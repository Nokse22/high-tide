# artist_page.py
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
from concurrent.futures import ThreadPoolExecutor
from gettext import gettext as _
from typing import List

from gi.repository import GLib, Gtk

from tidalapi.album import Album
from tidalapi.artist import Artist
from tidalapi.media import Track, Video
from tidalapi.page import ItemList
from tidalapi.playlist import Playlist

from ..lib import utils
from ..lib.credited_albums import (FIRST_SONGS, PERFORMER, PRODUCER,
                                    SONGWRITER, AlbumDetails,
                                    CreditedAlbums, ask_first_details)
from ..widgets.link_label_widget import show_full_names
from .page import Page

logger = logging.getLogger(__name__)


class HTArtistPage(Page):
    """A page to display an artist"""

    __gtype_name__ = "HTArtistPage"

    waits_for_favourites = True

    top_tracks: List[Track] = []
    # The songs the artist is credited on, and a function giving all of them
    credited_songs: List[Track] = []
    get_credited_songs = None
    albums: List[Album] = []
    albums_ep_singles = []
    similar: List[Artist] = []
    bio: str = ""

    def _load_async(self) -> None:
        # (an error here shows the error page with Retry, see Page.load)
        self.artist = utils.get_artist(self.id)

        try:
            self.top_tracks = self.artist.get_top_tracks(limit=5)
        except Exception as e:
            logger.warning(f"Failed to load top tracks for {self.artist}: {e}")
            self.top_tracks = []

        try:
            self.get_albums_ep_singles = utils.AlbumVersionFilter(
                self.artist.get_albums_ep_singles
            )
            self.albums_ep_singles = self.get_albums_ep_singles(limit=10)
        except Exception as e:
            logger.warning(f"Failed to load EPs/singles for {self.artist}: {e}")
            self.albums_ep_singles = []

        self.rows = self._get_page_rows()

        # Next to the rest, so the page waits less for it
        with ThreadPoolExecutor(1) as pool:
            pool.submit(self._add_credited_albums)

            try:
                self.similar = self.artist.get_similar()
            except Exception as e:
                logger.warning(f"Failed to load similar artists for {self.artist}: {e}")
                self.similar = []

            try:
                self.bio = self.artist.get_bio()
            except Exception as e:
                logger.warning(f"Failed to load bio for {self.artist}: {e}")
                self.bio = ""

    def _add_credited_albums(self) -> None:
        """Add the albums they sang or played on to Appears On, and rows for the
        ones they wrote or produced for others. TIDAL knows who worked on an
        album, but its page only shows the ones that name them as an artist.
        Singles are apart from the albums, also the ones in TIDAL's own row; the
        ones they only wrote or produced are left out if there are albums."""
        # (not everyone has credits; TIDAL's own row is still sorted)
        get_songs = self.get_credited_songs or (lambda limit, offset: [])
        try:
            names = [name for name, _row in self.rows]
            place = next(
                (i for i, name in enumerate(names) if name.casefold() == "appears on"),
                None,
            )
            listed, get_listed = [], None
            found = place is not None
            if found:
                listed, get_listed = self.rows[place][1]
            else:
                place = names.index("similar")

            details = AlbumDetails(utils.session)
            with ThreadPoolExecutor(1) as pool:
                # (kept, for the rows)
                songs = pool.submit(get_songs, FIRST_SONGS, 0)
                if listed:
                    # The same albums in full, newest first: most of what the page
                    # needs to know, and some of each kind if the row starts with
                    # only singles
                    others = self.artist.get_other(limit=100)
                    details.learn(others)
                    listed = listed + others
                songs.result()

            def row(kind, singles=False, *tidals):
                return CreditedAlbums(
                    get_songs,
                    kind,
                    self.artist.id,
                    details,
                    singles,
                    *tidals,
                )

            appears = row(PERFORMER, False, listed, get_listed)
            singles = row(PERFORMER, True, listed, get_listed)
            # Each with the row to show instead if it's empty
            wanted = [
                (_("Appears On"), appears, None),
                (_("Appears On (Singles)"), singles, None),
                (_("Songwriting"), row(SONGWRITER), row(SONGWRITER, True)),
                (_("Production"), row(PRODUCER), row(PRODUCER, True)),
            ]
            # (the two of a kind start from the same albums)
            ask_first_details(details, [appears, wanted[2][1], wanted[3][1]])

            rows = []
            for name, albums, instead in wanted:
                items = albums.on_page()
                if not items and instead is not None:
                    albums, items = instead, instead.on_page()
                if items:
                    more = None if albums.is_whole() else albums
                    rows.append((name, (items, more)))
            self.rows[place : place + found] = rows
        except Exception:
            # The page shows what TIDAL has without them
            logger.exception(f"Failed to load the credited albums of {self.artist}")

    def _get_page_rows(self) -> list:
        """The rows of TIDAL's own artist page, after Top Tracks: Albums, EP &
        Singles, Compilations, Live albums, Playlists, Appears On, Influencers...
        (#208). Albums and EP & Singles stay High Tide's own lists, which hide
        other versions of a release; live albums and compilations are left out
        of Albums, as TIDAL has rows for them. Videos, links and Fans Also Like
        (Similar Artists is shown instead) are left out. Credits are kept apart:
        they're shown for someone without songs of their own."""
        try:
            categories = self.artist.page().categories
        except Exception as e:
            logger.warning(f"Failed to load the artist page of {self.artist}: {e}")
            categories = []

        rows = []
        in_other_rows = set()
        for category in categories:
            title = getattr(category, "title", None) or ""
            items = [i for i in getattr(category, "items", None) or [] if i is not None]
            key = title.casefold()
            more = getattr(category, "_more", None)
            if items and "pages/contributor" in getattr(more, "api_path", ""):
                self.credited_songs = [i for i in items if isinstance(i, Track)]
                self.get_credited_songs = self._full_row(category, self.credited_songs)
                continue
            # (the untitled first row is the page's header: the artist again)
            if not items or not title or key == "top tracks":
                continue
            if key in ("featured albums", "albums"):
                rows.append(("albums", None))
            elif key in ("ep & singles", "eps & singles"):
                rows.append(("ep", None))
            elif key == "fans also like":
                rows.append(("similar", None))
            elif all(isinstance(i, (Album, Artist, Playlist)) for i in items):
                full = self._full_row(category, items)
                if key in ("compilations", "live albums"):
                    in_other_rows.update(utils.album_release_key(a) for a in full())
                rows.append((title, (items, full)))
        for name in ("albums", "ep", "similar"):
            if (name, None) not in rows:
                rows.append((name, None))

        self.get_albums = utils.AlbumVersionFilter(
            self.artist.get_albums, exclude=in_other_rows
        )
        try:
            self.albums = self.get_albums(limit=10)
        except Exception as e:
            logger.warning(f"Failed to load albums for {self.artist}: {e}")
            self.albums = []
        return rows

    @staticmethod
    def _full_row(category, items):
        """The whole row for "See all". TIDAL gives 50 at a time, so it's loaded as
        far as it's asked for"""
        more = getattr(category, "_more", None)
        where = {"deviceType": "BROWSER", "locale": utils.session.locale}
        module = {}
        cache = []
        loaded = 0

        def load_next():
            """Load the next 50, False when there are no more"""
            nonlocal loaded
            request = utils.session.request.request
            if not module:
                page = request("GET", more.api_path, params=where).json()
                modules = [m for row in page["rows"] for m in row["modules"]]
                module.update(next(m for m in modules if m.get("pagedList")))
            elif loaded >= module["pagedList"].get("totalNumberOfItems", 0):
                return False
            else:
                module["pagedList"] = {
                    **module["pagedList"],
                    **request(
                        "GET",
                        module["pagedList"]["dataApiPath"],
                        params={**where, "limit": 50, "offset": loaded},
                    ).json(),
                }
            page_items = module["pagedList"]["items"]
            parsed = ItemList(utils.session).parse(module).items
            loaded += len(page_items)
            cache.extend(
                i for i in parsed if i is not None and not isinstance(i, Video)
            )
            return bool(page_items)

        def full(limit=None, offset=0):
            end = None if limit is None else offset + limit
            try:
                while more and (end is None or len(cache) < end) and load_next():
                    pass
            except Exception as e:
                if cache and end is not None:
                    raise  # not the end of the list: scrolling on asks again
                logger.warning(f"Failed to load the whole row {category.title}: {e}")
            return (cache or items)[offset:end]

        return full

    def _load_finish(self) -> None:
        self.set_title(self.artist.name)

        builder = Gtk.Builder.new_from_resource(
            "/io/github/nokse22/high-tide/ui/pages_ui/artist_page_template.ui"
        )

        self.append(builder.get_object("_main"))
        self.fit_header(builder)

        builder.get_object("_name_label").set_label(self.artist.name)
        show_full_names(builder.get_object("_name_label"))

        play_btn = builder.get_object("_play_button")
        self.signals.append(
            (
                play_btn,
                play_btn.connect("clicked", self.on_play_button_clicked),
            )
        )

        shuffle_btn = builder.get_object("_shuffle_button")
        self.signals.append(
            (
                shuffle_btn,
                shuffle_btn.connect("clicked", self.on_shuffle_button_clicked),
            )
        )

        follow_button = builder.get_object("_follow_button")
        self.signals.append(
            (
                follow_button,
                follow_button.connect(
                    "clicked", utils.on_in_to_my_collection_button_clicked, self.artist
                ),
            )
        )

        share_button = builder.get_object("_share_button")
        self.signals.append(
            (
                share_button,
                share_button.connect(
                    "clicked", lambda *_: utils.share_this(self.artist)
                ),
            )
        )

        utils.set_in_my_collection_button(
            follow_button, utils.is_favourited(self.artist)
        )

        block_button = builder.get_object("_block_button")
        self._update_block_button(block_button, utils.is_blocked(self.artist))
        self.signals.append(
            (
                block_button,
                block_button.connect(
                    "clicked",
                    lambda *_: utils.toggle_blocked(
                        self.artist,
                        lambda blocked: self._update_block_button(
                            block_button, blocked
                        ),
                    ),
                ),
            )
        )

        artist_picture = builder.get_object("_avatar")

        threading.Thread(
            target=utils.add_image_to_avatar, args=(artist_picture, self.artist)
        ).start()

        builder.get_object("_first_subtitle_label").set_label(_("Artist"))

        self.new_track_list_for(
            _("Top Tracks"),
            self.top_tracks,
            self.artist.get_top_tracks,
            source=self.artist,
        )
        if not self.top_tracks:
            # A songwriter or producer, or a singer's other name: TIDAL has the two
            # as different artists, and a song's credits can link to the empty one
            self.new_track_list_for(
                _("Credits"), self.credited_songs, self.get_credited_songs
            )

        for name, row in self.rows:
            if name == "albums":
                self.new_carousel_for(
                    _("Albums"), self.albums, self.get_albums, artist_row=self.artist
                )
            elif name == "ep":
                self.new_carousel_for(
                    _("EP & Singles"),
                    self.albums_ep_singles,
                    self.get_albums_ep_singles,
                    artist_row=self.artist,
                )
            elif name == "similar":
                self.new_carousel_for(_("Similar Artists"), self.similar)
            else:
                items, full = row
                if self._own_albums(items):
                    # Compilations, Live albums: albums can be hidden there too
                    self.new_carousel_for(name, items, full, artist_row=self.artist)
                else:
                    self.new_carousel_for(name, items, full)

        builder.get_object("_radio_button").set_action_target_value(
            GLib.Variant("s", str(self.artist.id))
        )

        if self.bio == "":
            return

        bio = utils.replace_links(self.bio)
        label = Gtk.Label(
            wrap=True,
            css_classes=[],
            margin_start=12,
            margin_end=12,
            margin_bottom=24,
        )
        label.set_markup(bio)
        self.append(
            Gtk.Label(
                wrap=True,
                css_classes=["title-3"],
                margin_start=12,
                label=_("Bio"),
                xalign=0,
                margin_top=12,
                margin_bottom=12,
            )
        )
        self.append(label)
        self.signals.append((label, label.connect("activate-link", utils.open_uri)))

    def _own_albums(self, items) -> bool:
        """Whether a row holds only this artist's own albums (Compilations, Live
        albums): their cards show year and kind like TIDAL's, while rows like
        Appears On keep showing whose albums they are"""
        return bool(items) and all(
            isinstance(item, Album)
            and getattr(getattr(item, "artist", None), "id", None) == self.artist.id
            for item in items
        )

    def _update_block_button(self, button, blocked: bool) -> None:
        if blocked:
            button.set_tooltip_text(_("Unblock Artist"))
            button.add_css_class("error")
        else:
            button.set_tooltip_text(_("Block Artist"))
            button.remove_css_class("error")

    def on_play_button_clicked(self, btn) -> None:
        player = utils.player_object
        if self._play_credited_songs(player.play_this):
            return
        if not any(t.available for t in utils.filter_ai_items(self.top_tracks)):
            player.fetch_and_play(self.artist)
            return
        # The songs shown start at once, all the others are lined up after them
        player.play_this(self.top_tracks, 0, source=self.artist)
        player.load_rest_of_list(self.artist.get_top_tracks, len(self.top_tracks))

    def on_shuffle_button_clicked(self, btn) -> None:
        if self._play_credited_songs(utils.player_object.shuffle_this):
            return
        utils.player_object.fetch_and_play(self.artist, shuffle=True)

    def _play_credited_songs(self, play) -> bool:
        """Play what the page shows when the artist has no songs of their own.

        Args:
            play: the player's play_this or shuffle_this

        Returns:
            bool: False if the page doesn't show the credits
        """
        if self.top_tracks or not self.credited_songs:
            return False
        play(self.credited_songs)
        utils.player_object.load_rest_of_list(
            self.get_credited_songs, len(self.credited_songs)
        )
        return True
