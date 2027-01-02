# artist_label_widget.py
#
# Copyright 2024 Nokse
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

import html
from typing import List

from gi.repository import GLib, Gtk

from tidalapi.album import Album
from tidalapi.artist import Artist


# The timer of the next _ask_again, and whether it's asking right now
_ask_timer = 0
_asking_again = False


def show_full_names(*labels: Gtk.Label) -> None:
    """Show the whole name in a tooltip for these labels, only while it's cut off"""
    for label in labels:
        label.set_has_tooltip(True)
        label.connect("query-tooltip", _on_query_tooltip)


def _on_query_tooltip(label, _x, _y, _keyboard, tooltip) -> bool:
    global _ask_timer
    if not label.get_layout().is_ellipsized():
        return False
    tooltip.set_text(label.get_text())
    if not _asking_again:
        if _ask_timer:
            GLib.source_remove(_ask_timer)
        _ask_timer = GLib.timeout_add(120, _ask_again, label)
    return True


def _ask_again(label) -> bool:
    """Once the pointer rests: half a second after another tooltip closed, GTK also
    drops the one about to show, until the pointer moves again. Does nothing if it
    shows already"""
    global _ask_timer, _asking_again
    _ask_timer = 0
    _asking_again = True
    label.trigger_tooltip_query()
    _asking_again = False
    return GLib.SOURCE_REMOVE


class HTLinkLabelWidget(Gtk.Label):
    """It is used to display multiple artist with a link"""

    __gtype_name__ = "HTLinkLabelWidget"

    def __init__(self) -> None:
        super().__init__(self)

        self.xalign = 0.0
        self.add_css_class("artist-link")
        show_full_names(self)

    def set_artists(self, artists: List[Artist]) -> None:
        """Set the artists for HTLinkLabelWidget

        Args:
            artists: a list of Artists"""
        if not isinstance(artists, list):
            return
        if not artists or not isinstance(artists[0], Artist):
            # A song or album TIDAL lists without an artist
            self.set_markup("")
            return

        label: str = ""

        for index, artist in enumerate(artists):
            if index >= 1:
                label += ", "
            label += "<a href='artist:{}'>{}</a>".format(
                artist.id, html.escape(artist.name)
            )

            self.set_markup(label)

    def set_album(self, album: Album) -> None:
        """Set the album for HTLinkLabelWidget

        Args:
            album: an Album"""
        label: str = f"""<a href="album:{album.id}">{html.escape(album.name)}</a>"""
        self.set_markup(label)
