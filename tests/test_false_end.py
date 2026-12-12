# A jump right after a song is loaded sometimes makes GStreamer end the song at
# once, and the next song started instead (coming back from a Cast or DLNA
# device). A song that ends within a second of a jump, still far from its end,
# jumps there again instead, once.

import time
import unittest

import support  # noqa: F401
from gi.repository import Gst

from high_tide.lib import player_object
from high_tide.lib.player_object import PlayerObject

Gst.init(None)


def player():
    p = PlayerObject.__new__(PlayerObject)
    p._jumped = None
    p._song_ended = False
    p.gapless_enabled = True
    p.loading_gapless = False
    p.next_track = None
    p.use_about_to_finish = True
    p.seeks, p.calls = [], []
    p._loading_another = lambda: False
    p._has_next_track = lambda: True
    p.play_next = lambda *a: p.calls.append("next")
    p.pause = lambda *a: p.calls.append("pause")
    p._set_prefetched_uri = lambda: p.calls.append("next uri set")

    def seek_to(position):
        p.seeks.append(position / Gst.SECOND)
        p._jumped = (time.monotonic(), position, 200 * Gst.SECOND)
        return True

    p._seek_to = seek_to
    return p


def jumped(p, seconds, ago=0.0, length=200):
    # a song of length s as the pipeline knows it
    p._jumped = (time.monotonic() - ago, int(seconds * Gst.SECOND), length * Gst.SECOND)


class FalseEndTest(unittest.TestCase):
    def test_ending_right_after_a_jump_far_from_the_end_jumps_there_again(self):
        p = player()
        jumped(p, 30, ago=0.01)
        p._on_bus_eos()
        self.assertEqual(p.seeks, [30])
        self.assertEqual(p.calls, [])
        self.assertFalse(p._song_ended)

    def test_only_once(self):
        p = player()
        jumped(p, 30, ago=0.01)
        p._on_bus_eos()
        p._on_bus_eos()
        self.assertEqual(p.seeks, [30])
        self.assertEqual(p.calls, ["next"])

    def test_ending_a_while_after_a_jump_is_a_real_end(self):
        p = player()
        jumped(p, 30, ago=player_object.FALSE_END_WITHIN + 1)
        p._on_bus_eos()
        self.assertEqual(p.seeks, [])
        self.assertEqual(p.calls, ["next"])

    def test_ending_after_a_jump_close_to_the_end_is_a_real_end(self):
        p = player()
        jumped(p, 195, ago=0.01)
        p._on_bus_eos()
        self.assertEqual(p.seeks, [])
        self.assertEqual(p.calls, ["next"])

    def test_ending_after_a_jump_close_to_the_files_end_is_a_real_end(self):
        # TIDAL says the song is longer, the file is a 30 s preview of it
        p = player()
        jumped(p, 25, ago=0.01, length=30)
        p._on_bus_eos()
        self.assertEqual(p.seeks, [])
        self.assertEqual(p.calls, ["next"])

    def test_about_to_finish_right_after_a_jump_doesnt_line_up_the_next_song(self):
        p = player()
        jumped(p, 30, ago=0.01)
        p.play_next_gapless(None)
        self.assertEqual(p.calls, [])

    def test_about_to_finish_near_the_end_lines_up_the_next_song(self):
        p = player()
        jumped(p, 195, ago=0.01)
        p.play_next_gapless(None)
        self.assertEqual(p.calls, ["next uri set"])


if __name__ == "__main__":
    unittest.main()
