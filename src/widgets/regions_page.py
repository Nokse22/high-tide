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
        self.picked_genres = set(settings.get_strv("skip-genres"))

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

        self.genres_group = Adw.PreferencesGroup(
            title=_("Genres"),
            description=_(
                "Genres tied to a place or a language, as TIDAL tags songs. Not "
                "every song has the one you'd expect: some K-pop songs are only "
                "“Pop”."
            ),
        )
        page.add(self.genres_group)
        self.genre_count_labels = {}
        order = sorted(
            regions.genre_names().items(),
            key=lambda i: (i[0] not in self.picked_genres, strxfrm(i[1])),
        )
        for genre, name in order:
            _row, self.genre_count_labels[genre] = self._add_check_row(
                self.genres_group,
                name,
                genre in self.picked_genres,
                self._on_genre_toggled,
                genre,
            )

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
        self.count_labels: dict[str, Gtk.Label] = {}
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
            songs = regions.own_songs(
                utils.session, list(utils.favourite_tracks), list(utils.user_playlists)
            )
        except Exception:
            logger.exception("Couldn't count the user's songs")
            return
        GLib.idle_add(
            self._show_counts, self.count_labels, regions.count_countries(songs)
        )
        try:
            genres = regions.count_genres(utils.session, songs)
        except Exception:
            logger.exception("Couldn't count the user's songs by genre")
            return
        GLib.idle_add(self._show_counts, self.genre_count_labels, genres)

    def _show_counts(
        self, labels: dict[str, Gtk.Label], counts: dict[str, int]
    ) -> bool:
        """Show what ticking a country or genre would take away. Beside the name: a
        row that grew would move the others while one is being clicked"""
        for key, label in labels.items():
            count = counts.get(key, 0)
            if count:
                text = ngettext("{} of your songs", "{} of your songs", count)
                label.set_label(text.format(count))
        return False

    def _add_check_row(
        self, group, name: str, active: bool, on_toggled, key: str, codes=()
    ) -> tuple[Adw.ActionRow, Gtk.Label]:
        """Add a row to tick. Returns it and the label its count of the user's
        songs goes in"""
        row = Adw.ActionRow(title=name, use_markup=False)
        count = Gtk.Label(css_classes=["dim-label", "caption"])
        row.add_suffix(count)
        if codes:
            row.add_suffix(
                Gtk.Label(
                    label=", ".join(codes),
                    css_classes=["dim-label"],
                    ellipsize=Pango.EllipsizeMode.END,
                )
            )
        check = Gtk.CheckButton(active=active, valign=Gtk.Align.CENTER)
        check.connect("toggled", on_toggled, key)
        row.add_prefix(check)
        row.set_activatable_widget(check)
        group.add(row)
        return row, count

    def _add_row(self, code: str, name: str) -> None:
        codes = regions.codes_of(code)
        row, self.count_labels[code] = self._add_check_row(
            self.list_group, name, code in self.picked, self._on_toggled, code, codes
        )
        self.rows.append((row, utils.search_text(name), codes))

    def _on_toggled(self, check: Gtk.CheckButton, code: str) -> None:
        if check.get_active():
            self.picked.add(code)
        else:
            self.picked.discard(code)
        self.settings.set_strv("skip-regions", sorted(self.picked))

    def _on_genre_toggled(self, check: Gtk.CheckButton, genre: str) -> None:
        if check.get_active():
            self.picked_genres.add(genre)
        else:
            self.picked_genres.discard(genre)
        self.settings.set_strv("skip-genres", sorted(self.picked_genres))

    def _filter(self) -> None:
        query = self.search.get_text().strip()
        for row, name, codes in self.rows:
            row.set_visible(utils.search_text(query) in name or query.upper() in codes)


def summary(settings: Gio.Settings) -> str:
    """What is skipped now, for the Preferences row that opens the page"""
    names = regions.names()
    skipped = [names[c] for c in settings.get_strv("skip-regions") if c in names]
    skipped.sort(key=strxfrm)
    genres = regions.genre_names()
    picked = [genres[g] for g in settings.get_strv("skip-genres") if g in genres]
    skipped += sorted(picked, key=strxfrm)
    if settings.get_boolean("skip-other-alphabets"):
        skipped.append(_("other alphabets"))
    if not skipped:
        return _(
            "Leave songs from some countries or genres out of mixes, radio and autoplay"
        )
    return _("Skipped: {}").format(", ".join(skipped))
