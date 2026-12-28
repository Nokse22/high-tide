# credits_page.py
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

import html
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from gettext import gettext as _
from gettext import ngettext
from typing import Dict, List

from gi.repository import GLib, Graphene, Gtk
from tidalapi.album import Album
from tidalapi.media import Track

from ..lib import regions, utils
from .page import Page

logger = logging.getLogger(__name__)

# What TIDAL calls the same job in an album's own credits and in its songs'
SAME_ROLES = (
    ("bass", "bass guitar", "electric bass guitar", "bass (electric)", "guitar (bass)"),
    ("drums", "drum kit"),
    ("guitar", "electric guitar"),
    ("keyboards", "keyboard"),
    ("vocals", "vocal", "vocalist", "lead vocalist"),
    ("vocals (background)", "background vocal", "background vocalist"),
    ("mixing", "mixer", "mixing engineer"),
    ("mastering", "mastering engineer"),
    ("programming", "programmer"),
    ("additional production", "additionalproducer"),
)
ROLE_KEYS = {role: roles[0] for roles in SAME_ROLES for role in roles}

# The order roles are listed in, by words in their names, tried from the top. The
# names are free text, and the ones that aren't here are nearly all instruments
MUSICIANS = 0
ROLE_ORDER = [
    (order, re.compile(words, re.IGNORECASE))
    for order, words in (
        (1, r"compos|lyric|writer|author|arrange|orchestration"),
        (2, r"producer|production|program|remix"),
        (3, r"engineer|mixing|mixer|mastering|editing|editor|recording|technical"),
        (4, r"\bart\b|artwork|cover|design|photo|layout|graphic|illustrat|package|packaging"),
        (5, r"label|distribut|publish|a&r|coordinat|manage"),
    )
]


def _role_order(credit: dict) -> int:
    for order, words in ROLE_ORDER:
        if words.search(credit["type"]):
            return order
    return MUSICIANS


def _role_key(role: str) -> str:
    """The same for a job however TIDAL calls it"""
    role = role.casefold()
    return ROLE_KEYS.get(role, role)


def _each_once(people: List[dict]) -> List[dict]:
    """The people without the ones TIDAL lists again in other capitals, as another
    artist: the older one (the lower id) is mostly the one with the music"""
    found = {}
    for person in people:
        name = person["name"].casefold()
        ids = [p["id"] for p in (found.get(name), person) if p and p.get("id")]
        if name not in found or (ids and person.get("id") == min(ids)):
            found[name] = person
    return list(found.values())


def _people_by_role(credits: List[dict]) -> dict:
    """The names of who did each job"""
    people = {}
    for credit in credits:
        for person in credit.get("contributors") or []:
            names = people.setdefault(_role_key(credit["type"]), set())
            names.add(person["name"].casefold())
    return people


def _pairs(people: dict) -> set:
    return {(role, name) for role, names in people.items() for name in names}


def _without(credits: List[dict], pairs: set) -> List[dict]:
    """The credits without these jobs of these people, and without emptied roles"""
    kept = []
    for credit in credits:
        role = _role_key(credit["type"])
        people = [
            person
            for person in credit.get("contributors") or []
            if (role, person["name"].casefold()) not in pairs
        ]
        if people:
            kept.append({**credit, "contributors": people})
    return kept


def merge_credits(
    album_credits: List[dict], songs_credits: List[List[dict]], artists: List[str]
) -> tuple:
    """Put an album's own credits and those of its songs together, each shown once:
    with the album if it's for every song, with the songs if it's for some.

    Args:
        album_credits: TIDAL's credits of the album as a whole
        songs_credits: TIDAL's credits of each song
        artists: The names of the album's artists, already shown under its title

    Returns:
        tuple: The credits of the whole album and a list with those of each song
    """
    songs = [_people_by_role(credits) for credits in songs_credits]
    pairs = [_pairs(people) for people in songs]
    on_every_song = set.intersection(*pairs) if pairs else set()
    on_some_songs = set().union(*pairs) - on_every_song
    shown = {("primary artist", name.casefold()) for name in artists}
    whole_album = _without(album_credits, on_some_songs | shown)

    # A role goes to the album only with the same people on every song: a composer
    # of all of them would seem to be missing from the one written with someone else
    if songs:
        listed = _pairs(_people_by_role(whole_album))
        rows = {_role_key(credit["type"]): credit for credit in whole_album}
        for credit in _without(songs_credits[0], listed):
            role = _role_key(credit["type"])
            if any(people.get(role) != songs[0][role] for people in songs):
                continue
            if role in rows:
                names = _people_by_role([rows[role]])[role]
                rows[role]["contributors"] += [
                    person
                    for person in credit["contributors"]
                    if person["name"].casefold() not in names
                ]
            else:
                rows[role] = credit
                whole_album.append(credit)

    of_album = _pairs(_people_by_role(whole_album))
    return whole_album, [_without(credits, of_album) for credits in songs_credits]


class HTCreditsPage(Page):
    """A page to display the info, review and credits of an album and of each of its
    songs, also opened at one of the songs"""

    __gtype_name__ = "HTCreditsPage"

    item: Album | None = None
    # The song it was opened for, if any, and what the page starts at then
    track_id: str | None = None
    track: Track | None = None
    track_heading: Gtk.Label | None = None
    tracks_credits: List[dict] = []
    # Who worked on the album as a whole, which its songs' credits don't say
    album_credits: List[dict] = []
    # By the songs' ids
    genres: Dict[int, List[str]] = {}
    review: dict | None = None
    role_size_group: Gtk.SizeGroup | None = None

    @classmethod
    def new_for_track(cls, track_id: str) -> "HTCreditsPage":
        """Create a new page showing a track's album, scrolled to the track.

        Args:
            track_id: The id of the track

        Returns:
            HTCreditsPage: A new instance for the track's album
        """
        instance = cls()
        instance.track_id = track_id
        return instance

    @classmethod
    def new_for_album(cls, album_id: str) -> "HTCreditsPage":
        """Create a new page showing the info, review and credits of an album.

        Args:
            album_id: The id of the album

        Returns:
            HTCreditsPage: A new instance for the album
        """
        return cls.new_from_id(album_id)

    def _load_async(self) -> None:
        if self.track_id is not None:
            self.track = utils.get_track(self.track_id)
            self.id = self.track.album.id
        self.item = utils.get_album(self.id)

        with ThreadPoolExecutor(max_workers=2) as pool:
            review = pool.submit(self._get_review)
            album_credits = pool.submit(self._get_album_credits)
            self.tracks_credits = self._get_tracks_credits()
            self.review = review.result()
            self.album_credits = album_credits.result()
        self.genres = self._get_genres()

    def _get_review(self) -> dict | None:
        try:
            return utils.session.request.request(
                "GET", f"albums/{self.item.id}/review"
            ).json()
        except Exception:
            # Most albums don't have a review
            return None

    def _get_album_credits(self) -> List[dict]:
        try:
            return utils.session.request.request(
                "GET",
                f"albums/{self.item.id}/credits",
                # Without it most names come without their artist
                params={"includeContributors": "true"},
            ).json()
        except Exception:
            # The credits of the songs show without them
            logger.info(f"Couldn't get the credits of album {self.item.id}")
            return []

    def _get_tracks_credits(self) -> List[dict]:
        tracks_credits = []
        limit = 100
        offset = 0
        while True:
            page = utils.session.request.request(
                "GET",
                f"albums/{self.item.id}/items/credits",
                params={
                    "limit": limit,
                    "offset": offset,
                    "replace": "true",
                    "includeContributors": "true",
                },
            ).json()
            tracks_credits += page["items"]
            offset += limit
            if offset >= page["totalNumberOfItems"]:
                return tracks_credits

    def _get_genres(self) -> Dict[int, List[str]]:
        try:
            return regions.songs_genres(
                utils.session, [entry["item"]["id"] for entry in self.tracks_credits]
            )
        except Exception:
            # The credits show without them
            logger.info(f"Couldn't get the genres of album {self.item.id}")
            return {}

    def _load_finish(self) -> None:
        self.set_title(_("Album Info"))
        self._append_heading(self.item.name, "title-1")
        if self.item.artist:
            self._append_label(
                self.item.artist.name, css_classes=["dim-label"], margin_top=0
            )

        songs_genres = [
            self.genres.get(entry["item"]["id"], []) for entry in self.tracks_credits
        ]
        # As with the credits: once, if every song has the same
        album_genres = []
        if songs_genres and all(genres == songs_genres[0] for genres in songs_genres):
            album_genres = songs_genres[0]
            songs_genres = [[] for _genres in songs_genres]
        self._append_info(album_genres)

        if self.review and self.review.get("text"):
            self._append_heading(_("Review"))
            self._append_label(utils.replace_links(self.review["text"]), markup=True)
            if self.review.get("source"):
                self._append_label(
                    _("Review by {}").format(self.review["source"]),
                    css_classes=["dim-label", "caption"],
                    margin_top=0,
                )

        whole_album, songs_credits = merge_credits(
            self.album_credits,
            [entry.get("credits") or [] for entry in self.tracks_credits],
            [artist.name for artist in self.item.artists or []],
        )
        if not whole_album and not any(songs_credits) and not any(songs_genres):
            if self.track is not None:
                self._append_label(_("No credits available"), css_classes=["dim-label"])
            return

        # For a song with nothing of its own, all of it is the album's
        self.track_heading = self._append_heading(_("Credits"))
        if whole_album:
            if len(songs_credits) > 1:
                self._append_heading(_("Whole Album"), "heading")
            self._append_credits(whole_album)
        several_volumes = (self.item.num_volumes or 1) > 1
        opened_for = self._opened_for()
        for entry, credits, genres in zip(
            self.tracks_credits, songs_credits, songs_genres
        ):
            if not credits and not genres:
                continue
            track = entry["item"]
            number = str(track.get("trackNumber"))
            if several_volumes:
                number = "{}-{}".format(track.get("volumeNumber"), number)
            heading = self._append_heading(
                "{}. {}".format(number, track.get("title")), "heading"
            )
            self._append_credits(credits, genres)
            if entry is opened_for:
                # The last ones can't be scrolled to the top: this tells which it is
                heading.add_css_class("accent")
                self.track_heading = heading

        if self.track is not None:
            adjustment = self.scrolled_window.get_vadjustment()
            self.signals.append(
                (adjustment, adjustment.connect("changed", self._on_laid_out))
            )

    def _opened_for(self) -> dict | None:
        """The entry in the album of the song the page was opened for"""
        if self.track is None:
            return None
        for entry in self.tracks_credits:
            if entry["item"]["id"] == self.track.id:
                return entry
        # TIDAL lists another version of a song that can't be played
        place = (self.track.volume_num, self.track.track_num)
        for entry in self.tracks_credits:
            song = entry["item"]
            if (song.get("volumeNumber"), song.get("trackNumber")) == place:
                return entry
        return None

    def _on_laid_out(self, adjustment: Gtk.Adjustment) -> None:
        """The page got its height, once: later the user may have scrolled"""
        if adjustment.get_upper() and self.track_heading is not None:
            GLib.idle_add(self._scroll_to, self.track_heading)
            self.track_heading = None

    def _scroll_to(self, heading: Gtk.Label) -> bool:
        _ok, point = heading.compute_point(self.content, Graphene.Point().init(0, 0))
        self.scrolled_window.get_vadjustment().set_value(
            point.y - heading.get_margin_top()
        )
        return GLib.SOURCE_REMOVE

    def _append_info(self, genres: List[str]) -> None:
        album: Album = self.item
        release_date = album.release_date or album.available_release_date

        rows = [
            (
                _("Released"),
                utils.format_date(release_date) if release_date else None,
            ),
            (
                _("Tracks"),
                ngettext("{} track ({})", "{} tracks ({})", album.num_tracks).format(
                    album.num_tracks, utils.pretty_duration(album.duration)
                ),
            ),
            (self._genre_title(genres), ", ".join(genres)),
            (_("Copyright"), album.copyright),
        ]

        self._append_rows(rows)

    @staticmethod
    def _genre_title(genres: List[str]) -> str:
        return _("Genre") if len(genres) == 1 else _("Genres")

    def _append_rows(self, rows: List[tuple]) -> None:
        """Append titles with their values, leaving out the ones without a value"""
        rows = [row for row in rows if row[1]]
        if not rows:
            return
        grid = self._new_grid()
        for index, (title, value) in enumerate(rows):
            grid.attach(self._new_role_label(title), 0, index, 1, 1)
            grid.attach(
                Gtk.Label(label=value, xalign=0, wrap=True, selectable=True),
                1,
                index,
                1,
                1,
            )
        self.append(grid)

    def _append_credits(
        self, credits: List[dict], genres: List[str] | None = None
    ) -> None:
        """Append the genres, if any, and the roles and their contributors: musicians
        first, then who wrote and produced it, the engineers, the artwork and the
        label."""
        credits = sorted(
            (credit for credit in credits if credit.get("contributors")),
            key=_role_order,
        )
        rows = [
            (
                credit["type"],
                self._contributors_markup(_each_once(credit["contributors"])),
            )
            for credit in credits
        ]
        if genres:
            rows.insert(0, (self._genre_title(genres), html.escape(", ".join(genres))))
        if not rows:
            return

        grid = self._new_grid()
        for index, (title, markup) in enumerate(rows):
            grid.attach(self._new_role_label(title), 0, index, 1, 1)

            names = Gtk.Label(label=markup, use_markup=True, xalign=0, wrap=True)
            self.signals.append((names, names.connect("activate-link", utils.open_uri)))
            grid.attach(names, 1, index, 1, 1)
        self.append(grid)

    def _contributors_markup(self, contributors: List[dict]) -> str:
        names = []
        for contributor in contributors:
            name = html.escape(contributor["name"])
            if contributor.get("id"):
                names.append(f'<a href="artist:{contributor["id"]}">{name}</a>')
            else:
                names.append(name)
        return ", ".join(names)

    def _new_grid(self) -> Gtk.Grid:
        return Gtk.Grid(
            column_spacing=24,
            row_spacing=6,
            margin_start=12,
            margin_end=12,
            margin_bottom=12,
        )

    def _new_role_label(self, role: str) -> Gtk.Label:
        label = Gtk.Label(label=role, xalign=0, yalign=0, css_classes=["dim-label"])
        # Keep the second column aligned across all the grids of the page
        if self.role_size_group is None:
            self.role_size_group = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        self.role_size_group.add_widget(label)
        return label

    def _append_heading(self, text: str, css_class: str = "title-3") -> Gtk.Label:
        heading = Gtk.Label(
            label=text,
            css_classes=[css_class],
            xalign=0,
            wrap=True,
            margin_start=12,
            margin_end=12,
            margin_top=12,
            margin_bottom=12 if css_class == "title-3" else 6,
        )
        self.append(heading)
        return heading

    def _append_label(
        self,
        text: str,
        markup: bool = False,
        css_classes: List[str] | None = None,
        margin_top: int = 0,
    ) -> None:
        label = Gtk.Label(
            wrap=True,
            xalign=0,
            css_classes=css_classes or [],
            margin_start=12,
            margin_end=12,
            margin_top=margin_top,
            margin_bottom=12,
        )
        if markup:
            label.set_markup(text)
            self.signals.append((label, label.connect("activate-link", utils.open_uri)))
        else:
            label.set_label(text)
        self.append(label)
