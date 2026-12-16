# The quality setting changed shortly before a song ends: the next song, fetched early in the
# old quality, was played in it and kept in the cache as the new one.

import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import support  # noqa: F401

from high_tide.lib import player_object, scramble, utils
from high_tide.lib.player_object import PlayerObject


class Player:
    """The parts of the player that fetch the next song early"""

    _prefetch_next_track = PlayerObject._prefetch_next_track
    _prefetch_thread = PlayerObject._prefetch_thread
    _set_prefetched_uri = PlayerObject._set_prefetched_uri
    _start_caching = PlayerObject._start_caching

    def __init__(self):
        self.playbin = Mock()
        self.prefetched = self.prefetch_id = self.prefetch_quality = None
        self.handed_off_track = self.next_track = None
        self.loading_gapless = False


class QualityChangedTest(unittest.TestCase):
    def setUp(self):
        self.p = Player()
        self.next = SimpleNamespace(id=2)
        self.p._has_next_track = lambda: True
        self.p._peek_next_track = lambda: self.next
        self.session = SimpleNamespace(audio_quality="LOW")
        self.fetched = []

        def get_stream(track):
            self.fetched.append(self.session.audio_quality)
            return Mock()

        class Thread:
            """Runs at once"""

            def __init__(self, target, args=(), daemon=None):
                self.start = lambda: target(*args)

        for target, name, value in (
            (utils, "session", self.session),
            (utils, "get_stream", get_stream),
            (utils, "check_stream_quality", Mock()),
            (player_object.threading, "Thread", Thread),
        ):
            patcher = patch.object(target, name, value, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_the_next_song_is_fetched_again_in_the_new_quality(self):
        self.p._prefetch_next_track()
        self.p._prefetch_next_track()
        self.assertEqual(self.fetched, ["LOW"])
        self.session.audio_quality = "LOSSLESS"
        self.p._prefetch_next_track()
        self.assertEqual(self.fetched, ["LOW", "LOSSLESS"])

    def test_one_fetched_in_the_old_quality_isnt_used(self):
        self.p._get_cached_or_stream_url = Mock(return_value="file:///next")
        self.p._prefetch_next_track()
        self.session.audio_quality = "LOSSLESS"
        self.p._set_prefetched_uri()
        self.p._get_cached_or_stream_url.assert_not_called()
        self.assertIsNone(self.p.handed_off_track)

    def test_a_song_is_kept_as_the_quality_it_was_asked_for_in(self):
        p = self.p
        p._cache_lock = player_object.threading.Lock()
        p._closing = False
        p._cache_downloads, p._play_caching, p._cache_stopped = {}, {}, set()
        self.session.audio_quality = "LOSSLESS"
        kept = Mock()
        with patch.object(utils, "MUSIC_DIR", Path("/music"), create=True), \
                patch.object(utils, "disk_has_room", return_value=True):
            p._start_caching(self.next, "LOW", kept, "url")
            kept.assert_called_once_with(
                self.next, "url", scramble.cache_file(2, "LOW")
            )


if __name__ == "__main__":
    unittest.main()
