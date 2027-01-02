# player_object.py
#
# Copyright 2023 Nokse
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>.
#
# SPDX-License-Identifier: GPL-3.0-or-later

import logging
import random
import shutil
import subprocess
import threading
import time
import base64
import copy
from concurrent.futures import ThreadPoolExecutor
from enum import IntEnum
from gettext import gettext as _
from pathlib import Path
from typing import Any, Callable, List, NamedTuple, Tuple, Union

import gi

gi.require_version("GstController", "1.0")

from gi.repository import Adw, GLib, GObject, Gst, Gio, GstController  # noqa: E402

from tidalapi.album import Album
from tidalapi.artist import Artist
from tidalapi.mix import Mix, MixV2
from tidalapi.playlist import Playlist
from tidalapi.media import Track, ManifestMimeType

from . import jack
from . import cast, discord_rpc, dlna, regions, scramble, utils

logger = logging.getLogger(__name__)

# How many played songs the history keeps
HISTORY_LIMIT = 100
# Songs in a row that may fail to load before the music stops trying the next one
# (without a network, every song of the list would be tried and skipped)
MAX_FAILED_LOADS = 3
# A list started from the songs loaded so far: the rest is asked for this many
# songs at a time, up to this many
REST_PAGE = 100
MAX_REST = 10000

# Seconds of audio a cached track can lack. Audio frames are under 0.1 s and MPD
# segments about 4 s, and track durations are rounded to whole seconds.
MAX_CACHE_GAP = 1.5
# Seconds a song being saved may bring nothing new before it's given up
DOWNLOAD_STALLED = 60

# ALSA output holds the sound card exclusively, so it's let go after pausing this long
ALSA_RELEASE_SECONDS = 5

# How long the music takes to fade out when pausing, and back in when playing
FADE_SECONDS = 0.3
# The same before a skip or a jump, and at the start of what comes after it: only
# long enough that the sound isn't cut off, which clicks
SKIP_FADE_SECONDS = 0.1
START_FADE_SECONDS = 0.03
# GStreamer's volume passes the audio on without looking at the fade while it's at
# exactly 100 %, and only notices a block or two later: a fade out starts just below
ALMOST_FULL = 0.9999

# How often to start the JACK output again in a row before saying it isn't available
JACK_TRIES = 8


class RepeatType(IntEnum):
    NONE = 0
    SONG = 1
    LIST = 2


class AudioSink(IntEnum):
    AUTO = 0
    PULSE = 1
    ALSA = 2
    JACK = 3
    OSS = 4
    # 5 was GStreamer's native PipeWire sink, which crackled and couldn't play
    # gapless. Automatic plays through PipeWire too, via its PulseAudio server


# Seconds between seeks sent to a device while the progress slider is dragged
SEEK_SPACING = 0.25

# Seconds a device can go without answering before it counts as gone (switched
# off): Kodi drops a request now and then, and a Cast request waits 10 s
GONE_AFTER = 20

# Seconds a device can stay stopped after being told to play a track before it
# counts as unable to play it (Kodi once took 15 s to start one)
NEVER_STARTED_AFTER = 20

# A jump right after a track is loaded sometimes makes GStreamer end the track at
# once (playbin3, about 1 in 7 when continuing a track loaded again): the next one
# started instead. A track that ends this soon after a jump, still this far from
# its end, jumps there again instead
FALSE_END_WITHIN = 1.0
FALSE_END_LEFT = 10 * Gst.SECOND


def _same_song(track) -> set:
    """What makes two songs the same recording, whichever release they're from:
    their ISRC, and their title and version by the same main artist"""
    keys = set()
    isrc = getattr(track, "isrc", None)
    if isrc:
        keys.add(("isrc", isrc.upper()))
    name = (getattr(track, "name", None) or "").casefold().strip()
    artist = getattr(getattr(track, "artist", None), "id", None)
    if name and artist is not None:
        version = (getattr(track, "version", None) or "").casefold().strip()
        keys.add(("name", name, version, artist))
    return keys


def _wait_while_growing(process: Any, path: Path) -> bytes:
    """Wait for the ffmpeg that saves a song to path, and give its messages. It has
    no time limit of its own: with a server that went silent it waited for good,
    and every download after it too, so it's stopped once nothing more comes."""
    size, grew_at = -1, time.monotonic()
    while True:
        try:
            return process.communicate(timeout=1)[1]
        except subprocess.TimeoutExpired:
            pass
        now = path.stat().st_size if path.exists() else -1
        if now != size:
            size, grew_at = now, time.monotonic()
        elif time.monotonic() - grew_at > DOWNLOAD_STALLED:
            logger.warning(f"Nothing more came for {path.name}: giving it up")
            process.kill()
            return process.communicate()[1]


class SavedSong(NamedTuple):
    """A song to put back in the queue after a restart, that the list played
    doesn't bring back: one added by hand, or that Back went to"""

    track: Track
    # What it was played or added from
    source: Any
    # How many of the list's own songs come before it in the queue, None if it isn't
    # still to come: it's playing, or was played before the playing song
    place: int | None
    # Its place in what repeat all repeats: how many of the list's own songs come
    # before it there, and which of these songs it is. None if it isn't repeated,
    # False if that wasn't saved (1.19 and before)
    loop: Tuple[int, int] | None | bool = False


class PlayerObject(GObject.GObject):
    """Handles player logic, queue, and shuffle functionality."""

    current_song_index = GObject.Property(type=int, default=-1)
    can_go_next = GObject.Property(type=bool, default=True)
    can_go_prev = GObject.Property(type=bool, default=True)
    # When the list ends, keep playing the last song's radio (the autoplay setting)
    autoplay = GObject.Property(type=bool, default=False)
    # A click on a song in a list plays that song alone, not the ones after it too
    # (the play-only-clicked setting)
    only_clicked = GObject.Property(type=bool, default=False)

    __gsignals__ = {
        "songs-list-changed": (GObject.SignalFlags.RUN_FIRST, None, (int,)),
        "update-slider": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "song-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        # old and new position in seconds
        "seeked": (GObject.SignalFlags.RUN_FIRST, None, (float, float)),
        "song-added-to-queue": (GObject.SignalFlags.RUN_FIRST, None, ()),
        # Songs were added to the next songs (autoplay)
        "next-songs-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        # The history was restored after a restart
        "history-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "duration-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "volume-changed": (GObject.SignalFlags.RUN_FIRST, None, (float,)),
        "buffering": (GObject.SignalFlags.RUN_FIRST, None, (int,)),
        # Playing moved to another device or back here, see set_renderer
        "renderer-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        # The playing song's stream info (quality, loudness) came after it started
        "stream-info-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        # What the device gets the playing song in is known (remote_sent)
        "remote-format-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(
        self,
        preferred_sink: AudioSink = AudioSink.AUTO,
        alsa_device: str = "default",
        normalize: bool = False,
        quadratic_volume: bool = False,
        output_rate: int = 0,
        jack_connect: str = "",
        fade_on_pause: bool = False,
    ) -> None:
        GObject.GObject.__init__(self)
        # Sample rate everything is converted to before the output, 0 for each
        # song's own: cards and DACs that pop when the rate changes stay at one
        self.output_rate = output_rate

        # The DLNA device playing instead of this computer, see set_renderer
        self.renderer: dlna.Renderer | cast.CastDevice | None = None
        # What the device got the playing song in: the track, the AudioFormat and
        # dlna.file_details() of the file sent
        self.remote_sent: dict | None = None
        # TIDAL's stream info of songs got ready for a device, by track id, so the
        # quality label shows the song on the device
        self._remote_streams: dict = {}

        Gst.init(None)

        version_str = Gst.version_string()
        logger.info(f"GStreamer version: {version_str}")

        self.pipeline = Gst.Pipeline.new("dash-player")

        self.playbin = Gst.ElementFactory.make("playbin3", "playbin")
        if self.playbin:
            self.playbin.connect("about-to-finish", self.play_next_gapless)
            self.gapless_enabled = True
        else:
            logger.error("Could not create playbin3 element, trying playbin...")
            self.playbin = Gst.ElementFactory.make("playbin", "playbin")
            self.gapless_enabled = False

        self.use_about_to_finish = True

        self.pipeline.add(self.playbin)
        # Scrambled songs of the music cache play through an appsrc
        self.playbin.connect("source-setup", self._on_source_setup)

        self.normalize = normalize
        self.quadratic_volume = quadratic_volume
        self.most_recent_rg_tags = ""

        self.discord_rpc_enabled = True

        self.alsa_device: str = alsa_device
        # Where the JACK output connects to: a JACK client's name, or
        # jack.SOUND_CARD / jack.NOTHING
        self.jack_connect: str = jack_connect
        # Position and duration (ns) of the paused track while the sound card is let go
        self.released_at: tuple[int, int] | None = None
        self.release_timer: int | None = None
        self.resuming_released = False
        # Where to continue the track once it is ready, when it couldn't be done
        # as it started
        self.resume_position: int | None = None
        # Fade out when pausing and in when playing, see _fade_to
        self.fade_on_pause = fade_on_pause
        self._fade: Any = None
        self._fade_control: Any = None
        self._fade_timer: int | None = None
        # What to do once the running fade is heard
        self._fade_done: Any = None
        # When that is (GLib's monotonic time, microseconds)
        self._fade_ends = 0
        # The running fade makes way for another song or a jump, which follows it
        self._fade_skipping = False
        # True while the fade volume isn't at 100 %
        self._faded = False
        # End (segment time) of the last audio that went through the fade volume
        self._fade_processed: int | None = None
        # The next audio to come starts with a short fade in, see _on_fade_input
        self._fade_in_next = False
        # Where that fade in started (stream time), until it's through
        self._fading_in: int | None = None
        # Where a jump goes once the music before it has faded out (nanoseconds)
        self._seek_waiting: int | None = None
        self._seek_wait_timer: int | None = None
        # Configure audio sink
        self._setup_audio_sink(preferred_sink)

        # Set up message bus
        self._bus = self.pipeline.get_bus()
        self._bus.add_signal_watch()
        self._bus.connect("message::eos", self._on_bus_eos)
        self._bus.connect("message::error", self._on_bus_error)
        self._bus.connect("message::buffering", self._on_buffering_message)
        self._bus.connect("message::stream-start", self._on_track_start)
        self._bus.connect("message::async-done", self._on_async_done)

        # Initialize state utils
        self._shuffle = False
        self._playing = False
        self._repeat_type = RepeatType.NONE

        self.id_list: List[str] = []

        self.current_mix_album_playlist: Union[Mix, Album, Playlist] | None = None
        self.play_source = None
        # Autoplay: the radio being loaded for (a track id), and the songs it added
        # with the radio they come from
        self._autoplay_loading_for = None
        self._autoplay_sources: dict = {}
        # The song the list playing was started with, see skip_regions
        self._started_with: Track | None = None
        # That song was played without the rest of its list, see play_alone
        self._started_alone = False
        # Turned on during the list's last song, also while it's paused: carry on
        # from it too
        self.connect("notify::autoplay", lambda *_: self._autoplay_if_ending())
        # The queue: the songs still to play, in their order. Songs the user
        # added go in it too (see add_tracks_to_queue)
        self._tracks_to_play: List[Track] = []
        # The list in use: _tracks_to_play itself, or the shuffled one with
        # shuffle on. The same list from the start, so songs added before a
        # list was played are in it
        self.tracks_to_play: List[Track] = self._tracks_to_play
        self._shuffled_tracks_to_play: List[Track] = []
        # The list in the order it was started in, to continue from when shuffle is
        # turned off
        self._play_order: List[Track] = []
        # Every song played before the current one, oldest first, whatever it was
        # played from: switching albums doesn't clear it. Back goes through it.
        self.played_songs: List[Track] = []
        self.playing_track: Track | None = None
        # The song asked for that hasn't loaded yet: playing_track only changes
        # to it once it has
        self._asked_track: Track | None = None
        # The songs that couldn't be loaded since a song last started
        self._failed_tracks: List[Track] = []
        # All of them, also the ones known to be unavailable: not tried twice in a row
        self._tried_tracks: List[Track] = []
        # The playing song reached its end, and no other has started since
        self._song_ended = False
        self.song_album: Album | None = None
        self.duration = self.query_duration()
        self.manifest: Any | None = None
        self.stream: Any | None = None
        self.update_timer: Any | None = None
        self.seek_after_sink_reload: int | None = None
        # Pending check whether the JACK output stopped after one of its errors
        self.jack_stall_check: int | None = None
        # Getting ready silently, to start once the song is at its place (_start)
        self._start_at_place: bool = False
        # How often the output was started again in a row, for which song and when last
        self.jack_restarts: int = 0
        self.jack_restarted_track: Track | None = None
        self.jack_restarted_at: float = 0
        self.last_stream_reload: int = 0
        # the track being loaded again by _reload_track
        self.reloading_track: Track | None = None
        # when the uri of the playing track was loaded, its stream urls expire after
        # about an hour (wall-clock time, to count time spent suspended)
        self.stream_loaded_at: float = 0
        # to notice when the stream of the playing track gets stuck
        self.last_position: int | None = None
        self.position_stuck_since: float = 0.0
        # where the last seek went, as the position can't be queried until it's done
        self.last_seek_position: int | None = None
        # (time.monotonic(), position, track length) of the last jump, to tell a
        # false end after it
        self._jumped: tuple[float, int, int] | None = None

        # next track variables for gapless
        self.next_track: Any | None = None
        # (track id, stream, manifest, fetch time) of the next track, fetched
        # before the current one ends so its uri can be set in about-to-finish
        self.prefetched: tuple | None = None
        self.prefetch_id: int | None = None
        # The quality setting it was fetched with
        self.prefetch_quality: str | None = None
        # track whose uri was set in about-to-finish from the prefetched stream
        self.handed_off_track: Track | None = None
        # a gapless track is being loaded / the current one ended before it was
        self.loading_gapless = False
        self.reached_eos = False
        # the last track requested for gapless playback, dropped if another track
        # is played directly while it loads
        self.gapless_request: Track | None = None
        # counts the tracks played directly; a track that finishes loading after
        # another one was played is dropped, so only the last one asked for plays
        self.play_request = 0
        # counts the lists started (play_this); a list whose songs arrive from
        # TIDAL after another one was started is dropped (fetch_and_play)
        self.list_request = 0
        # the list_request whose remaining songs are still being loaded
        self._rest_request: int | None = None

        # for not caching on metered networks
        self.monitor = Gio.NetworkMonitor.get_default()
        # Music cache downloads in progress, by cache file: one per track at a time
        self._cache_downloads: dict = {}
        self._cache_lock = threading.Lock()
        # Music cache downloads started by playing a song (not Downloads): its id by
        # file, and the files of those stopped because the song was skipped past
        self._play_caching: dict = {}
        self._cache_stopped: set = set()
        self._closing = False

        self._media_server: dlna.MediaServer | None = None
        # When the playing track was last sent to the device, and its address
        # there, see _remote_reached
        self._remote_loaded_at: float | None = None
        self._remote_url: str | None = None
        # Commands to the device, sent in order and off the main thread
        self._remote_commands = ThreadPoolExecutor(max_workers=1)
        # Changes with every track sent to the device, so late results are ignored
        self._remote_token = 0
        # Position, duration (seconds) and volume (0 to 1) on the device
        self.remote_position = 0.0
        self.remote_duration = 0.0
        self.remote_volume = 1.0
        # When the volume was last sent to the device: it can take a moment to apply,
        # and readings from before that would move the slider back
        self._remote_volume_set_at = 0.0
        # Volumes waiting to be sent (behind other commands, like loading a track)
        self._remote_volume_pending = 0
        self._remote_volume_lock = threading.Lock()
        # The newest volume not sent yet (renderer, 0-100), and whether a send runs
        self._remote_volume_target = None
        self._remote_volume_sending = False
        # Where play starts the song on the device, while it isn't playing there:
        # after switching to it while paused, or for a song that waits for play
        self._remote_resume_at = 0.0
        # A song changed to while paused is given to the device when play is
        # pressed: this sends it (see _remote_load)
        self._remote_held = None
        # The _remote_token of the track the device was last given
        self._remote_given = 0
        # (position, until when) while the device is getting there: after play, or
        # after a seek; the slider shows it meanwhile
        self._remote_resuming = None
        # The newest seek not sent yet (renderer, seconds), and whether a send runs
        self._remote_seek_target = None
        self._remote_seeking = False
        self._remote_seek_sent_at = 0.0
        self._remote_sent_from = 0.0
        self._remote_wanted = None
        self._remote_prepare_locks: dict[str, threading.Lock] = {}

    # False while playing on a device whose volume can't be read or set
    volume_available = GObject.Property(type=bool, default=True)

    @GObject.Property(type=bool, default=False)
    def playing(self) -> bool:
        return self._playing

    @playing.setter
    def playing(self, _playing: bool) -> None:
        self._playing = _playing
        self.notify("playing")

    @GObject.Property(type=bool, default=False)
    def shuffle(self) -> bool:
        return self._shuffle

    @shuffle.setter
    def shuffle(self, _shuffle: bool) -> None:
        if self._shuffle == _shuffle:
            return

        self._shuffle = _shuffle
        self.notify("shuffle")
        if not _shuffle:
            self._continue_in_order()
        self._update_shuffle_queue()
        # The songs to play next are the other list's now
        self._update_can_go_next()
        self.emit("song-added-to-queue")
        # The queue panel shows the next songs in their new order
        self.emit("next-songs-changed")
        # self.emit("song-changed")

    @GObject.Property(type=int, default=0)
    def repeat_type(self) -> RepeatType:
        return self._repeat_type

    @repeat_type.setter
    def repeat_type(self, _repeat_type: RepeatType) -> None:
        self._repeat_type = _repeat_type
        self.notify("repeat-type")
        self._update_can_go_next()

    def _setup_audio_sink(self, sink_type: AudioSink) -> None:
        """Configure the audio sink using parse_launch for simplicity."""
        sink_map = {
            AudioSink.AUTO: "autoaudiosink",
            AudioSink.PULSE: "pulsesink",
            AudioSink.ALSA: f"alsasink device={self.alsa_device}",
            AudioSink.JACK: "jackaudiosink name=jacksink",
            AudioSink.OSS: "osssink",
        }

        sink_name = sink_map.get(sink_type, "autoaudiosink")
        self.sink_type = sink_type

        # add normalization to pipeline if set by settings
        normalization = ""
        if self.normalize:
            # the pre-amp value is set to match tidal webs volume
            normalization = (
                f"taginject name=rgtags {self.most_recent_rg_tags} ! "
                f"rgvolume name=rgvol pre-amp=4.0 fallback-gain=-10 headroom=6.0 ! "
                f"rglimiter ! audioconvert !"
            )

        rate = f"audio/x-raw,rate={self.output_rate} ! " if self.output_rate else ""
        # The fade volume lets the audio through untouched at 100 %. The audioconvert
        # after it gives the sound card back the format it had (no dithering, so
        # 24-bit songs stay bit-perfect)
        fade = "volume name=fade ! audioconvert dithering=none noise-shaping=none ! "
        pipeline_str = (
            f"queue ! audioconvert ! {normalization} {fade}"
            f"audioresample ! {rate}{sink_name}"
        )

        try:
            audio_bin = Gst.parse_bin_from_description(pipeline_str, True)
            if not audio_bin:
                raise RuntimeError("Failed to create audio bin")

            if sink_type == AudioSink.JACK:
                self._set_jack_connect(audio_bin.get_by_name("jacksink"))
            self.playbin.set_property("audio-sink", audio_bin)
            self._set_up_fade(audio_bin.get_by_name("fade"))
        except GLib.Error:
            logger.exception("Error creating pipeline")
            self.playbin.set_property(
                "audio-sink", Gst.ElementFactory.make("autoaudiosink", None)
            )
            self._set_up_fade(None)

    def converted_to(self) -> int | None:
        """The rate the sound output runs at, when it isn't the playing song's own (the
        song is converted to it then). None when it's the same or can't be told.

        Waits for the sound server's answer: not for the main thread.
        """
        # As the quality label says it: playbin can convert it before our own output
        song = getattr(self.stream, "sample_rate", None)
        if not song or self.renderer or not self.playing:
            return None
        output = self._output_runs_at()
        return output if output and output != song else None

    def _output_runs_at(self) -> int | None:
        if sink := self._find_output("pulsesink"):
            # Shared with other apps: one that was there first can keep it at its rate
            return utils.get_sink_rate(sink.get_property("current-device"))
        # With these it runs at what it's given (ALSA's default can be shared too)
        if self.sink_type == AudioSink.JACK:
            sink = self._find_output("jackaudiosink")
        elif self.sink_type == AudioSink.ALSA and self.alsa_device != "default":
            sink = self._find_output("alsasink")
        return self._pad_rate(sink) if sink else None

    def _find_output(self, kind: str) -> Any:
        """The output of this kind in use, also when Automatic has picked it"""
        audio_bin = self.playbin.get_property("audio-sink")
        found, sink = audio_bin.iterate_all_by_element_factory_name(kind).next()
        return sink if found == Gst.IteratorResult.OK else None

    @staticmethod
    def _pad_rate(element: Any) -> int | None:
        """The sample rate of the audio going into this element"""
        caps = element.get_static_pad("sink").get_current_caps()
        if caps is None:
            return None
        found, rate = caps.get_structure(0).get_int("rate")
        return rate if found else None

    def _set_up_fade(self, fade: Any) -> None:
        """Use this volume element of the output for fading."""
        self._cancel_fade()
        self._faded = False
        self._fade_processed = None
        self._fade = fade
        self._fade_control = None
        if fade is None:
            return
        control = GstController.InterpolationControlSource()
        control.props.mode = GstController.InterpolationMode.LINEAR
        fade.add_control_binding(
            GstController.DirectControlBinding.new_absolute(fade, "volume", control)
        )
        fade.set_control_bindings_disabled(True)
        self._fade_control = control
        fade.get_static_pad("src").add_probe(
            Gst.PadProbeType.BUFFER, self._on_fade_buffer
        )
        fade.get_static_pad("sink").add_probe(
            Gst.PadProbeType.BUFFER | Gst.PadProbeType.EVENT_FLUSH, self._on_fade_input
        )

    def _on_fade_buffer(self, pad: Any, info: Any) -> Any:
        buffer = info.get_buffer()
        if buffer and buffer.pts != Gst.CLOCK_TIME_NONE:
            duration = buffer.duration if buffer.duration != Gst.CLOCK_TIME_NONE else 0
            self._fade_processed = buffer.pts + duration
        return Gst.PadProbeReturn.OK

    def _on_fade_input(self, pad: Any, info: Any) -> Any:
        """Fade in the first audio after a jump or a skip (from a streaming thread)"""
        if info.type & Gst.PadProbeType.EVENT_FLUSH:
            if info.get_event().type == Gst.EventType.FLUSH_STOP:
                # Not while fading out to pause: that goes on
                self._fade_in_next = self.fade_on_pause and not (
                    self._fade_timer is not None and not self.playing
                )
            return Gst.PadProbeReturn.OK
        buffer = info.get_buffer()
        if not self._fade_in_next or not buffer or buffer.pts == Gst.CLOCK_TIME_NONE:
            return Gst.PadProbeReturn.OK
        self._fade_in_next = False
        event = pad.get_sticky_event(Gst.EventType.SEGMENT, 0)
        if event is None:
            return Gst.PadProbeReturn.OK
        start = event.parse_segment().to_stream_time(Gst.Format.TIME, buffer.pts)
        if start != Gst.CLOCK_TIME_NONE:
            self._set_fade(start, 0.0, int(START_FADE_SECONDS * Gst.SECOND), 1.0)
            self._fading_in = start
            # (well after it: the first blocks can be very short)
            GLib.timeout_add(500, self._on_faded_in, start)
        return Gst.PadProbeReturn.OK

    def _on_faded_in(self, start: int) -> bool:
        # (paused before it was heard: play() goes on from it)
        if self._fading_in == start and self.playing:
            self._reset_fade()
        return False

    def _set_fade(self, start: int, current: float, length: int, target: float) -> None:
        """Go from the current level to target, from start on (stream time)"""
        self._fading_in = None
        current = min(current, ALMOST_FULL)
        control = self._fade_control
        control.unset_all()
        control.set(start, current)
        control.set(start + length, target)
        # Audio from before start (after a seek back) is kept at the starting level
        self._fade.set_property("volume", current)
        self._fade.set_control_bindings_disabled(False)
        self._faded = True

    def _fade_ahead(self) -> int | None:
        """Where (stream time) the audio not yet through the fade volume starts.

        The sound card's buffer holds what went through before it, so a fade
        starting there is heard that much later.
        """
        if self._fade is None or self._fade_processed is None:
            return None
        event = self._fade.get_static_pad("src").get_sticky_event(
            Gst.EventType.SEGMENT, 0
        )
        if event is None:
            return None
        position = event.parse_segment().to_stream_time(
            Gst.Format.TIME, self._fade_processed
        )
        return None if position == Gst.CLOCK_TIME_NONE else position

    def _fade_to(self, target: float, done=None, seconds: float = FADE_SECONDS) -> int:
        """Fade the music to target (0 or 1) and call done once it's heard.

        Returns how long that takes (milliseconds). 0 when it can't fade (nothing
        playing yet): the caller goes on at once.
        """
        start = self._fade_ahead()
        if start is None or self._fade_control is None:
            return 0
        success, heard = self.playbin.query_position(Gst.Format.TIME)
        if not success:
            return 0
        if self._faded:
            # Turned around in the middle of a fade: from where it is now
            current = self._fade.get_value("volume", start)
            if current is None:
                current = self._fade.get_property("volume")
        else:
            # Fading in starts from silence
            current = 1.0 if target < 1.0 else 0.0
        self._cancel_fade()
        length = int(seconds * abs(target - current) * Gst.SECOND)
        self._set_fade(start, current, length, target)
        wait = min(2000, (max(0, start - heard) + length) // Gst.MSECOND + 20)
        self._fade_done = done
        self._fade_ends = GLib.get_monotonic_time() + wait * 1000
        self._fade_timer = GLib.timeout_add(wait, self._on_fade_done, target)
        return wait

    def _fade_before_skip(self) -> int:
        """Fade the music out before it's replaced or jumps, if turned on. Returns how
        long to wait for it (milliseconds), 0 when there's nothing to hear."""
        if self._fade_timer is not None and not self.playing:
            # Fading out to pause already: right after that
            self._fade_skipping = True
            return max(0, self._fade_ends - GLib.get_monotonic_time()) // 1000 + 1
        if (
            not self.fade_on_pause
            or not self.playing
            or self.pipeline.get_state(0)[1] != Gst.State.PLAYING
        ):
            return 0
        wait = self._fade_to(0.0, seconds=SKIP_FADE_SECONDS)
        self._fade_skipping = bool(wait)
        return wait

    def _on_fade_done(self, target: float) -> bool:
        self._fade_timer = None
        self._fade_skipping = False
        done, self._fade_done = self._fade_done, None
        if target >= 1.0:
            self._reset_fade()
        if done:
            done()
        return False

    def _cancel_waiting_seek(self) -> None:
        self._seek_waiting = None
        if self._seek_wait_timer:
            GLib.source_remove(self._seek_wait_timer)
            self._seek_wait_timer = None

    def _cancel_fade(self) -> None:
        if self._fade_timer:
            GLib.source_remove(self._fade_timer)
            self._fade_timer = None
        self._fade_done = None
        self._fade_skipping = False

    def _reset_fade(self) -> None:
        """Back to 100 %, letting the audio through untouched."""
        self._cancel_fade()
        self._fading_in = None
        if self._fade is None or not self._faded:
            return
        self._fade.set_control_bindings_disabled(True)
        self._fade_control.unset_all()
        self._fade.set_property("volume", 1.0)
        self._faded = False

    def _set_jack_connect(self, sink) -> None:
        """Connect the JACK output where the user chose, so it doesn't start on
        the sound card and get moved there by a patchbay a moment later."""
        if sink is None:
            return
        if jack.IN_FLATPAK or self.jack_connect == jack.NOTHING:
            Gst.util_set_object_arg(sink, "connect", "none")
        elif self.jack_connect != jack.SOUND_CARD:
            sink.set_property("port-pattern", jack.port_pattern(self.jack_connect))

    def change_audio_sink(self, sink_type: AudioSink) -> None:
        """Change the audio sink while maintaining playback state.

        Args:
            sink_type (int): The audio sink `AudioSink` enum
        """
        self._cancel_release()
        if self.renderer:
            # A device plays: only for when the music comes back to this computer.
            # Starting the song here too played it in both places
            self.pipeline.set_state(Gst.State.NULL)
            self._setup_audio_sink(sink_type)
            return
        self.use_about_to_finish = False
        was_playing: bool = self.playing
        position: int = self.query_position()
        duration: int = self.query_duration()
        lined_up = self.next_track is not None or self.handed_off_track is not None
        next_given = self._next_given()
        pausing = self._fade_timer is not None and not self.playing
        if self.resume_position:
            # On its way back to the place it was paused at
            position = self.resume_position
        elif (
            self.last_seek_position
            and self.pipeline.get_state(0)[0] == Gst.StateChangeReturn.ASYNC
        ):
            # On its way to where it jumped
            position = self.last_seek_position

        self._cancel_waiting_seek()
        self.pipeline.set_state(Gst.State.NULL)
        # The pipeline forgets a song lined up to follow this one
        self.next_track = None
        self.gapless_request = None
        self.handed_off_track = None
        self._setup_audio_sink(sink_type)

        if pausing:
            # Changed while the music faded out: it's paused now
            self._paused()
        if next_given and self.playing_track and self.duration:
            # The pipeline already had the next song, and would start that one, or
            # go on at the next song's length. As for a jump then (seek): load this
            # one again and continue from its place
            self.seek_after_sink_reload = position / self.duration
            self.play_track(self.playing_track)
        elif was_playing:
            # Play the same track again after reload
            self.next_track = self.playing_track
            self.released_at = None
            self.resuming_released = False
            self.resume_position = None
            # Changed again before the last change was through: the song isn't at
            # the place it continues from yet, so that place stays
            length = duration or self.duration
            if not self.seek_after_sink_reload and length:
                self.seek_after_sink_reload = position / length
            if self.playing_track:
                self._start()
        elif self.seek_after_sink_reload:
            # Paused before it was back at its place: play continues from there
            pass
        elif duration != 0 and not lined_up and not self.released_at:
            # Paused: the pipeline would start the song from its beginning on
            # play. Keep the place, as when the sound card is let go while paused:
            # play continues from it, and the slider still shows and moves it.
            # Not in a song's last seconds (the next one lined up): continuing
            # that close to the end started the song over or cut its end
            self.released_at = (position, duration)
            self.resume_position = None
        self.use_about_to_finish = True

    def _on_bus_eos(self, *args) -> None:
        """Handle end of stream."""
        self._song_ended = True
        if self._loading_another():
            # A song was asked for and plays once it has loaded: going on to the
            # next one here played that instead, or the one after the song asked for
            return
        position = self._false_end()
        if position is not None:
            logger.warning(
                f"Track ended right after a jump to {position / Gst.SECOND:.1f}s, "
                "jumping there again"
            )
            self._song_ended = False
            self._seek_to(position)
            # Only once: a track that really ends there isn't jumped back again
            self._jumped = None
            return
        if not self.gapless_enabled:
            GLib.idle_add(self.play_next)
        elif self.loading_gapless:
            # The next uri wasn't set in time, _play_track_url will play it
            logger.warning("Track ended before the next one was loaded")
            self.reached_eos = True
        elif self.next_track or self._has_next_track():
            logger.warning("Track ended without switching to the next one")
            self.play_next()
        else:
            self.pause()

    def _on_bus_error(self, bus: Any, message: Any) -> None:
        """Handle pipeline errors."""
        err, debug = message.parse_error()
        logger.error(f"Error: {err.message}")
        logger.error(f"Debug info: {debug}")

        if self._is_output_failure(message.src, err):
            self._on_output_failed()

        # Use string compare instead of error codes (Seems be just generic error)
        elif "Internal data stream error" in err.message and "not-linked" in debug:
            logger.error(
                "Stream error: Element not linked. Attempting to restart pipeline..."
            )
            self.play_track(self.playing_track)

        elif (
            "Error outputting to audio device" in err.message
            and "disconnected" in err.message
        ):
            utils.send_toast(_("ALSA Audio Device is not available"), 5)
            self.pause()
            self.pipeline.set_state(Gst.State.NULL)

        # The stream URLs expire after a while (e.g. after a long pause or suspend),
        # so reload the track to get new ones and continue from the same position
        elif "Couldn't download fragments" in err.message:
            now = GLib.get_monotonic_time()
            if now - self.last_stream_reload < 30_000_000:
                return
            self.last_stream_reload = now

            logger.error(
                "Stream error: Couldn't download fragments. Reloading track..."
            )
            self._reload_track()

        elif self.sink_type == AudioSink.JACK and message.src.get_name() == "jacksink":
            self._check_jack_stall()

    def _is_output_failure(self, source: Any, err: GLib.Error) -> bool:
        """Whether the error says the sound output couldn't be opened (OSS on a
        computer without it, a sound card in use or gone)"""
        if err.matches(Gst.ResourceError.quark(), Gst.ResourceError.NOT_FOUND) and (
            source.get_name() == "jacksink"
        ):
            # JACK also says this when it only needs another try (_check_jack_stall)
            return False
        output = self.playbin.get_property("audio-sink")
        return (
            err.domain == GLib.quark_to_string(Gst.ResourceError.quark())
            and output is not None
            and source.has_as_ancestor(output)
            # Once it plays, the output was opened: that's another kind of error
            and self.pipeline.get_state(0)[1] < Gst.State.PAUSED
        )

    def _on_output_failed(self) -> None:
        """Stop on the song and say so. The errors that follow this one look like
        a broken stream, which loads the song again: it did that without end."""
        # The pipeline may already have the next song to follow this one
        uri = self.playbin.get_property("current-uri")
        if not self.released_at and not self.seek_after_sink_reload and self.duration:
            # It had jumped to its place already: play continues from there
            position = self.resume_position or self.query_position()
            self.seek_after_sink_reload = max(position, 0) / self.duration or None
        self.resume_position = None
        self.playing = False
        self._reset_fade()
        # Also drops the errors that follow
        self.pipeline.set_state(Gst.State.NULL)
        if uri:
            self.playbin.set_property("uri", uri)
        self.next_track = None
        self.gapless_request = None
        self.handed_off_track = None
        # released_at stays: play continues from there
        self.resuming_released = False
        self._paused()
        self._cancel_release()
        utils.send_toast(
            _("This sound output isn't available, pick another one in Preferences"), 5
        )

    def _check_jack_stall(self) -> None:
        """GStreamer's JACK output stops while JACK runs at another sample rate
        than the one it started at (PipeWire switches it for other apps), and
        only reports a server shutdown. If the song stopped moving, start the
        output again, at the new rate, from the same place. That can take a few
        tries; without a JACK server none works, so it stops after JACK_TRIES."""
        if self.jack_stall_check:
            return
        position = 0

        def note_position():
            # Not right away: a song that was just started again still jumps back to
            # its place, which looked like it was playing
            nonlocal position
            position = self.query_position()
            self.jack_stall_check = GLib.timeout_add(750, check)
            return False

        def check():
            self.jack_stall_check = None
            if (
                self.playing
                and self.sink_type == AudioSink.JACK
                and self.query_position() - position < 200_000_000
            ):
                now = time.monotonic()
                if (
                    now - self.jack_restarted_at > 10
                    or self.jack_restarted_track is not self.playing_track
                ):
                    self.jack_restarts = 0
                self.jack_restarted_track = self.playing_track
                if self.jack_restarts >= JACK_TRIES:
                    self.jack_restarts = 0
                    self._on_output_failed()
                    return False
                self.jack_restarts += 1
                self.jack_restarted_at = now
                logger.warning("The JACK output stopped, starting it again")
                self.change_audio_sink(AudioSink.JACK)
            return False

        self.jack_stall_check = GLib.timeout_add(750, note_position)

    def _reload_track(self) -> None:
        """Load the playing track again and continue from the same position"""
        self.reloading_track = self.playing_track
        self.play_track(self.playing_track)

    def _stream_expires_soon(self) -> bool:
        """Whether the stream urls of the playing track expire before it's downloaded"""
        if not self.playing_track or not self.stream_loaded_at or self.next_track:
            return False
        uri = self.playbin.get_property("current-uri") or ""
        if uri.startswith("appsrc://") or (
            uri.startswith("file://") and not uri.endswith(".mpd")
        ):
            # Playing from the music cache
            return False
        # They last about an hour, but very long tracks would never finish in time,
        # so only bother after at least a short pause
        age = time.time() - self.stream_loaded_at
        remaining = max(self.query_duration() - self.query_position(), 0) / Gst.SECOND
        return age > 10 * 60 and age + remaining > 50 * 60

    def _on_buffering_message(self, bus: Any, message: Any) -> None:
        buffer_per: int = message.parse_buffering()
        mode, avg_in, avg_out, buff_left = message.parse_buffering_stats()

        self.emit("buffering", buffer_per)

    def set_track(self, track: Track | None = None):
        """Sets the currently Playing track

        Args:
            track: If set, the playing track is set to it.
            Otherwise self.next_track is used
        """
        if not track and not self.next_track:
            # This method has already been called in _play_track_url
            return
        if track:
            self.playing_track = track
        else:
            self.playing_track = self.next_track
            self.next_track = None
        if self.playing_track is self._asked_track:
            self._asked_track = None
        self._song_ended = False
        for failed in self._failed_tracks:
            utils.send_toast(_("Couldn't play {}, skipped it").format(failed.name), 3)
        self._failed_tracks = []
        self._tried_tracks = []
        self.song_album = self.playing_track.album
        self.can_go_prev = self._can_go_back()
        self.duration = self.query_duration()
        # Should only trigger when track is enqued on start without playback
        if not self.duration:
            # self.duration is microseconds, but self.playing_track.duration is seconds
            self.duration = self.playing_track.duration * 1_000_000_000
        self.notify("can-go-prev")
        self._update_can_go_next()
        autoplay_source = self._autoplay_sources.get(self.playing_track.id)
        if autoplay_source is not None and not self.is_added(self.playing_track):
            # Played from the radio autoplay added: say so (Playing from, reports)
            self.play_source = autoplay_source
            self.current_mix_album_playlist = autoplay_source
        self.emit("song-changed")
        self._autoplay_if_ending()

    def _on_track_start(self, bus: Any, message: Any):
        """This Method is called when a new track starts playing

        Args:
            bus: required by Gst
            message: required by Gst
        """
        if self.resuming_released:
            # The same track again, after letting go of the sound card while paused.
            # The duration may not be known yet, so seek to the position itself
            self.resuming_released = False
            position = self.released_at[0] if self.released_at else 0
            self.released_at = None
            logger.info(f"Continuing at {position / Gst.SECOND:.1f}s")
            # Jumping while the pipeline is still starting is accepted at times, and
            # then leaves it stuck before it plays (see _continue_after_reload)
            starting = self.pipeline.get_state(0)[0] == Gst.StateChangeReturn.ASYNC
            if position and (starting or not self._seek_to(position)):
                # Too early for the pipeline: once the track is ready
                logger.info("Not ready to continue yet, doing it once the track is")
                self.resume_position = position
            return

        if self.next_track is not None and self.next_track is self.gapless_request:
            if not self._start_lined_up(self.next_track):
                return

        self._cancel_waiting_seek()
        if self._faded and self._fading_in is None:
            # A fade set for the last track's audio doesn't fit this one
            if self.playing:
                self._reset_fade()
            elif self._fade_timer is not None:
                self._cancel_fade()
                self._pause_after_fade()

        # apply replaygain first to avoid volume clipping
        # (Idk if that will happen but its the only thing that has effect on audio in here)
        self.apply_replaygain_tags()
        self.set_track()
        self.stream_loaded_at = time.time()

        if self.discord_rpc_enabled and self.playing_track:
            discord_rpc.set_activity(self.playing_track, 0)

        if self.update_timer:
            GLib.source_remove(self.update_timer)
        self.update_timer = GLib.timeout_add(1000, self._update_slider_callback)

        self.last_seek_position = None
        self._continue_after_reload(retry=True)

        self.can_go_prev = self._can_go_back()
        # Only notify to deactivate
        if not self.can_go_prev:
            self.notify("can-go-prev")
            GLib.timeout_add(2000, self.previous_timer_callback)

    def _continue_after_reload(self, retry=False) -> None:
        """Seek to where the track was before it was loaded again.

        The position to continue at is a fraction of the duration, which GStreamer
        may not know yet when the track starts; seeking then would start it over,
        so it waits for the track to be ready.
        """
        if not self.seek_after_sink_reload:
            return
        if retry and self.pipeline.get_state(0)[0] == Gst.StateChangeReturn.ASYNC:
            # The pipeline is still starting. A seek now is accepted at times and
            # then lost (the track starts over), or leaves the pipeline stuck
            # before it plays: it is done once the track is ready (_on_async_done)
            logger.info("Still starting, continuing once the track is ready")
            return
        success, duration = self.playbin.query_duration(Gst.Format.TIME)
        if not success or duration <= 0:
            logger.info("Duration not known yet, continuing once the track is ready")
            return
        # Continue exactly where it was, without repeating part of the track
        fraction, self.seek_after_sink_reload = self.seek_after_sink_reload, None
        logger.info(f"Continuing at {fraction:.0%}")
        if not self.seek(fraction, accurate=True) and retry:
            # Too early for the pipeline at times, as the track starts
            logger.info("Not ready to continue yet, doing it once the track is")
            self.seek_after_sink_reload = fraction

    def _false_end(self) -> int | None:
        """Where the track jumped to, if it ends now only because of that jump
        (FALSE_END_WITHIN)"""
        if self._jumped is None:
            return None
        jumped_at, position, duration = self._jumped
        if time.monotonic() - jumped_at > FALSE_END_WITHIN:
            return None
        if not duration or duration - position < FALSE_END_LEFT:
            return None
        return position

    def _note_jump(self, position: int, duration: int | None = None) -> None:
        # The length as the pipeline knows it, asked for here: _false_end is also
        # called from a streaming thread, where asking could wait on a lock that
        # thread holds. TIDAL's length can differ (a preview of a song)
        if duration is None:
            success, duration = self.playbin.query_duration(Gst.Format.TIME)
            duration = duration if success else 0
        self._jumped = (time.monotonic(), position, duration)

    def _seek_to(self, position: int) -> bool:
        self.last_seek_position = position
        self._note_jump(position)
        return self.playbin.seek_simple(
            Gst.Format.TIME, Gst.SeekFlags.FLUSH | Gst.SeekFlags.ACCURATE, position
        )

    def _on_async_done(self, bus: Any, message: Any) -> None:
        if self.resume_position:
            position, self.resume_position = self.resume_position, None
            self._seek_to(position)
        else:
            self._continue_after_reload()
        if self._start_at_place and self.playing:
            self._start_at_place = False
            self.pipeline.set_state(Gst.State.PLAYING)

    def play_this(
        self,
        thing: Union[Mix, Album, Playlist, List[Track], Track],
        index: int = 0,
        tracks: List[Track] | None = None,
        source=None,
        alone: bool = False,
    ) -> None:
        """Play tracks from a mix, album, playlist, or artist.

        Args:
            thing: An object (Mix, Album, Playlist, Artist, or list of Tracks) to play
            index (int): The index of the track to start playing (default: 0)
            tracks: The tracks of thing, if already fetched (default: None)
            source: What a list of tracks was played from (Album, Playlist, Mix,
                Artist), for the plays reported to TIDAL
            alone: This is one song of its source, played without the rest of it,
                see play_alone
        """
        self.list_request += 1
        # What the current song was played from, before it changes to this list
        current = self._current_track()
        if current is not None:
            self._remember_source(current)
        self.current_mix_album_playlist = thing
        self.play_source = source if source is not None else thing
        self._autoplay_sources = {}
        if tracks is None:
            tracks = self.get_track_list(thing)
        else:
            tracks = utils.filter_ai_items(tracks)

        if not tracks:
            logger.info("No tracks found to play")
            return

        self.id_list = [track.id for track in tracks]

        if not 0 <= index < len(tracks):
            return
        track: Track = tracks[index]
        self._started_with = track
        # Before the song starts: what's playing is saved then
        self._started_alone = alone
        if isinstance(self.play_source, (Mix, MixV2)):
            # The song asked for always plays, wherever it's from
            kept = [t is track or not regions.is_skipped(t) for t in tracks]
            index = sum(kept[:index])
            tracks = [t for t, keep in zip(tracks, kept) if keep]
        self._play_order = list(tracks)

        # As in TIDAL's apps, the music stops after the last song unless
        # repeat is on (#261). With shuffle on, all the others are shuffled.
        if self.shuffle:
            self._tracks_to_play = tracks[index + 1 :] + tracks[:index]
        else:
            self._tracks_to_play = tracks[index + 1 :]
        self.tracks_to_play = self._tracks_to_play
        # The song that was playing goes to the history, so Back returns to it.
        # Not the clicked song itself (a double-click, or clicking it again):
        # Back would only replay it
        if current is not None and current is not track:
            self._add_to_history(current)
        # These songs are now played from this list
        for listed in tracks:
            listed.__dict__.pop("_ht_source", None)

        if self.shuffle:
            self._update_shuffle_queue()

        # Will result in play() call later
        self.playing = True
        self.play_track(track)
        # Songs on a page opened before any region was picked
        if regions.missing_details(self._from_mixes(self._tracks_to_play)):
            self.skip_regions()

    def play_clicked(self, tracks: List[Track], index: int, source=None) -> bool:
        """Play a song clicked in a list and the songs after it, or only that song
        if the user chose so in the settings. In the list that is playing already,
        the songs the user added to the queue stay in it.

        Args:
            tracks: The songs of the list
            index: Which one was clicked
            source: What the list is, see play_this

        Returns:
            Whether the rest of the list plays too
        """
        next_up, last = [], []
        if self._same_list(source if source is not None else tracks, self.play_source):
            next_up, last = self._added_to_keep()
        only_clicked = self.only_clicked
        if only_clicked:
            self.play_alone(tracks[index], source)
        else:
            self.play_this(tracks, index, source=source)
        if next_up:
            for track in next_up:
                track.__dict__["_ht_next"] = True
            self._insert_upcoming(next_up, 0)
        if last:
            self.append_added(last)
        elif next_up:
            self._on_upcoming_changed()
        return not only_clicked

    @staticmethod
    def _same_list(a, b) -> bool:
        """Whether two things played from are the same album, playlist, mix or
        artist (each page has its own object for it), or the very same list"""
        return a is b or any(
            isinstance(a, kind) and isinstance(b, kind) and str(a.id) == str(b.id)
            for kind in (Album, Playlist, (Mix, MixV2), Artist)
        )

    def _added_to_keep(self) -> Tuple[List[Track], List[Track]]:
        """The songs in the queue the user added: the ones that play before the
        list goes on, and the others, which go after it"""
        upcoming = list(self.tracks_to_play)
        added = [t for t in upcoming if self.is_added(t)]
        if any(
            not self.is_added(t) and t.id not in self._autoplay_sources
            for t in upcoming
        ):
            first = next(i for i, t in enumerate(upcoming) if not self.is_added(t))
            next_up = upcoming[:first]
        else:
            # The list is over, so their place doesn't tell
            next_up = [t for t in added if t.__dict__.get("_ht_next")]
        kept = {id(t) for t in next_up}
        return next_up, [t for t in added if id(t) not in kept]

    def play_alone(self, track: Track, source=None) -> None:
        """Play a song of a list without the rest of the list: repeat all then
        repeats only this song, and the ones added to the queue."""
        self.play_this([track], 0, source=source, alone=True)

    def is_alone(self, track: Track) -> bool:
        """Whether this song was played without the rest of its list"""
        return self._started_alone and track is self._started_with

    def shuffle_this(
        self,
        thing: Union[Mix, Album, Playlist, List[Track], Track],
        source=None,
        tracks: List[Track] | None = None,
    ) -> None:
        """Same as play_this, but enables shuffle mode.

        Args:
            thing: An object (Mix, Album, Playlist, Artist, or list of Tracks) to play
            source: What a list of tracks was played from, see play_this
            tracks: The tracks of thing, if already fetched (default: None)
        """
        if tracks is None:
            tracks = self.get_track_list(thing)
        if not tracks:
            return
        # On first, so the songs after a random first one are all of the others
        self.shuffle = True
        self.play_this(thing, random.randrange(len(tracks)), tracks, source=source)

    def fetch_and_play(
        self, thing: Union[Mix, Album, Playlist, Artist], shuffle: bool = False
    ) -> None:
        """play_this (or shuffle_this) for something whose songs TIDAL has to be
        asked for, as a Play or Shuffle button does: asked on another thread, so
        the window isn't frozen until TIDAL answers. Dropped if something else
        was started meanwhile.

        Args:
            thing: An object (Mix, Album, Playlist or Artist) to play
            shuffle: Play it shuffled
        """
        self.list_request += 1
        request = self.list_request

        def fetch():
            tracks = None
            try:
                tracks = self.get_track_list(thing)
            except Exception:
                logger.exception("Couldn't get the songs to play")
            GLib.idle_add(start, tracks)

        def start(tracks):
            if tracks and request == self.list_request:
                if shuffle:
                    self.shuffle_this(thing, tracks=tracks)
                else:
                    self.play_this(thing, 0, tracks)
            return False

        threading.Thread(target=fetch, daemon=True).start()

    def get_track_list(
        self, thing: Union[Mix, Album, Playlist, Artist, List[Track], Track]
    ) -> List[Track]:
        """Convert various sources into a list of tracks.

        Args:
            thing: A TIDAL object (Mix, Album, Playlist, Artist, or list of Tracks)

        Returns:
            list: List of Track objects, or None if conversion failed
        """
        tracks_list: List[Track] | None = None

        if isinstance(thing, Mix):
            songs = utils.mix_tracks(thing)
            tracks_list = [t for t in songs if not regions.is_skipped(t)]
            if songs and not tracks_list:
                GLib.idle_add(
                    utils.send_toast,
                    _("All of these songs are from regions or genres you skip"),
                    3,
                )
        elif isinstance(thing, Album):
            tracks_list = thing.tracks()
        elif isinstance(thing, Playlist):
            tracks_list = thing.tracks()
        elif isinstance(thing, Artist):
            tracks_list = thing.get_top_tracks()
        elif isinstance(thing, list):
            tracks_list = thing
        elif isinstance(thing, Track):
            tracks_list = [thing]

        if tracks_list is None:
            return None

        return utils.filter_ai_items(tracks_list)

    def play(self, fade=False) -> None:
        """Start playback of the current track.

        Args:
            fade: fade the music in (when the user presses play), if turned on
        """
        self._cancel_release()
        was_playing = self.playing
        self.playing = True
        if self.renderer:
            if self._remote_held or self._remote_given == self._remote_token:
                self._resume_remote()
            # Else the track is still being got ready: it is sent, playing, once it
            # is (_remote_load). Until then the device has the track before it
        else:
            if self.released_at:
                self.resuming_released = True
            fading_in = (
                fade
                and self.fade_on_pause
                and not self.released_at
                and (not was_playing or self._fade_timer is not None)
            )
            # (fading out for a skip or jump: that comes first, and fades in itself)
            if not self._fade_skipping and not (fading_in and self._fade_to(1.0)):
                self._reset_fade()
            if self._stream_expires_soon():
                # Resuming after a long pause: get new stream urls (or play the track
                # from the cache) now, instead of failing to download the rest of it
                logger.info("Stream urls expire soon, reloading track")
                self._reset_fade()
                self._reload_track()
                return
            self._start()

        if self.discord_rpc_enabled and self.playing_track:
            discord_rpc.set_activity(
                self.playing_track, self.query_position() / 1_000_000_000
            )
        if self.update_timer:
            GLib.source_remove(self.update_timer)
        self.update_timer = GLib.timeout_add(1000, self._update_slider_callback)

    def _start(self) -> None:
        """Start the pipeline. A song that goes on from a place gets ready silently
        first, and starts once it's there (_on_async_done): its beginning was heard
        for a moment otherwise."""
        result, state, _pending = self.pipeline.get_state(0)
        self._start_at_place = bool(
            self.seek_after_sink_reload or self.resume_position or self.resuming_released
        ) and not (
            # Ready already: there's no async-done to come
            result == Gst.StateChangeReturn.SUCCESS and state >= Gst.State.PAUSED
        )
        self.pipeline.set_state(
            Gst.State.PAUSED if self._start_at_place else Gst.State.PLAYING
        )

    def pause(self, fade=False) -> None:
        """Pause playback of the current track.

        Args:
            fade: fade the music out first (when the user presses pause), if turned on
        """
        was_playing = self.playing
        self.playing = False
        self._cancel_release()
        if self.renderer:
            self._remote_command(self.renderer.pause)
        elif fade and self._fade_skipping:
            # Fading out for a skip or jump already, which doesn't wait for another
            # fade: paused at the end of this one, right before it
            self._fade_done = self._pause_after_fade
            return
        elif (
            fade
            and self.fade_on_pause
            and was_playing
            and self._fade_to(0.0, self._pause_after_fade)
        ):
            # Paused once the fade is heard
            return
        else:
            self._cancel_fade()
            self.pipeline.set_state(Gst.State.PAUSED)
        self._paused()

    def _pause_after_fade(self) -> None:
        if not self.playing:
            self.pipeline.set_state(Gst.State.PAUSED)
            self._paused()

    def _paused(self) -> None:
        self._cancel_release()
        if self.sink_type == AudioSink.ALSA and not self.renderer:
            self.release_timer = GLib.timeout_add_seconds(
                ALSA_RELEASE_SECONDS, self._release_sound_card
            )

        if self.discord_rpc_enabled:
            discord_rpc.set_activity()

    def _cancel_release(self) -> None:
        if self.release_timer:
            GLib.source_remove(self.release_timer)
            self.release_timer = None

    def _release_sound_card(self) -> bool:
        """Stop the pipeline while paused, so other programs can use the sound card.

        play() starts the track again from the same position.
        """
        self.release_timer = None
        if self.playing or self.released_at or self.next_track:
            # A track queued for gapless playback would play instead of this one
            return False
        self.released_at = (self.query_position(), self.query_duration())
        self.pipeline.set_state(Gst.State.NULL)
        logger.info("Paused on ALSA, let go of the sound card")
        return False

    def play_pause(self) -> None:
        """Toggle between play and pause states (the user's play/pause button)."""
        if self.playing:
            self.pause(fade=True)
        else:
            self.play(fade=True)

    def play_track(self, track: Track, gapless=False) -> None:
        """Play a specific track immediately or enqueue it for gapless playback

        Args:
            track: The Track object to play
            gapless: Whether to enqueue the track for gapless playback
        """
        if not gapless:
            self._asked_track = track
        if self.renderer:
            # Only this computer plays tracks gaplessly, from about-to-finish
            if not gapless:
                # A track still loading here mustn't replace this one on the device
                self.play_request += 1
                self._play_remote(track)
            return
        if gapless:
            self.gapless_request = track
        handed_off_track = self.handed_off_track
        self.handed_off_track = None
        if gapless and track is handed_off_track:
            # The uri was already set in play_next_gapless
            self.next_track = track
            return
        request = None
        if gapless:
            self.loading_gapless = True
        else:
            self.play_request += 1
            request = self.play_request
        threading.Thread(
            target=self._play_track_thread, args=(track, gapless, request)
        ).start()

    def _is_outdated(self, track, request) -> bool:
        """Whether another track was played directly after this one was asked for"""
        if request is None or request == self.play_request:
            return False
        logger.info(f"Dropping track {track.id}: another track was played")
        return True

    def _play_track_thread(self, track: Track, gapless=False, request=None) -> None:
        if request is not None and request != self.play_request:
            # Already skipped past (Next pressed again): don't ask TIDAL for it
            return
        self.stream = None
        self.manifest = None
        if not gapless:
            self._stop_skipped_caching(track)

        downloads = getattr(utils, "downloads", None)
        if downloads and downloads.is_expired(track.id) and not downloads.renew(track):
            GLib.idle_add(
                utils.send_toast,
                _("The download of {} expired, connect to renew it").format(track.name),
                3,
            )

        cached_music = self._cached_music_path(track)
        if cached_music:
            self._play_cached_track(track, cached_music, gapless, request)
            return

        try:
            quality = utils.session.audio_quality
            stream = utils.get_stream(track)
            if self._is_outdated(track, request):
                return
            utils.check_stream_quality(track, stream)
            self.stream = stream
            self.manifest = self.stream.get_stream_manifest()
            urls = self.manifest.get_urls()

            music_url = self._get_cached_or_stream_url(track, quality, gapless)

            GLib.idle_add(self._play_track_url, track, music_url, gapless, request)
        except Exception:
            logger.exception("Error getting track URL")
            if gapless:
                GLib.idle_add(self._on_gapless_load_failed, track)
            else:
                # TIDAL marks old copies of a song as not streamable, but sends a
                # newer copy's stream for them, as in its own apps. When it has
                # nothing, such a song is skipped without a message, as before.
                GLib.idle_add(self._on_load_failed, track, track.available)

    def _on_load_failed(self, track: Track, tell: bool = True) -> None:
        """A song asked for couldn't be loaded (TIDAL refused it, the network is
        gone): the song after it plays instead, and a message names the one
        skipped. It used to end there, shown as playing with nothing heard.

        Args:
            tell: False for a song known to be unavailable, which is skipped
                without a message and doesn't count towards MAX_FAILED_LOADS
        """
        if self._asked_track is not track:
            return  # another song was asked for meanwhile
        self._asked_track = None
        if self.renderer:
            return
        self._tried_tracks.append(track)
        if tell:
            self._failed_tracks.append(track)
        following = None
        if len(self._failed_tracks) < MAX_FAILED_LOADS:
            following = self._take_untried()
        if following is not None:
            self.play_track(following)
        else:
            self._stop_on_failed_tracks()

    def _take_untried(self) -> Track | None:
        """Take the next song that hasn't just failed to load off the queue. None
        when there is none: repeat all would start the same songs again, asking
        TIDAL for them without end."""
        tried = {id(track) for track in self._tried_tracks}
        while self.tracks_to_play or any(id(t) not in tried for t in self._play_order):
            # The song before the failed one already went to the history
            track = self._take_next(leave=False)
            if track is None or id(track) not in tried:
                return track
        return None

    def _stop_on_failed_tracks(self) -> None:
        """No song could be loaded in place of the playing one (nothing comes
        after the one that failed, or MAX_FAILED_LOADS failed in a row): the
        playing song is the current one again, and the ones that failed come
        next again, so that none is lost and Next tries them again."""
        failed, self._failed_tracks = self._failed_tracks, []
        self._tried_tracks = []
        if len(failed) == 1:
            utils.send_toast(_("Couldn't play {}").format(failed[0].name), 3)
        elif failed:
            utils.send_toast(
                _("Couldn't play {} and the songs after it").format(failed[0].name), 3
            )
        track_list = (
            self._shuffled_tracks_to_play if self.shuffle else self._tracks_to_play
        )
        track_list[0:0] = [track for track in failed if track is not self.playing_track]
        if self.played_songs and self.played_songs[-1] is self.playing_track:
            self.played_songs.pop()
        heard = (
            self.pipeline.get_state(0)[1] == Gst.State.PLAYING and not self._song_ended
        )
        if not heard:
            # Nothing is playing: don't show it as playing
            if self.playing_track:
                self.pause()
            else:
                self.playing = False
        self.can_go_prev = self._can_go_back()
        self.notify("can-go-prev")
        self.emit("history-changed")
        self.emit("next-songs-changed")
        self._on_upcoming_changed()

    def _on_gapless_load_failed(self, track: Track) -> None:
        self.loading_gapless = False
        if track is not self.gapless_request:
            return  # another track was played meanwhile
        self.gapless_request = None
        # It's still the next song: it's loaded again when the current one ends
        if self.reached_eos:
            # The current track already ended, so nothing would start it
            self.reached_eos = False
            self.play_next()

    def _play_cached_track(self, track, cached_music, gapless=False, request=None) -> None:
        """Play a track from the music cache.

        Its stream info (ReplayGain, quality label) comes from TIDAL, but a slow or
        missing connection (e.g. offline, which retries for minutes) shouldn't hold
        up a track that's on disk, so it plays without it after a short wait.
        """
        info = {}
        lock = threading.Lock()

        def get_info():
            try:
                stream = utils.get_stream(track)
                manifest = stream.get_stream_manifest()
            except Exception:
                logger.warning(f"Couldn't get the stream info of {track.id}")
                return
            with lock:
                info["stream"], info["manifest"] = stream, manifest
                late = info.get("late")
            if late:
                GLib.idle_add(self._set_late_stream_info, track, info, request)

        thread = threading.Thread(target=get_info, daemon=True)
        thread.start()
        if self.normalize:
            # Its loudness must be known before it starts; without normalizing, only
            # the quality label needs it, and that can come a moment later (TIDAL
            # sometimes took most of the 2 s to answer, for every song)
            thread.join(2)
        if self._is_outdated(track, request):
            return
        with lock:
            if "stream" in info:
                self.stream, self.manifest = info["stream"], info["manifest"]
            else:
                info["late"] = True
        if info.get("late") and self.normalize:
            logger.warning(f"Playing {track.id} from the music cache without its stream info")
        logger.info(f"Playing from music cache: {track.id}")
        utils.mark_used(cached_music)
        GLib.idle_add(
            self._play_track_url, track, self.cached_uri(cached_music), gapless, request
        )

    def _set_late_stream_info(self, track, info, request=None) -> None:
        """The stream info of a song from the music cache came after it was sent to
        play: before it starts, its start applies it; once it plays, apply it now"""
        if self.stream:
            return
        if self.playing_track is track:
            self.stream, self.manifest = info["stream"], info["manifest"]
            self.apply_replaygain_tags()
            self.emit("stream-info-changed")
        elif request is not None and request == self.play_request:
            self.stream, self.manifest = info["stream"], info["manifest"]

    @staticmethod
    def cached_uri(cached_music: Path) -> str:
        """The uri that plays a file of the music cache: scrambled ones through
        an appsrc (_on_source_setup), older plain ones as they are"""
        if scramble.is_scrambled(cached_music):
            return f"appsrc://{cached_music}"
        return cached_music.as_uri()

    def _on_source_setup(self, playbin, source) -> None:
        uri = source.get_uri() if hasattr(source, "get_uri") else None
        if not uri or not uri.startswith("appsrc://"):
            return
        path = Path(uri[len("appsrc://"):])
        if not path.exists():
            # Loaded before the songs were moved to another folder
            path = utils.MUSIC_DIR / path.name
        try:
            reader = scramble.ScrambledReader(path)
        except Exception:
            logger.exception(f"Couldn't open {path.name} from the music cache")
            return
        # Seekable, not random-access: in random-access mode appsrc can hand out
        # data read for the place before a jump at the new place, and the MP4
        # demuxer took the short read for the end of the song (the next one
        # started). Here appsrc asks for the new place first, then drops what
        # it has queued
        source.set_property("stream-type", 1)  # GST_APP_STREAM_TYPE_SEEKABLE
        source.set_property("format", Gst.Format.BYTES)
        source.set_property("size", reader.size)
        lock = threading.Lock()

        def need_data(src, length):
            # Read and push together: a seek in between would put the data read
            # before it after it
            with lock:
                data = reader.read(length if length > 0 else 1 << 16)
                if data:
                    src.emit("push-buffer", Gst.Buffer.new_wrapped(data))
                else:
                    src.emit("end-of-stream")

        def seek_data(src, offset):
            with lock:
                reader.seek(offset)
            return True

        source.connect("need-data", need_data)
        source.connect("seek-data", seek_data)
        # The reader closes with the source
        source.reader = reader

    def _cached_music_path(self, track) -> Path | None:
        """Get the track's file in the music cache, if it's there. A downloaded
        song plays in the quality it was downloaded in, and not at all from the
        cache once its download expired (TIDAL's offline rules)."""
        if not track or not getattr(utils, "MUSIC_DIR", None):
            return None
        downloads = getattr(utils, "downloads", None)
        if downloads:
            if downloads.is_expired(track.id):
                return None
            downloaded = downloads.file_for(track.id)
            if downloaded:
                return downloaded
        cached_music = scramble.cache_file(track.id, utils.session.audio_quality)
        if cached_music.exists():
            return cached_music
        # Cached before the cache was scrambled, not scrambled yet
        older = cached_music.with_suffix(".m4a")
        return older if older.exists() else None

    def _get_cached_or_stream_url(self, track, quality, gapless=False):
        """Get URL from cache or stream, caching if not cached.

        Args:
            quality: The quality setting the stream was asked for with
        """
        cached_music = self._cached_music_path(track)
        if cached_music:
            logger.info(f"Playing from music cache: {track.id}")
            utils.mark_used(cached_music)
            return self.cached_uri(cached_music)

        return self._get_stream_url(track, quality, gapless)

    def _get_stream_url(self, track, quality, gapless=False):
        """Get stream URL and start background caching."""
        if not gapless:
            self.apply_replaygain_tags()

        if self.stream.manifest_mime_type == ManifestMimeType.MPD:
            data = self.stream.get_manifest_data()
            if not data:
                raise AttributeError("No MPD manifest available!")

            major, minor, micro, nano = Gst.version()
            if (major, minor) >= (1, 26):
                # Write manifest to temp location for GStreamer and caching
                mpd_path = Path(utils.CACHE_DIR, "manifest.mpd")
                with open(mpd_path, "w") as f:
                    f.write(data)

                if not self.monitor.get_network_metered():
                    self._start_caching(track, quality, self._cache_mpd_track, data)

                return f"file://{mpd_path}"
            else:
                if isinstance(data, str):
                    mpd_bytes = data.encode("utf-8")
                else:
                    mpd_bytes = data
                mpd_b64 = base64.b64encode(mpd_bytes).decode("ascii")
                return "data:application/dash+xml;base64," + mpd_b64

        elif self.stream.manifest_mime_type == ManifestMimeType.BTS:
            urls = self.manifest.get_urls()
            stream_url = urls[0] if isinstance(urls, list) else urls

            if not self.monitor.get_network_metered():
                self._start_caching(
                    track, quality, self._cache_bts_track, stream_url
                )

            return stream_url

        raise AttributeError(f"Unhandled manifest mime type: {self.stream.manifest_mime_type}")

    def _start_caching(self, track, quality, download, source) -> None:
        """Download a track into the music cache in the background, unless it's
        already being downloaded (playing it again while it downloads, e.g. repeat).

        quality is the setting its stream was asked for with: by now it may have
        changed, and the song was then kept as a quality it isn't."""
        if utils.MUSIC_CACHE_GB <= 0:
            return  # Played songs aren't kept (Preferences)
        cached_music = scramble.cache_file(track.id, quality)
        if not utils.disk_has_room(utils.MUSIC_DIR):
            logger.warning(f"Not caching {track.id}: under 2 GB free on the disk")
            return
        with self._cache_lock:
            if self._closing or cached_music in self._cache_downloads:
                return
            if not utils.music_dir_ready():
                # Its disk isn't connected, or the songs are being moved
                logger.info(f"Not caching {track.id}: the music folder isn't ready")
                return
            self._cache_downloads[cached_music] = None
            self._play_caching[cached_music] = track.id
            self._cache_stopped.discard(cached_music)

        def run():
            try:
                download(track, source, cached_music)
            finally:
                with self._cache_lock:
                    self._cache_downloads.pop(cached_music, None)
                    self._play_caching.pop(cached_music, None)
            # Not only at the next start: High Tide can stay open for days
            utils.trim_music_cache()

        # Daemon, so a download never keeps the app running after it closes
        threading.Thread(target=run, daemon=True).start()

    def download_to_cache(self, track, stream, cached_music) -> bool:
        """Download a track into the music cache now, from a stream TIDAL gave for
        offline use (downloads). Returns whether the file is there afterwards."""
        while True:
            with self._cache_lock:
                if self._closing or not utils.music_dir_ready():
                    return False
                if cached_music not in self._cache_downloads:
                    self._cache_downloads[cached_music] = None
                    # A download, even if caching it from playing was stopped
                    self._cache_stopped.discard(cached_music)
                    break
            # Being cached from playing it: wait for that instead
            time.sleep(1)
        try:
            if cached_music.exists():
                return True
            if stream.manifest_mime_type == ManifestMimeType.MPD:
                self._cache_mpd_track(track, stream.get_manifest_data(), cached_music)
            else:
                urls = stream.get_stream_manifest().get_urls()
                url = urls[0] if isinstance(urls, list) else urls
                self._cache_bts_track(track, url, cached_music)
        finally:
            with self._cache_lock:
                self._cache_downloads.pop(cached_music, None)
        return cached_music.exists()

    def _stop_skipped_caching(self, track) -> None:
        """Another song was asked for: stop downloading the songs played before it
        into the music cache. Skipping through songs fast started a whole download
        of each, all competing with the one playing. Downloads aren't stopped."""
        with self._cache_lock:
            skipped = [
                (cached_music, self._cache_downloads.get(cached_music))
                for cached_music, track_id in self._play_caching.items()
                if track_id != track.id
            ]
            self._cache_stopped.update(cached_music for cached_music, _p in skipped)
        for cached_music, process in skipped:
            if process:
                process.kill()

    def stop_caching(self) -> None:
        """Stop the music cache downloads, e.g. when the app closes."""
        with self._cache_lock:
            self._closing = True
            downloads = list(self._cache_downloads.items())
        for cached_music, process in downloads:
            if process:
                process.kill()
                process.wait()
            # The app can end before the download's own thread cleans up
            cached_music.with_suffix(".tmp").unlink(missing_ok=True)
            cached_music.with_suffix(".mpd").unlink(missing_ok=True)

    def _cache_mpd_track(self, track, manifest, cached_music):
        """Download and cache MPD track via ffmpeg in background."""
        tmp = cached_music.with_suffix(".tmp")
        # Its own copy of the manifest: the shared one is replaced by the next track
        mpd_path = cached_music.with_suffix(".mpd")

        try:
            logger.info(f"Caching MPD track: {track.id}")
            mpd_path.write_text(manifest)
            process = subprocess.Popen(
                [
                    "ffmpeg",
                    # Leave the terminal alone when started from one: reading it from
                    # the sandbox's background process group stops the whole app
                    "-nostdin",
                    "-protocol_whitelist", "file,crypto,data,http,https,tcp,tls",
                    "-i", str(mpd_path),
                    "-f", "mp4",
                    "-c", "copy",
                    "-y", str(tmp)
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )
            with self._cache_lock:
                self._cache_downloads[cached_music] = process
                closing = self._closing or cached_music in self._cache_stopped
            if closing:
                process.kill()
            stderr = _wait_while_growing(process, tmp)

            if self._closing:
                tmp.unlink(missing_ok=True)
            elif cached_music in self._cache_stopped:
                logger.info(f"Stopped caching {track.id}: skipped past")
                tmp.unlink(missing_ok=True)
            elif process.returncode != 0:
                logger.warning(f"ffmpeg failed for {track.id}: {stderr.decode()}")
                tmp.unlink(missing_ok=True)
            elif missing := self._find_missing_audio(tmp, track.duration):
                errors = [
                    line for line in stderr.decode().splitlines()
                    if "error" in line.lower() or "failed" in line.lower()
                ]
                logger.warning(f"Not caching {track.id}, {missing}: {errors}")
                tmp.unlink(missing_ok=True)
            else:
                scramble.scramble_file(tmp, cached_music)
                tmp.unlink(missing_ok=True)
                logger.info(f"Cached MPD track: {track.id}")
        except Exception as e:
            logger.warning(f"Failed to cache MPD track {track.id}: {e}")
            tmp.unlink(missing_ok=True)
        finally:
            mpd_path.unlink(missing_ok=True)

    def _find_missing_audio(self, path, duration) -> str | None:
        """Describe the audio missing from a downloaded track, if any.

        ffmpeg skips a segment of an MPD stream it can't download and still exits
        successfully, so the cached file would go silent there on every play.
        """
        result = subprocess.run(
            [
                "ffprobe",
                "-v", "error",
                "-select_streams", "a",
                "-show_entries", "packet=pts_time",
                "-of", "csv=p=0",
                str(path)
            ],
            capture_output=True,
            text=True,
            check=True
        )

        previous = 0.0
        for line in result.stdout.splitlines():
            position = float(line.split(",")[0])
            if position - previous > MAX_CACHE_GAP:
                return f"no audio from {previous:.1f} s to {position:.1f} s"
            previous = position

        if duration - previous > MAX_CACHE_GAP:
            return f"audio ends at {previous:.1f} s of {duration} s"
        return None

    def _cache_bts_track(self, track, stream_url, cached_music):
        """Download and cache BTS track in background."""
        tmp = cached_music.with_suffix(".tmp")

        try:
            import requests
            logger.info(f"Caching BTS track: {track.id}")
            response = requests.get(
                stream_url, stream=True, timeout=(10, DOWNLOAD_STALLED)
            )
            if response.status_code == 200:
                with open(tmp, "wb") as f:
                    for chunk in response.iter_content(chunk_size=8192):
                        if self._closing or cached_music in self._cache_stopped:
                            break
                        f.write(chunk)
                if self._closing or cached_music in self._cache_stopped:
                    tmp.unlink(missing_ok=True)
                    if not self._closing:
                        logger.info(f"Stopped caching {track.id}: skipped past")
                    return
                scramble.scramble_file(tmp, cached_music)
                tmp.unlink(missing_ok=True)
                logger.info(f"Cached BTS track: {track.id}")
            else:
                logger.warning(f"BTS download failed for {track.id}: HTTP {response.status_code}")
        except Exception as e:
            logger.warning(f"Failed to cache BTS track {track.id}: {e}")
            tmp.unlink(missing_ok=True)

    def apply_replaygain_tags(self):
        """Apply ReplayGain normalization tags to the current track if enabled.

        The output keeps a value until another one replaces it, the track's and
        the album's apart. So every song gets both: the song before's was used for
        a song with only the other one, or with none.
        """
        audio_sink = self.playbin.get_property("audio-sink")
        rgtags = audio_sink.get_by_name("rgtags") if audio_sink else None

        # Not known (offline, or TIDAL is slow): as fallback-gain in _setup_audio_sink
        gain, peak = -10.0, 1.0
        # 1.0 means TIDAL didn't give it:
        # https://github.com/EbbLabs/python-tidal/issues/332
        # Rather quiet album than broken eardrums
        if self.stream and self.stream.album_replay_gain != 1.0:
            gain = self.stream.album_replay_gain
            peak = self.stream.album_peak_amplitude
        elif self.stream and self.stream.track_replay_gain != 1.0:
            gain = self.stream.track_replay_gain
            peak = self.stream.track_peak_amplitude
        tags = (
            f"replaygain-track-gain={gain},replaygain-track-peak={peak},"
            f"replaygain-album-gain={gain},replaygain-album-peak={peak}"
        )

        if rgtags:
            rgtags.set_property("tags", tags)
            logger.info("Applied RG Tags")
        # Save replaygain tags for every song to avoid missing tags when
        # toggling the option
        self.most_recent_rg_tags = f"tags={tags}"

    def _play_track_url(
        self, track, music_url, gapless=False, request=None, faded=False
    ):
        """Set up and play track from URL.

        faded: the song before it has faded out already
        """
        if self._is_outdated(track, request):
            return
        if self.renderer:
            # A device was picked while the track was loading here
            if not gapless:
                self._play_remote(track)
            return
        if gapless:
            self.loading_gapless = False
            if track is not self.gapless_request:
                logger.info(f"Dropping gapless track {track.id}: another track was played")
                return
            if self.reached_eos:
                # Too late for gapless, the previous track already ended
                gapless = False
                if not self._start_lined_up(track):
                    return
        if not gapless and not faded and (wait := self._fade_before_skip()):
            GLib.timeout_add(
                wait, self._play_track_url, track, music_url, False, request, True
            )
            return
        if not gapless and track is self.reloading_track:
            # What was already downloaded keeps playing while the track loads again,
            # so continue from where it is now, not from where the reload started
            duration = self.query_duration()
            if duration:
                self.seek_after_sink_reload = self.query_position() / duration
        if not gapless:
            if track is not self.playing_track:
                # A place kept for the song before isn't this one's
                self.seek_after_sink_reload = None
            self._cancel_release()
            self.released_at = None
            self.resuming_released = False
            self.resume_position = None
            # A track played directly replaces the one queued for gapless playback,
            # which would otherwise be shown as playing when this one starts
            self.gapless_request = None
            self.next_track = None
            self.reached_eos = False
            self.reloading_track = None
            self.use_about_to_finish = False
            self._cancel_waiting_seek()
            self.pipeline.set_state(Gst.State.NULL)
            if self._fade_timer is not None and not self.playing:
                # Skipped while it faded out to pause: it's paused now
                if self.discord_rpc_enabled:
                    discord_rpc.set_activity()
            self._reset_fade()
            self._fade_in_next = self.fade_on_pause
            self.playbin.set_property("volume", self.playbin.get_property("volume"))
        self.playbin.set_property("uri", music_url)

        logger.info(music_url)

        if gapless:
            self.next_track = track
        else:
            self.set_track(track)
            self.stream_loaded_at = time.time()

        if not gapless and self.playing:
            self.play()

        if not gapless:
            self.use_about_to_finish = True

    def play_next_gapless(self, playbin: Any):
        """Enqueue the next track for gapless playback.

        Args:
            playbin: required by Gst
        """
        # playbin is need as arg but we access it later over self
        if self._false_end() is not None:
            # The track goes on from where it jumped to (_on_bus_eos): the next
            # one would play instead
            logger.info("Ignoring about to finish event right after a jump")
        elif self._loading_another():
            # Another song was asked for and replaces this one once it has loaded
            logger.info("Ignoring about to finish event: another song is loading")
        elif (
            self.gapless_enabled and self.use_about_to_finish and self._has_next_track()
        ):
            # The current track can reach EOS soon after this signal, and then
            # a uri set later is ignored, so set it now if it's ready
            self._set_prefetched_uri()
            GLib.idle_add(self.play_next, True)
            logger.info("Trying gapless playbck")
        else:
            logger.info("Ignoring about to finish event")

    def _next_given(self) -> bool:
        """Whether the pipeline already has the song that follows this one (it gets
        it about 3 s before this one ends)"""
        return self.handed_off_track is not None or (
            self.next_track is not None and self.next_track is self.gapless_request
        )

    def _has_next_track(self) -> bool:
        """Whether play_next will play a track after the current one"""
        return bool(
            self.tracks_to_play
            or (self.playing_track and self._repeat_type != RepeatType.NONE)
        )

    def _update_can_go_next(self) -> None:
        """Whether Next does something: a song still to play in the queue (the
        shuffled one with shuffle on), or the list starting again with repeat
        all"""
        self.can_go_next = bool(
            self.tracks_to_play
            or (self._repeat_type == RepeatType.LIST and self.playing_track)
        )
        self.notify("can-go-next")

    def _peek_next_track(self) -> Track | None:
        """Get the track that plays when the playing one ends, without removing it"""
        if self._repeat_type == RepeatType.SONG:
            return self.playing_track
        if self.shuffle:
            track_list = self._shuffled_tracks_to_play
        else:
            track_list = self._tracks_to_play
        if not track_list and self._repeat_type == RepeatType.LIST and not self.shuffle:
            # play_next starts the list again
            return (self._play_order or [self.playing_track])[0]
        return track_list[0] if track_list else None

    def _prefetch_next_track(self) -> None:
        """Fetch the stream of the next track in the background"""
        if self.next_track or self.handed_off_track or self.loading_gapless:
            return
        if not self._has_next_track():
            return
        track = self._peek_next_track()
        quality = utils.session.audio_quality
        if not track or (
            track.id == self.prefetch_id and quality == self.prefetch_quality
        ):
            return
        # Also again when the quality setting changed since it was fetched
        self.prefetched = None
        self.prefetch_id = track.id
        self.prefetch_quality = quality
        threading.Thread(target=self._prefetch_thread, args=(track, quality)).start()

    def _prefetch_thread(self, track: Track, quality: str) -> None:
        try:
            stream = utils.get_stream(track)
            utils.check_stream_quality(track, stream)
            manifest = stream.get_stream_manifest()
            if self.prefetch_id != track.id or self.prefetch_quality != quality:
                return  # the next track or the quality changed meanwhile
            self.prefetched = (track.id, stream, manifest, GLib.get_monotonic_time())
            logger.info(f"Prefetched stream: {track.id}")
        except Exception:
            logger.exception("Error prefetching track stream")

    def _set_prefetched_uri(self) -> None:
        """Set the uri of the next track from its prefetched stream, if any.

        Called from a streaming thread in about-to-finish.
        """
        prefetched = self.prefetched
        quality = self.prefetch_quality
        self.prefetched = None
        self.prefetch_id = None
        track = self._peek_next_track()
        if not prefetched or not track:
            return
        track_id, stream, manifest, fetched_at = prefetched
        # Stream urls expire an hour after they are fetched
        too_old = GLib.get_monotonic_time() - fetched_at > 30 * 60 * 1_000_000
        if track_id != track.id or too_old or quality != utils.session.audio_quality:
            return
        try:
            self.stream = stream
            self.manifest = manifest
            music_url = self._get_cached_or_stream_url(track, quality, gapless=True)
        except Exception:
            logger.exception("Error using prefetched stream")
            return
        self.playbin.set_property("uri", music_url)
        self.handed_off_track = track
        logger.info(f"Using prefetched stream: {music_url}")

    def play_next(self, gapless=False, skip=False):
        """Play the next track in the queue or playlist.

        Args:
            gapless: Only line the track up, to start without a gap when the
                playing one ends (from about-to-finish, about 3 s before that)
            skip: The user asked for the next track, so repeating one track
                doesn't apply: it's only for when the track ends
        """
        if gapless:
            self._line_up_next()
            return
        if self._repeat_type == RepeatType.SONG and not skip:
            if self.next_track:
                # Lined up to start again, but the pipeline didn't go on to it
                self.play_track(self.playing_track)
            else:
                self.seek(0)
                self.apply_replaygain_tags()
            return

        track = self._take_next()
        if track is None:
            # The music stops on this song: it isn't history until another starts
            self.pause()
            return
        self.play_track(track)

    def _take_next(self, leave: bool = True) -> Track | None:
        """Take the song that comes next off the queue, and move the current one
        to the history (unless leave is False). None when nothing comes next."""
        self._restart_ended_list()
        track_list = (
            self._shuffled_tracks_to_play if self.shuffle else self._tracks_to_play
        )
        if not self.tracks_to_play or not track_list:
            return None
        # Repeat all with one song: the same song again isn't history, as with
        # repeat one. It filled up with that song
        if leave and track_list[0] is not self._current_track():
            self._leave_playing_track()
        return track_list.pop(0)

    def _restart_ended_list(self) -> bool:
        """With repeat all, once the list has no songs left: the whole list again
        from its first song (the list's own order, not the history, which also
        holds what was played before it). After Clear on the queue, the list is
        only the current song."""
        if self.tracks_to_play or self._repeat_type != RepeatType.LIST:
            return False
        self._tracks_to_play = list(self._play_order) or (
            [self.playing_track] if self.playing_track else []
        )
        self._update_shuffle_queue()
        return True

    def _line_up_next(self) -> None:
        """Give the pipeline the song that comes next, about 3 s before the
        playing one ends, so it starts without a gap.

        Nothing else changes yet: the song stays in the queue, and the playing one
        out of the history, until it starts
        (_start_lined_up). They used to change here, so for a song's last
        seconds the lists were one song ahead of the music: "Play next" came
        second, and a click on a played song played the current one twice and
        lost the one lined up.
        """
        if self._loading_another():
            # Another song was asked for and replaces this one once it has loaded
            return
        if self.pipeline.get_state(0)[1] == Gst.State.NULL:
            # Stopped since it asked for the next song (_on_output_failed)
            return
        if self._repeat_type != RepeatType.SONG:
            if self._restart_ended_list():
                self.emit("next-songs-changed")
        track = self._peek_next_track()
        if track is not None:
            self.play_track(track, gapless=True)

    def _start_lined_up(self, track: Track) -> bool:
        """The song lined up for the gapless change starts: now it leaves the
        queue or the next songs and the song before it joins the history.

        Returns False when it isn't the song that comes next any more (since it
        was lined up, a song was queued, moved, removed or clicked, or shuffle or
        repeat changed). The pipeline can't be given another one by then, so
        the right one is played the direct way instead.
        """
        self.gapless_request = None
        if self._loading_another() or track is not self._peek_next_track():
            self.next_track = None
            self._play_instead_of_lined_up()
            return False
        if self._repeat_type != RepeatType.SONG:
            self._take_next()
        return True

    def _play_instead_of_lined_up(self) -> None:
        """The pipeline went on to the song that was lined up, which isn't the
        one that comes next any more: stop it and play the right one"""
        logger.info("The song lined up isn't the next one any more")
        if self._loading_another():
            # The song asked for plays once it has loaded; not this one until then
            self.pipeline.set_state(Gst.State.NULL)
        elif self._repeat_type == RepeatType.SONG:
            self.play_track(self.playing_track)
        elif self._has_next_track():
            self.play_next()
        else:
            # Nothing comes next any more: the music stops on the song that
            # ended, loaded again so that play starts it and not the one lined up
            self.pause()
            self.play_track(self.playing_track)

    def skip_hidden(self) -> None:
        """Leave out hidden tracks from what is left to play.

        Hidden tracks are the blocked ones, and AI-generated ones when they are
        set to be hidden. Removes them from the rest of the playing list and the
        played songs, and skips the playing track if it was just hidden, as the
        official apps do.
        """
        self._drop_hidden()

        if self.playing_track and utils.is_hidden_track(self.playing_track):
            has_next = (
                self._tracks_to_play
                or (self._repeat_type == RepeatType.LIST and self._play_order)
            )
            if self._repeat_type == RepeatType.SONG or not has_next:
                self.pause()
            else:
                self.play_next()
                # play_next adds the hidden track to the played songs
                self._drop_hidden()

        self._update_can_go_next()
        self.emit("song-added-to-queue")

    def _from_mixes(self, tracks: List[Track]) -> List[Track]:
        """Those of the songs to play that a mix, radio or autoplay put there, and
        not the user"""
        return [
            t
            for t in tracks
            if not self.is_added(t) and isinstance(self.source_of(t), (Mix, MixV2))
        ]

    def skip_regions(self) -> None:
        """Leave the songs of skipped regions out of what is left to play of a mix,
        radio or autoplay: the regions changed, or it wasn't known yet where some
        songs are from. The song playing, the one the list was started with and the
        songs added to the queue stay: the user asked for those."""
        if not regions.is_on():
            return
        request = self.list_request
        by_mix: dict = {}
        for track in self._from_mixes(self._tracks_to_play):
            by_mix.setdefault(self.source_of(track).id, []).append(track)

        def ask():
            for mix_id, tracks in by_mix.items():
                regions.fill_details(utils.session, mix_id, tracks)
            GLib.idle_add(drop)

        def drop():
            if request != self.list_request:
                return False
            skipped = {
                id(t)
                for t in self._from_mixes(self._play_order + self._tracks_to_play)
                if t is not self._current_track()
                and t is not self._started_with
                and regions.is_skipped(t)
            }
            if not skipped:
                return False
            for track_list in (
                self._tracks_to_play,
                self._shuffled_tracks_to_play,
                self._play_order,
            ):
                track_list[:] = [t for t in track_list if id(t) not in skipped]
            self.emit("next-songs-changed")
            self._on_upcoming_changed()
            # The song playing may be the last one now
            self._autoplay_if_ending()
            return False

        if any(regions.missing_details(tracks) for tracks in by_mix.values()):
            threading.Thread(target=ask, daemon=True).start()
        else:
            ask()

    def _autoplay_if_ending(self) -> None:
        """With autoplay on and repeat off, when the last song of the list starts,
        load its radio and add the songs not heard yet as the next songs, so the
        music goes on (and the change to them stays gapless)"""
        track = self.playing_track
        if (
            not self.autoplay
            or track is None
            or self._repeat_type != RepeatType.NONE
            or self.tracks_to_play  # the queue (the shuffled one too)
            or self._rest_request == self.list_request  # more songs are coming
            or self._autoplay_loading_for == track.id
        ):
            return
        self._autoplay_loading_for = track.id
        heard = {t.id for t in self.played_songs} | {track.id}
        heard_songs = {k for t in [*self.played_songs, track] for k in _same_song(t)}

        def new_song(t) -> bool:
            # A song's radio starts with the song, often from another release (the
            # single and the album): the same recording isn't played twice
            keys = _same_song(t)
            if t.id in heard or keys & heard_songs:
                return False
            heard_songs.update(keys)
            return True

        def load():
            try:
                mix = utils.get_track(track.id).get_radio_mix()
                songs = [
                    t
                    for t in utils.mix_tracks(mix)
                    if getattr(t, "available", True)
                    and not utils.is_hidden_track(t)
                    and not regions.is_skipped(t)
                    and new_song(t)
                ]
            except Exception:
                logger.exception(f"Could not load the radio of {track.id} for autoplay")
                mix, songs = None, []
            GLib.idle_add(add, mix, songs)

        def add(mix, songs):
            self._autoplay_loading_for = None
            # Only if the list still ends with this song
            if (
                not songs
                or self.playing_track is not track
                or self.tracks_to_play
                or self._repeat_type != RepeatType.NONE
            ):
                return False
            logger.info(f"Autoplay: {len(songs)} songs from the radio of {track.id}")
            for song in songs:
                self._autoplay_sources[song.id] = mix
            self._tracks_to_play.extend(songs)
            self._play_order.extend(songs)
            if self.shuffle:
                self._shuffled_tracks_to_play.extend(songs)
            self.tracks_to_play = (
                self._shuffled_tracks_to_play if self.shuffle else self._tracks_to_play
            )
            self._update_can_go_next()
            self.emit("next-songs-changed")
            return False

        threading.Thread(target=load, daemon=True).start()

    def _drop_hidden(self) -> None:
        for track_list in (
            self._tracks_to_play,
            self._shuffled_tracks_to_play,
            self.played_songs,
            self._play_order,
        ):
            track_list[:] = [
                track for track in track_list if not utils.is_hidden_track(track)
            ]

    def get_playing_source(self):
        """What the playing track was played from: an Album, Playlist, Mix or
        Artist, or something else (a track or a list) when it was played on its
        own"""
        return self.source_of(self.playing_track)

    def source_of(self, track: Track | None):
        """What the playing track, or the one asked for and still loading, is
        played from"""
        if track is not None and "_ht_source" in track.__dict__:
            # Back or the history went to a song played from something else, or
            # it was added to the queue from a list or on its own from its album
            # (_queued)
            source = track.__dict__["_ht_source"]
            return track if source is None else source
        if track is self.playing_track:
            return self.play_source
        # Not started yet: set_track hasn't made the radio autoplay added its source
        autoplay_source = self._autoplay_sources.get(track.id) if track else None
        return self.play_source if autoplay_source is None else autoplay_source

    def _current_track(self) -> Track | None:
        """The song the history and the next songs count as the current one: the
        one asked for while it loads, else the playing one. playing_track only
        changes once a song has loaded, so Next, Back or a click during that time
        took the old song as the current one again: it went to the history twice,
        or the song asked for was lost. They now act as if it had already started"""
        return self._asked_track or self.playing_track

    def _loading_another(self) -> bool:
        """Whether a song other than the playing one was asked for and is loading"""
        return (
            self._asked_track is not None
            and self._asked_track is not self.playing_track
        )

    def _remember_source(self, track: Track) -> None:
        """Keep what the current track is played from on it, for when Back or the
        history plays it again (None: on its own)"""
        if track is not self._current_track():
            return
        source = self.source_of(track)
        track.__dict__["_ht_source"] = None if source is track else source

    def _leave_playing_track(self) -> None:
        """The current song is about to be replaced by another: it joins the
        history"""
        current = self._current_track()
        if current is not None:
            self._add_to_history(current)

    def _add_to_history(self, track: Track) -> None:
        """Add a played song to the end of the history, keeping the last
        HISTORY_LIMIT"""
        self._remember_source(track)
        self.played_songs.append(track)
        del self.played_songs[: -HISTORY_LIMIT]

    def restore_history(self, entries: List[Tuple[Track, Any]]) -> None:
        """Put the history saved before a restart (songs with what they were
        played from) before the songs played since"""
        for track, source in entries:
            track.__dict__["_ht_source"] = source
        self.played_songs[:0] = [track for track, source in entries]
        del self.played_songs[: -HISTORY_LIMIT]
        self.can_go_prev = self._can_go_back()
        self.notify("can-go-prev")
        self.emit("history-changed")

    def play_previous(self):
        """Play the previous track or restart current track if near beginning."""
        # if not in the first 2 seconds of the track restart song (a song still
        # loading hasn't started: the position is the old song's)
        if not self._loading_another() and self.query_position() > 2 * Gst.SECOND:
            self.seek(0, fade=True)
            self.can_go_prev = self._can_go_back()
            # only notify when can't go to previous
            if not self.can_go_prev:
                self.notify("can-go-prev")
                GLib.timeout_add(2000, self.previous_timer_callback)
            return

        # Back goes to the song played before, whatever it was played from; the
        # current song comes next again, so Next returns to it
        if not self.played_songs:
            return
        track = self.played_songs.pop()
        current = self._current_track()
        if current:
            self._remember_source(current)
            track_list = (
                self._shuffled_tracks_to_play if self.shuffle else self._tracks_to_play
            )
            track_list.insert(0, current)
        self.play_track(track)

    def _can_go_back(self) -> bool:
        return bool(self.played_songs)

    def play_from_next_songs(self, index: int) -> None:
        """Play a song from the queue, as shown in the queue panel: the same as
        pressing Next until it. The songs before it are left out, also the ones
        the user added.
        """
        track_list = (
            self._shuffled_tracks_to_play if self.shuffle else self._tracks_to_play
        )
        if not 0 <= index < len(track_list):
            return
        # The skipped songs weren't played: they don't go to the history
        self._leave_playing_track()
        track = track_list[index]
        del track_list[: index + 1]
        # Clicking a song plays it, also when paused
        self.playing = True
        self.play_track(track)

    def play_from_start(self) -> None:
        """Play the current song again from its start, as clicking a song does
        anywhere else. After a list ends, that's the song that just finished."""
        if not self.playing_track:
            return
        self.seek(0, fade=True)
        if not self.playing:
            self.play()
        # The list ended on this song: with autoplay on, carry on from it
        self._autoplay_if_ending()

    def play_from_played_songs(self, index: int) -> None:
        """Go back to a song from the history: it plays now, and what came after it
        comes next again, in order (on song 5, clicking 2 plays 2, 3, 4, 5, 6...).
        The history is everything played, so it stays as it is. Each song keeps
        what it was played from."""
        if not 0 <= index < len(self.played_songs):
            return
        track = self.played_songs[index]
        heard_since = self.played_songs[index + 1 :]
        current = self._current_track()
        if current:
            heard_since.append(current)
        track_list = (
            self._shuffled_tracks_to_play if self.shuffle else self._tracks_to_play
        )
        rest = self._rest_of_list(track)
        if rest is None:
            rest = self._each_once(heard_since + track_list, track)
        if current is not track:
            # Clicking the song that's playing only starts it over
            self._leave_playing_track()
        track_list[:] = rest
        self.playing = True
        self.play_track(track)

    def _rest_of_list(self, track: Track) -> List[Track] | None:
        """What comes after a played song in the list that's playing, with the songs
        skipped since. None if it isn't from that list, or with shuffle on, when
        the order heard counts."""
        if self.shuffle:
            return None
        order = self._play_order
        place = next((i for i, t in enumerate(order) if t is track), None)
        if (
            place is None
            and not self.is_added(track)
            and self._same_list(track.__dict__.get("_ht_source"), self.play_source)
        ):
            # After a restart the history has its own copies of the songs
            place = next(
                (
                    i
                    for i, t in enumerate(order)
                    if t.id == track.id and not self.is_added(t)
                ),
                None,
            )
        return None if place is None else order[place + 1 :]

    def _each_once(self, tracks: List[Track], playing: Track) -> List[Track]:
        """The tracks without the playing one and without repeats: the history can
        have a song many times. Songs the user added, and those the list itself has
        more than once, only count as repeats if they're the very same entry."""
        in_list = [t.id for t in self._play_order if not self.is_added(t)]

        def key(track):
            if self.is_added(track) or in_list.count(track.id) > 1:
                return "entry", id(track)
            return "song", track.id

        seen = {key(playing)}
        once = []
        for track in tracks:
            if key(track) not in seen:
                seen.add(key(track))
                once.append(track)
        return once

    def previous_timer_callback(self):
        """Send a notify Event after 2s of the song playing"""
        self.can_go_prev = True
        self.notify("can-go-prev")

    def _continue_in_order(self) -> None:
        """Make the tracks after the current one, in the list's order, play next.

        Used when shuffle is turned off: the official apps carry on from the
        current track instead of going back to where the list was started.
        """
        playing = self.playing_track
        after = 1
        if playing and not self.is_added(playing) and self._in_play_order(playing):
            current = playing
        else:
            # A song added by hand plays, or Back went to a song from before the
            # list: continue after the last list song played
            current = next(
                (
                    t
                    for t in reversed(self.played_songs)
                    if not self.is_added(t) and self._in_play_order(t)
                ),
                None,
            )
            if current is None:
                # None played since a restart: from the list's next song on
                after = 0
                current = next(
                    (t for t in self.tracks_to_play if not self.is_added(t)), None
                )
        for position, track in enumerate(self._play_order):
            if track is current:
                rest = self._play_order[position + after :]
                self._tracks_to_play = [t for t in rest if t is not playing]
                return

    def _in_play_order(self, track: Track) -> bool:
        return any(t is track for t in self._play_order)

    def restore_shuffled_order(self, track_ids: List[str]) -> None:
        """Play the songs still to come in the shuffled order saved before a
        restart. Songs not in it were played already."""
        if not self.shuffle:
            return
        waiting = {}
        for track in self._shuffled_tracks_to_play:
            waiting.setdefault(str(track.id), []).append(track)
        order = [waiting[i].pop(0) for i in track_ids if waiting.get(i)]
        self._shuffled_tracks_to_play[:] = order
        self.tracks_to_play = self._shuffled_tracks_to_play
        self._update_can_go_next()
        self.emit("next-songs-changed")

    def _update_shuffle_queue(self):
        if self.shuffle:
            # Only the list's own songs: songs added by hand keep their place, so
            # Play next's song still plays next
            own = [t for t in self._tracks_to_play if not self.is_added(t)]
            random.shuffle(own)
            mixed = iter(own)
            self._shuffled_tracks_to_play = [
                t if self.is_added(t) else next(mixed) for t in self._tracks_to_play
            ]
            self.tracks_to_play = self._shuffled_tracks_to_play
        else:
            self.tracks_to_play = self._tracks_to_play

    @staticmethod
    def _queued(track: Track, source=None) -> Track:
        """A copy of a song the user adds to the queue, knowing what it's played
        from: the list it was added from (an album, playlist, mix, artist or My
        Tracks), or else its own album. "Playing from" shows it, and plays report
        it. A copy, so the song shown in that list isn't marked, and a song that is
        also in the queue already stays a separate entry."""
        queued = copy.copy(track)
        if source is None:
            source = getattr(track, "album", None)
        queued.__dict__["_ht_source"] = source
        queued.__dict__["_ht_added"] = True
        queued.__dict__["_ht_next"] = False
        return queued

    @staticmethod
    def is_added(track: Track | None) -> bool:
        """Whether the user added this song to the queue (Add to queue, Play next),
        rather than it coming from the list played"""
        return track is not None and track.__dict__.get("_ht_added", False)

    @property
    def playing_added_song(self) -> bool:
        """Whether the song playing is one the user added to the queue"""
        return self.is_added(self.playing_track)

    def saved_songs(self) -> Tuple[Track | None, bool, bool, List[SavedSong]]:
        """What to save to have the same queue after a restart.

        Returns:
            The song of the list played to bring the list back at: the one
                playing, or else the next one, or the last one when it's over
            Whether the playing song isn't that one, but the first of the others
            Whether the list is over, so none of its songs are still to come
            The songs the list doesn't bring back, see restore_added
        """
        own = {id(t) for t in self._play_order if not self.is_added(t)}
        loop = {}
        before = 0
        for position, track in enumerate(self._play_order):
            if id(track) in own:
                before += 1
            else:
                loop[id(track)] = (before, position)

        def saved(track, place):
            source = track.__dict__.get("_ht_source")
            return SavedSong(track, source, place, loop.get(id(track)))

        playing = self._current_track()
        others = playing is not None and id(playing) not in own
        songs = []
        if others:
            self._remember_source(playing)
            songs.append(saved(playing, None))
        before = 0
        for track in self.tracks_to_play:
            if id(track) in own:
                before += 1
            else:
                songs.append(saved(track, before))
        kept = {id(song.track) for song in songs}
        songs += [
            saved(t, None)
            for t in self._play_order
            if id(t) not in own and id(t) not in kept
        ]
        if not others:
            return playing, False, False, songs
        coming = next((t for t in self.tracks_to_play if id(t) in own), None)
        if coming is not None:
            return coming, True, False, songs
        last = next((t for t in reversed(self._play_order) if id(t) in own), None)
        return last, True, True, songs

    def restore_added(
        self, entries: List[SavedSong], playing: bool, over: bool = False
    ) -> None:
        """Put back the songs the list played doesn't bring back after a restart
        (see saved_songs), each where it was in the queue and in what repeat all
        repeats.

        Args:
            entries: The songs
            playing: The first one was the song playing, so it plays again and the
                list's current song comes first in the queue
            over: The list was over, so none of its songs come
        """
        songs = [SavedSong(*entry) for entry in entries]
        songs = [s._replace(track=self._queued(s.track, s.source)) for s in songs]
        added = [(s.track, s.place) for s in songs]
        if over:
            self._tracks_to_play.clear()
            self._shuffled_tracks_to_play.clear()
        if playing and added:
            first = added.pop(0)[0]
            # At start the list's song was only just asked for and hasn't loaded:
            # it's the one that comes after the added song
            current = self._current_track()
            if current is not None and not over:
                self._insert_upcoming([current], 0, in_order=False)
            self.play_track(first)
        added = [(track, place) for track, place in added if place is not None]
        active = self._shuffled_tracks_to_play if self.shuffle else self._tracks_to_play
        # In order of place, so each lands where it was, after any added before it
        for track, place in sorted(added, key=lambda entry: entry[1]):
            index, own = 0, 0
            while index < len(active) and (
                own < place or self.is_added(active[index])
            ):
                own += not self.is_added(active[index])
                index += 1
            self._insert_upcoming([track], index)
        if all(song.loop is not False for song in songs):
            own = [t for t in self._play_order if not self.is_added(t)]
            order = []
            taken = 0
            for song in sorted((s for s in songs if s.loop), key=lambda s: s.loop):
                order += own[taken : song.loop[0]]
                taken = max(taken, song.loop[0])
                order.append(song.track)
            self._play_order = order + own[taken:]
        self._on_upcoming_changed()

    def add_to_queue(self, track, source=None):
        """Add a song to the end of the queue.

        Args:
            track: The Track object to add to the queue
            source: What it was added from, see _queued
        """
        self.add_tracks_to_queue([track], False, source)

    def add_next(self, track, source=None):
        """Add a song to the start of the queue, to play after the current one.

        Args:
            track: The Track object to play next
            source: What it was added from, see _queued
        """
        self.add_tracks_to_queue([track], True, source)

    def add_tracks_to_queue(
        self, tracks: List[Track], next_up: bool = False, source=None
    ) -> None:
        """Add several songs to the queue in their order: at its end, or at its
        start with next_up (a whole album or playlist, #259)"""
        tracks = [self._queued(track, source) for track in tracks]
        if next_up:
            for track in tracks:
                track.__dict__["_ht_next"] = True
            self._insert_upcoming(tracks, 0)
            self._on_upcoming_changed()
        else:
            self.append_added(tracks)

    def append_added(self, tracks: List[Track]) -> None:
        """Put songs added by hand (from _queued) at the end of the queue: after
        the list, before the songs autoplay added after it (a radio's worth, so
        they'd have played after all of those)"""
        lists = [self._tracks_to_play, self._play_order]
        if self.shuffle:
            lists.append(self._shuffled_tracks_to_play)
        for order in lists:
            end = next(
                (
                    i
                    for i, t in enumerate(order)
                    if not self.is_added(t) and t.id in self._autoplay_sources
                ),
                len(order),
            )
            order[end:end] = tracks
        self._on_upcoming_changed()

    def _after_list(self, order: List[Track]) -> int:
        """Where the list's own songs end in order: after its last one (and the
        ones that play next), before the songs added by hand at the end"""
        end = len(order)
        while (
            end
            and self.is_added(order[end - 1])
            and not order[end - 1].__dict__.get("_ht_next")
        ):
            end -= 1
        return end

    def _insert_upcoming(self, tracks: List[Track], index: int, in_order=True) -> None:
        """Put songs into the queue at index (as shown, the shuffled one with
        shuffle on), and into the list's own order so turning shuffle off or
        repeating all keeps them (in_order False: they're in it already)"""
        active = self._shuffled_tracks_to_play if self.shuffle else self._tracks_to_play
        index = max(0, min(index, len(active)))
        active[index:index] = tracks
        if not self.shuffle:
            if in_order:
                self._keep_next_songs_order()
            return
        if not in_order:
            return
        # At the start of the queue: right after the current song once shuffle is
        # turned off; anywhere else, at the end
        current = self._current_track()
        place = len(self._play_order)
        if index == 0:
            place = next(
                (i + 1 for i, t in enumerate(self._play_order) if t is current), place
            )
        self._play_order[place:place] = tracks
        start = 0 if index == 0 else len(self._tracks_to_play)
        self._tracks_to_play[start:start] = tracks

    def load_rest_of_list(self, function: Callable, start: int) -> None:
        """Line up the songs of the list just started that aren't loaded yet, once
        TIDAL gives them. The music starts meanwhile.

        Args:
            function: gives the list's songs, with limit and offset arguments
            start: how many of them are loaded already
        """
        request = self._rest_request = self.list_request

        def fetch():
            rest = []
            last = None
            try:
                while len(rest) < MAX_REST and request == self.list_request:
                    page = function(limit=REST_PAGE, offset=start + len(rest))
                    ids = [getattr(item, "id", None) for item in page or []]
                    # The same songs again: not a list that loads in parts
                    if not ids or ids == last:
                        break
                    last = ids
                    rest.extend(page)
            except TypeError:
                pass  # not a list that loads in parts
            except Exception:
                logger.exception("Couldn't get the rest of the list to play")
            GLib.idle_add(self.add_rest_of_list, rest, request)

        threading.Thread(target=fetch, daemon=True).start()

    def add_rest_of_list(self, tracks: List[Track], request: int) -> None:
        """Add the songs of the list being played that weren't loaded yet when
        one of its songs was clicked (a long playlist shows its first songs and
        loads more while scrolling), so the whole list plays, as with Play.

        Args:
            tracks: the songs after the ones the list was started with
            request: list_request right after the list was started: dropped if
                something else was started since
        """
        if request != self.list_request:
            return
        self._rest_request = None
        tracks = utils.filter_ai_items(tracks)
        if not tracks:
            # The song playing may be the last one after all
            self._autoplay_if_ending()
            return
        self.id_list.extend(track.id for track in tracks)
        # Before the songs added by hand meanwhile, which go after the list
        for order in (self._tracks_to_play, self._play_order):
            end = self._after_list(order)
            order[end:end] = tracks
        if self.shuffle:
            # Shuffled in among the others still to play
            for track in tracks:
                self._shuffled_tracks_to_play.insert(
                    random.randint(0, self._after_list(self._shuffled_tracks_to_play)),
                    track,
                )
        self.tracks_to_play = (
            self._shuffled_tracks_to_play if self.shuffle else self._tracks_to_play
        )
        self.emit("next-songs-changed")
        self._on_upcoming_changed()

    def remove_from_next_songs(self, index: int) -> None:
        """Remove a track from the rest of the playing list, as shown in the queue"""
        if self._take_next_song(index) is None:
            return
        self._update_can_go_next()
        self._on_upcoming_changed()

    def _take_next_song(self, index: int) -> Track | None:
        """Take a track out of the rest of the playing list, as shown in the queue"""
        track_list = (
            self._shuffled_tracks_to_play if self.shuffle else self._tracks_to_play
        )
        if not 0 <= index < len(track_list):
            return None
        track = track_list.pop(index)
        # Also from the other orders of the list, so it doesn't come back when
        # shuffle is turned off
        for other in (self._tracks_to_play, self._shuffled_tracks_to_play, self._play_order):
            if other is track_list:
                continue
            for position, t in enumerate(other):
                if t is track:
                    del other[position]
                    break
        return track

    def _keep_next_songs_order(self) -> None:
        """Have turning shuffle off continue from the order shown now"""
        upcoming = {id(t) for t in self._tracks_to_play}
        self._play_order = [
            t for t in self._play_order if id(t) not in upcoming
        ] + self._tracks_to_play

    def clear_next_songs(self) -> None:
        """Empty the queue. The current song keeps playing."""
        self._tracks_to_play.clear()
        self._shuffled_tracks_to_play.clear()
        # Nothing to continue from when shuffle is turned off; repeat all then
        # repeats the current song, all that is left of the list
        self._play_order = []
        self._update_can_go_next()
        self._on_upcoming_changed()

    def move_in_next_songs(self, index: int, new_index: int) -> None:
        """Move a track to another place in the rest of the playing list.

        With shuffle on this changes the shuffled order only, and turning shuffle
        off goes back to the list's order. Without shuffle the new order is kept,
        also when shuffle is turned on and off again.

        Args:
            index: Where the track is now, as shown in the queue
            new_index: Where it goes, counted without the track itself
        """
        track_list = (
            self._shuffled_tracks_to_play if self.shuffle else self._tracks_to_play
        )
        if not 0 <= index < len(track_list):
            return
        track = track_list.pop(index)
        track_list.insert(max(0, min(new_index, len(track_list))), track)
        if not self.shuffle:
            self._keep_next_songs_order()
        self._on_upcoming_changed()

    def _on_upcoming_changed(self) -> None:
        """The tracks to play next changed: fetch the new next track early instead"""
        if self.prefetch_id is not None:
            track = self._peek_next_track()
            if not track or track.id != self.prefetch_id:
                self.prefetch_id = None
                self.prefetched = None
                if track:
                    self._prefetch_next_track()
        self._update_can_go_next()
        self.emit("song-added-to-queue")

    def query_volume(self):
        """Get the current playback volume.

        Returns:
            float: Current volume level (0.0 to 1.0), adjusted for quadratic scaling if enabled
        """
        if self.renderer:
            return self.remote_volume
        volume = self.playbin.get_property("volume")
        if self.quadratic_volume:
            return volume ** (1 / 2)
        return volume

    def change_volume(self, value):
        """Set the playback volume.

        Args:
            value (float): Volume level (0.0 to 1.0), will be squared if quadratic volume is enabled
        """
        if self.renderer:
            # The device's own volume, which has its own curve
            self.remote_volume = value
            self._send_remote_volume(self.renderer, round(value * 100))
        elif self.quadratic_volume:
            self.playbin.set_property("volume", value**2)
        else:
            self.playbin.set_property("volume", value)
        self.emit("volume-changed", value)

    def _update_slider_callback(self):
        """Update playback slider and duration."""
        if not self.duration:
            logger.warning("Duration missing, trying again")
            self.duration = self.query_duration()
        if not self.renderer:
            if self.gapless_enabled and self.duration:
                if self.duration - self.query_position() < 30 * Gst.SECOND:
                    self._prefetch_next_track()
            self._check_stream_stuck()
        self.emit("update-slider")
        if not self.playing:
            # Returning False removes the timer. While it keeps running, keep its id
            # so the next play() or track start replaces it instead of adding another
            self.update_timer = None
        return self.playing

    def _check_stream_stuck(self) -> None:
        """Continue from the music cache if the stream of the playing track is stuck.

        E.g. the internet went out: the track may have been cached in the meantime.
        """
        position = self.query_position(-1)
        now = time.monotonic()
        if not self.playing or position != self.last_position:
            self.last_position = position
            self.position_stuck_since = now
            return
        # During a gapless change the next track is loading, also when the track
        # already ended before it was ready
        if now - self.position_stuck_since < 3 or self.next_track or self.reached_eos:
            return
        cached_music = self._cached_music_path(self.playing_track)
        uri = self.playbin.get_property("current-uri") or ""
        if not cached_music or uri == self.cached_uri(cached_music):
            return

        self.position_stuck_since = now
        if position <= 0 and self.last_seek_position is not None:
            # Stuck right after a seek, before anything could be downloaded
            position = self.last_seek_position
        duration = self.query_duration()
        if duration and position > 0:
            self.seek_after_sink_reload = position / duration
        logger.warning("Stream stuck, continuing from the music cache")
        self._play_track_url(self.playing_track, self.cached_uri(cached_music))

    def query_duration(self):
        """Get the duration of the current track.

        Returns:
            int: Duration in nanoseconds, or 0 if query failed
        """
        if self.renderer:
            return int(self.remote_duration * Gst.SECOND)
        if self.released_at:
            return self.released_at[1]
        success, duration = self.playbin.query_duration(Gst.Format.TIME)
        return duration if success else 0

    def query_position(self, default=0) -> int | None:
        """Get the current playback position.

        Args:
            default (int): Default value to return if query fails (default: 0)

        Returns:
            int: Position in nanoseconds, or default value if query failed
        """
        if self.renderer:
            return int(self.remote_position * Gst.SECOND)
        if self.released_at:
            return self.released_at[0]
        if self._seek_waiting is not None:
            return self._seek_waiting
        success, position = self.playbin.query_position(Gst.Format.TIME)
        if not success and self.seek_after_sink_reload and not self.playing:
            # Not started yet: where play will start it
            return int(self.seek_after_sink_reload * self.duration)
        return position if success else default

    def seek(self, seek_fraction, accurate=False, fade=False) -> bool:
        """Seek to a position in the current track.

        Args:
            seek_fraction (float): Position as a fraction of total duration (0.0 to 1.0)
            accurate (bool): Seek to the exact position instead of the nearest
                keyframe, which can be seconds earlier in a stream
            fade: fade the music out first (when the user jumps), if turned on

        Returns:
            bool: False if the pipeline refused the seek
        """
        self._cancel_waiting_seek()
        old_position = self.query_position(default=0)
        duration = self.query_duration()
        position = int(seek_fraction * duration)
        # A stream seeked to its very end can stop without ever ending, so land a
        # second before it: the song then ends and the next one starts as usual
        position = min(position, max(duration - Gst.SECOND, 0))
        if self.renderer:
            self.remote_position = position / Gst.SECOND
            if self._remote_held or self._remote_resume_at:
                # Not playing there yet: play starts it from here
                self._remote_resuming = None
                self._remote_resume_at = self.remote_position
            else:
                self._remote_resuming = (self.remote_position, time.monotonic() + 8)
                self._send_remote_seek(self.renderer, self.remote_position)
            self.emit("seeked", old_position / Gst.SECOND, position / Gst.SECOND)
            return True
        if self.released_at:
            # Paused without the sound card: play() continues from here
            self.released_at = (position, self.released_at[1])
            self.emit("seeked", old_position / Gst.SECOND, position / Gst.SECOND)
            return True
        result, state, _pending = self.pipeline.get_state(0)
        if state == Gst.State.NULL or (
            self.seek_after_sink_reload and result == Gst.StateChangeReturn.ASYNC
        ):
            # Loaded but not started yet (after a restart, Next while paused):
            # there is nothing to seek in, so play starts the song there. Or on its
            # way to the place it goes on from: it goes to this one instead
            self.seek_after_sink_reload = seek_fraction
            # The pipeline doesn't know the song's length yet: self.duration does
            position = int(seek_fraction * self.duration)
            self.emit("seeked", old_position / Gst.SECOND, position / Gst.SECOND)
            return True
        if fade and (wait := self._fade_before_skip()):
            self._seek_waiting = position
            self._seek_wait_timer = GLib.timeout_add(
                wait, self._seek_after_fade, seek_fraction, accurate
            )
            return True
        if self._next_given():
            # The pipeline already has the next song (it's given about 3 s before
            # this one ends), and a seek makes it go on to that song at once: Back
            # or the slider in a song's last seconds started the next song. Load
            # this one again instead, without the next, and continue from there
            logger.info("Seek with the next song lined up: loading the song again")
            self.next_track = None
            self.gapless_request = None
            self.handed_off_track = None
            self.pipeline.set_state(Gst.State.NULL)
            self.seek_after_sink_reload = seek_fraction
            self.play_track(self.playing_track)
            return True
        flags = Gst.SeekFlags.ACCURATE if accurate else Gst.SeekFlags.KEY_UNIT
        self.last_seek_position = position
        self._note_jump(position, duration)
        self._song_ended = False
        done = self.playbin.seek_simple(
            Gst.Format.TIME, Gst.SeekFlags.FLUSH | flags, position
        )
        self.emit("seeked", old_position / Gst.SECOND, position / Gst.SECOND)

        if self.discord_rpc_enabled and self.playing:
            discord_rpc.set_activity(self.playing_track, position // 1_000_000_000)
        return done

    def _seek_after_fade(self, seek_fraction: float, accurate: bool) -> bool:
        self._seek_wait_timer = None
        self.seek(seek_fraction, accurate)
        return False

    def set_renderer(self, renderer: "dlna.Renderer | cast.CastDevice | None") -> None:
        """Play on a DLNA or Google Cast device, or on this computer with None.

        The playing track continues at the same position on the new output.
        """
        if renderer == self.renderer:
            return
        position = self.query_position() / Gst.SECOND if self.playing_track else 0
        self._cancel_waiting_seek()
        old = self.renderer
        self._remote_token += 1
        self._remote_resume_at = 0.0
        self._remote_held = None
        if old:
            self._remote_command(old.stop)
            if isinstance(old, cast.CastDevice):
                self._remote_command(old.close)
        else:
            self._cancel_release()
            self.released_at = None
            self.next_track = None
            self.handed_off_track = None
            self.pipeline.set_state(Gst.State.NULL)
        if renderer and not self._media_server:
            # Files left from an earlier run
            shutil.rmtree(Path(utils.CACHE_DIR, "dlna"), ignore_errors=True)
            self._media_server = dlna.MediaServer()
        self.renderer = renderer
        self.remote_sent = None
        # Until the device has the song, the slider stays where the song is here
        self.remote_position = position
        logger.info(f"Playing on {renderer.name if renderer else 'this computer'}")
        self.emit("renderer-changed")
        if renderer:
            # Unavailable until the device says its volume, so the slider can't send
            # this computer's level to it first
            self.volume_available = False
            self._remote_volume_set_at = 0.0
            self._remote_command(self._read_remote_volume, renderer)
        else:
            self.volume_available = True
            self.emit("volume-changed", self.query_volume())
            self._remove_remote_files([])
        if not self.playing_track:
            return
        if renderer:
            self._play_remote(self.playing_track, position, switching=True)
        else:
            if self.playing_track.duration:
                self.seek_after_sink_reload = position / self.playing_track.duration
            self.play_track(self.playing_track)

    def stop_device(self, timeout: float = 3) -> None:
        """Stop the device playing, as the app quits: its song comes from this
        computer, so it would cut out with an error a little later. Waits at most
        timeout seconds, so a device that doesn't answer can't hold up quitting"""
        renderer = self.renderer
        if not renderer:
            return

        def stop():
            try:
                renderer.stop()
            except Exception as e:
                logger.warning(f"Couldn't stop {renderer.name}: {e}")
            if isinstance(renderer, cast.CastDevice):
                renderer.close()

        thread = threading.Thread(target=stop, daemon=True)
        thread.start()
        thread.join(timeout)

    def _send_remote_seek(self, renderer, seconds: float) -> None:
        """Seek on the device, only to the newest position: dragging the slider
        makes dozens of seeks a second, and a device answering each in turn
        played bits of every one of them"""
        with self._remote_volume_lock:
            self._remote_seek_target = (renderer, seconds)
            if self._remote_seeking:
                return
            self._remote_seeking = True
        self._remote_command(self._run_remote_seeks)

    def _run_remote_seeks(self) -> None:
        try:
            while True:
                # At most one seek every SEEK_SPACING: each one breaks up the sound
                # (Kodi took all 30 seeks of a fast drag). A single seek goes at once,
                # and the newest position is the one sent
                wait = self._remote_seek_sent_at + SEEK_SPACING - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
                with self._remote_volume_lock:
                    target = self._remote_seek_target
                    self._remote_seek_target = None
                    if target is None:
                        self._remote_seeking = False
                        return
                renderer, seconds = target
                if renderer is self.renderer:
                    renderer.seek(seconds)
                    self._remote_seek_sent_at = time.monotonic()
        finally:
            with self._remote_volume_lock:
                self._remote_seeking = False

    def _send_remote_volume(self, renderer, volume: int) -> None:
        """Send the volume to the device, only the newest one: a device can take a
        second to answer each change, so sending every step of a drag or of the
        buttons one after another left it far behind"""
        with self._remote_volume_lock:
            self._remote_volume_target = (renderer, volume)
            if self._remote_volume_sending:
                return
            self._remote_volume_sending = True
            self._remote_volume_pending += 1
        self._remote_command(self._set_remote_volume)

    def _set_remote_volume(self) -> None:
        try:
            while True:
                with self._remote_volume_lock:
                    target = self._remote_volume_target
                    self._remote_volume_target = None
                    if target is None:
                        self._remote_volume_sending = False
                        return
                renderer, volume = target
                if renderer is self.renderer:
                    renderer.set_volume(volume)
        finally:
            with self._remote_volume_lock:
                self._remote_volume_sending = False
                self._remote_volume_set_at = time.monotonic()
                self._remote_volume_pending -= 1

    def _read_remote_volume(self, renderer) -> None:
        volume = None
        try:
            volume = renderer.get_volume()
        finally:
            if volume is None:
                logger.info(f"No volume from {renderer.name}, the slider is off")
            GLib.idle_add(
                self._on_remote_volume, renderer, volume, time.monotonic(), True
            )

    def _on_remote_volume(
        self, renderer, volume: int | None, read_at: float, first=False
    ) -> bool:
        """Show the device's volume, read at read_at (None: it has none)"""
        if renderer != self.renderer:
            return False
        if volume is None:
            self.volume_available = False
            return False
        if not first and (
            self._remote_volume_pending or read_at - self._remote_volume_set_at < 2
        ):
            # Read before a volume being sent had reached it. Not the first reading
            # after a switch: nothing was sent to this device yet, and a change still
            # on its way to the previous one kept the slider at that one's level
            self.volume_available = True
            return False
        changed = abs(volume / 100 - self.remote_volume) > 0.005
        self.remote_volume = volume / 100
        self.volume_available = True
        if changed or first:
            self.emit("volume-changed", self.remote_volume)
        return False

    def _resume_remote(self) -> None:
        """Play was pressed while on a device: continue the track there, after
        giving it to the device if it was changed to while paused"""
        renderer, token = self.renderer, self._remote_token
        held, self._remote_held = self._remote_held, None
        resume_at, self._remote_resume_at = self._remote_resume_at, 0.0
        if held:
            self._remote_sent_from = resume_at
        if held or resume_at:
            # The slider stays there until the device gets there
            self._remote_resuming = (resume_at, time.monotonic() + 15)

        def resume():
            if held:
                if token != self._remote_token:
                    return
                try:
                    held()
                except Exception as e:
                    logger.exception("Couldn't play on the DLNA device")
                    answered = isinstance(e, (dlna.Refused, cast.Refused))
                    GLib.idle_add(self._remote_failed, renderer, token, answered)
                    return
            renderer.play()
            if resume_at:
                renderer.seek_when_playing(resume_at)

        self._remote_command(resume)

    def _remote_command(self, function, *args) -> None:
        def run():
            try:
                function(*args)
            except Exception as e:
                logger.warning(f"DLNA device: {e}")

        self._remote_commands.submit(run)

    def _play_remote(self, track: Track, position: float = 0, switching=False) -> None:
        self._remote_token += 1
        # The newest track asked for: getting an earlier one ready stops
        self._remote_wanted = track
        self._remote_resuming = None
        self._remote_held = None
        # Where the song was when it was sent, for going back if the device can't
        # get it (it may still report a position of its own)
        self._remote_sent_from = position
        threading.Thread(
            target=self._remote_load,
            args=(self.renderer, track, position, self._remote_token, switching),
            daemon=True,
        ).start()

    def _remote_load(self, renderer, track, position, token, switching) -> None:
        """Get a track ready and send it to the device"""
        try:
            audio_format = self._remote_format(renderer)
            path = self._prepare_remote_file(
                track,
                audio_format,
                # Skipped past (Next pressed again): stop, so the song wanted
                # gets the connection and the processor. Also when the device was
                # left: the file would only stay behind
                cancelled=lambda: (
                    self._remote_wanted is not track or self.renderer is not renderer
                ),
            )
            if token != self._remote_token:
                return
            sent = {"track": track, "format": audio_format, **dlna.file_details(path)}
            stream = self._remote_streams.pop(str(track.id), None)
            if stream is None:
                try:
                    stream = utils.get_stream(track)
                except Exception:
                    logger.warning(f"Couldn't get the stream info of {track.id}")
            if stream is not None:
                sent["stream"] = stream
                sent["manifest"] = stream.get_stream_manifest()
            url = self._media_server.add(
                path, audio_format.mime, renderer.host, audio_format.extension
            )
            cover_url = self._remote_cover_url(renderer, track)

            def send():
                self._remote_loaded_at = time.monotonic()
                self._remote_url = url
                renderer.load(url, audio_format.mime, track, cover_url)
                self._remote_given = token

            def load():
                if token != self._remote_token:
                    return True
                if not switching and not self.playing:
                    # Paused: the device gets the track when play is pressed
                    # (_resume_remote). Given it now, some play a moment of it
                    # before they can be paused (Kodi), and they refuse a seek in
                    # a track they haven't started, so a slider drag was lost
                    return False
                send()
                if self.playing:
                    renderer.play()
                    if position > 1:
                        renderer.seek_when_playing(position)
                return True

            held = None if self._remote_commands.submit(load).result() else send
        except dlna.Cancelled:
            logger.info(f"Stopped getting {track.id} ready: skipped past")
            return
        except Exception as e:
            logger.exception("Couldn't play on the DLNA device")
            # It answered (refused the track) rather than not answering at all
            answered = isinstance(e, (dlna.Refused, cast.Refused))
            GLib.idle_add(self._remote_failed, renderer, token, answered)
            return
        GLib.idle_add(
            self._remote_started,
            renderer,
            track,
            position,
            token,
            switching,
            sent,
            held,
        )

    def _remote_cover_url(self, renderer, track) -> str | None:
        """The album cover's address for the device, which can't open files here"""
        album = getattr(track, "album", None)
        if not album:
            return None
        try:
            cover = utils.get_image_url(album, 640)
        except Exception:
            logger.warning(f"Couldn't get the cover of {track.id} for the device")
            return None
        if not cover or not Path(cover).is_file():
            return None
        return self._media_server.add_cover(Path(cover), renderer.host)

    def _remote_started(
        self, renderer, track, position, token, switching, sent=None, held=None
    ) -> bool:
        if token != self._remote_token:
            return False
        self._remote_held = held
        self.remote_sent = sent
        if sent and not (switching and track is self.playing_track):
            # What the quality label shows: this song, not the last one played here
            self.stream, self.manifest = sent.get("stream"), sent.get("manifest")
        self.emit("remote-format-changed")
        self.remote_position = position
        self.remote_duration = float(track.duration or 0)
        self._remote_resume_at = position if not self.playing and position > 1 else 0.0
        if switching and track is self.playing_track:
            # The same play, only on another output
            self.duration = self.query_duration()
        else:
            self.set_track(track)
        if self._remote_held and self.playing:
            # Play was pressed while the track was got ready
            self._resume_remote()
        if self.playing and self.discord_rpc_enabled:
            discord_rpc.set_activity(track, position)
        if self.update_timer:
            GLib.source_remove(self.update_timer)
        self.update_timer = GLib.timeout_add(1000, self._update_slider_callback)
        threading.Thread(
            target=self._poll_remote, args=(renderer, token), daemon=True
        ).start()

        # Get the next track ready, so it starts without waiting
        audio_format = self._remote_format(renderer, ask=False)
        keep = [self._remote_file_path(track, audio_format)]
        next_track = self._peek_next_track()
        if next_track and next_track is not track:
            keep.append(self._remote_file_path(next_track, audio_format))
            threading.Thread(
                target=self._prepare_next_remote_file,
                args=(next_track, audio_format, renderer),
                daemon=True,
            ).start()
        self._remove_remote_files(keep)
        return False

    def _remove_remote_files(self, keep: list[Path]) -> None:
        """Delete the songs got ready for the device, but those in keep. Also the
        ones got ready as the next song and never sent, when another song was
        picked: the media server doesn't know those, and they stayed on disk"""
        if self._media_server:
            self._media_server.remove_all_but(keep)
        dlna.remove_prepared(Path(utils.CACHE_DIR, "dlna"), keep)

    def _remote_failed(self, renderer, token, answered=False) -> bool:
        if token == self._remote_token:
            if answered and not self._remote_reached(renderer):
                # It refused the track without fetching it: often it couldn't
                self._show_unreachable(renderer)
                self.remote_position = self._remote_sent_from
            else:
                utils.send_toast(_("Couldn't play on {}").format(renderer.name), 5)
            self._back_to_this_computer(renderer, self.playing)
        return False

    def _remote_reached(self, renderer) -> bool:
        """Whether the device fetched the track from this computer since it was
        sent. Never: a firewall, or the device is on another network"""
        loaded_at, url = self._remote_loaded_at, self._remote_url
        if loaded_at is None or url is None or self._media_server is None:
            return True
        return self._media_server.fetched_since(url, loaded_at)

    def _remote_unreachable(self, renderer, token) -> bool:
        if token == self._remote_token:
            logger.warning(f"{renderer.name} fetched nothing from this computer")
            self.remote_position = self._remote_sent_from
            self._remote_command(renderer.stop)
            self._show_unreachable(renderer)
            self._back_to_this_computer(renderer, self.playing)
        return False

    def _show_unreachable(self, renderer) -> None:
        toast = Adw.Toast(
            title=_("{} couldn't reach this computer. A firewall may be blocking it").format(
                renderer.name
            ),
            button_label=_("Help"),
            timeout=10,
            use_markup=False,
        )
        toast.connect(
            "button-clicked",
            lambda *_: Gio.AppInfo.launch_default_for_uri(dlna.HELP_URL, None),
        )
        utils.toast_overlay.add_toast(toast)

    def _poll_remote(self, renderer, token) -> None:
        """Follow the position on the device, play the next track at the end, and
        step back when another app takes the device over"""
        was_playing = False
        # Kodi starts a loaded track by itself, also when it was loaded paused
        settle_until = time.monotonic() + dlna.LOAD_GRACE
        # When the device was told to play this track, to check it fetched it
        play_sent_at = self._remote_loaded_at if self.playing else None
        reach_checked = False
        # Asking for its volume again when the first answer failed (the slider is
        # off until then): Kodi sometimes drops a request right after a switch
        volume_tries, volume_tried_at = 0, time.monotonic()
        answered_at = time.monotonic()
        # Since when the device is stopped though told to play, before it ever played
        stopped_since = None
        while token == self._remote_token:
            try:
                position, duration = renderer.get_position()
                state = renderer.get_state()
            except Exception as e:
                logger.warning(f"DLNA device not answering: {e}")
                if time.monotonic() - answered_at > GONE_AFTER:
                    # Switched off or gone from the network: High Tide showed it
                    # playing for good, with the slider stuck
                    GLib.idle_add(self._remote_gone, renderer, token)
                    return
                time.sleep(2)
                continue
            answered_at = time.monotonic()
            if token != self._remote_token:
                return
            if (
                not self.volume_available
                and volume_tries < 5
                and time.monotonic() - volume_tried_at > 3
            ):
                volume_tries += 1
                volume_tried_at = time.monotonic()
                try:
                    volume = renderer.get_volume()
                except Exception as e:
                    logger.debug(f"Still no volume from {renderer.name}: {e}")
                else:
                    if volume is not None:
                        logger.info(f"Got the volume of {renderer.name} after all")
                        GLib.idle_add(
                            self._on_remote_volume,
                            renderer,
                            volume,
                            time.monotonic(),
                            True,
                        )
            elif self.volume_available:
                # Follows changes made on the device itself or by another app
                read_at = time.monotonic()
                try:
                    volume = renderer.get_volume()
                except Exception as e:
                    logger.debug(f"Couldn't read the device's volume: {e}")
                else:
                    GLib.idle_add(self._on_remote_volume, renderer, volume, read_at)
            if state == "TAKEN_OVER":
                GLib.idle_add(self._remote_taken_over, renderer, token)
                return
            if state == "CLOSED":
                GLib.idle_add(self._remote_closed, renderer, token)
                return
            if state == "ERROR":
                # It took the track and couldn't play it (a format it doesn't
                # play): High Tide showed it playing for good, with no message
                logger.warning(f"{renderer.name} couldn't play the track")
                GLib.idle_add(self._remote_failed, renderer, token, True)
                return
            if not reach_checked and self.playing:
                play_sent_at = play_sent_at or time.monotonic()
                if time.monotonic() - play_sent_at > dlna.REACH_TIMEOUT:
                    reach_checked = True
                    # Not by its state: some devices (gmrender) say PLAYING even
                    # when they couldn't fetch the song
                    if not self._remote_reached(renderer):
                        GLib.idle_add(self._remote_unreachable, renderer, token)
                        return
            if (
                state == "PLAYING"
                and not self.playing
                and time.monotonic() < settle_until
            ):
                logger.info(f"{renderer.name} started by itself, pausing it")
                self._remote_command(renderer.pause)
            ours = renderer.plays_ours() if hasattr(renderer, "plays_ours") else True
            # A track that waits for play isn't on the device yet: its position
            # and length there are those of the track before
            ours = ours and self._remote_given == token
            if (
                state in ("STOPPED", "NO_MEDIA_PRESENT")
                and ours
                and self.playing
                and not was_playing
            ):
                # Told to play, never started: it couldn't play the track, as with
                # ERROR, from devices that only say they stopped
                stopped_since = stopped_since or time.monotonic()
                if time.monotonic() - stopped_since > NEVER_STARTED_AFTER:
                    logger.warning(f"{renderer.name} never started the track")
                    GLib.idle_add(self._remote_failed, renderer, token, True)
                    return
            else:
                stopped_since = None
            if state in ("PLAYING", "PAUSED_PLAYBACK") and ours:
                was_playing = was_playing or state == "PLAYING"
                self.remote_position = self._shown_remote_position(position)
                if duration:
                    self.remote_duration = duration
            elif state in ("STOPPED", "NO_MEDIA_PRESENT") and was_playing:
                if self.playing:
                    ended = getattr(renderer, "ended_by_itself", lambda: False)()
                    if self.remote_position < self.remote_duration - 5 and ended:
                        # A Cast device that says the track finished long before
                        # its end couldn't play the rest; no other app took it
                        logger.warning(f"{renderer.name} ended the track early")
                        GLib.idle_add(self._remote_failed, renderer, token, True)
                    elif self.remote_position < self.remote_duration - 5:
                        # Stopped from elsewhere (its remote, another app), not ended
                        GLib.idle_add(self._remote_taken_over, renderer, token)
                    else:
                        GLib.idle_add(self._remote_ended, token)
                    return
            time.sleep(1)

    def _shown_remote_position(self, position: float) -> float:
        """Where the slider is while on a device: switched to it while paused, the
        device starts the song at 0 and only gets to where it was paused once
        play is pressed, so until then the slider stays where it was paused"""
        if self._remote_resume_at and not self.playing:
            return self._remote_resume_at
        if self._remote_resuming:
            target, until = self._remote_resuming
            if abs(position - target) > 2 and time.monotonic() < until:
                return target
            self._remote_resuming = None
        return position

    def _back_to_this_computer(self, renderer, keep_playing: bool) -> None:
        """Leave the device and continue here at the same position: playing when
        a song couldn't be played there, paused when another app took it over"""
        position = self.remote_position
        self._remote_token += 1
        self._remote_resume_at = 0.0
        self._remote_resuming = None
        self._remote_held = None
        self.renderer = None
        self._remove_remote_files([])
        if isinstance(renderer, cast.CastDevice):
            # Only this app's connection: another app keeps playing
            self._remote_command(renderer.close)
        self.playing = keep_playing
        self.emit("renderer-changed")
        self.volume_available = True
        self.emit("volume-changed", self.query_volume())
        if self.playing_track:
            if self.playing_track.duration:
                self.seek_after_sink_reload = position / self.playing_track.duration
            self.play_track(self.playing_track)

    def _remote_taken_over(self, renderer, token) -> bool:
        """Leave the device to the other app: pause here at the same position"""
        if token != self._remote_token:
            return False
        logger.info(f"{renderer.name} was taken over by another app")
        self._back_to_this_computer(renderer, False)
        utils.send_toast(_("{} is playing something else").format(renderer.name), 5)
        return False

    def _remote_closed(self, renderer, token) -> bool:
        """The device's media player closed with no other app open: pause here
        at the same position. It said another app was playing before"""
        if token != self._remote_token:
            return False
        logger.info(f"{renderer.name} closed its media player")
        self._back_to_this_computer(renderer, False)
        utils.send_toast(_("{} closed its player").format(renderer.name), 5)
        return False

    def _remote_gone(self, renderer, token) -> bool:
        """Leave a device that stopped answering: pause here at the same position"""
        if token != self._remote_token:
            return False
        logger.warning(f"{renderer.name} stopped answering, back to this computer")
        self._back_to_this_computer(renderer, False)
        utils.send_toast(_("{} stopped answering").format(renderer.name), 5)
        return False

    def _remote_ended(self, token) -> bool:
        if token != self._remote_token or not self.playing:
            return False
        logger.info("Track ended on the DLNA device")
        if self._repeat_type == RepeatType.SONG and self.playing_track:
            self._play_remote(self.playing_track)
        else:
            self.play_next()
        return False

    @staticmethod
    def _remote_format(renderer, ask=True) -> "dlna.AudioFormat":
        """The format the device gets songs in. ask: may ask the device (a network
        call, so not on the main thread); else the answer it gave before"""
        if isinstance(renderer, dlna.Renderer):
            return renderer.audio_format() if ask else renderer.known_audio_format()
        return dlna.CAST_FLAC

    def _remote_file_path(self, track: Track, audio_format=dlna.FLAC) -> Path:
        quality = utils.session.audio_quality if utils.session else ""
        name = f"{track.id}_{quality}.{audio_format.file_suffix}"
        return Path(utils.CACHE_DIR, "dlna", name)

    def _prepare_next_remote_file(
        self, track: Track, audio_format=dlna.FLAC, renderer=None
    ) -> None:
        try:
            # Left the device meanwhile: the file would only stay behind
            self._prepare_remote_file(
                track, audio_format, cancelled=lambda: self.renderer is not renderer
            )
        except dlna.Cancelled:
            logger.info(f"Stopped getting {track.id} ready: the device was left")
        except Exception:
            logger.exception("Couldn't get the next track ready for the DLNA device")

    def _prepare_remote_file(
        self, track: Track, audio_format=dlna.FLAC, cancelled=None
    ) -> Path:
        """Turn a track into a file the device can play (FLAC, unless it can't)"""
        path = self._remote_file_path(track, audio_format)
        lock = self._remote_prepare_locks.setdefault(str(track.id), threading.Lock())
        with lock:
            if path.exists():
                return path
            path.parent.mkdir(parents=True, exist_ok=True)
            manifest_path = None
            cached = self._cached_music_path(track)
            if cached:
                utils.mark_used(cached)
            if cached and scramble.is_scrambled(cached):
                # ffmpeg reads a plain copy, removed with the manifest below
                manifest_path = path.with_suffix(".plain.m4a")
                scramble.unscramble_file(cached, manifest_path)
                source = manifest_path.as_uri()
            elif cached:
                source = cached.as_uri()
            else:
                stream = utils.get_stream(track)
                self._remote_streams[str(track.id)] = stream
                if stream.manifest_mime_type == ManifestMimeType.MPD:
                    manifest_path = path.with_suffix(".mpd")
                    manifest_path.write_text(stream.get_manifest_data())
                    source = manifest_path.as_uri()
                else:
                    urls = stream.get_stream_manifest().get_urls()
                    source = urls[0] if isinstance(urls, list) else urls
            start = time.monotonic()
            try:
                dlna.prepare(source, path, audio_format, cancelled)
            finally:
                if manifest_path:
                    manifest_path.unlink(missing_ok=True)
            logger.info(
                f"Got {track.id} ready for the DLNA device in "
                f"{time.monotonic() - start:.1f} s"
            )
        return path

    def set_discord_rpc(self, enabled: bool = True):
        """Enable or disable Discord Rich Presence integration.

        Args:
            enabled (bool): Whether to enable Discord RPC (default: True)
        """
        self.discord_rpc_enabled = enabled
        if enabled and self.playing:
            discord_rpc.set_activity(
                self.playing_track,
                self.query_position() / 1_000_000_000,
            )
        elif enabled:
            discord_rpc.set_activity()
        else:
            discord_rpc.disconnect()

    def get_index(self):
        """Get the index of the currently playing track in the playlist.

        Returns:
            int: Index of current track, or 0 if not found
        """
        for index, track_id in enumerate(self.id_list):
            if track_id == self.playing_track.id:
                return index
        return 0
