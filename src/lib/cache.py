# cache.py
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

import logging
from typing import Any, Dict

from tidalapi.album import Album
from tidalapi.artist import Artist
from tidalapi.exceptions import ObjectNotFound
from tidalapi.mix import Mix
from tidalapi.playlist import Playlist
from tidalapi.media import Track

logger = logging.getLogger(__name__)


class HTCache:
    artists: Dict[str, Artist] = {}
    albums: Dict[str, Album] = {}
    tracks: Dict[str, Track] = {}
    playlists: Dict[str, Playlist] = {}
    mixes: Dict[str, Mix] = {}

    def __init__(self, session: Any) -> None:
        self.session = session

    def get_artist(self, artist_id: str) -> Artist:
        """Get an artist from cache or fetch from TIDAL API if not cached.

        Args:
            artist_id (str): The TIDAL artist ID

        Returns:
            Artist: The artist object from TIDAL API
        """
        if artist_id in self.artists:
            return self.artists[artist_id]
        artist = Artist(self.session, artist_id)
        self.artists[artist_id] = artist
        return artist

    def get_album(self, album_id: str) -> Album:
        """Get an album from cache or fetch from TIDAL API if not cached.

        Args:
            album_id (str): The TIDAL album ID

        Returns:
            Album: The album object from TIDAL API
        """
        if album_id in self.albums:
            return self.albums[album_id]
        album = Album(self.session, album_id)
        self.albums[album_id] = album
        return album

    def get_track(self, track_id: str) -> Track:
        """Get a track from cache or fetch from TIDAL API if not cached.

        Args:
            track_id (str): The TIDAL track ID

        Returns:
            Track: The track object from TIDAL API
        """
        if track_id in self.tracks:
            return self.tracks[track_id]
        track = Track(self.session, track_id)
        self.tracks[track_id] = track
        return track

    def get_playlist(self, playlist_id: str, fresh: bool = False) -> Playlist:
        """Get a playlist from cache or fetch from TIDAL API if not cached.

        Args:
            playlist_id (str): The TIDAL playlist ID
            fresh (bool): Ask TIDAL for it as it is now

        Returns:
            Playlist: The playlist object from TIDAL API
        """
        if playlist_id in self.playlists and not fresh:
            return self.playlists[playlist_id]
        playlist = Playlist(self.session, playlist_id)
        self.playlists[playlist_id] = playlist
        return playlist

    def get_mix(self, mix_id: str) -> Mix:
        """Get a mix from TIDAL, or the one fetched before when that fails.

        Asked each time: TIDAL puts other songs in the same mix (My Daily
        Discovery every day), and High Tide can stay open for days.

        Args:
            mix_id (str): The TIDAL mix ID

        Returns:
            Mix: The mix object from TIDAL API
        """
        try:
            mix = Mix(self.session, mix_id)
        except ObjectNotFound:
            raise
        except Exception:
            if mix_id not in self.mixes:
                raise
            logger.exception(f"Couldn't get mix {mix_id}, using it as it was")
            return self.mixes[mix_id]
        self.mixes[mix_id] = mix
        return mix
