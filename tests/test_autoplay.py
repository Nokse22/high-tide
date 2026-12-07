# Autoplay leaves out songs already heard. A song's radio starts with the song,
# often from another release (the single of an album track) and without an
# ISRC, so a song counts as heard when it is the same recording: the same ISRC,
# or the same title and version by the same main artist.

import copy
import unittest

import support
import tidalapi

from high_tide.lib import utils
from high_tide.lib.player_object import _same_song

utils._install_null_media_metadata_fix()


class SameSongTest(unittest.TestCase):
    def setUp(self):
        self.session = tidalapi.Session()
        # RAYE's Love Of Your Life from the album
        self.answer = support.sample("track")
        self.album_track = self.session.parse_track(copy.deepcopy(self.answer))

    def other(self, **changes):
        answer = copy.deepcopy(self.answer)
        answer.update(changes)
        return self.session.parse_track(answer)

    def same(self, a, b):
        return bool(_same_song(a) & _same_song(b))

    def test_the_single_without_an_isrc_is_the_same_song(self):
        # As in the radio: another id, another album, no ISRC
        single = self.other(
            id=160532489, isrc=None, album=dict(self.answer["album"], id=1)
        )
        self.assertTrue(self.same(self.album_track, single))

    def test_the_same_isrc_is_the_same_song(self):
        renamed = self.other(id=1, title="Love Of Your Life (Radio)")
        self.assertTrue(self.same(self.album_track, renamed))

    def test_case_and_spaces_dont_matter(self):
        single = self.other(id=1, isrc=None, title=" love of your life ")
        self.assertTrue(self.same(self.album_track, single))

    def test_another_version_is_another_song(self):
        live = self.other(id=1, isrc=None, version="Live")
        self.assertFalse(self.same(self.album_track, live))

    def test_another_artist_is_another_song(self):
        artist = dict(self.answer["artist"], id=1, name="Someone Else")
        cover = self.other(id=1, isrc=None, artist=artist, artists=[artist])
        self.assertFalse(self.same(self.album_track, cover))

    def test_another_title_is_another_song(self):
        self.assertFalse(
            self.same(self.album_track, self.other(id=1, isrc=None, title="Secrets"))
        )


if __name__ == "__main__":
    unittest.main()
