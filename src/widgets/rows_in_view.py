# rows_in_view.py
#
# Copyright 2026 High Tide contributors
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

from gi.repository import Graphene, Gtk

from ..disconnectable_iface import IDisconnectable


# Songs kept live at the start of a list that isn't shown, for when it is
AT_FIRST = 20


class RowsInView(IDisconnectable):
    """Keeps only the songs in view live in a long list, with a few above and
    below. The others keep their place and height, with their content hidden.

    GTK restyles everything in the window when its layout changes with its width, so
    every song of every open list made resizing freeze for longer.
    """

    def __init__(self, list_box: Gtk.ListBox) -> None:
        super().__init__()
        self.list_box = list_box
        self.adjustment = None
        self.adjustment_signals = []
        self.live = set()
        # A live row: the others are as high as it is
        self.example = None
        self.waiting = False
        self.all_rows = False
        # The songs changed: they have their new places only after the next layout
        self.places_old = False

        self.connect_signal(list_box, "map", self._on_map)
        self.connect_signal(list_box, "unmap", self._on_unmap)
        if list_box.get_mapped():
            self._on_map()

    def disconnect_all(self, *args) -> None:
        self._on_unmap()
        super().disconnect_all()

    def _on_map(self, *_args) -> None:
        self._on_unmap()
        scrolled_window = self.list_box.get_ancestor(Gtk.ScrolledWindow)
        if scrolled_window is None:
            return
        self.adjustment = scrolled_window.get_vadjustment()
        self.adjustment_signals = [
            self.adjustment.connect("value-changed", self._on_scrolled),
            # Songs added or removed, or a window of another height
            self.adjustment.connect("changed", self._look_at_all),
        ]
        self.places_old = True
        self._look_at_all()

    def _on_unmap(self, *_args) -> None:
        for signal in self.adjustment_signals:
            self.adjustment.disconnect(signal)
        self.adjustment_signals = []
        self.adjustment = None
        self.live = set()

    def refresh(self) -> None:
        """To be called when songs were added to the list"""
        if self.adjustment is not None:
            self.places_old = True
            self._look_at_all()
            return
        rows = self._rows()
        if rows:
            self.example = rows[0]
            rows[0].set_live(True)
        for row in rows[AT_FIRST:]:
            row.set_live(False, like=self.sample)

    def _rows(self) -> list:
        # By number: "Volume 2" headings sit between the songs
        rows = []
        while (row := self.list_box.get_row_at_index(len(rows))) is not None:
            rows.append(row)
        return rows

    def _look_at_all(self, *_args) -> None:
        self.all_rows = True
        self._on_scrolled()

    def _on_scrolled(self, *_args) -> None:
        # In the next frame, before it's laid out: both can come while a frame is
        # being laid out, when nothing may be shown or hidden
        if not self.waiting:
            self.waiting = True
            self.list_box.add_tick_callback(self._on_tick)

    def _on_tick(self, *_args) -> bool:
        self.waiting = False
        if self.adjustment is not None:
            self.update()
            if self.places_old:
                # Again once they're laid out. Nothing else would ask for it when a
                # song only moved from the queue to the played ones: the height and
                # the scrolling stay the same, and the song stayed empty on screen
                self.places_old = False
                self._look_at_all()
        return False

    def _top(self) -> float | None:
        """How far down the scrolled content the list starts"""
        viewport = self.list_box.get_ancestor(Gtk.Viewport)
        if viewport is None:
            return None
        ok, point = self.list_box.compute_point(viewport.get_child(), Graphene.Point())
        return point.y if ok else None

    def update(self) -> None:
        """Show the content of the songs in view and near it, hide the others'"""
        top, height = self._top(), self.list_box.get_height()
        screen = self.adjustment.get_page_size()
        if top is None or not height or not screen:
            return  # not laid out yet: "changed" comes once it is

        more = screen / 4
        start = self.adjustment.get_value() - top - more
        first = self.list_box.get_row_at_y(int(min(max(start, 0), height - 1)))
        end = start + screen + 2 * more
        last = self.list_box.get_row_at_y(int(min(max(end, 0), height - 1)))
        if first is None or last is None:
            return

        # At least one, also with the whole list out of view: it gives the height
        near = {
            self.list_box.get_row_at_index(index)
            for index in range(first.get_index(), last.get_index() + 1)
        }
        for row in near:
            row.set_live(True)

        if self.all_rows:
            others = set(self._rows()) - near
            self.all_rows = False
        else:
            others = self.live - near
        self.example = first
        keep = {row for row in others if row.is_in_use()}
        if self.places_old:
            # A new song has no place yet and seems out of view. A few can wait for
            # the next look, a whole new list would take long to lay out
            waiting = {row for row in others if row.is_live()}
            if len(waiting) <= AT_FIRST:
                keep |= waiting
        for row in others - keep:
            row.set_live(False, like=self.sample)
        self.live = near | keep

    def sample(self) -> Gtk.Widget:
        """A live song of the list"""
        if self.example.get_parent() is not self.list_box:  # removed since
            self.example = next(
                (row for row in self._rows() if row.is_live()), self.example
            )
        return self.example
