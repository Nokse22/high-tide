# auto_load_widget.py
#
# Copyright 2025 Nokse <nokse@posteo.com>
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>.
#
# SPDX-License-Identifier: GPL-3.0-or-later

import threading

from gettext import gettext as _

from gi.repository import GLib, GObject, Gtk

from ..disconnectable_iface import IDisconnectable
from ..lib import utils
from .card_widget import HTCardWidget
from .generic_track_widget import HTGenericTrackWidget

import logging

logger = logging.getLogger(__name__)

# How many pages of hidden AI tracks to skip over before giving up
MAX_EMPTY_PAGES = 20

# A song clicked in a list that isn't loaded to its end: the rest is asked for
# this many songs at a time, up to this many
REST_PAGE = 100
MAX_REST = 10000


@Gtk.Template(
    resource_path="/io/github/nokse22/high-tide/ui/widgets/auto_load_widget.ui"
)
class HTAutoLoadWidget(Gtk.Box, IDisconnectable):
    __gtype_name__ = "HTAutoLoadWidget"

    content = Gtk.Template.Child()
    spinner = Gtk.Template.Child()

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        IDisconnectable.__init__(self)

        self.function = None
        self.type = None

        self.parent = None

        self.is_loading = False

        self.items = []

        self.items_limit = 50
        self.items_n = 0
        # Items requested so far, including the AI-generated ones left out
        self.offset = 0

        self.handler_id = None
        self.scrolled_window = None

        self.playlist = None
        # Called with a track removed from the playlist, after its row is gone
        self.on_track_removed = None
        # How the list is ordered: as the playlist is ("playlist"), the other way
        # round ("reversed"), or something else, as a sort or a search (None)
        self.playlist_order = "playlist"

        # What the tracks belong to (album, playlist, mix), see play_this
        self.source = None

        # Counts set_items() calls, so items still loading for the list shown
        # before are dropped
        self.generation = 0
        # The list is loaded to its end
        self.complete = False

        # The artist whose own albums these are (artist pages), see HTCardWidget
        self.artist_row = None

        # Returns whether to head each volume of an album with "Volume N", as
        # TIDAL does (#213): set by album pages with more than one volume
        self.show_volumes = None

    def reset(self):
        """Reset the widget so it can be reused with new data"""
        self.generation += 1
        self.items = []
        self.items_n = 0
        self.offset = 0
        self.type = None
        self.is_loading = False
        self.complete = False
        self.spinner.set_visible(False)

        # Scrolling to the end loads more again, also after the last list ran out
        if self.scrolled_window is not None and not (
            self.scrolled_window.handler_is_connected(self.handler_id)
        ):
            self.handler_id = self.scrolled_window.connect(
                "edge-reached", self._on_edge_reached
            )
            self.signals.append((self.scrolled_window, self.handler_id))

        if self.parent is not None:
            child = self.parent.get_first_child()
            while child:
                self.parent.remove(child)
                child = self.parent.get_first_child()

        # The rows shown before stop following the player
        for widget in self.disconnectables:
            widget.disconnect_all()
        self.disconnectables = []

    def set_function(self, function: callable) -> None:
        """
        Set the function to use to fetch new items, it needs to support limit and
            offset arguments

        Args:
            function (callable): the function to call
        """
        self.function = function

    def set_items(self, items: list) -> None:
        """
        Call once to set the initial items to display. Subsequent calls are supported.

        Args:
            items (list): the list of items
        """
        self.reset()

        if not items:
            return

        raw_items = list(items)
        self.offset = len(raw_items)
        # Fewer than the lists are loaded by: there are no more
        self.complete = len(raw_items) < self.items_limit
        self.items = utils.filter_ai_items(raw_items)

        if not self.items:
            return

        self.type = utils.get_type(self.items[0])
        generation = self.generation

        def _add():
            if generation != self.generation:
                return  # the list was set again meanwhile: that call adds its own
            if self.type == "track":
                self._add_tracks(self.items)
            elif self.type is not None:
                self._add_cards(self.items)

            self.items_n = len(self.items)

        GLib.idle_add(_add)

    def set_scrolled_window(self, scrolled_window) -> None:
        """
        Set the scrolled window

        Args:
            scrolled_window (Gtk.ScrolledWindow): the scrolled window
        """
        self.scrolled_window = scrolled_window
        self.handler_id = self.scrolled_window.connect(
            "edge-reached", self._on_edge_reached
        )
        self.signals.append((self.scrolled_window, self.handler_id))

    def th_load_items(self) -> None:
        """Load more items, this function can be called in a thread"""
        if self.is_loading or not self.function:
            return
        self.is_loading = True
        generation = self.generation
        function = self.function
        offset = self.offset
        GLib.idle_add(
            lambda: generation == self.generation and self.spinner.set_visible(True)
        )

        # Keep asking while the pages only hold hidden AI tracks, so the list
        # fills up instead of stopping early
        new_items = []
        for _page in range(MAX_EMPTY_PAGES):
            try:
                raw_items = function(limit=self.items_limit, offset=offset)
            except TypeError:
                raw_items = []
            except Exception:
                # Not the end of the list: the next try asks again
                GLib.idle_add(self._on_load_failed, generation)
                raise
            if not raw_items:
                break
            # Count what was fetched, so a page of hidden AI tracks doesn't make
            # the next request repeat the same items
            offset += len(raw_items)
            new_items = utils.filter_ai_items(raw_items)
            if new_items:
                break

        def _add():
            if generation != self.generation:
                return  # the list was set again meanwhile
            if not new_items:
                self._on_items_exhausted()
                return
            self.offset = offset
            self.items.extend(new_items)
            if self.type is None:
                self.type = utils.get_type(new_items[0])
            if self.type == "track":
                self._add_tracks(new_items)
            elif self.type is not None:
                self._add_cards(new_items)

            self.items_n += len(new_items)
            self.spinner.set_visible(False)
            self.is_loading = False

        GLib.idle_add(_add)

    def _on_load_failed(self, generation):
        if generation == self.generation:
            self.spinner.set_visible(False)
            self.is_loading = False

    def _load_more(self):
        try:
            self.th_load_items()
        except Exception:
            logger.exception("Error while loading more items")

    def _on_items_exhausted(self):
        self.complete = True
        if self.scrolled_window.handler_is_connected(self.handler_id):
            GObject.signal_handler_disconnect(self.scrolled_window, self.handler_id)
        self.spinner.set_visible(False)
        self.is_loading = False

    def _on_edge_reached(self, scrolled_window, pos):
        GObject.signal_handler_block(self.scrolled_window, self.handler_id)
        if pos == Gtk.PositionType.BOTTOM:
            threading.Thread(target=self._load_more).start()
        GObject.signal_handler_unblock(self.scrolled_window, self.handler_id)

    def _add_tracks(self, new_items):
        if self.parent is None:
            self.parent = Gtk.ListBox(css_classes=["tracks-list-box", "playable-tracks"])
            self.parent.set_header_func(self._volume_header)
            self.content.set_child(self.parent)
            self.signals.append(
                (
                    self.parent,
                    self.parent.connect("row-activated", self._on_tracks_row_selected),
                )
            )

        for index, track in enumerate(new_items):
            listing = HTGenericTrackWidget(track)
            self.disconnectables.append(listing)
            listing.source_of = lambda: self.source
            listing.index = index + self.items_n
            if self.playlist is not None:
                listing.set_playlist(
                    self.playlist,
                    lambda row=listing: self._remove_track_row(row),
                    lambda row=listing: self._place_of(row),
                )
            self.parent.append(listing)

    def _volume_header(self, row, before) -> None:
        """A "Volume N" heading above the first song of each volume"""
        volume = getattr(getattr(row, "track", None), "volume_num", None)
        previous = getattr(getattr(before, "track", None), "volume_num", None)
        if not (self.show_volumes and self.show_volumes()) or not volume or volume == previous:
            row.set_header(None)
            return
        header = row.get_header()
        if header is None or getattr(header, "volume", None) != volume:
            header = Gtk.Label(
                label=_("Volume {}").format(volume),
                xalign=0,
                margin_start=12,
                margin_top=6 if before is None else 18,
                margin_bottom=6,
                css_classes=["heading"],
            )
            header.volume = volume
            row.set_header(header)

    def set_playlist(self, playlist) -> None:
        """Let the tracks be removed from this playlist (one of the user's own)

        Args:
            playlist: The playlist the tracks belong to
        """
        self.playlist = playlist

    def _place_of(self, row) -> tuple:
        """Where a row's track is in the playlist: its position, if the list is in
        the playlist's order, and which copy of the track it is (0 for the first,
        -1 for the last)"""
        copy = sum(t.id == row.track.id for t in self.items[: row.index])
        if self.playlist_order == "reversed":
            copy = -1 - copy
        return (row.index if self.playlist_order == "playlist" else None), copy

    def _remove_track_row(self, row) -> None:
        track = row.track
        index = row.index
        if row not in self.disconnectables:
            # Sorted or searched meanwhile: the track has another row now, or none
            places = [i for i, t in enumerate(self.items) if t is track] or [
                i for i, t in enumerate(self.items) if t.id == track.id
            ]
            index = places[0] if places else None
            row = None
            if places and self.parent is not None:
                row = self.parent.get_row_at_index(index)

        if index is not None:
            del self.items[index]
            # The list the next items come from is one shorter too
            self.offset = max(0, self.offset - 1)
        if row is not None:
            self.items_n -= 1
            self.parent.remove(row)
            row.disconnect_all()
            self.disconnectables.remove(row)

            child = self.parent.get_first_child()
            while child:
                if child.index > index:
                    child.index -= 1
                child = child.get_next_sibling()

        if self.on_track_removed is not None:
            self.on_track_removed(track)

    def _add_cards(self, new_items):
        if self.parent is None:
            self.parent = Gtk.FlowBox(selection_mode=0)
            self.content.set_child(self.parent)

        for index, item in enumerate(new_items):
            card = HTCardWidget(item, artist_row=self.artist_row)
            self.disconnectables.append(card)
            self.parent.append(card)

    def _on_tracks_row_selected(self, list_box, row):
        player = utils.player_object
        player.play_this(self.items, row.index, source=self.source)
        if self.function is None or self.complete:
            return
        # The songs not loaded here yet are lined up too, once TIDAL gives them:
        # the clicked song starts meanwhile
        function, start, request = self.function, self.offset, player.list_request

        def fetch():
            rest = []
            last = None
            try:
                while len(rest) < MAX_REST and request == player.list_request:
                    page = function(limit=REST_PAGE, offset=start + len(rest))
                    ids = [getattr(item, "id", None) for item in page or []]
                    # The same songs again: not a list that loads in parts
                    if not ids or ids == last:
                        break
                    last = ids
                    rest.extend(page)
            except TypeError:
                pass  # not a list that loads in parts
            except Exception:
                logger.exception("Couldn't get the rest of the list to play")
            GLib.idle_add(player.add_rest_of_list, rest, request)

        threading.Thread(target=fetch, daemon=True).start()
