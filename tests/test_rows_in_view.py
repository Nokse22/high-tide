# Only the songs in view are live in a long list: the others' content is hidden, as
# every live song made the window freeze longer when its layout changed with its
# width. A song on screen must never be one of the hidden ones. No window: the list,
# its rows and the scrolling are stand-ins.

import unittest
from unittest.mock import MagicMock

import support  # noqa: F401

from high_tide.widgets.rows_in_view import AT_FIRST, RowsInView  # noqa: E402

ROW = 60
SCREEN = 600


class Row:
    def __init__(self, songs):
        self.songs = songs
        self.live = True
        self.in_use = False

    def set_live(self, live, like=None):
        self.live = live

    def is_live(self):
        return self.live

    def is_in_use(self):
        return self.in_use

    def get_index(self):
        return self.songs.rows.index(self)

    def get_parent(self):
        return self.songs if self in self.songs.rows else None


class Songs:
    """A list box of songs, all ROW high"""

    def __init__(self, count):
        self.rows = [Row(self) for _ in range(count)]
        self.connect = MagicMock()
        self.get_mapped = lambda: False

    def get_height(self):
        return ROW * len(self.rows)

    def get_row_at_index(self, index):
        return self.rows[index] if 0 <= index < len(self.rows) else None

    def get_row_at_y(self, y):
        return self.get_row_at_index(int(y // ROW))


class Adjustment:
    value = 0

    def get_value(self):
        return self.value

    def get_page_size(self):
        return SCREEN


class RowsInViewTest(unittest.TestCase):
    def setUp(self):
        self.songs = Songs(100)
        self.in_view = RowsInView(self.songs)

    def show(self, top=0):
        """The list comes on screen, with something as high as top above it"""
        self.in_view._top = lambda: top
        self.in_view.adjustment = Adjustment()
        self.in_view.all_rows = True
        self.in_view.update()

    def scroll(self, value):
        self.in_view.adjustment.value = value
        self.in_view.update()

    def live(self):
        return [i for i, row in enumerate(self.songs.rows) if row.live]

    def test_songs_on_screen_are_live_wherever_it_is_scrolled(self):
        self.show(top=300)
        for value in (0, 90, 1500, 5700, 40, 3000):
            self.scroll(value)
            first = max(0, (value - 300) // ROW)
            last = min(99, (value - 300 + SCREEN - 1) // ROW)
            self.assertLessEqual(set(range(first, last + 1)), set(self.live()), value)
            self.assertLess(len(self.live()), 35, value)

    def test_a_list_out_of_view_keeps_a_song_to_measure_the_others_by(self):
        self.show(top=5000)
        self.assertEqual(self.live(), [0])
        self.assertIs(self.in_view.sample(), self.songs.rows[0])

    def test_a_song_in_use_stays_live_until_it_is_not(self):
        self.show()
        self.songs.rows[2].in_use = True
        self.scroll(4000)
        self.assertIn(2, self.live())
        self.songs.rows[2].in_use = False
        self.scroll(4100)
        self.assertNotIn(2, self.live())

    def test_a_list_not_shown_rests_past_its_start(self):
        self.in_view.refresh()
        self.assertEqual(self.live(), list(range(AT_FIRST)))

    def test_the_song_measured_by_can_be_removed(self):
        self.show()
        self.songs.rows.pop(0)
        self.assertIn(self.in_view.sample(), self.songs.rows)
        self.assertTrue(self.in_view.sample().is_live())


if __name__ == "__main__":
    unittest.main()
