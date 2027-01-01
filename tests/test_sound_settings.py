# Sound settings changed while a song plays or is paused. What went wrong: an output that
# can't be opened loaded the song again without end, two changes at once stopped the music,
# a change while a device plays started the song here too, play got stuck after a change
# while paused, and the song's start was heard before it was back at its place.

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import support  # noqa: F401
from gi.repository import GLib, Gst

from high_tide import window
from high_tide.lib import player_object, utils
from high_tide.lib.player_object import AudioSink, PlayerObject
from high_tide.main import HighTideApplication

Gst.init(None)

SECOND = Gst.SECOND


class Pipeline:
    """Remembers the states asked for; starting is True until a song is ready"""

    def __init__(self):
        self.state = Gst.State.PLAYING
        self.starting = False
        self.asked = []

    def set_state(self, state):
        self.asked.append(state)
        self.state = state
        self.starting = state != Gst.State.NULL

    def get_state(self, _timeout):
        result = Gst.StateChangeReturn
        if self.starting:
            return result.ASYNC, Gst.State.READY, self.state
        return result.SUCCESS, self.state, Gst.State.VOID_PENDING


class Player:
    """The parts of the player that change the output, with a stand-in pipeline"""

    change_audio_sink = PlayerObject.change_audio_sink
    _start = PlayerObject._start
    _next_given = PlayerObject._next_given
    apply_replaygain_tags = PlayerObject.apply_replaygain_tags
    seek = PlayerObject.seek
    _on_async_done = PlayerObject._on_async_done
    _on_bus_error = PlayerObject._on_bus_error
    _is_output_failure = PlayerObject._is_output_failure
    _on_output_failed = PlayerObject._on_output_failed
    _check_jack_stall = PlayerObject._check_jack_stall
    _on_track_start = PlayerObject._on_track_start

    def __init__(self):
        self.pipeline = Pipeline()
        self.playbin = Mock()
        self.playing = True
        self.renderer = None
        self.playing_track = SimpleNamespace(id=1)
        self.duration = 200 * SECOND
        self.sink_type = AudioSink.AUTO
        self.sinks = []
        self.jumps = []
        for name in (
            "next_track", "gapless_request", "handed_off_track", "released_at",
            "resume_position", "last_seek_position", "seek_after_sink_reload",
            "_fade_timer", "stream", "_seek_waiting",
            "_fading_in",
        ):
            setattr(self, name, None)
        self._faded = False
        self.jack_stall_check = self.jack_restarted_track = None
        self.jack_restarts = self.jack_restarted_at = 0
        self.resuming_released = self._start_at_place = False
        self.loading_gapless = False
        for name in (
            "_cancel_release", "_reset_fade", "_paused", "play_track",
            "_cancel_waiting_seek",
        ):
            setattr(self, name, Mock())

    def _setup_audio_sink(self, sink):
        self.sinks.append(sink)

    # As the pipeline does: nothing is known while a song starts
    def query_position(self, default=0):
        return 0 if self.pipeline.starting else 50 * SECOND

    def query_duration(self):
        return 0 if self.pipeline.starting else 200 * SECOND

    def ready(self):
        """The song is ready: what GStreamer says then"""
        self.pipeline.starting = False
        self._on_async_done(None, None)

    def _continue_after_reload(self):
        if self.seek_after_sink_reload:
            self._seek_to(int(self.seek_after_sink_reload * self.duration))
            self.seek_after_sink_reload = None

    def _seek_to(self, position):
        self.jumps.append(position)
        return True


class ChangeOutputTest(unittest.TestCase):
    def test_two_changes_at_once_keep_playing_from_the_same_place(self):
        p = Player()
        p.change_audio_sink(AudioSink.PULSE)
        p.change_audio_sink(AudioSink.ALSA)
        self.assertEqual(p.seek_after_sink_reload, 0.25)
        self.assertEqual(p.sinks, [AudioSink.PULSE, AudioSink.ALSA])
        p.ready()
        self.assertEqual(p.jumps, [50 * SECOND])
        self.assertEqual(p.pipeline.state, Gst.State.PLAYING)

    def test_the_songs_start_isnt_heard_before_it_is_back_at_its_place(self):
        p = Player()
        p.change_audio_sink(AudioSink.PULSE)
        self.assertNotIn(Gst.State.PLAYING, p.pipeline.asked)
        p.ready()
        self.assertEqual(p.jumps, [50 * SECOND])
        self.assertEqual(p.pipeline.state, Gst.State.PLAYING)

    def test_a_jump_before_it_is_back_at_its_place_goes_there_instead(self):
        p = Player()
        p.emit = Mock()
        p.change_audio_sink(AudioSink.PULSE)
        self.assertTrue(p.seek(0.5))
        p.ready()
        self.assertEqual(p.jumps, [100 * SECOND])

    def test_paused_before_it_is_back_at_its_place_stays_paused(self):
        p = Player()
        p.change_audio_sink(AudioSink.PULSE)
        p.playing = False
        p.ready()
        self.assertNotIn(Gst.State.PLAYING, p.pipeline.asked)

    def test_a_change_during_a_jump_goes_on_from_where_it_jumped(self):
        p = Player()
        p.pipeline.starting = True
        p.last_seek_position = 100 * SECOND
        p.change_audio_sink(AudioSink.PULSE)
        self.assertEqual(p.seek_after_sink_reload, 0.5)

    def test_nothing_starts_here_while_a_device_plays(self):
        p = Player()
        p.pipeline.state = Gst.State.NULL
        p.renderer = object()
        p.change_audio_sink(AudioSink.PULSE)
        self.assertNotIn(Gst.State.PLAYING, p.pipeline.asked)
        self.assertEqual(p.sinks, [AudioSink.PULSE])
        self.assertIsNone(p.next_track)

    def test_paused_keeps_its_place(self):
        p = Player()
        p.playing = False
        p.pipeline.state = Gst.State.PAUSED
        p.change_audio_sink(AudioSink.PULSE)
        self.assertEqual(p.released_at, (50 * SECOND, 200 * SECOND))
        self.assertNotIn(Gst.State.PLAYING, p.pipeline.asked)

    def test_in_a_songs_last_seconds_that_song_goes_on(self):
        # The pipeline has the next song by then, and says that one's length
        p = Player()
        p.handed_off_track = SimpleNamespace(id=2)
        p.query_position = lambda: 198 * SECOND
        p.query_duration = lambda: 60 * SECOND
        p.change_audio_sink(AudioSink.PULSE)
        p.play_track.assert_called_once_with(p.playing_track)
        self.assertEqual(p.seek_after_sink_reload, 0.99)
        self.assertIsNone(p.handed_off_track)

    def test_changed_while_the_pause_fades_out_it_is_paused(self):
        # Discord went on showing it as playing
        p = Player()
        p.playing = False
        p._fade_timer = 1
        p.change_audio_sink(AudioSink.PULSE)
        p._paused.assert_called_once_with()

    def test_leaving_alsa_changes_only_the_output(self):
        # The card's row went back to the first card, which changed the output again
        app = Mock(alsa_row=Mock())
        for sink, usable in ((AudioSink.PULSE, False), (AudioSink.ALSA, True)):
            row = Mock(get_selected=lambda sink=sink: sink)
            HighTideApplication.deactive_alsa_device_row(app, row)
            app.alsa_row.set_sensitive.assert_called_with(usable)
        app.alsa_row.set_selected.assert_not_called()


class PlayAfterChangeTest(unittest.TestCase):
    def test_the_jump_back_waits_while_the_song_is_starting(self):
        p = Player()
        p.pipeline.starting = True
        p.resuming_released = True
        p.released_at = (50 * SECOND, 200 * SECOND)
        p._on_track_start(None, None)
        self.assertEqual(p.jumps, [])
        self.assertEqual(p.resume_position, 50 * SECOND)

    def test_the_jump_back_is_done_at_once_when_it_can(self):
        p = Player()
        p.resuming_released = True
        p.released_at = (50 * SECOND, 200 * SECOND)
        p._on_track_start(None, None)
        self.assertEqual(p.jumps, [50 * SECOND])
        self.assertIsNone(p.resume_position)


class LoudnessTest(unittest.TestCase):
    """What the output is told a song's loudness is (normalizing)"""

    def told(self, stream):
        p = Player()
        p.stream = stream
        p.apply_replaygain_tags()
        name, tags = p.playbin.get_property().get_by_name().set_property.call_args[0]
        self.assertEqual(p.most_recent_rg_tags, f"tags={tags}")
        return dict(tag.split("=") for tag in tags.split(","))

    def stream(self, track, album):
        return SimpleNamespace(
            track_replay_gain=track, track_peak_amplitude=0.8,
            album_replay_gain=album, album_peak_amplitude=0.9,
        )

    def check(self, stream, gain, peak):
        # The output keeps the track's and the album's apart until they are replaced
        self.assertEqual(
            self.told(stream),
            {
                "replaygain-track-gain": gain, "replaygain-track-peak": peak,
                "replaygain-album-gain": gain, "replaygain-album-peak": peak,
            },
        )

    def test_the_albums_comes_first(self):
        self.check(self.stream(-5.0, -7.0), "-7.0", "0.9")

    def test_the_songs_own_without_the_albums(self):
        self.check(self.stream(-5.0, 1.0), "-5.0", "0.8")

    def test_not_known_replaces_the_song_befores(self):
        self.check(None, "-10.0", "1.0")
        self.check(self.stream(1.0, 1.0), "-10.0", "1.0")


class MovingCoverTest(unittest.TestCase):
    def test_turned_off_right_after_a_song_started_it_doesnt_come(self):
        win = Mock(video_cover_timer=7)
        win.settings.get_boolean.return_value = True
        with patch.object(window.GLib, "source_remove") as removed, \
                patch.object(window.threading, "Thread"):
            window.HighTideWindow.change_video_covers_enabled(win, False)
        removed.assert_called_once_with(7)
        self.assertEqual(win.video_cover_timer, 0)
        self.assertIsNone(win.video_cover_pending)

    def test_turned_off_while_downloading_it_doesnt_come(self):
        win = Mock(video_cover_timer=0)
        downloading = win.image_canc
        win.settings.get_boolean.return_value = True
        with patch.object(window.threading, "Thread"):
            window.HighTideWindow.change_video_covers_enabled(win, False)
        downloading.cancel.assert_called_once_with()
        self.assertIsNot(win.image_canc, downloading)

    def test_window_left_right_after_a_song_started_it_comes_later(self):
        album = SimpleNamespace(id=1)
        win = Mock(video_cover_pending=None)
        win._video_cover_can_move.return_value = False
        win.player_object.song_album = album
        window.HighTideWindow._load_video_cover_if_still_playing(win, album)
        win._load_video_cover.assert_not_called()
        self.assertIs(win.video_cover_pending, album)

    def downloaded(self, can_move):
        """The player after a moving cover's download, and the cover still to come"""
        album = SimpleNamespace(id=1)
        win = Mock(video_cover_pending=None)
        win._video_cover_can_move.return_value = can_move
        player = Mock()
        with patch.object(utils, "get_video_cover_url", return_value="/cover.mp4"), \
                patch.object(utils.GLib, "idle_add", lambda f, *args: f(*args)):
            utils.add_video_cover(
                Mock(), player, album, 320,
                lambda: window.HighTideWindow._can_show_video_cover(win, album),
                player.play,
                None,
            )
        return player, win.video_cover_pending, album

    def test_window_left_while_downloading_it_waits(self):
        player, pending, album = self.downloaded(can_move=False)
        player.set_filename.assert_not_called()
        player.play.assert_not_called()
        self.assertIs(pending, album)

    def test_in_front_it_plays_once_downloaded(self):
        player, pending, _album = self.downloaded(can_move=True)
        player.play.assert_called_once_with()
        self.assertIsNone(pending)


class OutputFailedTest(unittest.TestCase):
    def setUp(self):
        self.p = Player()
        self.output = Gst.Bin.new("output")
        self.sink = Gst.ElementFactory.make("fakesink", "sink")
        self.output.add(self.sink)
        self.p.playbin.get_property = lambda name: (
            self.output if name == "audio-sink" else "file:///song"
        )
        toast = patch.object(utils, "send_toast")
        self.toast = toast.start()
        self.addCleanup(toast.stop)

    def error(self, source, domain, code, text, debug=""):
        err = GLib.Error.new_literal(domain.quark(), text, code)
        self.p._on_bus_error(None, Mock(src=source, parse_error=lambda: (err, debug)))

    def test_an_output_that_cant_be_opened_stops_and_says_so(self):
        self.p.pipeline.state = Gst.State.READY
        self.p.seek_after_sink_reload = 0.25
        self.error(
            self.sink, Gst.ResourceError, Gst.ResourceError.OPEN_WRITE,
            "Could not open audio device for playback.",
        )
        self.assertFalse(self.p.playing)
        self.assertEqual(self.p.pipeline.state, Gst.State.NULL)
        self.assertEqual(self.p.seek_after_sink_reload, 0.25)
        self.p.play_track.assert_not_called()
        self.toast.assert_called_once()

    def test_a_broken_stream_still_loads_the_song_again(self):
        self.error(
            Gst.ElementFactory.make("fakesrc", "src"), Gst.StreamError,
            Gst.StreamError.FAILED, "Internal data stream error.",
            "streaming stopped, reason not-linked (-1)",
        )
        self.p.play_track.assert_called_once_with(self.p.playing_track)
        self.assertTrue(self.p.playing)

    def test_an_error_once_it_plays_isnt_taken_for_one_that_cant_be_opened(self):
        self.error(
            self.sink, Gst.ResourceError, Gst.ResourceError.NOT_FOUND,
            "Resource not found.",
        )
        self.assertTrue(self.p.playing)
        self.toast.assert_not_called()

    def test_jack_gets_a_few_tries_before_it_counts_as_unavailable(self):
        # It sends the same error without a server and when it only needs another try
        self.p.pipeline.state = Gst.State.READY
        self.p.sink_type = AudioSink.JACK
        self.p.change_audio_sink = Mock()
        jack = Gst.ElementFactory.make("fakesink", "jacksink")
        self.output.add(jack)
        checks = []

        def wait():
            # The jump back to its place comes after the error: that isn't playing
            self.p.query_position = lambda: 50 * SECOND
            while checks:
                checks.pop()()

        with patch.object(
            player_object.GLib, "timeout_add", lambda _ms, check: checks.append(check) or 1
        ):
            for tries in range(1, player_object.JACK_TRIES + 1):
                self.p.query_position = lambda: 0
                self.error(
                    jack, Gst.ResourceError, Gst.ResourceError.NOT_FOUND,
                    "Resource not found.",
                )
                wait()
                self.assertEqual(self.p.change_audio_sink.call_count, tries)
                self.assertTrue(self.p.playing)
            self.toast.assert_not_called()
            self.error(
                jack, Gst.ResourceError, Gst.ResourceError.NOT_FOUND,
                "Resource not found.",
            )
            wait()
        self.assertFalse(self.p.playing)
        self.assertEqual(self.p.seek_after_sink_reload, 0.25)
        self.toast.assert_called_once()


if __name__ == "__main__":
    unittest.main()
