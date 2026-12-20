# regions_page.py
#
# Copyright 2026 The High Tide Contributors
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
from locale import strxfrm

from gi.repository import Adw, Gio, GLib, Gtk, Pango

from ..lib import regions, utils

logger = logging.getLogger(__name__)


class HTRegionsPage(Adw.NavigationPage):
    """The Preferences page to pick which release regions mixes, radio and
    autoplay leave out."""

    __gtype_name__ = "HTRegionsPage"

    def __init__(self, settings: Gio.Settings) -> None:
        super().__init__(title=_("Skip Songs by Region"))
        self.settings = settings
        self.picked = set(settings.get_strv("skip-regions"))

        page = Adw.PreferencesPage()
        view = Adw.ToolbarView(content=page)
        view.add_top_bar(Adw.HeaderBar())
        self.set_child(view)

        group = Adw.PreferencesGroup(
            description=_(
                "Songs left out of mixes, radio and autoplay. A song you pick "
                "yourself always plays, and so do albums and playlists."
            )
        )
        self.alphabets_row = Adw.SwitchRow(
            title=_("Skip other alphabets"),
            subtitle=_(
                "Songs with a title, artist or album in Japanese, Korean, Arabic, "
                "Cyrillic or another alphabet than the Latin one"
            ),
        )
        settings.bind(
            "skip-other-alphabets",
            self.alphabets_row,
            "active",
            Gio.SettingsBindFlags.DEFAULT,
        )
        group.add(self.alphabets_row)
        page.add(group)

        group = Adw.PreferencesGroup(
            title=_("Regions"),
            description=_(
                "The country a song's recording code was registered in, often the "
                "label's. It isn't always where the artist is from or the language "
                "they sing in."
            ),
        )
        self.search = Gtk.SearchEntry(placeholder_text=_("Search countries"))
        self.search.connect("search-changed", lambda *_: self._filter())
        group.add(self.search)
        page.add(group)

        self.list_group = Adw.PreferencesGroup(
            description=_(
                "The numbers count your most played songs, your saved ones and "
                "those in your playlists."
            )
        )
        page.add(self.list_group)
        self.rows = []
        self.count_labels = {}
        # The picked ones first, the rest by name
        order = sorted(
            regions.names().items(),
            key=lambda i: (i[0] not in self.picked, strxfrm(i[1])),
        )
        for code, name in order:
            self._add_row(code, name)
        threading.Thread(target=self._th_count, daemon=True).start()

    def _th_count(self) -> None:
        try:
            counts = regions.count_own_songs(
                utils.session, list(utils.favourite_tracks), list(utils.user_playlists)
            )
        except Exception:
            logger.exception("Couldn't count the user's songs by country")
            return
        GLib.idle_add(self._show_counts, counts)

    def _show_counts(self, counts: dict[str, int]) -> bool:
        """Show what ticking a country would take away. Beside the name: a row that
        grew would move the others while one is being clicked"""
        for code, label in self.count_labels.items():
            count = counts.get(code, 0)
            if count:
                text = ngettext("{} of your songs", "{} of your songs", count)
                label.set_label(text.format(count))
        return False

    def _add_row(self, code: str, name: str) -> None:
        codes = regions.codes_of(code)
        row = Adw.ActionRow(title=name, use_markup=False)
        self.count_labels[code] = Gtk.Label(css_classes=["dim-label", "caption"])
        row.add_suffix(self.count_labels[code])
        row.add_suffix(
            Gtk.Label(
                label=", ".join(codes),
                css_classes=["dim-label"],
                ellipsize=Pango.EllipsizeMode.END,
            )
        )
        check = Gtk.CheckButton(active=code in self.picked, valign=Gtk.Align.CENTER)
        check.connect("toggled", self._on_toggled, code)
        row.add_prefix(check)
        row.set_activatable_widget(check)
        self.list_group.add(row)
        self.rows.append((row, name.casefold(), codes))

    def _on_toggled(self, check: Gtk.CheckButton, code: str) -> None:
        if check.get_active():
            self.picked.add(code)
        else:
            self.picked.discard(code)
        self.settings.set_strv("skip-regions", sorted(self.picked))

    def _filter(self) -> None:
        query = self.search.get_text().strip()
        for row, name, codes in self.rows:
            row.set_visible(query.casefold() in name or query.upper() in codes)


def summary(settings: Gio.Settings) -> str:
    """What is skipped now, for the Preferences row that opens the page"""
    names = regions.names()
    skipped = [names[c] for c in settings.get_strv("skip-regions") if c in names]
    skipped.sort(key=strxfrm)
    if settings.get_boolean("skip-other-alphabets"):
        skipped.append(_("other alphabets"))
    if not skipped:
        return _("Leave songs from some countries out of mixes, radio and autoplay")
    return _("Skipped: {}").format(", ".join(skipped))
