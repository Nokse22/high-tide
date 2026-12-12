# The song files got ready for a DLNA or Cast device: which ones are deleted.

import tempfile
import unittest
from pathlib import Path

import support  # noqa: F401

from high_tide.lib import dlna


class RemovePreparedTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())

    def make(self, name: str) -> Path:
        path = self.folder / name
        path.write_bytes(b"fLaC")
        return path

    def left(self) -> list[str]:
        return sorted(path.name for path in self.folder.iterdir())

    def test_keeps_the_playing_and_next_songs_only(self):
        # The next song got ready but never sent (another song was picked) used to
        # stay on disk: only the files the media server had sent were deleted
        playing = self.make("7_LOSSLESS.flac")
        following = self.make("8_LOSSLESS.flac")
        self.make("2_LOSSLESS.flac")
        self.make("6_LOSSLESS.copy.flac")
        self.make("6_LOSSLESS.48k.wav")
        dlna.remove_prepared(self.folder, [playing, following])
        self.assertEqual(self.left(), ["7_LOSSLESS.flac", "8_LOSSLESS.flac"])

    def test_back_on_this_computer_nothing_is_kept(self):
        self.make("7_LOSSLESS.flac")
        self.make("8_LOSSLESS.mp3")
        dlna.remove_prepared(self.folder, [])
        self.assertEqual(self.left(), [])

    def test_songs_being_got_ready_are_left_alone(self):
        # prepare writes to .tmp and renames it when done; it reads a manifest or a
        # plain copy of a cached song meanwhile
        for name in ("9_LOSSLESS.tmp", "9_LOSSLESS.mpd", "9_LOSSLESS.plain.m4a"):
            self.make(name)
        dlna.remove_prepared(self.folder, [])
        self.assertEqual(
            self.left(), ["9_LOSSLESS.mpd", "9_LOSSLESS.plain.m4a", "9_LOSSLESS.tmp"]
        )

    def test_no_folder_yet(self):
        dlna.remove_prepared(self.folder / "dlna", [])


if __name__ == "__main__":
    unittest.main()
