# The quality label's tooltip when the sound output runs at another rate than the song:
# another app that was there first can keep it at its own, and the song is converted.

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import support  # noqa: F401
from gi.repository import Gst

from high_tide import window
from high_tide.lib import player_object, utils
from high_tide.lib.player_object import AudioSink, PlayerObject

Gst.init(None)

SINKS = (
    "55\thdmi\tPipeWire\ts32le 2ch 192000Hz\tSUSPENDED\n"
    "56\tspeakers\tPipeWire\ts32le 2ch 48000Hz\tRUNNING\n"
)


class SinkRateTest(unittest.TestCase):
    def rate(self, name):
        answer = SimpleNamespace(stdout=SINKS)
        with patch.object(utils.subprocess, "run", return_value=answer):
            return utils.get_sink_rate(name)

    def test_the_rate_of_the_output_that_plays(self):
        self.assertEqual(self.rate("speakers"), 48000)

    def test_nothing_for_one_that_is_off_or_unknown(self):
        for name in ("hdmi", "gone", "", None):
            self.assertIsNone(self.rate(name))

    def test_nothing_without_pactl(self):
        with patch.object(utils.subprocess, "run", side_effect=FileNotFoundError):
            self.assertIsNone(utils.get_sink_rate("speakers"))


class Player:
    """A player whose output is a real pipeline that plays into nothing"""

    converted_to = PlayerObject.converted_to
    _output_runs_at = PlayerObject._output_runs_at
    _pad_rate = staticmethod(PlayerObject._pad_rate)
    alsa_device = "hw:CARD=DAC,DEV=0"
    sink_type = AudioSink.AUTO
    renderer = None
    playing = True

    def __init__(self, song, output):
        self.stream = SimpleNamespace(sample_rate=song)
        self.pipeline = Gst.parse_launch(
            f"audiotestsrc num-buffers=1 ! audio/x-raw,rate={output} ! "
            "fakesink name=sink"
        )
        self.pipeline.set_state(Gst.State.PAUSED)
        self.pipeline.get_state(5 * Gst.SECOND)

    # Which kind of output is in use
    kind = "pulsesink"

    def _find_output(self, kind):
        if kind != self.kind:
            return None
        if kind == "pulsesink":
            return Mock(get_property=Mock(return_value="speakers"))
        return self.pipeline.get_by_name("sink")


class FindOutputTest(unittest.TestCase):
    def test_inside_the_one_automatic_makes(self):
        outer = Gst.parse_bin_from_description("identity ! bin.( fakesink )", False)
        player = SimpleNamespace(playbin=Mock(get_property=Mock(return_value=outer)))
        sink = PlayerObject._find_output(player, "fakesink")
        self.assertEqual(sink.get_factory().get_name(), "fakesink")
        self.assertIsNone(PlayerObject._find_output(player, "pulsesink"))


class ConvertedTest(unittest.TestCase):
    def player(self, song=44100, output=44100, **changes):
        player = Player(song, output)
        self.addCleanup(player.pipeline.set_state, Gst.State.NULL)
        for name, value in changes.items():
            setattr(player, name, value)
        return player

    def test_held_at_another_rate_by_another_app(self):
        with patch.object(player_object.utils, "get_sink_rate", return_value=48000):
            self.assertEqual(self.player().converted_to(), 48000)

    def test_nothing_to_say_at_the_songs_own_rate(self):
        for rate in (44100, None):
            with patch.object(player_object.utils, "get_sink_rate", return_value=rate):
                self.assertIsNone(self.player().converted_to())

    def test_nothing_while_paused_or_on_a_device(self):
        with patch.object(player_object.utils, "get_sink_rate", return_value=48000):
            self.assertIsNone(self.player(playing=False).converted_to())
            self.assertIsNone(self.player(renderer=Mock()).converted_to())

    def test_nothing_without_the_songs_rate(self):
        with patch.object(player_object.utils, "get_sink_rate", return_value=48000):
            self.assertIsNone(self.player(stream=None).converted_to())

    def test_a_card_of_its_own(self):
        alsa = {"kind": "alsasink", "sink_type": AudioSink.ALSA}
        self.assertEqual(self.player(output=96000, **alsa).converted_to(), 96000)
        self.assertIsNone(self.player(**alsa).converted_to())
        # ALSA's default can be the shared output: its rate isn't known
        player = self.player(output=96000, alsa_device="default", **alsa)
        self.assertIsNone(player.converted_to())


class TooltipTest(unittest.TestCase):
    def window(self, rate):
        player = SimpleNamespace(
            renderer=None, playing_track="song", converted_to=lambda: rate
        )
        win = SimpleNamespace(player_object=player, quality_label=Mock())
        for name in ("_on_quality_label_entered", "_show_converted_to"):
            method = getattr(window.HighTideWindow, name)
            setattr(win, name, method.__get__(win))
        return win

    def hover(self, win, meanwhile=lambda: None):
        """What the tooltip says in the end"""
        waiting = []
        now = Mock(side_effect=lambda target, **_: Mock(start=target))
        with (
            patch.object(window.threading, "Thread", now),
            patch.object(
                window.GLib, "idle_add", lambda *call: waiting.append(call)
            ),
        ):
            win._on_quality_label_entered()
        meanwhile()
        for function, *args in waiting:
            function(*args)
        calls = win.quality_label.set_tooltip_text.call_args_list
        return calls[-1].args[0] if calls else "untouched"

    def test_says_the_rate(self):
        self.assertIn("48 kHz", self.hover(self.window(48000)))
        self.assertIn("44.1 kHz", self.hover(self.window(44100)))

    def test_empty_at_the_songs_own_rate(self):
        self.assertIsNone(self.hover(self.window(None)))

    def test_not_for_a_song_that_is_over(self):
        win = self.window(48000)
        change = lambda: setattr(win.player_object, "playing_track", "next")  # noqa: E731
        self.assertIsNone(self.hover(win, change))

    def test_a_devices_own_tooltip_stays(self):
        win = self.window(48000)
        win.player_object.renderer = Mock()
        self.assertEqual(self.hover(win), "untouched")


if __name__ == "__main__":
    unittest.main()
