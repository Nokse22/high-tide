# Albums someone worked on without being named as their artist. What went wrong: Anette Olzon
# sings all of Ultima Grace and Yuki Nakajima wrote it, and neither page showed it.

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import support  # noqa: F401
from tidalapi.artist import Role

from high_tide.lib import utils
from high_tide.lib.credited_albums import (MOST_SONGS, PERFORMER, SONGWRITER,
                                           AlbumDetails, CreditedAlbums,
                                           ask_first_details)
from high_tide.pages.artist_page import HTArtistPage

THEM = 1
BAND = 2


def album(id, name=None, artist=BAND, type=None):
    # Without a type, as in the songs and in TIDAL's own row on the page
    artist = SimpleNamespace(id=artist)
    name = name or f"Album {id}"
    return SimpleNamespace(id=id, name=name, artist=artist, artists=[artist], type=type)


class Tidal:
    """Answers what the albums are: the ones in singles are singles"""

    country_code = "NO"

    def __init__(self, singles=()):
        self.singles = singles
        self.asked = []
        self.request = SimpleNamespace(request=self.answer)

    def answer(self, method, path, params, base_url):
        ids = params["filter[id]"].split(",")
        self.asked.append(ids)
        assert len(ids) <= 20, "TIDAL refuses more than 20"
        data = [
            {
                "id": id,
                "attributes": {"type": "SINGLE" if int(id) in self.singles else "ALBUM"},
                "relationships": {"artists": {"data": [{"id": "7", "type": "artists"}]}},
            }
            for id in ids
        ]
        names = [{"id": "7", "type": "artists", "attributes": {"name": "Whose it is"}}]
        return SimpleNamespace(json=lambda: {"data": data, "included": names})

    def parse_artist(self, artist):
        return SimpleNamespace(**artist)


def song(of, *kinds, main=BAND):
    return SimpleNamespace(
        album=of,
        artist_roles=[{"name": "?", "category": kind} for kind in kinds],
        artists=[SimpleNamespace(id=main, roles=[Role.main])],
    )


class CreditedAlbumsTest(unittest.TestCase):
    def songs(self, *songs):
        self.asked = []

        def get_songs(limit=None, offset=0):
            self.asked.append((limit, offset))
            return list(songs)[offset : None if limit is None else offset + limit]

        return get_songs

    def row(self, songs, kind=PERFORMER, tidal=None, **more):
        self.tidal = tidal or Tidal()
        details = AlbumDetails(self.tidal)
        row = CreditedAlbums(self.songs(*songs), kind, THEM, details, **more)
        ask_first_details(details, [row])
        return row

    def ids(self, albums):
        return [a.id for a in albums]

    def test_sorted_by_what_they_did(self):
        songs = [song(album(10), PERFORMER), song(album(11), SONGWRITER)]
        songs.append(song(album(12), SONGWRITER, PERFORMER))
        self.assertEqual(self.ids(self.row(songs).on_page()), [10, 12])
        self.assertEqual(self.ids(self.row(songs, SONGWRITER).on_page()), [11, 12])

    def test_their_own_albums_are_left_out(self):
        songs = [song(album(10), PERFORMER, main=THEM), song(album(11), PERFORMER)]
        self.assertEqual(self.ids(self.row(songs).on_page()), [11])

    def test_whole_albums_come_before_tidals_and_single_songs_after(self):
        songs = [song(album(10), PERFORMER)] + [song(album(11), PERFORMER)] * 3
        row = self.row(songs, listed=[album(20), album(10)])
        self.assertEqual(self.ids(row.on_page()), [11, 20, 10])

    def test_a_song_released_ahead_is_not_a_second_album(self):
        songs = [song(album(10, "Songs the Night Sings"), PERFORMER)]
        songs += [song(album(11, "Songs the Night Sings"), PERFORMER)] * 9
        self.assertEqual(self.ids(self.row(songs).on_page()), [11])

    def test_see_all_goes_on_after_the_page(self):
        songs = [song(album(i), PERFORMER) for i in range(230)]
        row = self.row(songs)
        self.assertEqual(self.ids(row.on_page()), list(range(40)))
        self.assertEqual((len(self.asked), len(self.tidal.asked)), (1, 2))
        self.assertFalse(row.is_whole())
        found = []
        while page := row(limit=50, offset=len(found)):
            found += page
        self.assertEqual(self.ids(found), list(range(230)))

    def test_singles_are_apart(self):
        songs = [song(album(i, "The same name"), PERFORMER) for i in (10, 11)]
        listed = [album(20), album(21, "Another")]
        tidal = Tidal(singles=[10, 20])
        for singles, ids in ((False, [21, 11]), (True, [20, 10])):
            row = self.row(songs, tidal=tidal, singles=singles, listed=listed)
            self.assertEqual(self.ids(row.on_page()), ids)
            self.assertEqual(self.ids(row()), ids)

    def test_whose_album_it_is(self):
        # Not the singer of the one song: The Lion King isn't Carmen Twillie's
        found = self.row([song(album(10), PERFORMER)]).on_page()
        self.assertEqual(found[0].artist.name, "Whose it is")

    def test_see_all_has_all_of_tidals_row_once(self):
        tidals = [album(i) for i in range(20, 90)]
        row = self.row(
            [song(album(25), PERFORMER)] * 3 + [song(album(10), PERFORMER)],
            listed=tidals[:5],
            get_listed=lambda limit, offset: tidals[offset : offset + limit],
        )
        rest = [i for i in range(20, 90) if i != 25]
        self.assertEqual(self.ids(row()), [25] + rest + [10])

    def test_does_not_go_through_thousands_of_songs(self):
        songs = [song(album(i), SONGWRITER) for i in range(3900)]
        row = self.row(songs, PERFORMER)
        self.assertEqual(row(limit=50, offset=0), [])
        last = max(offset + limit for limit, offset in self.asked)
        self.assertEqual(last, MOST_SONGS)


class ArtistPageTest(unittest.TestCase):
    def rows(self, songs, rows, tidal=None, others=()):
        artist = SimpleNamespace(id=THEM, get_other=lambda limit: list(others)[:limit])
        page = Mock(rows=rows, artist=artist)
        page.get_credited_songs = songs and (
            lambda limit, offset: songs[offset : offset + limit]
        )
        with patch.object(utils, "session", tidal or Tidal(), create=True):
            HTArtistPage._add_credited_albums(page)
        return [(name, row and [a.id for a in row[0]]) for name, row in page.rows]

    def test_the_rows_they_go_in(self):
        songs = [song(album(10), PERFORMER)] * 3
        songs += [song(album(i), SONGWRITER) for i in (11, 12)]
        listed = ("Appears On", ([album(20), album(21)], None))
        self.assertEqual(
            self.rows(songs, [("albums", None), listed, ("similar", None)], Tidal([12, 21])),
            [
                ("albums", None),
                ("Appears On", [10, 20]),
                ("Appears On (Singles)", [21]),
                ("Songwriting", [11]),
                ("similar", None),
            ],
        )

    def test_someone_who_only_wrote_singles(self):
        rows = self.rows([song(album(10), SONGWRITER)], [("similar", None)], Tidal([10]))
        self.assertEqual(rows, [("Songwriting", [10]), ("similar", None)])

    def test_the_title_of_tidals_own_row_is_translated(self):
        # TIDAL always names it in English
        rows = [("Appears On", ([album(20)], None)), ("similar", None)]
        with patch("high_tide.pages.artist_page._", lambda text: f"{text} (de)"):
            rows = self.rows(None, rows, Tidal())
        self.assertEqual(rows, [("Appears On (de)", [20]), ("similar", None)])

    def test_tidals_row_starting_with_singles_keeps_its_albums(self):
        every = [album(i) for i in range(20, 41)]
        others = [album(i, type="SINGLE") for i in range(20, 40)]
        others.append(album(40, type="ALBUM"))
        listed = (every[:12], lambda limit, offset: every[offset : offset + limit])
        tidal = Tidal()
        rows = [("Appears On", listed), ("similar", None)]
        rows = self.rows(None, rows, tidal, others)
        self.assertEqual(tidal.asked, [])
        self.assertEqual(rows[0], ("Appears On", [40]))
        self.assertEqual(rows[1], ("Appears On (Singles)", list(range(20, 40))))

    def test_a_failure_changes_nothing(self):
        rows = [("Appears On", ([album(20)], None)), ("similar", None)]
        page = Mock(rows=list(rows), artist=SimpleNamespace(id=THEM))
        page.get_credited_songs.side_effect = ConnectionError("no network")
        with patch("high_tide.pages.artist_page.logger"):
            with patch.object(utils, "session", Tidal(), create=True):
                HTArtistPage._add_credited_albums(page)
        self.assertEqual(page.rows, rows)


if __name__ == "__main__":
    unittest.main()
