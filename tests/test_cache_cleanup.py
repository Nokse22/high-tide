# The cache cleanup: which songs and covers go when there are too many. The ones
# not played for longest go first, downloads never do, and a cover being saved at
# the same moment doesn't stop it.

import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import support  # noqa: F401

from high_tide.lib import scramble, utils
from high_tide.lib.player_object import PlayerObject
from high_tide.window import HighTideWindow

DAY = 24 * 3600
SIZE = 100_000
# Room for five of the songs
FIVE = 5.5 * SIZE / 1000**3


class CleanupTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        scramble._key = bytes(range(32))
        plain = self.dir / "plain"
        plain.write_bytes(b"fLaC" + os.urandom(SIZE))
        # Song n was played n days ago; saved in no order
        for n in (3, 9, 0, 6, 1, 8, 4, 2, 7, 5):
            scramble.scramble_file(plain, self.song(n))
            used = time.time() - n * DAY - 60
            os.utime(self.song(n), (used, used))
        plain.unlink()
        self.addCleanup(setattr, utils, "downloads", getattr(utils, "downloads", None))
        utils.MUSIC_DIR = self.dir
        utils.downloads = SimpleNamespace(kept_files=lambda: set())

    def song(self, n: int) -> Path:
        return self.dir / f"{n}_LOSSLESS{scramble.SUFFIX}"

    def left(self) -> list:
        return sorted(int(f.name.split("_")[0]) for f in self.dir.iterdir())

    def test_looking_into_the_songs_isnt_playing_them(self):
        # Every start looks whether each song can still be unlocked
        self.assertEqual(scramble.remove_locked(self.dir), 0)
        utils.evict_cache(self.dir, FIVE)
        self.assertEqual(self.left(), [0, 1, 2, 3, 4])

    def test_a_song_played_again_stays(self):
        player = SimpleNamespace(
            _cached_music_path=lambda track: self.song(9),
            cached_uri=PlayerObject.cached_uri,
        )
        PlayerObject._get_cached_or_stream_url(player, SimpleNamespace(id=9), "LOSSLESS")
        utils.evict_cache(self.dir, FIVE)
        self.assertEqual(self.left(), [0, 1, 2, 3, 9])

    def test_downloads_stay_and_dont_count(self):
        utils.downloads.kept_files = lambda: {self.song(8).name, self.song(9).name}
        with mock.patch.object(utils, "MUSIC_CACHE_GB", FIVE):
            utils.trim_music_cache()
        self.assertEqual(self.left(), [0, 1, 2, 3, 4, 8, 9])

    def test_nothing_goes_before_the_downloads_are_known(self):
        utils.downloads = None
        with mock.patch.object(utils, "MUSIC_CACHE_GB", FIVE):
            utils.trim_music_cache()
        self.assertEqual(len(self.left()), 10)

    def test_the_limit_holds_while_high_tide_is_open(self):
        player = SimpleNamespace(
            _cache_lock=threading.Lock(),
            _closing=False,
            _cache_downloads={},
            _play_caching={},
            _cache_stopped=set(),
        )

        def download(_track, _source, path):
            path.write_bytes(bytes(SIZE))

        with (
            mock.patch.object(utils, "MUSIC_CACHE_GB", FIVE),
            mock.patch.object(utils, "disk_has_room", lambda path: True),
        ):
            PlayerObject._start_caching(
                player, SimpleNamespace(id=10), "LOSSLESS", download, None
            )
            for _ in range(100):
                if len(self.left()) <= 5:
                    break
                time.sleep(0.05)
        self.assertEqual(self.left(), [0, 1, 2, 3, 10])

    def test_a_cover_saved_meanwhile_doesnt_stop_it(self):
        listed = [*self.dir.iterdir(), self.dir / ".5_320.jpg.part"]
        folder = SimpleNamespace(exists=lambda: True, iterdir=lambda: iter(listed))
        utils.evict_cache(folder, FIVE)
        self.assertEqual(self.left(), [0, 1, 2, 3, 4])


    def test_clear_removes_played_songs_but_not_downloads(self):
        utils.downloads.kept_files = lambda: {self.song(8).name}
        being_saved = self.dir / f"11_LOSSLESS{scramble.SUFFIX}"
        being_saved.with_suffix(".tmp").write_bytes(b"half a song")
        self.assertEqual(utils.music_cache_size(), 10 * os.path.getsize(self.song(0)) - os.path.getsize(self.song(8)))
        utils.clear_music_cache()
        self.assertEqual(sorted(f.name for f in self.dir.iterdir()), sorted([self.song(8).name, being_saved.with_suffix(".tmp").name]))

    def test_a_full_cache_shows_as_its_limit(self):
        # Empty files that only claim to be 10 MB each, 1.1 GB together
        for n in range(100, 210):
            with open(self.song(n), "wb") as song:
                song.truncate(10_000_000)
        for n in range(10):
            self.song(n).unlink()
        with mock.patch.object(utils, "MUSIC_CACHE_GB", 1):
            utils.trim_music_cache()
        self.assertEqual(utils.music_cache_size(), 1_000_000_000)

    def test_off_keeps_no_played_song(self):
        utils.downloads.kept_files = lambda: {self.song(8).name}
        started = []
        player = SimpleNamespace(_cache_lock=threading.Lock(), _closing=False)
        with mock.patch.object(utils, "MUSIC_CACHE_GB", 0):
            utils.trim_music_cache()
            PlayerObject._start_caching(
                player, SimpleNamespace(id=10), "LOSSLESS", lambda *a: started.append(a), None
            )
        time.sleep(0.1)
        self.assertEqual((self.left(), started), ([8], []))

    def test_a_smaller_choice_trims_at_once(self):
        with mock.patch.object(utils, "MUSIC_CACHE_GB", 2.5 * SIZE / 1000**3):
            window = SimpleNamespace()
            settings = mock.Mock(get_int=lambda key: utils.MUSIC_CACHE_GB)
            with mock.patch("high_tide.window.threading.Thread") as thread:
                HighTideWindow._on_music_cache_gb_changed(window, settings, "music-cache-gb")
            thread.call_args.kwargs["target"]()
        self.assertEqual(self.left(), [0, 1])


if __name__ == "__main__":
    unittest.main()
