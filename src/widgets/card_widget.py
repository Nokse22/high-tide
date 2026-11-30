# card_widget.py
#
# Copyright 2023 Nokse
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
from gettext import ngettext
from typing import Union

from gi.repository import Adw, Gdk, Gio, GLib, Graphene, Gtk

from tidalapi.album import Album
from tidalapi.artist import Artist
from tidalapi.mix import Mix, MixV2
from tidalapi.playlist import Folder, Playlist
from tidalapi.media import Track
from tidalapi.page import PageItem

from ..disconnectable_iface import IDisconnectable
from ..lib import ai, utils
from .playlist_options import PlaylistOptions
from .track_menu import TrackMenu

import logging

logger = logging.getLogger(__name__)


def album_details_text(album) -> str | None:
    """An album's year and kind, as TIDAL shows them on an artist's page:
    "2026 • Album", "2022 • EP", "2026 • Single" """
    kinds = {"ALBUM": _("Album"), "EP": _("EP"), "SINGLE": _("Single")}
    kind = kinds.get(getattr(album, "type", None) or "", _("Album"))
    year = getattr(album, "year", None) or getattr(
        getattr(album, "release_date", None), "year", None
    )
    return f"{year} • {kind}" if year else kind


@Gtk.Template(resource_path="/io/github/nokse22/high-tide/ui/widgets/card_widget.ui")
class HTCardWidget(Adw.BreakpointBin, IDisconnectable):
    """A card widget that adapts to display different types of TIDAL content.

    This widget automatically configures itself based on the type of TIDAL item
    it receives (Track, Album, Artist, Playlist, Mix) and displays appropriate
    information and imagery. It handles click events to navigate to detail pages
    or start playback for tracks.
    """

    __gtype_name__ = "HTCardWidget"

    image = Gtk.Template.Child()
    click_gesture = Gtk.Template.Child()
    motion_controller = Gtk.Template.Child()
    play_revealer = Gtk.Template.Child()
    play_button = Gtk.Template.Child()
    more_revealer = Gtk.Template.Child()
    more_button = Gtk.Template.Child()
    title_label = Gtk.Template.Child()
    ai_label = Gtk.Template.Child()
    detail_label = Gtk.Template.Child()

    track_artist_label = Gtk.Template.Child()

    def __init__(
        self,
        item: Union[Track, Album, Artist, Playlist, Mix, MixV2],
        artist_row: Artist | None = None,
    ) -> None:
        """Initialize the card widget with a TIDAL item.

        Args:
            item: A TIDAL object (Track, Album, Artist, Playlist, or Mix) to display
            artist_row: On an artist's page, the artist whose own albums the row
                holds: an album shows its year and kind ("2026 • EP") instead of
                its artists (#476), and can be hidden from that page (#98)
        """
        self.artist_row = artist_row
        IDisconnectable.__init__(self)
        super().__init__()

        self.signals.append(
            (
                self.track_artist_label,
                self.track_artist_label.connect("activate-link", utils.open_uri),
            )
        )

        self.signals.append(
            (
                self.click_gesture,
                self.click_gesture.connect("released", self._on_click),
            )
        )

        self.signals.append(
            (
                self.motion_controller,
                self.motion_controller.connect("enter", self._on_enter),
            )
        )

        self.signals.append(
            (
                self.motion_controller,
                self.motion_controller.connect("leave", self._on_leave),
            )
        )

        self.signals.append(
            (
                self.play_button,
                self.play_button.connect("clicked", self._on_play_clicked),
            )
        )

        self.item: Union[Track, Album, Artist, Playlist, Mix, MixV2] = item

        self.action: str | None = None
        self.loading = False

        self._populate()

    def _populate(self):
        self.ai_label.set_visible(ai.is_ai(self.item))

        if isinstance(self.item, MixV2) or isinstance(self.item, Mix):
            self._make_mix_card()
            self.action = "win.push-mix-page"
        elif isinstance(self.item, Album):
            self._make_album_card()
            self.action = "win.push-album-page"
        elif isinstance(self.item, Playlist):
            self._make_playlist_card()
            self.action = "win.push-playlist-page"
        elif isinstance(self.item, Folder):
            self._make_folder_card()
            self.action = "win.push-folder-page"
        elif isinstance(self.item, Artist):
            self._make_artist_card()
            self.action = "win.push-artist-page"
        elif isinstance(self.item, Track):
            self._make_track_card()
        elif isinstance(self.item, PageItem):
            self._make_page_item_card()
        elif isinstance(self.item, utils.MyTracks):
            self._make_my_tracks_card()

    def _make_my_tracks_card(self) -> None:
        """Configure the card to open the saved tracks (TIDAL's My Tracks)"""
        self.title_label.set_label(self.item.name)
        self.title_label.set_tooltip_text(self.item.name)
        self.track_artist_label.set_visible(False)
        self.detail_label.set_visible(False)
        # A tile like the playlist folders', with a heart
        self.image.set_from_icon_name("heart-filled-symbolic")
        self.image.set_pixel_size(64)
        self.image.set_size_request(155, 155)
        self.image.add_css_class("folder-cover")
        self.play_revealer.set_visible(False)

    def _make_track_card(self) -> None:
        """Configure the card to display a Track item"""
        self.title_label.set_label(self.item.name)
        self.title_label.set_tooltip_text(self.item.name)
        self.track_artist_label.set_artists(self.item.artists)
        self.track_artist_label.set_label(
            _("Track by {}").format(self.track_artist_label.get_label())
        )
        self.detail_label.set_visible(False)

        self._add_track_menu()

        threading.Thread(
            target=utils.add_image, args=(self.image, self.item.album)
        ).start()

    def _add_track_menu(self) -> None:
        """Open the track menu on a right click or a long press, and from the ⋮
        shown on hover, with the play button moved to the left like other cards"""
        self.track_menu = TrackMenu(self, None, self.item, self.signals)
        self.more_revealer.set_visible(True)
        self.more_button.set_tooltip_text(_("More"))
        self.play_revealer.set_halign(Gtk.Align.START)
        self.signals.append(
            (
                self.more_button,
                self.more_button.connect("clicked", self._on_track_more_clicked),
            )
        )

        right_click = Gtk.GestureClick(button=Gdk.BUTTON_SECONDARY)
        long_press = Gtk.GestureLongPress(touch_only=True)
        for gesture in (right_click, long_press):
            self.add_controller(gesture)
            self.signals.append(
                (
                    gesture,
                    gesture.connect(
                        "pressed", lambda g, *a: self._on_menu_requested(g, *a)
                    ),
                )
            )

    def _on_track_more_clicked(self, button) -> None:
        # The menu belongs to the card: one of the ⋮'s own would close right
        # away (the ⋮ is in the part that hides again)
        ok, point = button.compute_point(
            self,
            Graphene.Point().init(button.get_width() / 2, button.get_height()),
        )
        if ok:
            self.track_menu.popup(point.x, point.y)
        else:
            self.track_menu.popup()

    def _on_menu_requested(self, gesture, *args) -> None:
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        x, y = args[-2], args[-1]
        self.track_menu.popup(x, y)

    def _make_mix_card(self) -> None:
        """Configure the card to display a Mix item"""
        self.title_label.set_label(self.item.title)
        self.title_label.set_tooltip_text(self.item.title)
        self.detail_label.set_label(self.item.sub_title)
        self.track_artist_label.set_visible(False)
        self._add_queue_menu(Gio.Menu(), _("Mix Options"))

        threading.Thread(target=utils.add_image, args=(self.image, self.item)).start()

    def _add_queue_menu(self, menu: Gio.Menu, tooltip: str, before_show=None) -> None:
        """The ⋮ and right-click menu with Play next and Add to queue for the
        whole album, playlist or mix (#259), then the items already in menu"""
        queue, actions = utils.queue_menu(self.item)
        self.insert_action_group("queue", actions)
        full = Gio.Menu()
        full.append_section(None, queue)
        if menu.get_n_items():
            full.append_section(None, menu)

        def refresh():
            utils.refresh_queue_menu(actions, self.item)
            if before_show:
                before_show()

        self._add_options_menu(full, tooltip, refresh)
        # The ⋮ is on the right: the play button moves to the left, like TIDAL's
        self.play_revealer.set_halign(Gtk.Align.START)

    def _make_album_card(self) -> None:
        """Configure the card to display an Album item"""
        self.title_label.set_label(self.item.name)
        self.title_label.set_tooltip_text(self.item.name)
        details = album_details_text(self.item) if self.artist_row else None
        if details:
            self.track_artist_label.set_visible(False)
            self.detail_label.set_label(details)
            self.detail_label.set_visible(True)
        else:
            self.track_artist_label.set_artists(self.item.artists)
            self.detail_label.set_visible(False)
        menu = Gio.Menu()
        if self.artist_row is not None:
            menu.append(_("Hide from this artist"), "album.hide")
            actions = Gio.SimpleActionGroup()
            hide = Gio.SimpleAction.new("hide", None)
            hide.connect("activate", self._on_hide_album)
            actions.add_action(hide)
            self.insert_action_group("album", actions)
            # Hidden or shown again from elsewhere (Undo, Preferences, another page)
            self.signals.append(
                (
                    utils.hidden_albums,
                    utils.hidden_albums.connect("changed", self._update_hidden),
                )
            )
            self._update_hidden()
        self._add_queue_menu(menu, _("Album Options"))

        threading.Thread(target=utils.add_image, args=(self.image, self.item)).start()

    def _on_hide_album(self, *_args) -> None:
        """Hide the album from this artist's page (#98), with Undo"""
        artist, album = self.artist_row, self.item
        utils.hidden_albums.hide(artist, album)
        toast = Adw.Toast(
            title=_("“{}” hidden from {}").format(album.name, artist.name),
            button_label=_("Undo"),
            timeout=5,
            use_markup=False,
        )
        toast.connect(
            "button-clicked",
            lambda *_: utils.hidden_albums.show(artist.id, album.id),
        )
        utils.toast_overlay.add_toast(toast)

    def _update_hidden(self, *_args) -> None:
        # Hidden albums are loaded too, with their cards hidden: shown again
        # (Undo, Preferences) they come back in place, without reloading
        hidden_ids = utils.hidden_albums.ids_for(self.artist_row.id)
        hidden = bool(utils.album_release_ids(self.item) & hidden_ids)
        if self.get_visible() == hidden:
            self.set_visible(not hidden)
            # On a View All page, its slot too, or an empty one stays. Afterwards:
            # a new card isn't in its slot yet
            GLib.idle_add(self._update_slot)

    def _update_slot(self) -> bool:
        parent = self.get_parent()
        if isinstance(parent, Gtk.FlowBoxChild):
            parent.set_visible(self.get_visible())
        return False

    def _make_playlist_card(self) -> None:
        """Configure the card to display a Playlist item"""
        self.title_label.set_label(self.item.name)
        self.title_label.set_tooltip_text(self.item.name)
        self.track_artist_label.set_visible(False)

        creator_name = "TIDAL"
        if self.item.creator is not None and self.item.creator.name is not None:
            creator_name = self.item.creator.name
        self.detail_label.set_label(_("By {}").format(creator_name))

        if PlaylistOptions.applies_to(self.item):
            # Own and saved playlists: also the options of their page, like TIDAL's
            self.playlist_options = PlaylistOptions(self.item)
            self.insert_action_group("playlist", self.playlist_options.actions)
            self._add_queue_menu(
                self.playlist_options.menu,
                _("Playlist Options"),
                self.playlist_options.update,
            )
        else:
            self._add_queue_menu(Gio.Menu(), _("Playlist Options"))

        threading.Thread(target=utils.add_image, args=(self.image, self.item)).start()

    def _make_folder_card(self) -> None:
        """Configure the card to display a playlist folder"""
        self.title_label.set_label(self.item.name or "")
        self.title_label.set_tooltip_text(self.item.name or "")
        self.track_artist_label.set_visible(False)
        count = self.item.total_number_of_items or 0
        self.detail_label.set_label(
            ngettext("{} playlist", "{} playlists", count).format(count)
        )
        # Like TIDAL's: the folder icon in the accent colour on a tinted tile
        self.image.set_from_icon_name("folder-symbolic")
        self.image.set_pixel_size(64)
        self.image.set_size_request(155, 155)
        self.image.add_css_class("folder-cover")

        # Rename, delete, a new playlist in it: on hover (⋮) and on a right click
        # or a long press
        menu, actions = utils.folder_menu(self.item)
        self.insert_action_group("folder", actions)
        self._add_options_menu(menu, _("Folder Options"))
        self.play_revealer.set_visible(False)

    def _add_options_menu(self, menu: Gio.Menu, tooltip: str, before_show=None) -> None:
        """A menu shown by the ⋮ on hover and by a right click or a long press.
        It belongs to the card: a menu of the ⋮'s own closed right away (the ⋮ is
        in the part that hides again)."""
        self._options_menu = menu
        self._options_before_show = before_show
        self.more_revealer.set_visible(True)
        self.more_button.set_tooltip_text(tooltip)
        self.signals.append(
            (
                self.more_button,
                self.more_button.connect("clicked", self._on_options_button_clicked),
            )
        )
        right_click = Gtk.GestureClick(button=Gdk.BUTTON_SECONDARY)
        long_press = Gtk.GestureLongPress(touch_only=True)
        for gesture in (right_click, long_press):
            self.add_controller(gesture)
            self.signals.append(
                (gesture, gesture.connect("pressed", self._on_options_requested))
            )

    def _on_options_requested(self, gesture, *args) -> None:
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self._show_options_menu(args[-2], args[-1])

    def _on_options_button_clicked(self, button) -> None:
        ok, point = button.compute_point(
            self, Graphene.Point().init(button.get_width() / 2, button.get_height())
        )
        self._show_options_menu(point.x, point.y)

    def _show_options_menu(self, x: float, y: float) -> None:
        if self._options_before_show:
            self._options_before_show()
        popover = Gtk.PopoverMenu.new_from_model_full(
            self._options_menu, Gtk.PopoverMenuFlags.NESTED
        )
        popover.set_has_arrow(False)
        popover.set_parent(self)
        self.options_popover = popover
        rect = Gdk.Rectangle()
        rect.x, rect.y, rect.width, rect.height = int(x), int(y), 1, 1
        popover.set_pointing_to(rect)
        popover.connect(
            "closed", lambda p: GLib.idle_add(lambda: (p.unparent(), False)[1])
        )
        # GTK adds the line between the menu's sections a moment after it's made:
        # opened at once, it's sized without it and has to scroll
        GLib.idle_add(lambda: (popover.popup(), False)[1])

    def _make_artist_card(self) -> None:
        """Configure the card to display an Artist item"""
        self.title_label.set_label(self.item.name)
        self.title_label.set_tooltip_text(self.item.name)
        self.detail_label.set_label(_("Artist"))
        self.track_artist_label.set_visible(False)
        self._add_artist_menu()

        threading.Thread(target=utils.add_image, args=(self.image, self.item)).start()

    def _add_artist_menu(self) -> None:
        """The ⋮ and right-click menu of an artist card: what the artist page's
        buttons do (radio, collection, share, block), so the page needn't open"""
        artist = self.item
        actions = Gio.SimpleActionGroup()

        def add(name, function):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda *_: function())
            actions.add_action(action)

        def toggle_collection():
            if utils.is_favourited(artist):
                target = utils.th_remove_from_my_collection
            else:
                target = utils.th_add_to_my_collection
            threading.Thread(target=target, args=(None, artist), daemon=True).start()

        add(
            "radio",
            lambda: self.activate_action(
                "win.push-artist-radio-page", GLib.Variant("s", str(artist.id))
            ),
        )
        add("collection", toggle_collection)
        add("share", lambda: utils.share_this(artist))
        add("block", lambda: utils.toggle_blocked(artist))
        self.insert_action_group("artist", actions)

        menu = Gio.Menu()

        def fill():
            # Following and blocking can change meanwhile: labelled when shown
            menu.remove_all()
            menu.append(_("Go to artist radio"), "artist.radio")
            if utils.is_favourited(artist):
                menu.append(_("Remove from my collection"), "artist.collection")
            else:
                menu.append(_("Add to my collection"), "artist.collection")
            menu.append(_("Copy share url"), "artist.share")
            if utils.is_blocked(artist):
                menu.append(_("Unblock artist"), "artist.block")
            else:
                menu.append(_("Block artist"), "artist.block")

        fill()
        self._add_options_menu(menu, _("Artist Options"), fill)
        self.play_revealer.set_halign(Gtk.Align.START)

    def _make_page_item_card(self) -> None:
        """Configure the card to display a PageItem"""

        def _get_item():
            if self.item.type == "PLAYLIST":
                self.item = utils.get_playlist(self.item.artifact_id)
            elif self.item.type == "TRACK":
                self.item = utils.get_track(self.item.artifact_id)
            elif self.item.type == "ARTIST":
                self.item = utils.get_artist(self.item.artifact_id)
            elif self.item.type == "ALBUM":
                self.item = utils.get_album(self.item.artifact_id)

            GLib.idle_add(self._populate)

        threading.Thread(target=_get_item).start()

    def _on_enter(self, *args) -> None:
        self.play_revealer.set_reveal_child(True)
        self.more_revealer.set_reveal_child(True)

    def _on_leave(self, *args) -> None:
        self.play_revealer.set_reveal_child(False)
        self.more_revealer.set_reveal_child(False)

    def _on_play_clicked(self, *args) -> None:
        """Start playback of the card's item without opening its page."""
        if self.loading:
            return

        self.loading = True
        self.play_button.set_child(Adw.Spinner())

        def th_get_tracks():
            item = self.item
            tracks = None
            try:
                if isinstance(item, PageItem):
                    item = item.get()
                elif isinstance(item, MixV2):
                    item = utils.get_mix(item.id)
                tracks = utils.player_object.get_track_list(item)
            except Exception:
                logger.exception("Could not get the tracks of %s", item)

            GLib.idle_add(_on_tracks_loaded, item, tracks)

        def _on_tracks_loaded(item, tracks):
            self.loading = False
            self.play_button.set_icon_name("media-playback-start-symbolic")
            if tracks:
                utils.player_object.play_this(item, 0, tracks)

        threading.Thread(target=th_get_tracks).start()

    def _on_click(self, *args) -> None:
        """Handle click events on the card.

        For non-track items, activates the appropriate navigation action to show
        the detail page. For track items, starts playback immediately.
        """
        if isinstance(self.item, utils.MyTracks):
            self.activate_action("win.push-my-tracks-page", None)
        elif self.action:
            self.activate_action(self.action, GLib.Variant("s", str(self.item.id)))
        elif isinstance(self.item, Track):
            utils.player_object.play_this(self.item)
        elif isinstance(self.item, PageItem) and self.item.type == "TRACK":

            def _get():
                GLib.idle_add(utils.player_object.play_this, self.item.get())

            threading.Thread(target=_get).start()
