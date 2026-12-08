# album_page.py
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

from gi.repository import GLib, Gtk

from .track_list_page import TrackListPage
from ..lib import utils


class HTAlbumPage(TrackListPage):
    """A page to display an album"""

    def _load_async(self):
        self.item = utils.get_album(self.id)
        self.top_tracks = self.item.tracks(limit=50)
        self.original_tracks = self.top_tracks.copy()

    def _load_finish(self):
        builder = Gtk.Builder.new_from_resource(
            "/io/github/nokse22/high-tide/ui/pages_ui/tracks_list_template.ui"
        )
        title = self.item.name
        released = (
            utils.format_date(self.item.release_date)
            if self.item.release_date
            else _("Unknown")
        )
        # An album TIDAL lists without an artist shows only its date
        artist = self.item.artist.name if self.item.artist else ""
        subtitle = "{} - {}".format(artist, released) if artist else released
        if (self.item.num_volumes or 1) > 1:
            # Head each volume like TIDAL, while the songs are in album order
            # (sorted otherwise, the volumes are mixed)
            builder.get_object("_auto_load").show_volumes = (
                lambda: self.current_sort in (0, None)
            )
        self._setup_ui(
            builder, title, subtitle, self.top_tracks, reload_function=self.item.tracks
        )

        info_button = builder.get_object("_info_button")
        info_button.set_action_target_value(GLib.Variant("s", str(self.item.id)))
        info_button.set_visible(True)
        badges_box = builder.get_object("_badges_box")
        tags = self.item.media_metadata_tags or []
        badges = []
        if self.item.explicit:
            badges.append(("E", _("Explicit")))
        if "DOLBY_ATMOS" in tags:
            badges.append((_("Dolby Atmos"), None))
        if "HIRES_LOSSLESS" in tags:
            badges.append((_("Hi-Res"), _("Available in Hi-Res Lossless")))
        elif "LOSSLESS" in tags:
            badges.append((_("Lossless"), _("Available in Lossless")))
        for label, tooltip in badges:
            badges_box.append(
                Gtk.Label(
                    label=label, tooltip_text=tooltip, css_classes=["explicit-label"]
                )
            )
        badges_box.set_visible(bool(badges))
