# track_list_page.py
#
# Copyright 2023 p0ryae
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

import logging
import threading
from gettext import gettext as _
from gettext import ngettext

from gi.repository import Gio, GLib, Gtk, Pango
from tidalapi.playlist import Playlist

from ..lib import utils
from ..widgets.link_label_widget import show_full_names
from .page import Page

logger = logging.getLogger(__name__)

# The sort choices that order the whole list: by title, artist, album, duration
SORTED_WHOLE = (1, 2, 3, 4)
RECENTLY_ADDED = 5


def shortening_factory() -> Gtk.SignalListItemFactory:
    """For a dropdown's button: a text too long for the space ends in "…", where the
    button would otherwise be as wide as the text"""

    def on_bind(_factory, item):
        text = item.get_item().get_string()
        item.set_child(Gtk.Label(label=text, ellipsize=Pango.EllipsizeMode.END, xalign=0))

    factory = Gtk.SignalListItemFactory()
    factory.connect("bind", on_bind)
    return factory


class TrackListPage(Page):
    """Base class for pages displaying a list of tracks with sorting and autoload"""

    __gtype_name__ = "TrackListPage"

    waits_for_favourites = True

    original_tracks = []
    # The whole list in the chosen order, while it is shown sorted
    sorted_whole = []
    current_sort = 0
    auto_load = None
    loading_all = False
    changed_while_loading = False

    def _setup_ui(
        self, builder, title, subtitle, tracks, reload_function=None, hide_share=False
    ):
        self.append(builder.get_object("_main"))
        self.fit_header(builder)

        self.auto_load = builder.get_object("_auto_load")
        # Its rows are disconnected with the page
        self.disconnectables.append(self.auto_load)
        self.auto_load.source = getattr(self, "item", None)
        self.auto_load.set_scrolled_window(self.scrolled_window)
        self.auto_load.set_items(tracks)
        if reload_function:
            self.auto_load.set_function(reload_function)
        self.auto_load.on_track_removed = self._on_track_removed

        self.set_title(title)
        builder.get_object("_title_label").set_label(title)
        builder.get_object("_first_subtitle_label").set_label(subtitle)
        show_full_names(
            builder.get_object("_title_label"),
            builder.get_object("_first_subtitle_label"),
        )
        item = getattr(self, "item", None)
        num_tracks = getattr(item, "num_tracks", None) or len(tracks)
        total_duration = getattr(item, "duration", None) or sum(
            (t.duration or 0) for t in tracks
        )
        self.count_label = builder.get_object("_second_subtitle_label")
        self.shown_count = num_tracks
        self.shown_duration = total_duration
        self._show_count()

        play_btn = builder.get_object("_play_button")
        shuffle_btn = builder.get_object("_shuffle_button")
        in_my_collection_btn = builder.get_object("_in_my_collection_button")
        share_button = builder.get_object("_share_button")

        self.signals.extend(
            [
                (play_btn, play_btn.connect("clicked", self.on_play_button_clicked)),
                (
                    shuffle_btn,
                    shuffle_btn.connect("clicked", self.on_shuffle_button_clicked),
                ),
                (
                    in_my_collection_btn,
                    in_my_collection_btn.connect(
                        "clicked",
                        lambda btn: utils.on_in_to_my_collection_button_clicked(
                            btn, getattr(self, "item", None)
                        ),
                    ),
                ),
            ]
        )

        if hide_share:
            share_button.set_visible(False)
        else:
            self.signals.append(
                (
                    share_button,
                    share_button.connect(
                        "clicked",
                        lambda *_: utils.share_this(getattr(self, "item", None)),
                    ),
                )
            )

        utils.set_in_my_collection_button(
            in_my_collection_btn,
            bool(getattr(self, "item", None)) and utils.is_favourited(self.item),
        )

        image = builder.get_object("_image")
        if getattr(self, "item", None):
            threading.Thread(target=utils.add_image, args=(image, self.item)).start()

        self._setup_page_menu(builder)
        self._setup_download_status(builder)

        sort_dropdown = builder.get_object("_sort_by_dropdown")
        sort_dropdown.connect("notify::selected", self.on_sort_changed)
        # The open list keeps the full texts and the check mark
        sort_dropdown.set_list_factory(sort_dropdown.get_factory())
        sort_dropdown.set_factory(shortening_factory())
        self.sort_dropdown = sort_dropdown

        self._setup_search(builder)

    def _whole_length(self) -> int:
        """How long the whole list is. A playlist's videos are in its list too, but
        TIDAL doesn't count them as tracks"""
        item = getattr(self, "item", None)
        length = getattr(item, "num_tracks", None) or 0
        if isinstance(item, Playlist):
            length += max(0, item.num_videos or 0)
        return length

    def _show_count(self) -> None:
        self.count_label.set_label(
            ngettext("{} track ({})", "{} tracks ({})", self.shown_count).format(
                self.shown_count,
                utils.pretty_duration(self.shown_duration),
            )
        )

    def _on_track_removed(self, track) -> None:
        """A song was removed from the playlist (one of the user's own): it leaves
        the page's lists too, or sorting or searching would show it again"""
        for tracks in (self.original_tracks, self.sorted_whole):
            # This very row's song, or else the first one with its id (songs
            # loaded while scrolling aren't the ones kept here)
            places = [i for i, t in enumerate(tracks) if t is track] or [
                i for i, t in enumerate(tracks) if t is not None and t.id == track.id
            ]
            if places:
                del tracks[places[0]]
        item = getattr(self, "item", None)
        if getattr(item, "num_tracks", None):
            item.num_tracks -= 1
        if self.loading_all:
            self.changed_while_loading = True
        self.shown_count = max(0, self.shown_count - 1)
        self.shown_duration = max(0, self.shown_duration - (track.duration or 0))
        self._show_count()

    def on_track_added(self, track) -> None:
        """A song was added at the end of the playlist (one of the user's own): it
        shows here too"""
        if self.auto_load is None:
            return  # still loading
        total = self._whole_length()
        all_loaded = self._all_loaded()
        self.item.num_tracks = (self.item.num_tracks or 0) + 1
        self.shown_count += 1
        self.shown_duration += track.duration or 0
        self._show_count()
        if all_loaded:
            self.original_tracks.append(track)
        if self.loading_all:
            # What arrives was asked for without it: fetched again
            self.changed_while_loading = True
        elif self.search_query or self.current_sort:
            if self.search_query:
                self._load_all_tracks()
            self._show_tracks()
        elif self.auto_load.offset >= total and not self.auto_load.is_loading:
            self.auto_load.append_item(track)

    def _setup_download_status(self, builder) -> None:
        """The download icon with "3 of 10" while downloading (short: the header
        is narrow), then "Downloaded", next to the track count"""
        item = getattr(self, "item", None)
        downloads = utils.downloads
        if item is None or downloads is None:
            return
        box = builder.get_object("_download_status")
        label = builder.get_object("_download_status_label")

        def update(*_args):
            state = downloads.state(item)
            box.set_visible(state != "none")
            if state == "downloading":
                saved, total = downloads.progress(item)
                label.set_label(_("{} of {}").format(saved, total))
                box.set_tooltip_text(
                    _("Downloading: {} of {} songs saved").format(saved, total)
                )
            elif state == "partial":
                saved, total = downloads.progress(item)
                label.set_label(_("{} of {}").format(saved, total))
                box.set_tooltip_text(
                    _("{} of {} songs saved. The rest will be downloaded later").format(
                        saved, total
                    )
                )
            elif state == "downloaded":
                label.set_label(_("Downloaded"))
                box.set_tooltip_text(None)

        update()
        self.signals.append((downloads, downloads.connect("changed", update)))

    def _setup_page_menu(self, builder) -> None:
        """The ⋮ menu: Play next and Add to queue for the whole album, playlist
        or mix (#259). Playlist pages add their own options to page_menu."""
        self.page_menu = Gio.Menu()
        item = getattr(self, "item", None)
        if item is None:
            return
        queue, actions = utils.queue_menu(item)
        self.page_menu.append_section(None, queue)
        # On the content, not the page: the page's scrolled window doesn't see
        # action groups inserted on the page
        builder.get_object("_main").insert_action_group("queue", actions)
        menu_button = builder.get_object("_playlist_menu_button")
        menu_button.set_menu_model(self.page_menu)
        self.signals.append(
            (
                menu_button,
                menu_button.connect(
                    "notify::active",
                    lambda b, _p: b.get_active()
                    and utils.refresh_queue_menu(actions, item),
                ),
            )
        )
        menu_button.set_tooltip_text(
            {
                "album": _("Album Options"),
                "mix": _("Mix Options"),
            }.get(utils.get_type(item), _("Playlist Options"))
        )
        menu_button.set_visible(True)

    def _setup_search(self, builder) -> None:
        """A search field above the list, hidden until the search button, Ctrl+F or
        typing on the page opens it; it filters the list by title, artist or album"""
        self.search_query = ""
        self.loading_all = False
        self.search_bar = builder.get_object("_search_bar")
        self.search_entry = builder.get_object("_search_entry")
        search_button = builder.get_object("_search_button")

        self.setup_search_bar(self.search_bar, self.search_entry, search_button)

        self.signals.extend(
            [
                (
                    self.search_entry,
                    self.search_entry.connect("search-changed", self._on_search_changed),
                ),
                (
                    self.search_bar,
                    self.search_bar.connect(
                        "notify::search-mode-enabled", self._on_search_mode_changed
                    ),
                ),
            ]
        )

    def _on_search_mode_changed(self, search_bar, _pspec) -> None:
        if search_bar.get_search_mode():
            # The field is at the top of the list
            self.scrolled_window.get_vadjustment().set_value(0)
        else:
            self.search_entry.set_text("")

    def _on_search_changed(self, entry) -> None:
        query = utils.search_text(entry.get_text().strip())
        if query == self.search_query:
            return
        self.search_query = query
        if query:
            self._load_all_tracks()
        self._show_tracks()

    def _load_all_tracks(self) -> None:
        """Fetch the songs not loaded yet (pages load 50 at first), so a search
        covers the whole album or playlist"""
        item = getattr(self, "item", None)
        total = self._whole_length()
        if self.loading_all or not hasattr(item, "tracks"):
            return
        if len(self.original_tracks) >= total:
            return
        self.loading_all = True

        def fetch():
            tracks = list(self.original_tracks)
            try:
                while len(tracks) < total:
                    page = item.tracks(limit=100, offset=len(tracks))
                    if not page:
                        break
                    tracks.extend(page)
            except Exception:
                logger.exception("Error while loading all songs for the search")
            GLib.idle_add(done, tracks)

        def done(tracks):
            self.loading_all = False
            if self.changed_while_loading:
                # A song was removed meanwhile: these may still hold it, or miss
                # the one after it. Or one was added. Fetched again from what is
                # listed now
                self.changed_while_loading = False
                self._load_all_tracks()
                self.auto_load.spinner.set_visible(self.loading_all)
                return False
            self.original_tracks = tracks
            if self.search_query:
                self._show_tracks()
            elif self.current_sort in SORTED_WHOLE:
                self._show_sorted()
            return False

        threading.Thread(target=fetch, daemon=True).start()

    def _show_tracks(self) -> None:
        """Show the list in the chosen order, filtered by the search if any"""
        if not self.search_query:
            self.current_sort = None  # shows the list again as sorted
            self.on_sort_changed(self.sort_dropdown, None)
            return
        valid_tracks = [t for t in self.original_tracks if t is not None]
        ordered = self._sorted(self.current_sort, valid_tracks)
        self.auto_load.playlist_order = (
            "reversed" if self.current_sort == RECENTLY_ADDED else None
        )
        self.auto_load.set_function(None)
        self.auto_load.set_items(
            [t for t in ordered if utils.matches_search(t, self.search_query)]
        )
        if self.loading_all:
            # Searched again once the rest of the list is here
            self.auto_load.spinner.set_visible(True)

    def on_sort_changed(self, dropdown, _pspec):
        selected = dropdown.get_selected()
        if selected == self.current_sort:
            return
        self.current_sort = selected
        if getattr(self, "search_query", ""):
            self._show_tracks()
            return
        if selected in SORTED_WHOLE:
            # The songs not loaded yet (pages load 50 at first) are sorted too
            self._load_all_tracks()
        self._show_sorted()

    def _show_sorted(self) -> None:
        """Show the list in the chosen order"""
        selected = self.current_sort
        valid_tracks = [t for t in self.original_tracks if t is not None]
        sorted_tracks = self._sorted(selected, valid_tracks)
        self.auto_load.playlist_order = {0: "playlist", RECENTLY_ADDED: "reversed"}.get(
            selected
        )

        if selected == 0 and hasattr(self.item, "tracks"):
            # After a search loaded all songs: show the first ones again and load the
            # rest while scrolling, as when the page opened
            sorted_tracks = sorted_tracks[: self.auto_load.items_limit]
            self.auto_load.set_function(getattr(self.item, "tracks", None))
        elif selected == RECENTLY_ADDED and not self._all_loaded():
            # Asked from the end of the list, 50 at a time
            self.auto_load.set_function(self.load_new_recently_added)
            self.auto_load.set_items([])
            threading.Thread(
                target=self._load_recently_added,
                args=(self.auto_load.generation,),
                daemon=True,
            ).start()
            return
        elif selected in SORTED_WHOLE or selected == RECENTLY_ADDED:
            # The first ones, and the rest while scrolling
            whole = self.sorted_whole = sorted_tracks
            sorted_tracks = whole[: self.auto_load.items_limit]
            self.auto_load.set_function(
                lambda limit=50, offset=0: whole[offset : offset + limit]
            )
        else:
            self.auto_load.set_function(None)

        self.auto_load.set_items(sorted_tracks)
        if self.loading_all and selected in SORTED_WHOLE:
            # Sorted again once the rest of the list is here
            self.auto_load.spinner.set_visible(True)

    def _sorted(self, selected, tracks):
        sort_map = {
            0: lambda tracks: tracks.copy(),
            1: lambda tracks: sorted(
                tracks, key=lambda t: t.name.lower() if t.name else ""
            ),
            2: lambda tracks: sorted(
                tracks,
                key=lambda t: (
                    t.artist.name.lower() if t.artist and t.artist.name else ""
                ),
            ),
            3: lambda tracks: sorted(
                tracks,
                key=lambda t: t.album.name.lower() if t.album and t.album.name else "",
            ),
            4: lambda tracks: sorted(tracks, key=lambda t: t.duration or 0),
            # (a mix has no such order: it stays as it is)
            RECENTLY_ADDED: lambda tracks: (
                list(reversed(tracks))
                if hasattr(self.item, "tracks")
                else tracks.copy()
            ),
        }
        return sort_map.get(selected, lambda t: t.copy())(tracks)

    def _all_loaded(self) -> bool:
        """Whether every song of the list is here (pages load 50 at first)"""
        item = getattr(self, "item", None)
        if not hasattr(item, "tracks"):
            return True
        return len(self.original_tracks) >= self._whole_length()

    def _load_recently_added(self, generation) -> None:
        try:
            self.auto_load.th_load_items()
        except Exception:
            logger.exception("Error while loading the recently added songs")
            GLib.idle_add(self._show_loaded_recently_added, generation)

    def _show_loaded_recently_added(self, generation) -> None:
        """TIDAL can't be reached: the songs that are here, last first"""
        if generation != self.auto_load.generation:
            return  # another order or a search was chosen meanwhile
        valid_tracks = [t for t in self.original_tracks if t is not None]
        self.auto_load.set_function(None)
        self.auto_load.set_items(list(reversed(valid_tracks)))

    def load_new_recently_added(self, limit, offset):
        length = self._whole_length() or len(self.original_tracks)
        reversed_offset = max(0, length - offset - limit)
        # The last ones asked for are fewer: the start of the list
        reversed_limit = min(limit, length - offset)
        if reversed_limit <= 0:
            return []
        return list(
            reversed(self.item.tracks(limit=reversed_limit, offset=reversed_offset))
        )




