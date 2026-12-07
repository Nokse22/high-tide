# How High Tide reads TIDAL's answers (saved in tests/data) with the fixes it puts
# on python-tidal: songs and albums whose mediaMetadata is null (#217, #218), and
# artists without a picture, who get one of their album covers as TIDAL shows.

import copy
import unittest

import support
import tidalapi
from tidalapi.artist import DEFAULT_ARTIST_IMG

from high_tide.lib import utils

utils._install_null_media_metadata_fix()
utils._install_artist_cover_fallback()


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

    def test_artist_without_a_picture_gets_an_album_cover(self):
        answer = support.sample("artist-no-picture")
        artist = self.session.parse_artist(answer)
        self.assertEqual(artist.picture, answer["selectedAlbumCoverFallback"])

    def test_artist_with_neither_gets_python_tidals_microphone(self):
        # Similar Artists can leave out both: the app then asks for the artist
        artist = self.session.parse_artist(support.sample("similar-artist-no-picture"))
        self.assertEqual(artist.picture, DEFAULT_ARTIST_IMG)


if __name__ == "__main__":
    unittest.main()
