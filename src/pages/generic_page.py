# generic_page.py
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

import logging
import threading
import time
from gettext import gettext as _

from gi.repository import Gio, GLib, Gtk

from tidalapi.media import Track
from tidalapi.page import (
    HorizontalList,
    HorizontalListWithContext,
    ItemList,
    PageLinks,
    ShortcutList,
    TextBlock,
    TrackList,
)

from ..disconnectable_iface import IDisconnectable
from ..lib import utils
from ..widgets import HTShorcutsWidget, HTShorcutWidget
from .page import Page

logger = logging.getLogger(__name__)

# Home is loaded again when it's shown after this long (seconds): TIDAL changes its
# rows through the day, and High Tide can stay open for days
REFRESH_AFTER = 60 * 60
# How long "Loading..." is shown for that before the rows from before come back
REFRESH_WAIT = 3
# After it failed (no network), how long until it's tried again
REFRESH_RETRY = 5 * 60


class HTGenericPage(Page):
    """A generic page that can display any TIDAL API page content.

    This page dynamically renders content from TIDAL API page objects,
    automatically creating appropriate widgets based on the content type
    (tracks, carousels, shortcuts, etc.). It's used for displaying various
    TIDAL pages like home, explore, genres, and search results.
    """

    __gtype_name__ = "HTGenericPage"

    function = None
    page = None
    # Home: rows can be hidden with Customize Home (setting home-hidden-rows)
    hideable = False
    # When the rows shown were asked for (the clock's time, which goes on while the
    # computer sleeps), None until they are here
    loaded_at = None
    _refreshing = False
    _refresh_failed_at = 0.0
    # Rows that came too late to be shown: (page, when they were asked for)
    _late = None

    @classmethod
    def new_from_function(cls, function) -> "HTGenericPage":
        """Create a new generic page instance from a function that returns page data.

        This is useful for dynamic pages such as the home page, explore page,
        genres, or search results. The provided function is called to fetch
        the page content when the page is loaded.

        Args:
            function: A callable that returns a TIDAL API page object when called

        Returns:
            HTGenericPage: A new instance configured with the provided function
        """
        instance = cls()
        # What Page itself connected, which outlives the rows (_replace_rows)
        instance._own_signals = len(instance.signals)

        instance.function = function

        return instance

    def _load_async(self) -> None:
        self.page = self.function()
        # Blocked items are left out, so wait for the blocked lists after login
        utils.blocked_loaded.wait(10)

    def _load_finish(self) -> None:
        self.set_title(self.page.title or "")

        # (TIDAL's row id, title, widget) of each row shown, for Customize Home
        self.rows = []

        for category in self.page.categories:
            last_widget = self.content.get_last_child()
            self._add_category(category)
            widget = self.content.get_last_child()
            module_id = getattr(category, "module_id", None)
            if widget is not last_widget and module_id:
                self.rows.append((module_id, category.title or "", widget))

        if self.hideable:
            self.apply_hidden_rows()
        self.loaded_at = time.time()

    def refresh_if_old(self) -> None:
        """Load the page again if its rows are old. Called when the page comes into
        view, never while it's looked at. Rows that don't come within REFRESH_WAIT
        wait for the next time it's shown, and without a network the old ones stay."""
        now = time.time()
        if (
            self._refreshing
            or self.loaded_at is None
            or now - self.loaded_at < REFRESH_AFTER
            or now - self._refresh_failed_at < REFRESH_RETRY
        ):
            return
        late, self._late = self._late, None
        if late and now - late[1] < REFRESH_AFTER:
            self._replace_rows(*late)
            return

        self._refreshing = True
        self.content_stack.set_visible_child_name("loading")
        GLib.timeout_add_seconds(REFRESH_WAIT, self._stop_waiting)
        threading.Thread(target=self._th_refresh, args=(now,), daemon=True).start()

    def _th_refresh(self, asked_at: float) -> None:
        try:
            page = self.function()
        except Exception:
            logger.exception("Couldn't load the page again, keeping it as it was")
            page = None
        GLib.idle_add(self._on_refreshed, page, asked_at)

    def _stop_waiting(self) -> bool:
        if self._refreshing:
            self.content_stack.set_visible_child_name("content")
        return False

    def _on_refreshed(self, page, asked_at: float) -> None:
        self._refreshing = False
        if self.get_root() is None:
            return  # closed meanwhile (logged out)
        if page is None:
            self._refresh_failed_at = time.time()
            self.content_stack.set_visible_child_name("content")
        elif (
            self.content_stack.get_visible_child_name() == "loading"
            or not self.get_mapped()
        ):
            self._replace_rows(page, asked_at)
        else:
            self._late = (page, asked_at)

    def _replace_rows(self, page, asked_at: float) -> None:
        """Show the rows of page instead of the ones shown. If they can't be put
        together, the ones shown stay."""
        widgets = []
        child = self.content.get_first_child()
        while child:
            widgets.append(child)
            child = child.get_next_sibling()
        before = (self.page, self.rows, self.get_title())
        # What the new rows connect goes in new lists, so the old ones can be let go
        old = IDisconnectable()
        for name in ("signals", "bindings", "disconnectables"):
            setattr(old, name, getattr(self, name))
            setattr(self, name, [])

        self.page = page
        try:
            self._load_finish()
            self.loaded_at = asked_at
        except Exception:
            logger.exception("Couldn't show the page loaded again, keeping it as it was")
            self._refresh_failed_at = time.time()
            child = self.content.get_first_child()
            while child:
                following = child.get_next_sibling()
                if child not in widgets:
                    self.content.remove(child)
                child = following
            IDisconnectable.disconnect_all(self)
            self.page, self.rows, title = before
            self.set_title(title)
            for name in ("signals", "bindings", "disconnectables"):
                setattr(self, name, getattr(old, name))
            if self.hideable:
                self.apply_hidden_rows()
        else:
            for widget in widgets:
                if widget.get_parent() is self.content:
                    self.content.remove(widget)
            # The page's own (the Retry button, the main menu) stay connected
            own = self._own_signals
            self.signals = old.signals[:own] + self.signals
            old.signals = old.signals[own:]
            old.disconnect_all()
            self.scrolled_window.get_vadjustment().set_value(0)
            utils.fix_theme_icons(self, remember=False)
        self.content_stack.set_visible_child_name("content")

    def apply_hidden_rows(self) -> None:
        """Hide the rows the user turned off in Customize Home, and add the My
        Tracks button if it's turned on there"""
        settings = Gio.Settings.new("io.github.nokse22.high-tide")
        hidden = settings.get_value("home-hidden-rows").unpack()
        for module_id, _title, widget in self.rows:
            widget.set_visible(module_id not in hidden)
        self._show_my_tracks_shortcut(settings.get_boolean("home-my-tracks"))

    def _show_my_tracks_shortcut(self, wanted: bool) -> None:
        """Put a button to the liked songs first in the grid of shortcuts, or
        on its own at the top when that grid isn't shown"""
        added = getattr(self, "_my_tracks_shortcut", None)
        if added is not None:
            added.get_parent().remove(added)
            added.disconnect_all()
            self._my_tracks_shortcut = None
        if not wanted:
            return

        shortcuts = next(
            (w for m, _t, w in self.rows if m == "SHORTCUT_LIST" and w.get_visible()),
            None,
        )
        if shortcuts is None:
            added = HTShorcutsWidget([utils.MY_TRACKS])
            self.content.prepend(added)
        else:
            flow_box = shortcuts.shorcuts_flow_box
            child = flow_box.get_first_child()
            while child:
                if getattr(child, "item", None) is utils.MY_TRACKS:
                    return  # TIDAL sent it today
                child = child.get_next_sibling()
            added = HTShorcutWidget(utils.MY_TRACKS)
            flow_box.insert(added, 0)
        self._my_tracks_shortcut = added

    def _add_category(self, category) -> None:
        """Add the widget showing one of TIDAL's rows"""
        items = [
            item
            for item in getattr(category, "items", [])
            if item is not None and not utils.is_hidden_by_block(item)
        ]

        if isinstance(category, TrackList) or all(
            isinstance(item, Track) for item in items
        ):
            self.new_track_list_for(category.title, items)

        elif isinstance(category, TextBlock):
            self.append(
                Gtk.Label(
                    justify=0,
                    xalign=0,
                    wrap=True,
                    margin_start=12,
                    margin_top=12,
                    margin_bottom=12,
                    margin_end=12,
                    label=category.text,
                )
            )

        elif isinstance(category, PageLinks):
            self.new_link_carousel_for(category.title or _("More"), items)

        elif isinstance(category, ShortcutList):
            self.append(HTShorcutsWidget(items))

        elif isinstance(
            category, (ItemList, HorizontalList, HorizontalListWithContext)
        ):
            self.new_carousel_for(
                category.title,
                items,
                context=getattr(category, "header", None),
            )
