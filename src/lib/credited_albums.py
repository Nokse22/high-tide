# credited_albums.py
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

"""Albums someone sang, played, wrote or produced on without being named as an
artist of them, which TIDAL doesn't show on their page.

TIDAL only has a list of the songs they're credited on, the most popular first,
50 at a time. Each song comes with its album and what they did on it, so the
albums are put together from the songs. What the songs don't tell is whether it's
a single, and whose album it is when many artists are on it: that is asked for 20
albums at a time. TIDAL's own row on the page doesn't tell singles either.
"""

from concurrent.futures import ThreadPoolExecutor
from itertools import islice
from typing import Any, Callable, Iterable, Iterator, List

from tidalapi.album import Album
from tidalapi.artist import Role
from tidalapi.media import Track

# What TIDAL calls the kinds of credits that get a row
PERFORMER = "Performer"
SONGWRITER = "Songwriter"
PRODUCER = "Producer"

# How many songs are looked at for the page itself (2 requests), and at most for
# "See all" (10 requests): some people are credited on 10000 songs
FIRST_SONGS = 100
MOST_SONGS = 500
PAGE = 50
# How many albums TIDAL tells about at once, and how many are asked about for the
# page itself (2 requests)
DETAILS_ASKED = 20
FIRST_DETAILS = 40
# Albums with this many of their songs come before the ones TIDAL lists
SEVERAL = 3


def _is_theirs(song: Track, artist_id: int) -> bool:
    """Whether the song is the artist's own: those albums have their own rows"""
    return any(
        artist.id == artist_id and Role.main in (artist.roles or [])
        for artist in song.artists or []
    )


def _release(album: Album) -> tuple:
    """Albums with the same name by the same artist are shown once, the one with
    most of their songs (editions, a clean version...)"""
    return (album.name.casefold(), getattr(album.artist, "id", None))


def _count(songs: Iterable[Track], kind: str, artist_id: int) -> List[tuple]:
    """The albums of the songs with this kind of credit and how many of the songs
    each has, most songs first"""
    albums = {}
    for song in songs:
        kinds = {role.get("category") for role in song.artist_roles or []}
        if song.album is None or kind not in kinds or _is_theirs(song, artist_id):
            continue
        album, count = albums.get(song.album.id, (song.album, 0))
        albums[album.id] = (album, count + 1)
    return sorted(albums.values(), key=lambda found: -found[1])


class AlbumDetails:
    """What the songs don't tell about their albums: the kind (album, EP, single)
    and the artists. Shared by the rows of a page, so each album is asked about
    once."""

    def __init__(self, session: Any) -> None:
        self.session = session
        self.known = {}

    def learn(self, albums: Iterable[Album]) -> None:
        """Take over what is known from albums TIDAL listed in full"""
        for album in albums:
            self.known[album.id] = (album.type, album.artists or [])

    def ask(self, albums: Iterable[Album]) -> None:
        """Ask TIDAL about the albums that aren't known yet"""
        ids = list(dict.fromkeys(a.id for a in albums if a.id not in self.known))
        some = [
            ids[start : start + DETAILS_ASKED]
            for start in range(0, len(ids), DETAILS_ASKED)
        ]
        if some:
            with ThreadPoolExecutor(len(some)) as pool:
                list(pool.map(self._ask, some))

    def _ask(self, ids: List[int]) -> None:
        answer = self.session.request.request(
            "GET",
            "albums",
            params={
                "filter[id]": ",".join(str(i) for i in ids),
                "include": "artists",
                "countryCode": self.session.country_code,
            },
            base_url="https://openapi.tidal.com/v2/",
        ).json()
        names = {
            item["id"]: (item.get("attributes") or {}).get("name")
            for item in answer.get("included") or []
            if item.get("type") == "artists"
        }
        found = {}
        for item in answer.get("data") or []:
            artists = (item.get("relationships") or {}).get("artists") or {}
            found[int(item["id"])] = (
                (item.get("attributes") or {}).get("type"),
                [
                    self.session.parse_artist({"id": int(a["id"]), "name": names[a["id"]]})
                    for a in artists.get("data") or []
                    if names.get(a["id"])
                ],
            )
        # Also the ones TIDAL doesn't answer about, not to ask again
        for id in ids:
            self.known[id] = found.get(int(id), (None, []))

    def fill(self, album: Album) -> Album:
        """Give the album what is known about it"""
        kind, artists = self.known.get(album.id, (None, []))
        if kind:
            album.type = kind
        if artists:
            album.artists = artists
            album.artist = artists[0]
        return album


class CreditedAlbums:
    """A row of the albums, or of the singles, someone is credited on for one kind
    of work"""

    def __init__(
        self,
        get_songs: Callable,
        kind: str,
        artist_id: int,
        details: AlbumDetails,
        singles: bool = False,
        listed: List[Album] | None = None,
        get_listed: Callable | None = None,
    ) -> None:
        """
        Args:
            get_songs: gives the songs they're credited on (limit, offset), and
                keeps them, so asking again costs nothing
            kind: PERFORMER, SONGWRITER or PRODUCER
            artist_id: who the page is about
            details: what is known about the albums
            singles: whether the row has the singles, or all the others
            listed: the albums TIDAL itself has in this row on the page
            get_listed: gives all of those (limit, offset)
        """
        self.get_songs = get_songs
        self.kind = kind
        self.artist_id = artist_id
        self.details = details
        self.singles = singles
        self.listed = listed or []
        self.get_listed = get_listed

        songs = get_songs(FIRST_SONGS, 0)
        self.first = _count(songs, kind, artist_id)
        # Whether there are songs left to look at
        self.has_more = len(songs) >= FIRST_SONGS

    def is_whole(self) -> bool:
        """Whether on_page has everything there is"""
        return not (
            self.has_more
            or self.get_listed
            or any(album.id not in self.details.known for album, _count in self.first)
        )

    def on_page(self) -> List[Album]:
        """The albums known without asking TIDAL anything else"""
        return list(self._albums(self.listed, [], ask=False))

    def __call__(self, limit: int | None = None, offset: int = 0) -> List[Album]:
        """The whole row, for "See all" """
        listed = self._pages(self.get_listed) if self.get_listed else self.listed
        end = None if limit is None else offset + limit
        found = []
        # From the start each time: what was loaded before is kept
        for album in self._albums(listed, self._later_songs(), ask=True):
            if end is not None and len(found) >= end:
                break
            found.append(album)
        return found[offset:]

    def _albums(self, listed: Iterable, later: Iterable, ask: bool) -> Iterator[Album]:
        ids = set()
        releases = set()

        def new(counted):
            for album in self._detailed(counted, ask):
                if album.id not in ids and _release(album) not in releases:
                    ids.add(album.id)
                    releases.add(_release(album))
                    yield album

        yield from new(album for album, count in self.first if count >= SEVERAL)
        for album in self._detailed(listed, ask):
            # TIDAL's own row stays whole, also with two albums of the same name
            if album.id not in ids:
                ids.add(album.id)
                releases.add(_release(album))
                yield album
        yield from new(album for album, _count in self.first)
        for songs in later:
            found = _count(songs, self.kind, self.artist_id)
            yield from new(album for album, _count in found)

    def _belongs(self, album: Album) -> bool:
        return (album.type == "SINGLE") == self.singles

    def _detailed(self, albums: Iterable[Album], ask: bool) -> Iterator[Album]:
        """The albums that belong in this row, with what TIDAL tells about them.
        Without asking, only the ones already asked about"""
        albums = iter(albums)
        while some := list(islice(albums, DETAILS_ASKED)):
            if ask:
                self.details.ask(some)
            for album in some:
                if album.id in self.details.known:
                    self.details.fill(album)
                    if self._belongs(album):
                        yield album

    def _later_songs(self) -> Iterator[List[Track]]:
        if not self.has_more:
            return
        for offset in range(FIRST_SONGS, MOST_SONGS, PAGE):
            songs = self.get_songs(PAGE, offset)
            if not songs:
                return
            yield songs

    @staticmethod
    def _pages(function: Callable) -> Iterator[Any]:
        offset = 0
        while items := function(limit=PAGE, offset=offset):
            yield from items
            offset += len(items)


def ask_first_details(details: AlbumDetails, rows: List[CreditedAlbums]) -> None:
    """Ask about the albums each row and TIDAL's own start with, about as many for
    each"""
    albums = {}
    firsts = [[album for album, _count in row.first] for row in rows]
    firsts += [row.listed for row in rows if row.listed]
    for place in range(max(map(len, firsts), default=0)):
        for first in firsts:
            if place < len(first) and len(albums) < FIRST_DETAILS:
                if first[place].id not in details.known:
                    albums.setdefault(first[place].id, first[place])
    details.ask(albums.values())
