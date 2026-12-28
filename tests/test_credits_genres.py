# Album Info shows the genres TIDAL gives the songs: once if they all have the same.

import datetime
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import support  # noqa: F401

from high_tide.lib import regions, utils
from high_tide.pages.credits_page import HTCreditsPage

NAMES = {"4": "Metal", "50": "Rock", "154": "K-Pop", "9": "Unknown"}


def session_with(genres, names=NAMES):
    answer = {
        "data": [
            {
                "id": "7",
                "relationships": {
                    "genres": {"data": [{"id": g, "type": "genres"} for g in genres]}
                },
            }
        ],
        "included": [
            {"id": g, "type": "genres", "attributes": {"genreName": names[g]}}
            for g in genres
            if g in names
        ],
    }
    request = Mock(return_value=Mock(json=lambda: answer))
    return SimpleNamespace(request=SimpleNamespace(request=request), country_code="GB")


class SongGenresTest(unittest.TestCase):
    def test_in_tidals_order(self):
        self.assertEqual(
            regions.songs_genres(session_with(["50", "4"]), [7]),
            {7: ["Rock", "Metal"]},
        )

    def test_unknown_and_nameless_ones_are_left_out(self):
        self.assertEqual(
            regions.songs_genres(session_with(["4", "9", "999"]), [7]), {7: ["Metal"]}
        )
        self.assertEqual(regions.songs_genres(session_with(["9"]), [7]), {7: []})

    def test_translated_when_the_filter_has_it(self):
        with patch.object(regions, "_", side_effect=lambda name: name + "!"):
            self.assertEqual(
                regions.songs_genres(session_with(["154", "4"]), [7]),
                {7: ["K-Pop!", "Metal"]},
            )

    def test_a_song_tidal_knows_nothing_about(self):
        session = session_with([])
        self.assertEqual(regions.songs_genres(session, [7, 8]), {7: []})

    def test_a_few_songs_are_asked_about_at_a_time(self):
        session = session_with(["4"])
        regions.songs_genres(session, list(range(45)))
        self.assertEqual(session.request.request.call_count, 3)


def entry(song_id, number, volume=1, **roles):
    credits = [
        {"type": role, "contributors": [{"name": name}]} for role, name in roles.items()
    ]
    song = {"id": song_id, "title": f"Song {song_id}", "trackNumber": number}
    return {"item": {**song, "volumeNumber": volume}, "credits": credits}


class Heading:
    def __init__(self, text):
        self.text = text
        self.accent = False

    def add_css_class(self, name):
        self.accent = name == "accent"


class Page:
    """Album Info without its window: keeps what it would show, table by table"""

    def __init__(self, entries, genres, track=None):
        self.item = SimpleNamespace(
            name="Album",
            artist=SimpleNamespace(name="Ann"),
            artists=[SimpleNamespace(name="Ann")],
            release_date=datetime.datetime(2020, 5, 1),
            available_release_date=None,
            num_tracks=len(entries),
            num_volumes=2,
            duration=60,
            copyright="",
        )
        self.tracks_credits = entries
        self.album_credits = []
        self.review = None
        self.genres = genres
        self.track = track
        self.track_heading = None
        self.scrolled_window = Mock()
        self.signals = []
        self.shown = []
        HTCreditsPage._load_finish(self)

    def __getattr__(self, name):
        return getattr(HTCreditsPage, name).__get__(self)

    def set_title(self, title):
        pass

    _genre_title = staticmethod(HTCreditsPage._genre_title)

    def _append_heading(self, text, css_class=None):
        self.shown.append(text)
        return Heading(text)

    def _append_label(self, text, **_look):
        self.shown.append(text)

    def _append_rows(self, rows):
        self.shown.append([row for row in rows if row[1]])

    def _append_credits(self, credits, genres=None):
        self.shown.append((genres or [], [credit["type"] for credit in credits]))


def track(song_id, number, volume=1):
    return SimpleNamespace(id=song_id, volume_num=volume, track_num=number)


class AlbumInfoTest(unittest.TestCase):
    def test_the_same_genres_show_once(self):
        entries = [entry(1, 1, Composer="Bob"), entry(2, 2, Composer="Cy")]
        shown = Page(entries, {1: ["Metal"], 2: ["Metal"]}).shown
        self.assertIn(("Genre", "Metal"), shown[2])
        self.assertEqual(shown[-1], ([], ["Composer"]))

    def test_other_genres_show_with_their_songs(self):
        entries = [entry(1, 1, Composer="Bob"), entry(2, 2, Composer="Bob")]
        shown = Page(entries, {1: ["R&B", "Pop"], 2: []}).shown
        self.assertEqual([row[0] for row in shown[2]], ["Released", "Tracks"])
        self.assertEqual(shown[-2:], ["1-1. Song 1", (["R&B", "Pop"], [])])

    def test_opened_at_a_song(self):
        entries = [entry(1, 1, Composer="Bob"), entry(2, 2, Composer="Cy")]
        heading = Page(entries, {}, track(2, 2)).track_heading
        self.assertEqual((heading.text, heading.accent), ("1-2. Song 2", True))

    def test_opened_at_a_song_listed_in_another_version(self):
        entries = [entry(1, 1, Composer="Bob"), entry(2, 1, 2, Composer="Cy")]
        heading = Page(entries, {}, track(9, 1, volume=2)).track_heading
        self.assertEqual(heading.text, "2-1. Song 2")

    def test_opened_at_a_song_with_nothing_of_its_own(self):
        entries = [entry(1, 1, Composer="Bob"), entry(2, 2, Composer="Bob")]
        heading = Page(entries, {}, track(2, 2)).track_heading
        self.assertEqual((heading.text, heading.accent), ("Credits", False))

    def test_no_credits_at_all(self):
        opened = Page([entry(1, 1)], {}, track(1, 1))
        self.assertEqual(opened.shown[-1], "No credits available")
        self.assertNotIn("No credits available", Page([entry(1, 1)], {}).shown)

    def test_without_an_answer_the_credits_still_show(self):
        page = SimpleNamespace(item=SimpleNamespace(id=7), tracks_credits=[])
        with patch.object(regions, "songs_genres", side_effect=OSError):
            with patch.object(utils, "session", Mock(), create=True):
                self.assertEqual(HTCreditsPage._get_genres(page), {})


if __name__ == "__main__":
    unittest.main()
