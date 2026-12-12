# Songs of the music cache are fed to the player through an appsrc. In
# random-access mode appsrc could hand out data read for the place before a
# jump at the new place, and the song ended at once (the next one started), so
# it must stay in seekable mode, where a jump drops what appsrc has queued.

import os
import tempfile
import unittest
from pathlib import Path

import support  # noqa: F401
from gi.repository import Gst

from high_tide.lib import scramble
from high_tide.lib.player_object import PlayerObject

Gst.init(None)
SONG = b"ftyp" + os.urandom(200_000)


class CachedFeedTest(unittest.TestCase):
    def setUp(self):
        scramble._key = bytes(range(32))
        folder = Path(tempfile.mkdtemp())
        plain = folder / "song.m4a"
        plain.write_bytes(SONG)
        self.path = folder / f"1_LOSSLESS{scramble.SUFFIX}"
        scramble.scramble_file(plain, self.path)
        self.source = Gst.ElementFactory.make("appsrc")
        self.source.set_uri(f"appsrc://{self.path}")
        PlayerObject._on_source_setup(None, None, self.source)

    def test_seekable_not_random_access(self):
        self.assertEqual(int(self.source.get_property("stream-type")), 1)

    def test_it_reads_the_song_from_where_it_is_asked(self):
        self.assertEqual(self.source.get_property("size"), len(SONG))
        self.source.emit("seek-data", 1000)
        reader = self.source.reader
        self.assertEqual(reader.read(10), SONG[1000:1010])


if __name__ == "__main__":
    unittest.main()
