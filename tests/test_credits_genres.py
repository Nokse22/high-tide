# A song's credits show the genres TIDAL gives it, next to its album's date.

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
            regions.song_genres(session_with(["50", "4"]), 7), ["Rock", "Metal"]
        )

    def test_unknown_and_nameless_ones_are_left_out(self):
        self.assertEqual(
            regions.song_genres(session_with(["4", "9", "999"]), 7), ["Metal"]
        )
        self.assertEqual(regions.song_genres(session_with(["9"]), 7), [])

    def test_translated_when_the_filter_has_it(self):
        with patch.object(regions, "_", side_effect=lambda name: name + "!"):
            self.assertEqual(
                regions.song_genres(session_with(["154", "4"]), 7), ["K-Pop!", "Metal"]
            )

    def test_a_song_tidal_knows_nothing_about(self):
        session = session_with([])
        self.assertEqual(regions.song_genres(session, 7), [])
        self.assertEqual(regions.song_genres(session, 8), [])


class CreditsRowsTest(unittest.TestCase):
    def rows(self, genres, date=datetime.datetime(2020, 5, 1)):
        page = SimpleNamespace(
            album=SimpleNamespace(release_date=date, available_release_date=None),
            genres=genres,
            _append_rows=Mock(),
        )
        HTCreditsPage._append_track_info(page)
        return [row for row in page._append_rows.call_args[0][0] if row[1]]

    def test_the_line_shows_only_with_genres(self):
        self.assertEqual(self.rows(["Metal"])[1], ("Genre", "Metal"))
        self.assertEqual(self.rows(["Rock", "Metal"])[1], ("Genres", "Rock, Metal"))
        self.assertEqual(len(self.rows([])), 1)
        self.assertEqual(self.rows([], None), [])

    def test_nothing_to_show_adds_nothing(self):
        page = Mock()
        HTCreditsPage._append_rows(page, [("Genre", ""), ("Album released", None)])
        page.append.assert_not_called()

    def test_without_an_answer_the_credits_still_show(self):
        page = SimpleNamespace(item=SimpleNamespace(id=7))
        with patch.object(regions, "song_genres", side_effect=OSError):
            with patch.object(utils, "session", Mock(), create=True):
                self.assertEqual(HTCreditsPage._get_track_genres(page), [])


if __name__ == "__main__":
    unittest.main()
