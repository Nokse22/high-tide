# queue_widget.py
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

import time
from gi.repository import Gdk, GLib, GObject, Graphene, Gtk

from ..lib import utils
from ..widgets.generic_track_widget import HTGenericTrackWidget
from ..widgets.rows_in_view import RowsInView


# Seconds after scrolling the queue by hand before it follows the playing song again
FOLLOW_PAUSE = 10

# A song held this close to the top or bottom while dragged scrolls the list (px),
# up to this fast right at the edge (px per second)
EDGE = 48
EDGE_SPEED = 900


@Gtk.Template(resource_path="/io/github/nokse22/high-tide/ui/widgets/queue_widget.ui")
class HTQueueWidget(Gtk.Box):
    """It is used to display the track queue, including played tracks,
    tracks to play and tracks added to the queue"""

    __gtype_name__ = "HTQueueWidget"

    scrolled_window = Gtk.Template.Child()
    played_songs_list = Gtk.Template.Child()
    playing_song_list = Gtk.Template.Child()
    queued_songs_list = Gtk.Template.Child()
    next_songs_list = Gtk.Template.Child()

    played_songs_box = Gtk.Template.Child()
    playing_song_box = Gtk.Template.Child()
    queued_songs_box = Gtk.Template.Child()
    next_songs_box = Gtk.Template.Child()

    clear_queue_button = Gtk.Template.Child()
    clear_next_songs_button = Gtk.Template.Child()

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._dragged_row = None
        # Kept as the drag starts: a song change can rebuild the dragged row meanwhile
        self._dragged_from_queue = False
        # The row showing where the dragged song will land
        self._drop_row = None
        self._drop_below = False
        # On desktop a song is dragged by its whole row; on a phone by a handle,
        # as dragging a row with a finger would fight with scrolling the list
        self.drag_whole_rows = False
        # When the list was last scrolled by hand, see follow_playing
        self.scrolled_by_hand_at = 0.0
        # The player's list_request when the list last went to the playing song
        self._shown_request = 0
        self._watch_hand_scrolling()
        self.played_in_view = RowsInView(self.played_songs_list)
        self.queued_in_view = RowsInView(self.queued_songs_list)
        self.next_in_view = RowsInView(self.next_songs_list)
        # Where a dragged song is held, and the scrolling while that's near an edge
        self._drag_point = (0, 0)
        self._edge_tick = 0
        self._edge_time = 0
        # One for the whole list: a row can scroll away under a still pointer
        target = Gtk.DropTarget.new(GObject.TYPE_STRING, Gdk.DragAction.MOVE)
        target.connect("motion", self._on_drop_motion)
        target.connect("leave", self._on_drop_leave)
        target.connect("drop", self._on_drop)
        self.scrolled_window.add_controller(target)

    @Gtk.Template.Callback("on_played_song_activated")
    def _on_played_song_activated(self, list_box, row) -> None:
        player = utils.player_object
        self._play_row(row, player.played_songs, player.play_from_played_songs)

    @Gtk.Template.Callback("on_playing_song_activated")
    def _on_playing_song_activated(self, list_box, row) -> None:
        utils.player_object.play_from_start()

    @Gtk.Template.Callback("on_queued_song_activated")
    def _on_queued_song_activated(self, list_box, row) -> None:
        player = utils.player_object
        self._play_row(row, player.queue, player.play_from_queue)

    @Gtk.Template.Callback("on_next_song_activated")
    def _on_next_song_activated(self, list_box, row) -> None:
        player = utils.player_object
        self._play_row(row, player.tracks_to_play, player.play_from_next_songs)

    @Gtk.Template.Callback("on_clear_queue_clicked")
    def _on_clear_queue_clicked(self, *args) -> None:
        utils.player_object.clear_queue()

    @Gtk.Template.Callback("on_clear_next_songs_clicked")
    def _on_clear_next_songs_clicked(self, *args) -> None:
        utils.player_object.clear_next_songs()
        self.update_next_songs(utils.player_object)

    def _play_row(self, row, tracks, play) -> None:
        index = self._index_of(row, tracks)
        if index is not None:
            # Show the song once it plays, also right after scrolling to find it
            self.scrolled_by_hand_at = 0.0
            play(index)

    @staticmethod
    def _index_of(row, tracks) -> int | None:
        index = int(row.get_name())
        if index >= len(tracks) or tracks[index] is not row.track:
            # The list changed since it was shown
            index = next((i for i, t in enumerate(tracks) if t is row.track), None)
        return index

    def _remove_queued(self, row) -> None:
        def remove():
            player = utils.player_object
            index = self._index_of(row, player.queue)
            if index is not None:
                keyboard = self._keyboard_focus()
                player.remove_from_queue(index)
                self._refocus(self.queued_songs_list, index, keyboard)
            return False

        # Not while the clicked button is still handling the click: its row
        # is removed
        GLib.idle_add(remove, priority=GLib.PRIORITY_HIGH_IDLE)

    def _remove_next(self, row) -> None:
        def remove():
            player = utils.player_object
            index = self._index_of(row, player.tracks_to_play)
            if index is not None:
                keyboard = self._keyboard_focus()
                player.remove_from_next_songs(index)
                self.update_next_songs(player)
                self._refocus(self.next_songs_list, index, keyboard)
            return False

        GLib.idle_add(remove, priority=GLib.PRIORITY_HIGH_IDLE)

    def _keyboard_focus(self) -> bool:
        """Whether the focus is shown (keyboard use) and inside this panel"""
        root = self.get_root()
        focus = root.get_focus() if root else None
        return bool(root and root.get_focus_visible() and focus and focus.is_ancestor(self))

    def _refocus(self, list_box, index, keyboard) -> None:
        """For keyboard use, put the focus on the song now where the removed one
        was (already in view, so the list stays put)"""
        if not keyboard:
            return
        clock = self.get_frame_clock()
        if clock is None:
            return
        handler = None

        def after_paint(clock):
            # Once the rebuilt rows have their place: focused before that, the
            # list scrolled to where the new row seemed to be (the top)
            clock.disconnect(handler)
            row = list_box.get_row_at_index(index) or list_box.get_row_at_index(index - 1)
            if row is not None:
                row.grab_focus()

        handler = clock.connect("after-paint", after_paint)
        self.queue_draw()

    def set_drag_whole_rows(self, whole_rows: bool) -> None:
        """Drag songs by their whole row (desktop) or by a handle (phone)"""
        if whole_rows == self.drag_whole_rows:
            return
        self.drag_whole_rows = whole_rows
        # Not by building the lists again: this runs while the window is being
        # resized, and with many songs it froze for a moment
        for list_box in (self.queued_songs_list, self.next_songs_list):
            row = list_box.get_first_child()
            while row is not None:
                self._place_drag_source(row)
                row = row.get_next_sibling()

    def _make_draggable(self, row) -> None:
        """Let a queued or next song row be dragged to another place in the queue or
        the next songs, by the whole row or by its handle"""
        source = Gtk.DragSource(actions=Gdk.DragAction.MOVE)
        # Kept with the row's own connections, so they go when the row does
        row.signals += [
            (source, source.connect("prepare", self._on_drag_prepare, row)),
            (source, source.connect("drag-begin", self._on_drag_begin, row)),
            (source, source.connect("drag-end", self._on_drag_end)),
        ]
        row.drag_source = source
        row.drag_handle = None
        self._place_drag_source(row)

    def _place_drag_source(self, row) -> None:
        """Have the row dragged by all of it, or by its handle"""
        source = row.drag_source
        if source.get_widget() is not None:
            source.get_widget().remove_controller(source)
        if row.drag_handle is None and not self.drag_whole_rows:
            row.drag_handle = row.add_drag_handle()
        if row.drag_handle is not None:
            row.drag_handle.set_visible(not self.drag_whole_rows)
        (row if self.drag_whole_rows else row.drag_handle).add_controller(source)

    def _on_drag_prepare(self, source, x, y, row):
        if self.drag_whole_rows:
            # Not from the row's buttons (remove, menu) or links
            picked = row.pick(x, y, Gtk.PickFlags.DEFAULT)
            while picked is not None and picked is not row:
                if isinstance(picked, Gtk.Button) or (
                    isinstance(picked, Gtk.Label) and picked.get_current_uri()
                ):
                    return None
                picked = picked.get_parent()
        self._dragged_row = row
        self._dragged_from_queue = row.get_parent() is self.queued_songs_list
        return Gdk.ContentProvider.new_for_value(
            GObject.Value(GObject.TYPE_STRING, row.get_name())
        )

    def _on_drag_begin(self, source, drag, row) -> None:
        # A still picture, so it doesn't fade with the row left behind
        icon = Gtk.WidgetPaintable.new(row).get_current_image()
        source.set_icon(icon, 0, row.get_height() // 2)
        row.add_css_class("drag-source")

    def _on_drag_end(self, *args) -> None:
        if self._dragged_row is not None:
            self._dragged_row.remove_css_class("drag-source")
        self._dragged_row = None
        self._stop_edge_scroll()
        self._show_drop_line(None, False)

    def _show_drop_line(self, row, below) -> None:
        """Draw a line above or below row, where the dragged song will land"""
        if self._drop_row is not None and self._drop_row is not row:
            self._drop_row.remove_css_class("drop-above")
            self._drop_row.remove_css_class("drop-below")
        self._drop_row = row
        self._drop_below = below
        if row is not None:
            row.add_css_class("drop-below" if below else "drop-above")
            row.remove_css_class("drop-above" if below else "drop-below")

    def _update_drop_line(self) -> None:
        """Show the line at the queued or next song under the pointer, if any"""
        row = self.scrolled_window.pick(*self._drag_point, Gtk.PickFlags.INSENSITIVE)
        lists = (self.queued_songs_list, self.next_songs_list)
        while row is not None and row.get_parent() not in lists:
            row = row.get_parent()
        below = False
        if row is not None:
            ok, point = self.scrolled_window.compute_point(
                row, Graphene.Point().init(*self._drag_point)
            )
            below = ok and point.y > row.get_height() / 2
        self._show_drop_line(row, below)

    def _edge_speed(self) -> float:
        """How fast to scroll for where the dragged song is held: faster closer
        to the edge, 0 away from it"""
        above = self._drag_point[1]
        below = self.scrolled_window.get_height() - above
        if above < EDGE:
            return -EDGE_SPEED * (1 - above / EDGE)
        if below < EDGE:
            return EDGE_SPEED * (1 - below / EDGE)
        return 0

    def _edge_scroll(self, widget, clock) -> bool:
        speed = self._edge_speed()
        if not speed:
            self._edge_tick = 0
            return GLib.SOURCE_REMOVE
        now = clock.get_frame_time()
        adjustment = self.scrolled_window.get_vadjustment()
        adjustment.set_value(
            adjustment.get_value() + speed * (now - self._edge_time) / 1_000_000
        )
        self._edge_time = now
        self.scrolled_by_hand_at = time.monotonic()
        self._update_drop_line()
        return GLib.SOURCE_CONTINUE

    def _stop_edge_scroll(self) -> None:
        if self._edge_tick:
            self.remove_tick_callback(self._edge_tick)
            self._edge_tick = 0

    def _on_drop_motion(self, target, x, y):
        if self._dragged_row is None:
            return 0  # something from outside the queue
        self._drag_point = (x, y)
        self._update_drop_line()
        if not self._edge_tick and self._edge_speed():
            self._edge_time = self.get_frame_clock().get_frame_time()
            self._edge_tick = self.add_tick_callback(self._edge_scroll)
        return Gdk.DragAction.MOVE

    def _on_drop_leave(self, target) -> None:
        self._stop_edge_scroll()
        self._show_drop_line(None, False)

    def _on_drop(self, target, value, x, y) -> bool:
        dragged = self._dragged_row
        self._stop_edge_scroll()
        self._drag_point = (x, y)
        self._update_drop_line()
        row, below = self._drop_row, self._drop_below
        # Also if the dragged row was rebuilt away, and with it its drag-end
        self._on_drag_end()
        if dragged is None or row is None or dragged is row:
            return False
        player = utils.player_object
        from_queue = self._dragged_from_queue
        to_queue = row.get_parent() is self.queued_songs_list
        index = self._index_of(
            dragged, player.queue if from_queue else player.tracks_to_play
        )
        target_index = self._index_of(
            row, player.queue if to_queue else player.tracks_to_play
        )
        if index is None or target_index is None:
            return False
        # Above or below the row it's dropped on, where the line was
        new_index = target_index + (1 if below else 0)
        if from_queue == to_queue:
            if index < new_index:
                new_index -= 1  # counted without the moved track
            if new_index == index:
                return False
            move = player.move_in_queue if to_queue else player.move_in_next_songs
        else:
            move = player.move_to_queue if to_queue else player.move_to_next_songs

        def apply():
            move(index, new_index)
            if not (from_queue and to_queue):
                self.update_next_songs(player)
            return False

        # Not while the row handles the drop: the list is rebuilt
        GLib.idle_add(apply, priority=GLib.PRIORITY_HIGH_IDLE)
        return True

    def _watch_hand_scrolling(self) -> None:
        """Note when the list is scrolled by hand: the mouse wheel or touchpad,
        a finger, or the scrollbar"""

        def scrolled(*args):
            self.scrolled_by_hand_at = time.monotonic()

        wheel = Gtk.EventControllerScroll(
            flags=Gtk.EventControllerScrollFlags.VERTICAL
        )
        wheel.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        wheel.connect("scroll", lambda *args: (scrolled(), False)[1])
        self.scrolled_window.add_controller(wheel)
        finger = Gtk.GestureDrag(touch_only=True)
        finger.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        finger.connect("drag-update", scrolled)
        self.scrolled_window.add_controller(finger)
        bar = Gtk.GestureDrag()
        bar.connect("drag-begin", scrolled)
        bar.connect("drag-update", scrolled)
        self.scrolled_window.get_vscrollbar().add_controller(bar)

    def scrolled_by_hand(self) -> None:
        """Scrolled with Page Up/Down (the window handles them)"""
        self.scrolled_by_hand_at = time.monotonic()

    def follow_playing(self) -> None:
        """Keep the playing song in view as songs change: the history above it
        grows by a row each time and pushed it down. Not while the list is being
        looked through: for FOLLOW_PAUSE seconds after it was scrolled by hand,
        unless something new was started, as the songs looked through are gone."""
        paused = time.monotonic() - self.scrolled_by_hand_at < FOLLOW_PAUSE
        if paused and utils.player_object.list_request == self._shown_request:
            return
        self.scroll_to_playing()

    def scroll_to_playing(self) -> None:
        """Scroll so the playing song is at the top, below the songs played"""
        self._shown_request = utils.player_object.list_request
        clock = self.get_frame_clock()
        if clock is None:
            return
        handler = None

        def after_paint(clock):
            # The rebuilt lists have their size once a frame was drawn
            clock.disconnect(handler)
            if not self.playing_song_box.get_visible():
                return
            ok, point = self.playing_song_box.compute_point(
                self.scrolled_window.get_child().get_child(), Graphene.Point()
            )
            if ok:
                self.scrolled_window.get_vadjustment().set_value(max(0, point.y - 12))

        handler = clock.connect("after-paint", after_paint)
        self.queue_draw()

    def _sync(self, list_box, tracks, make_row) -> None:
        """Make a list show these songs. The rows at the start and end that still
        show the same songs in the same order are kept, and only the ones in
        between are built again: rebuilding a long list row by row on each song
        change or removal froze the window for seconds."""
        rows = []
        while (row := list_box.get_row_at_index(len(rows))) is not None:
            rows.append(row)

        def matching(skip):
            """With the first skip rows dropped: how many rows at the start match,
            and where the matching rows at the end start, in rows and in tracks"""
            start = 0
            while (
                skip + start < len(rows)
                and start < len(tracks)
                and rows[skip + start].track is tracks[start]
            ):
                start += 1
            old_end, new_end = len(rows), len(tracks)
            while (
                old_end > skip + start
                and new_end > start
                and rows[old_end - 1].track is tracks[new_end - 1]
            ):
                old_end -= 1
                new_end -= 1
            return start, old_end, new_end

        skip = 0
        same_start, old_end, new_end = matching(0)
        if rows and tracks and rows[0].track is not tracks[0]:
            # Songs left the start: the history keeps only its last songs, so
            # one more at its end drops one at its start, and neither end matched
            first = next((k for k, row in enumerate(rows) if row.track is tracks[0]), None)
            if first is not None:
                shifted = matching(first)
                if shifted[0] - shifted[1] > same_start - old_end:
                    skip = first
                    same_start, old_end, new_end = shifted

        gone = rows[:skip] + rows[skip + same_start : old_end]
        root = self.get_root()
        focus = root.get_focus() if root else None
        if focus is not None and any(focus.is_ancestor(row) for row in gone):
            # When the focused row went away, GTK moved the focus to another row
            # and the list scrolled to it: the list jumped after removing a song
            root.set_focus(None)
        for row in gone:
            # A row follows the player (song changes, play and pause) until it's
            # disconnected: dropped rows stayed alive and kept doing that
            row.disconnect_all()
            list_box.remove(row)
        for position in range(same_start, new_end):
            list_box.insert(make_row(tracks[position]), position)

        # Each row's name is its place in the list, see _index_of
        if skip:
            renamed = range(len(tracks))
        elif len(gone) != new_end - same_start:
            renamed = range(same_start, len(tracks))
        else:
            renamed = range(same_start, new_end)
        for index in renamed:
            list_box.get_row_at_index(index).set_name(str(index))

    def update_all(self, player) -> None:
        """Updates played songs, queue and next songs"""
        self.update_played_songs(player)
        self.update_playing_song(player)
        self.update_queue(player)
        self.update_next_songs(player)

    def update_played_songs(self, player) -> None:
        """Updates played songs"""
        def make_row(track):
            listing = HTGenericTrackWidget(track)
            listing.hide_queue_button()
            listing.never_mark_playing()
            return listing

        self._sync(self.played_songs_list, player.played_songs, make_row)
        self.played_songs_box.set_visible(len(player.played_songs) > 0)
        self.played_in_view.refresh()

    def update_playing_song(self, player) -> None:
        """Updates the playing song"""
        def make_row(track):
            listing = HTGenericTrackWidget(track)
            listing.hide_queue_button()
            listing.hide_playing_icon()
            return listing

        track = player.playing_track
        self._sync(self.playing_song_list, [track] if track else [], make_row)
        self.playing_song_box.set_visible(track is not None)

    def update_queue(self, player) -> None:
        """Updates the queue"""
        def make_row(track):
            listing = HTGenericTrackWidget(track)
            listing.hide_queue_button()
            listing.never_mark_playing()
            listing.add_remove_button(self._remove_queued)
            self._make_draggable(listing)
            return listing

        self._sync(self.queued_songs_list, player.queue, make_row)
        self.queued_songs_box.set_visible(len(player.queue) > 0)
        self.queued_in_view.refresh()

    def update_next_songs(self, player) -> None:
        """Updates next songs"""
        def make_row(track):
            listing = HTGenericTrackWidget(track)
            listing.hide_queue_button()
            listing.never_mark_playing()
            listing.add_remove_button(self._remove_next)
            self._make_draggable(listing)
            return listing

        self._sync(self.next_songs_list, player.tracks_to_play, make_row)
        self.next_songs_box.set_visible(len(player.tracks_to_play) > 0)
        self.next_in_view.refresh()
