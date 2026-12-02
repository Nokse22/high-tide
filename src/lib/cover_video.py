# cover_video.py
#
# Copyright 2026 Petru101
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

"""The player for moving album covers: one GStreamer pipeline for the whole app,
showing into a paintable (gtk4paintablesink), instead of a Gtk.MediaFile per
video. Changing the video takes it to NULL, which frees everything the previous
one used, then plays the new file.

It has the few methods of Gtk.MediaFile the window uses (set_filename, play,
pause, clear, set_loop), and the picture shows its paintable."""

import logging

from gi.repository import Gio, Gst

logger = logging.getLogger(__name__)

# playbin's flags: only the video (moving covers have no sound worth decoding)
PLAY_FLAG_VIDEO = 1 << 0


class CoverVideo:
    def __init__(self) -> None:
        self.loop = True
        self.playing = False
        self.has_file = False
        self.uri = None
        self.paintable = None
        self.playbin = None
        sink = Gst.ElementFactory.make("gtk4paintablesink", None)
        # Packaged outside Flatpak it can be missing (#524): still covers then
        self.available = sink is not None
        if not self.available:
            logger.warning(
                "Moving covers are off: GStreamer's GTK 4 plugin (gtk4paintablesink) "
                "isn't installed"
            )
            return
        self.paintable = sink.get_property("paintable")
        video_sink = sink
        if self.paintable.get_property("gl-context") is not None:
            # Frames stay on the graphics card
            gl_sink = Gst.ElementFactory.make("glsinkbin", None)
            if gl_sink is not None:
                gl_sink.set_property("sink", sink)
                video_sink = gl_sink
        self.playbin = Gst.ElementFactory.make("playbin", "cover-video")
        self.playbin.set_property("video-sink", video_sink)
        self.playbin.set_property("flags", PLAY_FLAG_VIDEO)
        bus = self.playbin.get_bus()
        bus.add_signal_watch()
        bus.connect("message::eos", self._on_eos)
        bus.connect("message::error", self._on_error)

    def _on_eos(self, *_args) -> None:
        if self.loop:
            self.playbin.seek_simple(
                Gst.Format.TIME, Gst.SeekFlags.FLUSH | Gst.SeekFlags.KEY_UNIT, 0
            )

    def _on_error(self, _bus, message) -> None:
        error, debug = message.parse_error()
        logger.warning(f"Moving cover: {error.message} ({debug})")
        self.clear()

    def set_loop(self, loop: bool) -> None:
        self.loop = loop

    def set_filename(self, path: str) -> None:
        if not self.available:
            return
        self.playbin.set_state(Gst.State.NULL)
        self.uri = Gst.filename_to_uri(path)
        self.playbin.set_property("uri", self.uri)
        self.has_file = True
        # Prerolled: the first frame shows even before it plays
        self.playbin.set_state(Gst.State.PLAYING if self.playing else Gst.State.PAUSED)

    def play(self) -> None:
        self.playing = True
        if self.has_file:
            self.playbin.set_state(Gst.State.PLAYING)

    def pause(self) -> None:
        self.playing = False
        if self.has_file:
            self.playbin.set_state(Gst.State.PAUSED)

    def get_file(self) -> Gio.File | None:
        """The video file it holds, if any"""
        if not self.has_file:
            return None
        return Gio.File.new_for_uri(self.uri)

    def get_playing(self) -> bool:
        return self.playing and self.has_file

    def clear(self) -> None:
        self.playing = False
        self.has_file = False
        if self.available:
            self.playbin.set_state(Gst.State.NULL)
