# The page of someone TIDAL only has credits for: a songwriter, or a singer's other name. What
# went wrong: a song's credits linked to "Tinashe Kachingwe", whose page was empty, while TIDAL
# has 488 songs she's credited on.

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import support
import tidalapi

from high_tide.lib import utils
from high_tide.pages import artist_page
from high_tide.pages.artist_page import HTArtistPage

TOTAL = 60


class CreditedArtistTest(unittest.TestCase):
    def setUp(self):
        session = tidalapi.Session()
        session.locale = "en_US"
        session.request.request = self.request
        self.player = Mock()
        for name, value in (("session", session), ("player_object", self.player)):
            patcher = patch.object(utils, name, value, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)

    def module(self, start, count):
        songs = [
            {
                "item": {**support.sample("track"), "id": i},
                "type": "track",
                "roles": [{"name": "Writer", "category": "Songwriter", "categoryId": 2}],
            }
            for i in range(start, min(start + count, TOTAL))
        ]
        return {
            "type": "ITEM_LIST_WITH_ROLES",
            "title": "Credits",
            "showMore": {"title": "View all", "apiPath": "pages/contributor?artistId=1"},
            "pagedList": {
                "items": songs,
                "totalNumberOfItems": TOTAL,
                "dataApiPath": "pages/data/rest",
            },
        }

    def request(self, method, path, params=None):
        module = self.module(params.get("offset", 0), 50)
        answer = (
            {"rows": [{"modules": [module]}]}
            if path.startswith("pages/contributor")
            else module["pagedList"]
        )
        return SimpleNamespace(json=lambda: answer)

    def page(self, top_tracks):
        credits = tidalapi.page.ItemList(utils.session).parse(self.module(0, 4))
        artist = Mock()
        artist.page.return_value.categories = [credits]
        page = MagicMock(artist=artist, top_tracks=top_tracks, credited_songs=[])
        page._full_row = HTArtistPage._full_row
        with patch.object(utils, "AlbumVersionFilter"):
            page.rows = HTArtistPage._get_page_rows(page)
        page._play_credited_songs = lambda play: HTArtistPage._play_credited_songs(
            page, play
        )
        return page

    def shown(self, page):
        with patch.object(artist_page, "Gtk"), patch.object(artist_page, "threading"):
            with patch.object(utils, "is_favourited"), patch.object(utils, "is_blocked"):
                with patch.object(utils, "set_in_my_collection_button"):
                    page.bio = ""
                    HTArtistPage._load_finish(page)
        return [call.args[0] for call in page.new_track_list_for.call_args_list]

    def test_all_the_songs_they_are_credited_on(self):
        page = self.page(top_tracks=[])
        self.assertIn("Credits", self.shown(page))
        self.assertEqual([song.id for song in page.credited_songs], [0, 1, 2, 3])
        every = page.get_credited_songs(limit=50) + page.get_credited_songs(50, 50)
        self.assertEqual([song.id for song in every], list(range(TOTAL)))

    def test_not_for_an_artist_with_songs(self):
        self.assertNotIn("Credits", self.shown(self.page(top_tracks=[Mock()])))

    def test_play_and_shuffle_play_them(self):
        page = self.page(top_tracks=[])
        HTArtistPage.on_play_button_clicked(page, None)
        self.player.play_this.assert_called_once_with(page.credited_songs)
        HTArtistPage.on_shuffle_button_clicked(page, None)
        self.player.shuffle_this.assert_called_once_with(page.credited_songs)
        self.player.load_rest_of_list.assert_called_with(page.get_credited_songs, 4)


if __name__ == "__main__":
    unittest.main()
