# tidal_compat.py
#
# Copyright 2026 Petru101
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

"""High Tide on python-tidal 0.8, which distributions still package.

The Flatpak ships 0.9.0. Everything here can go once 0.8 is no longer packaged.
"""

import logging

import tidalapi

logger = logging.getLogger(__name__)

try:
    from tidalapi.exceptions import AbuseDetected, TidalBackoffError
except ImportError:
    # Before 0.9.0 python-tidal never holds back questions after TIDAL asks to
    # slow down, so these are never raised

    class TidalBackoffError(Exception):
        pass

    class AbuseDetected(Exception):
        pass


def _version() -> tuple:
    try:
        return tuple(int(part) for part in tidalapi.__version__.split(".")[:2])
    except (AttributeError, ValueError):
        return (0, 9)


def install() -> None:
    """Read what python-tidal 0.8 can't, as 0.9.0 does"""
    if _version() >= (0, 9):
        return
    logger.info(f"python-tidal {tidalapi.__version__}: adding what 0.9.0 reads")
    _install_row_context()
    _install_null_media_metadata_fix()


def _install_row_context() -> None:
    """Keep what a home row like "Because you listened to" is about.

    TIDAL sends it as the row's header (an album, track, artist...), which
    python-tidal 0.8 ignores. It's kept as the row's header, as 0.9.0 does.
    """
    try:
        from tidalapi.page import HorizontalListWithContext
    except ImportError:
        return

    parse = HorizontalListWithContext.parse
    if getattr(parse, "with_header", False):
        return

    def parse_with_header(self, json_obj):
        result = parse(self, json_obj)
        self.header = None
        header = json_obj.get("header") or {}
        parse_item = self.item_types.get(header.get("type"))
        if parse_item is not None and header.get("data"):
            try:
                self.header = parse_item(header["data"])
            except Exception:
                logger.exception("Could not read what a home row is about")
        return result

    parse_with_header.with_header = True
    HorizontalListWithContext.parse = parse_with_header


def _install_null_media_metadata_fix() -> None:
    """Read songs and albums whose "mediaMetadata" TIDAL sends as null.

    python-tidal 0.8 crashes on those, so a playlist or album with one wouldn't
    play or load (#217, #218). The field is dropped before python-tidal reads
    it, as if TIDAL hadn't sent it.
    """
    from tidalapi.album import Album
    from tidalapi.media import Track

    def without_null_metadata(parse):
        if getattr(parse, "without_null_metadata", False):
            return parse

        def wrapper(self, json_obj, *args, **kwargs):
            if isinstance(json_obj, dict) and json_obj.get("mediaMetadata", {}) is None:
                json_obj = {k: v for k, v in json_obj.items() if k != "mediaMetadata"}
            return parse(self, json_obj, *args, **kwargs)

        wrapper.without_null_metadata = True
        return wrapper

    Track.parse_track = without_null_metadata(Track.parse_track)
    Album.parse = without_null_metadata(Album.parse)
