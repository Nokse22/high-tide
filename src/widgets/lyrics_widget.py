# lyrics_widget.py
#
# Copyright 2025 Nokse <nokse@posteo.com>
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

from bisect import bisect_right

from gi.repository import Adw, Gio, GLib, GObject, Gtk

from ..disconnectable_iface import IDisconnectable


class HTLine(GObject.Object):
    def __init__(self, text="", time=None):
        super().__init__()
        self.text = text
        self.time = time


class LineItemFactory(Gtk.SignalListItemFactory):
    def __init__(self, widget):
        super().__init__()
        self.widget = widget
        self.connect("setup", self._on_setup)
        self.connect("bind", self._on_bind)

    def _on_setup(self, factory, list_item):
        label = Gtk.Label(
            xalign=0.0,
            halign=Gtk.Align.FILL,
            hexpand=True,
            valign=Gtk.Align.FILL,
            vexpand=True,
            wrap=True,
            margin_start=12,
            margin_top=3,
            margin_bottom=3,
            margin_end=12,
        )

        list_item.set_child(label)
        # The marked line is set from the song's place only. A click doesn't mark
        # a line, it asks for its time (HTLyricsWidget._on_line_activated)
        list_item.set_selectable(False)

    def _on_bind(self, factory, list_item):
        label = list_item.get_child()
        lyric_line = list_item.get_item()

        if lyric_line.text:
            label.set_text(lyric_line.text)
        else:
            label.set_text("...")

        # Plain lyrics are just text: nothing to click or focus
        timed = self.widget.has_timestamps
        list_item.set_activatable(timed)
        list_item.set_focusable(timed)


@Gtk.Template(resource_path="/io/github/nokse22/high-tide/ui/widgets/lyrics_widget.ui")
class HTLyricsWidget(Gtk.Box, IDisconnectable):
    """A widget to display a track lyrics"""

    __gtype_name__ = "HTLyricsWidget"

    __gsignals__ = {"seek": (GObject.SignalFlags.RUN_FIRST, None, (int,))}

    list_view = Gtk.Template.Child()
    scrolled_window = Gtk.Template.Child()
    resync_revealer = Gtk.Template.Child()
    stack = Gtk.Template.Child()

    has_timestamps = False

    def __init__(self, _item=None):
        IDisconnectable.__init__(self)
        Gtk.Box.__init__(self, orientation=Gtk.Orientation.VERTICAL)

        self.list_store = Gio.ListStore.new(HTLine)
        self.factory = LineItemFactory(self)
        self.selection_model = None

        self.list_view.set_factory(self.factory)
        self.list_view.set_single_click_activate(True)
        self.signals.append(
            (self.list_view, self.list_view.connect("activate", self._on_line_activated))
        )

        self.adjustment = self.list_view.get_vadjustment()

        self.prev_index = 0
        self.prev_value = 0
        self._animation = None

        # Returns the playback position in nanoseconds, or None; set by the window
        self.position_func = None
        self.times = []
        # Follows the song between the player's once-a-second updates, only
        # while it plays and the lyrics are on screen
        self.playing = False
        self._timer_id = None
        self.connect("map", lambda *_: self._update_clock())
        self.connect("unmap", lambda *_: self._update_clock())

        # The user scrolled away: keep marking the line, but leave the view alone
        self.detached = False
        scroll = Gtk.EventControllerScroll.new(
            Gtk.EventControllerScrollFlags.VERTICAL
        )
        scroll.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        scroll.connect("scroll", self._on_user_scroll)
        self.scrolled_window.add_controller(scroll)
        # Touch panning
        drag = Gtk.GestureDrag()
        drag.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        drag.connect("drag-update", self._on_user_drag)
        self.scrolled_window.add_controller(drag)
        # The scrollbar takes its drags for itself before the one above sees
        # them, so a press on it (the slider or the track) detaches on its own
        bar_press = Gtk.GestureClick()
        bar_press.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        bar_press.connect("pressed", lambda *_: self._set_detached(True))
        self.scrolled_window.get_vscrollbar().add_controller(bar_press)

    def set_lines(self, kind: str, lines: list):
        """Set the lyrics.

        Args:
            kind (str): "line" or "plain", see lib/lyrics.py
            lines (list[lyrics.Line]): the lines
        """
        self.stack.set_visible_child_name("lyrics_page")
        self.list_store.remove_all()

        self.has_timestamps = kind != "plain"
        self._set_detached(False)
        if self.has_timestamps:
            self.list_view.remove_css_class("plain")
        else:
            self.list_view.add_css_class("plain")

        if self.has_timestamps:
            self.selection_model = Gtk.SingleSelection.new(self.list_store)
            self.selection_model.set_selected(0)
        else:
            self.selection_model = Gtk.NoSelection.new(self.list_store)

        self.list_view.set_model(self.selection_model)

        self.list_store.splice(
            0, 0, [HTLine(line.text, line.time_ms) for line in lines]
        )
        self.times = [line.time_ms for line in lines] if self.has_timestamps else []

        self._reset_scroll()
        self._update_clock()

    def clear(self, loading: bool = False):
        """Clears the lyrics

        Args:
            loading (bool): the lyrics of another song are on their way: no lines
                are shown, and not "No Lyrics" either
        """
        self.stack.set_visible_child_name("lyrics_page" if loading else "status_page")
        self.list_store.remove_all()

        # Reset selection model
        self.selection_model = None
        self.has_timestamps = False
        self.times = []
        self._set_detached(False)
        self._update_clock()
        self._reset_scroll()

    def set_playing(self, playing: bool):
        self.playing = playing
        self._update_clock()

    def _update_clock(self):
        running = self.has_timestamps and self.playing and self.get_mapped()
        if running and self._timer_id is None:
            self._timer_id = GLib.timeout_add(100, self._on_tick)
        elif not running and self._timer_id is not None:
            GLib.source_remove(self._timer_id)
            self._timer_id = None

    def set_time(self, time_seconds: float):
        """Updates the time of the widget to highlight the correct line

        Args:
            time_seconds (float): the time"""
        if self.list_store.get_n_items() == 0 or not self.has_timestamps:
            return

        time_ms = time_seconds * 1000
        self._go_to(self._index_at(time_ms))

    def _index_at(self, time_ms):
        return max(0, bisect_right(self.times, time_ms) - 1)

    def _on_tick(self, *_args):
        position = self.position_func() if self.position_func else None
        if position is None or not self.has_timestamps or not self.times:
            return True
        new_index = self._index_at(position / 1_000_000)
        if new_index != self.prev_index:
            self._go_to(new_index)
        return True

    def _go_to(self, new_index):
        """Marks line new_index and scrolls it to the middle, unless the user
        scrolled away"""
        lines = self.list_store.get_n_items()
        if self.detached:
            self.prev_index = new_index
        elif self.get_mapped():
            if self.prev_index == new_index:
                target_position = self.prev_value
            elif new_index == 0:
                target_position = 0
            else:
                view_height = self.adjustment.get_page_size()
                max_height = self.adjustment.get_upper()
                row_height = max_height / lines
                position = new_index * row_height
                target_position = position - (view_height / 2) + row_height

                target_position = max(0, min(target_position, max_height - view_height))

            self._scroll_to(target_position)
            self.prev_index = new_index

        if self.has_timestamps and self.selection_model:
            self.selection_model.select_item(new_index, True)

    def _scroll_to(self, value):
        if self._animation:
            self._animation.pause()
        target = Adw.PropertyAnimationTarget.new(self.adjustment, "value")
        self._animation = Adw.TimedAnimation.new(
            self, self.adjustment.get_value(), value, 200, target
        )
        self._animation.play()

        self.prev_value = value

    def _reset_scroll(self):
        """Start new lyrics at the top, without the previous song's position"""
        if self._animation:
            self._animation.pause()
            self._animation = None
        self.prev_index = 0
        self.prev_value = 0
        self.adjustment.set_value(0)

    def _on_user_scroll(self, controller, dx, dy):
        if dy:
            self._set_detached(True)
        return False

    def _on_user_drag(self, gesture, dx, dy):
        # A click on a line is a drag of zero; only a real drag detaches
        if abs(dy) > 8:
            self._set_detached(True)

    def scrolled_by_hand(self):
        """Scrolled with Page Up/Down (the window handles them)"""
        self._set_detached(True)

    def _set_detached(self, detached):
        detached = detached and self.has_timestamps
        if detached and self._animation:
            self._animation.pause()
        self.detached = detached
        self.resync_revealer.set_reveal_child(detached)

    @Gtk.Template.Callback("on_resync_clicked")
    def on_resync_clicked(self, *_args):
        self._set_detached(False)
        current = self.prev_index
        self.prev_index = -1  # force a scroll even though the line is unchanged
        self._go_to(current)

    def _on_line_activated(self, _list_view, position):
        """A click on a line: ask for its time. Taken from the line being
        selected before, which a click on the marked line (the one being sung)
        didn't do, as it is selected already"""
        # Jumping to a line: follow the song again
        self._set_detached(False)
        line = self.list_store.get_item(position)
        if line is not None and line.time is not None:
            self.emit("seek", line.time)
