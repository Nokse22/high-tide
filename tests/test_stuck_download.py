# A server that goes silent in the middle of a song: saving the song is given up,
# or the downloads behind it would wait for good. A stand-in server on this
# computer, nothing goes out.

import os
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import support  # noqa: F401

from high_tide.lib import player_object
from high_tide.lib.player_object import PlayerObject

MPD = """<?xml version="1.0"?>
<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" type="static"
 mediaPresentationDuration="PT10S" profiles="urn:mpeg:dash:profile:isoff-main:2011">
<Period><AdaptationSet contentType="audio" mimeType="audio/mp4">
<Representation id="0" codecs="flac" bandwidth="900000" audioSamplingRate="44100">
<SegmentTemplate timescale="44100" initialization="URL" media="URL$Number$" startNumber="1">
<SegmentTimeline><S d="176128" r="2"/></SegmentTimeline></SegmentTemplate>
</Representation></AdaptationSet></Period></MPD>"""


class StuckDownloadTest(unittest.TestCase):
    def setUp(self):
        self.server = socket.create_server(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self.server.getsockname()[1]}/song"
        self.open = []
        threading.Thread(target=self.serve, daemon=True).start()
        self.dir = Path(tempfile.mkdtemp())
        self.song = self.dir / "1_LOSSLESS.scrambled"
        self.player = SimpleNamespace(
            _closing=False,
            _cache_stopped=set(),
            _cache_downloads={},
            _cache_lock=threading.Lock(),
            # Never reached: the song doesn't come in whole
            _find_missing_audio=lambda path, duration: "everything",
        )
        self.addCleanup(self.stop)

    def serve(self):
        """Send the start of a song, then nothing, and keep the line open"""
        while True:
            try:
                client, _ = self.server.accept()
            except OSError:
                return
            client.recv(4096)
            client.sendall(
                b"HTTP/1.1 200 OK\r\nContent-Length: 9000000\r\n\r\n" + bytes(20000)
            )
            self.open.append(client)

    def stop(self):
        for process in self.player._cache_downloads.values():
            if process:
                process.kill()
        for client in self.open:
            client.close()
        self.server.close()

    def assert_given_up(self, download, source):
        track = SimpleNamespace(id=1, duration=10)
        with mock.patch.object(player_object, "DOWNLOAD_STALLED", 2, create=True):
            thread = threading.Thread(
                target=download, args=(self.player, track, source, self.song), daemon=True
            )
            thread.start()
            thread.join(20)
            self.assertFalse(thread.is_alive(), "still waiting for the server")
        # Nothing half saved stays
        self.assertEqual(os.listdir(self.dir), [])

    def test_a_song_in_pieces(self):
        self.assert_given_up(PlayerObject._cache_mpd_track, MPD.replace("URL", self.url))

    def test_a_song_in_one_file(self):
        self.assert_given_up(PlayerObject._cache_bts_track, self.url)


class SlowDownloadTest(unittest.TestCase):
    def test_a_slow_song_is_left_to_finish(self):
        # Longer than the limit in all, but something keeps coming
        path = Path(tempfile.mkdtemp()) / "song"
        process = player_object.subprocess.Popen(
            ["sh", "-c", f"for i in 1 2 3 4 5 6 7; do echo x >> {path}; sleep 1; done"],
            stderr=player_object.subprocess.PIPE,
        )
        started = time.monotonic()
        with mock.patch.object(player_object, "DOWNLOAD_STALLED", 3):
            player_object._wait_while_growing(process, path)
        self.assertEqual(process.returncode, 0)
        self.assertGreater(time.monotonic() - started, 6)


if __name__ == "__main__":
    unittest.main()
