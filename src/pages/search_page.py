# search_page.py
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

from gettext import gettext as _

from gi.repository import Gdk, Graphene, Gtk
from tidalapi.album import Album
from tidalapi.artist import Artist
from tidalapi.playlist import Playlist
from tidalapi.media import Track

from ..disconnectable_iface import IDisconnectable
from ..lib import utils
from ..widgets import HTCarouselWidget, HTTopHitWidget
from .page import Page


class HTSearchPage(Page):
    """It is used to display the search results. The arrow keys move through them
    and Enter opens the one they're on, as a click does."""

    __gtype_name__ = "HTSearchPage"

    def __init__(self, _search):
        IDisconnectable.__init__(self)
        super().__init__()

        self.search = _search

        self.results = None

        # The results as shown, row by row, and what opens each
        self.rows = []
        self.openers = {}
        self.keys = None

    def _load_async(self) -> None:
        self.results = utils.session.search(
            self.search, [Artist, Album, Playlist, Track], 10
        )
        playlists = utils.search_playlists(self.search, 10)
        if playlists is not None:
            self.results["playlists"] = playlists

    def _load_finish(self) -> None:
        # Instead of the "Loading..." every page starts with
        self.set_title(self.search)

        top_hit = self.results.get("top_hit")
        if top_hit is not None and utils.filter_ai_items([top_hit]):
            self.append(HTTopHitWidget(top_hit))

        self.new_carousel_for(_("Artists"), self.results["artists"])
        self.new_carousel_for(_("Albums"), self.results["albums"])
        self.new_carousel_for(_("Playlists"), self.results["playlists"])
        self.new_carousel_for(_("Tracks"), self.results["tracks"])

        self._setup_keys()

    def _setup_keys(self) -> None:
        child = self.content.get_first_child()
        while child is not None:
            widgets = []
            if isinstance(child, HTTopHitWidget):
                widgets.append(child)
            elif isinstance(child, HTCarouselWidget):
                card = child.cards_box.get_first_child()
                while card is not None:
                    widgets.append(card)
                    card = card.get_next_sibling()
            row = []
            for widget in widgets:
                # The part that takes clicks: a card itself (a BreakpointBin)
                # can't have the focus, it hands it to its child
                card = widget.click_gesture.get_widget()
                card.set_focusable(True)
                self.openers[card] = widget._on_click
                row.append(card)
            if row:
                self.rows.append(row)
            child = child.get_next_sibling()

        self.signals.extend(
            [
                (self, self.connect("shown", self._watch_keys)),
                (self, self.connect("hiding", self._stop_watching_keys)),
            ]
        )
        if utils.navigation_view.get_visible_page() is self:
            self._watch_keys()

    def _watch_keys(self, *_args) -> None:
        # On the window: right after a search nothing on the page has the focus
        self._stop_watching_keys()
        self.keys = Gtk.EventControllerKey()
        self.keys.connect("key-pressed", self._on_key_pressed)
        self.get_root().add_controller(self.keys)

    def _stop_watching_keys(self, *_args) -> None:
        if self.keys is not None:
            self.keys.get_widget().remove_controller(self.keys)
            self.keys = None

    def disconnect_all(self, *args) -> None:
        self._stop_watching_keys()
        self.rows = []
        self.openers = {}
        super().disconnect_all(*args)

    def _on_key_pressed(self, controller, keyval, _keycode, state) -> bool:
        if state & Gtk.accelerator_get_default_mod_mask() or not self.rows:
            return False
        window = controller.get_widget()
        focus = window.get_focus()
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_space):
            if focus not in self.openers:
                return False
            self.openers[focus]()
            return True

        step = {
            Gdk.KEY_Up: (-1, 0),
            Gdk.KEY_KP_Up: (-1, 0),
            Gdk.KEY_Down: (1, 0),
            Gdk.KEY_KP_Down: (1, 0),
            Gdk.KEY_Left: (0, -1),
            Gdk.KEY_KP_Left: (0, -1),
            Gdk.KEY_Right: (0, 1),
            Gdk.KEY_KP_Right: (0, 1),
        }.get(keyval)
        if step is None:
            return False
        if focus is not None and not focus.is_ancestor(self):
            # Outside the page the arrows are only taken from a button that was
            # clicked, not from one the keyboard is on
            if window._focus_by_keyboard or not isinstance(focus, Gtk.Button):
                return False
            focus = None

        down, along = step
        if self.get_direction() == Gtk.TextDirection.RTL:
            along = -along
        card = self._next_card(focus, down, along)
        if card is None:
            return False
        card.grab_focus()
        window.set_focus_visible(True)
        # GTK scrolls just to the card's edge, which cuts off the ring around it
        around = card.get_parent()
        viewport = around.get_ancestor(Gtk.Viewport)
        while viewport is not None:
            viewport.scroll_to(around, None)
            viewport = viewport.get_parent().get_ancestor(Gtk.Viewport)
        return True

    def _next_card(self, focus, down: int, along: int):
        """The result to go to from focus, None to leave the key to GTK (Up from
        the first row goes to the header bar)"""
        # The play button of a card counts as the card
        while focus is not None and focus not in self.openers:
            focus = focus.get_parent()
        if focus is None:
            return self.rows[0][0] if down >= 0 and along >= 0 else None
        index = next(i for i, row in enumerate(self.rows) if focus in row)
        row = self.rows[index]
        if along:
            return row[min(max(row.index(focus) + along, 0), len(row) - 1)]
        if index + down < 0:
            return None
        if index + down >= len(self.rows):
            return focus
        # The one right above or below on screen: each row scrolls on its own
        left = self._left_of(focus)
        return min(
            self.rows[index + down], key=lambda card: abs(self._left_of(card) - left)
        )

    def _left_of(self, card) -> float:
        _ok, point = card.compute_point(self, Graphene.Point().init(0, 0))
        return point.x
