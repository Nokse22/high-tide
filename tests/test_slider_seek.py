# Dragging the progress slider moves it dozens of times a second. The song jumps
# once, when the slider stays still or is let go: a jump per move cut up the sound
# and put hundreds of jumps in the play report. No window: the window's own slider
# code runs with a stand-in player.

import unittest
from unittest.mock import MagicMock

import gi
import support  # noqa: F401

gi.require_version("Gdk", "4.0")
gi.require_version("Gst", "1.0")
from gi.repository import Gdk, GLib, Gst  # noqa: E402

from high_tide import window  # noqa: E402
from high_tide.window import HighTideWindow  # noqa: E402


class Player:
    duration = 200 * Gst.SECOND
    volume_available = False
    seek_after_sink_reload = None

    def __init__(self):
        self.jumps = []

    def seek(self, fraction, fade=False):
        self.jumps.append(fraction)

    def query_position(self, default=0):
        return 10 * Gst.SECOND


class Window:
    """The slider's part of the window, without its widgets"""

    on_slider_seek = HighTideWindow.on_slider_seek
    update_slider = HighTideWindow.update_slider
    on_player_seeked = HighTideWindow.on_player_seeked
    _show_position = HighTideWindow._show_position
    _on_progress_bar_event = HighTideWindow._on_progress_bar_event
    _seek_to_slider = HighTideWindow._seek_to_slider
    _cancel_slider_seek = HighTideWindow._cancel_slider_seek

    def __init__(self):
        self.player_object = Player()
        self.duration = Player.duration
        self.previous_fraction = 0
        self._seek_timer = 0
        for name in (
            "time_played_label", "duration_label", "lyrics_widget",
            "small_progress_bar", "progress_bar",
        ):
            setattr(self, name, MagicMock())


def wait(milliseconds):
    loop = GLib.MainLoop()
    GLib.timeout_add(milliseconds, loop.quit)
    loop.run()


class SliderSeekTest(unittest.TestCase):
    def setUp(self):
        self.window = Window()
        self.jumps = self.window.player_object.jumps

    def drag(self):
        for step in range(1, 31):
            self.window.on_slider_seek(None, None, step / 50)

    def test_a_drag_is_one_jump_to_where_it_stopped(self):
        self.drag()
        self.assertEqual(self.jumps, [])
        wait(window.SEEK_WAIT + 100)
        self.assertEqual(self.jumps, [0.6])

    def test_letting_go_jumps_at_once_and_only_once(self):
        self.drag()
        controller = MagicMock()
        controller.get_current_event().get_event_type.return_value = (
            Gdk.EventType.BUTTON_RELEASE
        )
        self.window._on_progress_bar_event(controller, None)
        self.assertEqual(self.jumps, [0.6])
        wait(window.SEEK_WAIT + 100)
        self.assertEqual(self.jumps, [0.6])

    def test_the_slider_stays_where_it_is_dragged(self):
        self.drag()
        self.window.update_slider()
        self.assertEqual(self.window.previous_fraction, 0.6)

    def test_a_song_change_drops_the_jump(self):
        self.drag()
        self.window.update_slider(new_song=True)
        wait(window.SEEK_WAIT + 100)
        self.assertEqual(self.jumps, [])

    def test_a_jump_from_elsewhere_drops_the_jump(self):
        self.drag()
        self.window.on_player_seeked(None, 10, 0)
        wait(window.SEEK_WAIT + 100)
        self.assertEqual(self.jumps, [])


if __name__ == "__main__":
    unittest.main()
