# A song of a downloaded album that couldn't be fetched gets one more try once the
# other songs are done: the next check of the downloads can be a day away. TIDAL and
# the player are stand-ins, nothing is downloaded.

import importlib
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import support  # noqa: F401
from gi.repository import GLib
from tidalapi.album import Album

from high_tide.lib import utils

downloads = importlib.import_module("high_tide.lib.downloads")


class DownloadAgainTest(unittest.TestCase):
    def setUp(self):
        folder = Path(tempfile.mkdtemp())
        self.said = []
        self.tries = []
        # How many times each song fails before it works
        self.fails = {}
        self.refused = set()
        self.room = True
        for name, value in (
            ("MUSIC_DIR", folder),
            ("send_toast", lambda text, _seconds: self.said.append(text)),
            ("disk_has_room", lambda _path: self.room),
        ):
            patcher = mock.patch.object(utils, name, value, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)

        tracks = [
            SimpleNamespace(id=n, available=True, album=SimpleNamespace(id=42))
            for n in (1, 2, 3)
        ]
        player = SimpleNamespace(
            get_track_list=lambda _item: tracks, download_to_cache=self.download
        )
        self.album = Album.__new__(Album)
        self.album.id, self.album.name = 42, "Horizon"
        self.manager = downloads.DownloadManager(
            player, SimpleNamespace(), folder / "downloads.json"
        )
        self.manager._register_device = lambda: True
        self.manager._list_on_tidal = lambda _kind, _id: True
        self.manager._offline_stream = self.stream

    def stream(self, track):
        if track.id in self.refused:
            self.tries.append(track.id)
            raise RuntimeError("TIDAL said no")
        later = time.time() + 30 * 24 * 3600
        return SimpleNamespace(audio_quality="LOSSLESS"), later, later

    def download(self, track, _stream, path):
        self.tries.append(track.id)
        if self.fails.get(track.id, 0) > 0:
            self.fails[track.id] -= 1
            return False
        path.write_bytes(b"song")
        return True

    def run_download(self):
        self.manager.add(self.album)
        context = GLib.MainContext.default()
        end = time.monotonic() + 10
        while time.monotonic() < end and not self.said:
            context.iteration(False)
            time.sleep(0.01)

    def test_it_works_the_second_time(self):
        self.fails = {1: 1}
        self.run_download()
        # After the others, and nothing is said about the first try
        self.assertEqual(self.tries, [1, 2, 3, 1])
        self.assertEqual(self.said, ["Horizon is downloaded"])
        self.assertEqual(self.manager.state(self.album), "downloaded")

    def test_only_one_more_try(self):
        self.fails = {1: 5}
        self.run_download()
        self.assertEqual(self.tries, [1, 2, 3, 1])
        self.assertEqual(self.said, ["1 song of Horizon couldn't be downloaded"])
        self.assertEqual(self.manager.state(self.album), "partial")
        # The next check starts over, with its own second try
        self.assertFalse(self.manager.tried_again)

    def test_a_song_tidal_refused(self):
        self.refused = {2}
        self.run_download()
        self.assertEqual(self.tries, [1, 2, 3, 2])
        self.assertEqual(self.said, ["1 song of Horizon couldn't be downloaded"])

    def test_not_when_the_disk_is_full(self):
        self.room = False
        self.run_download()
        self.assertEqual(self.tries, [])
        self.assertEqual(self.said, ["Not enough disk space to download more songs"])


if __name__ == "__main__":
    unittest.main()
