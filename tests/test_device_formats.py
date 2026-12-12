# The files songs are turned into for DLNA and Cast devices: a song above 96 kHz
# reaches a Cast device at 96 kHz, one at its own rate is left alone.

import tempfile
import unittest
from pathlib import Path

import support  # noqa: F401

import gi

gi.require_version("Gst", "1.0")
from gi.repository import Gst  # noqa: E402

from high_tide.lib import dlna  # noqa: E402

Gst.init(None)


def tone(path: Path, rate: int, depth: int) -> None:
    """A second of a tone as FLAC, at that rate and bit depth"""
    fmt = "S24LE" if depth == 24 else "S16LE"
    pipeline = Gst.parse_launch(
        f"audiotestsrc num-buffers={rate // 1024} samplesperbuffer=1024 ! "
        f"audio/x-raw,rate={rate},channels=2,format={fmt} ! flacenc ! "
        f"filesink location={path}"
    )
    pipeline.set_state(Gst.State.PLAYING)
    pipeline.get_bus().timed_pop_filtered(
        30 * Gst.SECOND, Gst.MessageType.EOS | Gst.MessageType.ERROR
    )
    pipeline.set_state(Gst.State.NULL)


class CastFormatTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def sent(self, rate: int, depth: int) -> dict:
        source = self.dir / f"source-{rate}.flac"
        tone(source, rate, depth)
        target = self.dir / f"cast-{rate}.{dlna.CAST_FLAC.file_suffix}"
        dlna.prepare(source.as_uri(), target, dlna.CAST_FLAC)
        return dlna.file_details(target)

    def test_192_khz_reaches_a_cast_device_at_96_khz(self):
        # Google lists FLAC up to 96 kHz for its Cast speakers
        details = self.sent(192000, 24)
        self.assertEqual(details["rate"], 96000)
        self.assertEqual(details["depth"], 24)

    def test_rates_a_cast_device_plays_are_left_alone(self):
        for rate, depth in ((96000, 24), (88200, 24), (48000, 24), (44100, 16)):
            with self.subTest(rate=rate):
                details = self.sent(rate, depth)
                self.assertEqual(details["rate"], rate)
                self.assertEqual(details["depth"], depth)


if __name__ == "__main__":
    unittest.main()
