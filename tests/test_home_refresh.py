# Home was loaded once, at the start, and stayed like that for as long as High Tide was
# open. It's loaded again when it's shown after an hour. No window: the page, its rows
# and the clock are stand-ins, and nothing is asked of TIDAL.

import logging
import unittest
from unittest import mock

import support  # noqa: F401

from high_tide.pages import generic_page
from high_tide.pages.generic_page import HTGenericPage

HOUR = 60 * 60


class Row:
    def __init__(self, box, name):
        self.box, self.name = box, name

    def get_parent(self):
        return self.box if self in self.box.rows else None

    def get_next_sibling(self):
        after = self.box.rows[self.box.rows.index(self) + 1 :]
        return after[0] if after else None


class Box:
    def __init__(self):
        self.rows = []

    def get_first_child(self):
        return self.rows[0] if self.rows else None

    def remove(self, row):
        self.rows.remove(row)


class Connected:
    """Something a page listens to"""

    def __init__(self):
        self.connected = True

    def handler_is_connected(self, _id):
        return self.connected

    def disconnect(self, _id):
        self.connected = False


class Stack:
    name = "content"

    def set_visible_child_name(self, name):
        self.name = name

    def get_visible_child_name(self):
        return self.name


class Home:
    hideable = True
    _refreshing = False
    _refresh_failed_at = 0.0
    _late = None
    _own_signals = 1

    for _name in (
        "refresh_if_old _th_refresh _stop_waiting _on_refreshed _replace_rows"
    ).split():
        locals()[_name] = getattr(HTGenericPage, _name)

    def __init__(self, clock):
        self.clock = clock
        self.content, self.content_stack = Box(), Stack()
        self.scrolled_window = mock.MagicMock()
        self.apply_hidden_rows = mock.MagicMock()
        self.retry_button = Connected()
        self.signals = [(self.retry_button, 1)]
        self.bindings, self.disconnectables = [], []
        self.title, self.open, self.looked_at = "", True, True
        self.asked = 0
        self.tidal = ["morning"]
        self.page = self.tidal
        self._load_finish()

    def function(self):
        self.asked += 1
        if self.tidal is None:
            raise ConnectionError("no network")
        return self.tidal

    def _load_finish(self):
        self.rows = []
        for name in self.page:
            if name == "broken":
                raise ValueError("unexpected data")
            row = Row(self.content, name)
            row.button = Connected()
            self.signals.append((row.button, 1))
            self.content.rows.append(row)
            self.rows.append(row)
        self.title = self.page[0]
        self.loaded_at = self.clock.now

    def get_root(self):
        return self if self.open else None

    def get_mapped(self):
        return self.looked_at

    def get_title(self):
        return self.title

    def set_title(self, title):
        self.title = title

    def shown(self):
        return [row.name for row in self.content.rows]


class Clock:
    now = 1_000_000.0

    def time(self):
        return self.now


class HomeRefreshTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.threads, self.idle, self.timers = [], [], []
        glib = mock.MagicMock()
        glib.idle_add = lambda f, *args: self.idle.append((f, args))
        glib.timeout_add_seconds = lambda _s, f: self.timers.append(f)
        threading = mock.MagicMock()
        threading.Thread = lambda target, args, daemon: mock.MagicMock(
            start=lambda: self.threads.append((target, args))
        )
        for name, stand_in in (
            ("time", self.clock),
            ("GLib", glib),
            ("threading", threading),
            ("utils", mock.MagicMock()),
        ):
            patcher = mock.patch.object(generic_page, name, stand_in)
            patcher.start()
            self.addCleanup(patcher.stop)
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        self.home = Home(self.clock)
        self.home.tidal = ["evening", "mixes"]

    def answer(self):
        """TIDAL answers what was asked"""
        while self.threads:
            target, args = self.threads.pop(0)
            target(*args)
        while self.idle:
            function, args = self.idle.pop(0)
            function(*args)

    def come_back(self, after):
        self.clock.now += after
        self.home.refresh_if_old()

    def test_not_asked_again_within_the_hour(self):
        self.come_back(HOUR - 1)
        self.answer()
        self.assertEqual(self.home.asked, 0)
        self.assertEqual(self.home.shown(), ["morning"])

    def test_new_rows_instead_of_the_old_ones_after_an_hour(self):
        old = self.home.rows[0]
        self.come_back(HOUR)
        self.assertEqual(self.home.content_stack.name, "loading")
        self.answer()
        self.assertEqual(self.home.content_stack.name, "content")
        self.assertEqual(self.home.shown(), ["evening", "mixes"])
        # The old rows are let go, Retry and the new rows still work
        self.assertFalse(old.button.connected)
        self.assertTrue(self.home.retry_button.connected)
        self.assertTrue(all(row.button.connected for row in self.home.rows))
        self.come_back(HOUR - 1)
        self.answer()
        self.assertEqual(self.home.asked, 1)

    def test_without_a_network_the_old_rows_stay(self):
        self.home.tidal = None
        self.come_back(HOUR)
        self.answer()
        self.assertEqual(self.home.content_stack.name, "content")
        self.assertEqual(self.home.shown(), ["morning"])
        self.assertTrue(self.home.rows[0].button.connected)
        # Not at every visit, but again a bit later
        self.come_back(60)
        self.answer()
        self.assertEqual(self.home.asked, 1)
        self.home.tidal = ["evening"]
        self.come_back(HOUR)
        self.answer()
        self.assertEqual(self.home.shown(), ["evening"])

    def test_a_late_answer_doesnt_change_home_while_its_looked_at(self):
        self.come_back(HOUR)
        self.timers.pop()()
        self.assertEqual(self.home.content_stack.name, "content")
        self.answer()
        self.assertEqual(self.home.shown(), ["morning"])
        self.come_back(60)
        self.assertEqual(self.home.shown(), ["evening", "mixes"])
        self.assertEqual(self.home.asked, 1)

    def test_a_late_answer_is_used_at_once_when_another_page_is_shown(self):
        self.come_back(HOUR)
        self.timers.pop()()
        self.home.looked_at = False
        self.answer()
        self.assertEqual(self.home.shown(), ["evening", "mixes"])

    def test_the_old_rows_stay_when_the_new_ones_cant_be_shown(self):
        self.home.tidal = ["evening", "broken"]
        self.come_back(HOUR)
        self.answer()
        self.assertEqual(self.home.content_stack.name, "content")
        self.assertEqual(self.home.shown(), ["morning"])
        self.assertEqual(self.home.title, "morning")
        self.assertEqual([row.name for row in self.home.rows], ["morning"])
        self.assertTrue(self.home.rows[0].button.connected)
        self.assertTrue(self.home.retry_button.connected)

    def test_asked_once_when_shown_again_while_waiting(self):
        self.come_back(HOUR)
        self.come_back(1)
        self.assertEqual(len(self.threads), 1)

    def test_nothing_happens_after_logging_out(self):
        self.come_back(HOUR)
        self.home.open = False
        self.answer()
        self.assertEqual(self.home.shown(), ["morning"])


if __name__ == "__main__":
    unittest.main()
