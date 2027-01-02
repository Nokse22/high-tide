"""With the fade on, the music fades out before another song replaces it or it jumps
(cutting it off clicks). What was asked for happens once that's heard."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import support  # noqa: F401
from gi.repository import Gst

from high_tide.lib import player_object
from high_tide.lib.player_object import PlayerObject

SECOND = Gst.SECOND


class Player:
    _play_track_url = PlayerObject._play_track_url
    _is_outdated = PlayerObject._is_outdated
    _fade_before_skip = PlayerObject._fade_before_skip
    _cancel_waiting_seek = PlayerObject._cancel_waiting_seek
    _seek_after_fade = PlayerObject._seek_after_fade
    query_position = PlayerObject.query_position
    seek = PlayerObject.seek

    def __init__(self, state=Gst.State.PLAYING):
        self.fade_on_pause = True
        self.playing = True
        self.pipeline = Mock()
        self.pipeline.get_state.return_value = (
            Gst.StateChangeReturn.SUCCESS, state, Gst.State.VOID_PENDING,
        )
        self.playbin = Mock()
        self.playbin.query_position.return_value = (True, 50 * SECOND)
        self.playing_track = SimpleNamespace(id=1)
        self.play_request = 1
        self.discord_rpc_enabled = False
        for name in (
            "renderer", "reloading_track", "released_at", "seek_after_sink_reload",
            "_fade_timer", "_seek_waiting", "_seek_wait_timer",
        ):
            setattr(self, name, None)
        self._fade_to = Mock(return_value=200)
        for name in (
            "_cancel_release", "_reset_fade", "set_track", "play", "emit", "_note_jump",
        ):
            setattr(self, name, Mock())

    def query_duration(self):
        return 200 * SECOND

    def _next_given(self):
        return False


class SkipFadeTest(unittest.TestCase):
    def setUp(self):
        self.waiting = []
        glib = patch.object(player_object, "GLib").start()
        self.addCleanup(patch.stopall)
        glib.timeout_add.side_effect = self._wait
        glib.get_monotonic_time.return_value = 0
        self.glib = glib

    def _wait(self, _ms, function, *args):
        self.waiting.append((function, args))
        return len(self.waiting)

    def heard(self):
        """The fade is through"""
        function, args = self.waiting.pop(0)
        return function(*args)

    def test_the_next_song_waits_for_the_fade(self):
        p, song = Player(), SimpleNamespace(id=2)
        p._play_track_url(song, "file:///2", request=1)
        p.pipeline.set_state.assert_not_called()
        p.set_track.assert_not_called()
        self.assertFalse(self.heard())
        p.pipeline.set_state.assert_called_once_with(Gst.State.NULL)
        p.set_track.assert_called_once_with(song)
        p.play.assert_called_once_with()
        self.assertEqual(self.waiting, [])

    def test_only_the_last_song_skipped_to_plays(self):
        p, songs = Player(), [SimpleNamespace(id=2), SimpleNamespace(id=3)]
        p._play_track_url(songs[0], "file:///2", request=1)
        p.play_request = 2
        p._play_track_url(songs[1], "file:///3", request=2)
        self.heard()
        p.set_track.assert_not_called()
        self.heard()
        p.set_track.assert_called_once_with(songs[1])

    def test_paused_meanwhile_the_next_song_stays_paused(self):
        p = Player()
        p._play_track_url(SimpleNamespace(id=2), "file:///2", request=1)
        p.playing = False
        self.heard()
        p.set_track.assert_called_once()
        p.play.assert_not_called()

    def _fading(self):
        """A player whose fades are real, but for the volume itself"""
        p = Player()
        for name in (
            "_fade_to", "_on_fade_done", "_cancel_fade", "_pause_after_fade",
            "_on_faded_in", "pause", "play",
        ):
            setattr(p, name, getattr(PlayerObject, name).__get__(p))
        p._fade_ahead = lambda: 50 * SECOND + SECOND // 5
        p._fade_control, p._faded, p.sink_type = Mock(), False, None
        p._fade_done, p._fade_skipping, p.update_timer = None, False, None
        for name in ("_set_fade", "_paused", "_start", "_update_slider_callback"):
            setattr(p, name, Mock())
        p._stream_expires_soon = lambda: False
        return p

    def test_paused_during_a_skip_at_the_end_of_its_fade(self):
        p, song = self._fading(), SimpleNamespace(id=2)
        p._play_track_url(song, "file:///2", request=1)
        p.pause(fade=True)
        # No second fade, which the skip would cut off
        p._set_fade.assert_called_once()
        self.assertEqual(len(self.waiting), 2)
        self.heard()
        p.pipeline.set_state.assert_called_once_with(Gst.State.PAUSED)
        self.heard()
        p.set_track.assert_called_once_with(song)
        p._start.assert_not_called()

    def test_paused_during_a_jump_before_it_jumps(self):
        p = self._fading()
        p.seek(0.5, fade=True)
        p.pause(fade=True)
        self.heard()
        p.pipeline.set_state.assert_called_once_with(Gst.State.PAUSED)
        p.playbin.seek_simple.assert_not_called()
        self.heard()
        p.playbin.seek_simple.assert_called_once()

    def test_a_skip_or_jump_waits_for_the_pause(self):
        for skip in (True, False):
            p = self._fading()
            p.pause(fade=True)
            if skip:
                p._play_track_url(SimpleNamespace(id=2), "file:///2", request=1)
            else:
                p.seek(0.5, fade=True)
            p._set_fade.assert_called_once()
            p.pipeline.set_state.assert_not_called()
            self.heard()
            p.pipeline.set_state.assert_called_once_with(Gst.State.PAUSED)
            p.set_track.assert_not_called()
            p.playbin.seek_simple.assert_not_called()
            self.heard()
            (p.set_track if skip else p.playbin.seek_simple).assert_called_once()
            p._start.assert_not_called()

    def test_played_again_during_a_skip_its_fade_goes_on(self):
        p = self._fading()
        p._play_track_url(SimpleNamespace(id=2), "file:///2", request=1)
        p.pause(fade=True)
        p.play(fade=True)
        p._set_fade.assert_called_once()
        p._reset_fade.assert_not_called()
        self.heard()
        p.pipeline.set_state.assert_not_called()

    def test_the_fade_in_after_a_jump_is_kept_while_paused(self):
        p = self._fading()
        p._fading_in = 7
        p.playing = False
        self.assertFalse(p._on_faded_in(7))
        p._reset_fade.assert_not_called()
        p.playing = True
        p._on_faded_in(7)
        p._reset_fade.assert_called_once()

    def test_at_once_when_turned_off_or_nothing_is_heard(self):
        off, paused = Player(), Player(Gst.State.PAUSED)
        off.fade_on_pause = False
        for p in (off, paused):
            p._play_track_url(SimpleNamespace(id=2), "file:///2", request=1)
            p.set_track.assert_called_once()
        self.assertEqual(self.waiting, [])

    def test_a_jump_waits_and_the_slider_already_shows_it(self):
        p = Player()
        self.assertTrue(p.seek(0.5, fade=True))
        p.playbin.seek_simple.assert_not_called()
        self.assertEqual(p.query_position(), 100 * SECOND)
        self.heard()
        self.assertEqual(p.playbin.seek_simple.call_args.args[2], 100 * SECOND)
        # Once, and from where it was: listening time is counted from it
        p.emit.assert_called_once_with("seeked", 50.0, 100.0)
        self.assertEqual(p.query_position(), 50 * SECOND)

    def test_a_second_jump_replaces_the_first(self):
        p = Player()
        p.seek(0.5, fade=True)
        p.seek(0.25, fade=True)
        self.glib.source_remove.assert_called_once_with(1)
        self.assertEqual(p.query_position(), 50 * SECOND)

    def test_another_song_drops_a_waiting_jump(self):
        p = Player()
        p.seek(0.5, fade=True)
        p._play_track_url(SimpleNamespace(id=2), "file:///2", request=1, faded=True)
        self.glib.source_remove.assert_called_once_with(1)
        self.assertIsNone(p._seek_waiting)


if __name__ == "__main__":
    unittest.main()
