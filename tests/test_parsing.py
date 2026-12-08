# How High Tide reads TIDAL's answers (saved in tests/data): songs and albums whose
# mediaMetadata is null (#217, #218), what a "Because you listened to" row is about
# (python-tidal 0.9.0 reads both itself, High Tide adds them on 0.8), and, with the
# fix High Tide puts on python-tidal, artists without a picture, who get one of
# their album covers as TIDAL shows, also in lists that leave both out (Similar
# Artists, #593).

import copy
import unittest
from unittest import mock

import support
import tidalapi
from tidalapi.artist import DEFAULT_ARTIST_IMG

from tidalapi.page import PageCategoryV2

from high_tide.lib import tidal_compat, utils

tidal_compat.install()
utils._install_artist_cover_fallback()
OLD_TIDAL = tidal_compat._version() < (0, 9)


class ParsingTest(unittest.TestCase):
    def setUp(self):
        # No login and no network: parsing only
        self.session = tidalapi.Session()

    def test_song(self):
        track = self.session.parse_track(support.sample("track"))
        self.assertEqual((track.id, track.name), (162115628, "Love Of Your Life"))

    def test_song_with_null_media_metadata(self):
        answer = copy.deepcopy(support.sample("track"))
        answer["mediaMetadata"] = None
        self.assertEqual(self.session.parse_track(answer).id, 162115628)

    def test_album_with_null_media_metadata(self):
        answer = copy.deepcopy(support.sample("album"))
        answer["mediaMetadata"] = None
        self.assertEqual(self.session.parse_album(answer).id, answer["id"])

    def test_a_row_keeps_what_it_is_about(self):
        row = PageCategoryV2(self.session).parse_item(
            {
                "type": "HORIZONTAL_LIST_WITH_CONTEXT",
                "title": "Because you listened to",
                "items": [{"type": "TRACK", "data": support.sample("track")}],
                "header": {"type": "ALBUM", "data": support.sample("album")},
            }
        )
        self.assertEqual(len(row.items), 1)
        self.assertEqual(row.header.id, support.sample("album")["id"])

    @unittest.skipIf(OLD_TIDAL, "python-tidal 0.8 can't read those")
    def test_song_and_album_without_an_artist(self):
        # TIDAL lists a few without one; they are read and show no artist
        answer = copy.deepcopy(support.sample("track"))
        answer["artist"], answer["artists"] = None, []
        answer["album"].pop("artist", None)
        track = self.session.parse_track(answer)
        self.assertEqual(utils.get_track_artists(track), [])
        album = copy.deepcopy(support.sample("album"))
        album.pop("artist", None)
        album.pop("artists", None)
        self.assertIsNone(self.session.parse_album(album).artist)

    def test_artist_without_a_picture_gets_an_album_cover(self):
        answer = support.sample("artist-no-picture")
        artist = self.session.parse_artist(answer)
        self.assertEqual(artist.picture, answer["selectedAlbumCoverFallback"])

    def test_artist_with_neither_gets_python_tidals_microphone(self):
        # Similar Artists can leave out both: the app then asks for the artist
        artist = self.session.parse_artist(support.sample("similar-artist-no-picture"))
        self.assertEqual(artist.picture, DEFAULT_ARTIST_IMG)


class ArtistPictureTest(unittest.TestCase):
    """The picture a card shows: in Similar Artists an artist without a picture
    comes with the microphone, while their own page has an album cover"""

    def setUp(self):
        self.session = tidalapi.Session()
        self.own = self.session.parse_artist(support.sample("artist-no-picture"))

    def shown(self, answer, get_artist):
        artist = self.session.parse_artist(copy.deepcopy(support.sample(answer)))
        with mock.patch.object(utils, "get_artist", side_effect=get_artist) as asked:
            utils._use_own_picture(artist)
        return artist.picture, asked.call_count

    def test_similar_artist_gets_the_cover_their_page_shows(self):
        picture, asked = self.shown(
            "similar-artist-no-picture", lambda artist_id: self.own
        )
        self.assertEqual((picture, asked), (self.own.picture, 1))
        self.assertNotEqual(picture, DEFAULT_ARTIST_IMG)

    def test_an_artist_with_a_picture_asks_nothing(self):
        picture, asked = self.shown("artist-no-picture", lambda artist_id: self.own)
        self.assertEqual((picture, asked), (self.own.picture, 0))

    def test_keeps_the_microphone_when_tidal_cant_be_asked(self):
        def offline(artist_id):
            raise ConnectionError("offline")

        self.assertEqual(
            self.shown("similar-artist-no-picture", offline), (DEFAULT_ARTIST_IMG, 1)
        )

    def test_keeps_the_microphone_when_the_page_has_none_either(self):
        empty = self.session.parse_artist(support.sample("similar-artist-no-picture"))
        picture, asked = self.shown(
            "similar-artist-no-picture", lambda artist_id: empty
        )
        self.assertEqual((picture, asked), (DEFAULT_ARTIST_IMG, 1))


if __name__ == "__main__":
    unittest.main()
