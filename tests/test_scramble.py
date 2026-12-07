# The scrambled music cache: songs read back as they were saved, from any
# position (seeking), and only with the key they were scrambled with.

import os
import tempfile
import unittest
from pathlib import Path

import support  # noqa: F401

from high_tide.lib import scramble

KEY = bytes(range(32))
SONG = b"fLaC" + os.urandom(300_000)


class ScrambleTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        # A fixed key: no keyring involved
        scramble._key = KEY
        self.plain = self.dir / "song.m4a"
        self.plain.write_bytes(SONG)

    def scrambled(self) -> Path:
        target = self.dir / f"1_LOSSLESS{scramble.SUFFIX}"
        scramble.scramble_file(self.plain, target)
        return target

    def test_the_file_is_scrambled(self):
        target = self.scrambled()
        self.assertTrue(scramble.is_scrambled(target))
        self.assertNotIn(SONG[:64], target.read_bytes())

    def test_reads_back_whole(self):
        with scramble.ScrambledReader(self.scrambled()) as reader:
            self.assertEqual(reader.size, len(SONG))
            self.assertEqual(reader.read(len(SONG)), SONG)

    def test_reads_back_from_any_position(self):
        with scramble.ScrambledReader(self.scrambled()) as reader:
            for position in (0, 1, 15, 16, 17, 4095, 123_457, len(SONG) - 3):
                reader.seek(position)
                self.assertEqual(
                    reader.read(1000), SONG[position : position + 1000], position
                )

    def test_unscramble_gives_the_song_back(self):
        out = self.dir / "plain"
        scramble.unscramble_file(self.scrambled(), out)
        self.assertEqual(out.read_bytes(), SONG)

    def test_another_key_reads_something_else(self):
        target = self.scrambled()
        scramble._key = bytes(32)
        with scramble.ScrambledReader(target) as reader:
            self.assertNotEqual(reader.read(4), b"fLaC")

    def test_old_cache_files_get_scrambled(self):
        scramble.scramble_cache(self.dir)
        self.assertFalse(self.plain.exists())
        with scramble.ScrambledReader(
            self.plain.with_suffix(scramble.SUFFIX)
        ) as reader:
            self.assertEqual(reader.read(len(SONG)), SONG)


class LockedSongsTest(unittest.TestCase):
    """Songs scrambled with a key that is gone (Log Out removed it before
    1.15.1) can never be played: they are deleted, the others kept"""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def song(self, name: str, start: bytes, key: bytes) -> Path:
        plain = self.dir / f"{name}.plain"
        plain.write_bytes(start + os.urandom(5000))
        target = self.dir / f"{name}{scramble.SUFFIX}"
        scramble._key = key
        scramble.scramble_file(plain, target)
        plain.unlink()
        return target

    def test_only_songs_of_a_lost_key_are_deleted(self):
        lost = self.song("lost", b"fLaC", bytes(32))
        flac = self.song("flac", b"fLaC", KEY)
        mp4 = self.song("mp4", b"\x00\x00\x00\x20ftypisom", KEY)
        dash = self.song("dash", b"\x00\x00\x00\x18stypmsdh", KEY)
        short = self.dir / f"short{scramble.SUFFIX}"
        short.write_bytes(scramble.MAGIC + bytes(16) + b"abc")
        scramble._key = KEY
        self.assertFalse(scramble.unlocks(lost))
        self.assertTrue(all(scramble.unlocks(p) for p in (flac, mp4, dash)))
        self.assertEqual(scramble.remove_locked(self.dir), 1)
        self.assertFalse(lost.exists())
        # Too short to tell is kept too
        self.assertTrue(all(p.exists() for p in (flac, mp4, dash, short)))
        self.assertEqual(scramble.remove_locked(self.dir), 0)

    def test_files_that_arent_scrambled_are_left_alone(self):
        other = self.dir / f"other{scramble.SUFFIX}"
        other.write_bytes(b"not scrambled at all")
        scramble._key = KEY
        self.assertEqual(scramble.remove_locked(self.dir), 0)
        self.assertTrue(other.exists())


if __name__ == "__main__":
    unittest.main()
