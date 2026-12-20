# The player's More menu. What went wrong: it was made once, so it stayed about the first
# song it was opened for (Show credits, Go to album and Go to track radio opened that one's).

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import support  # noqa: F401

from high_tide import window
from high_tide.widgets import track_menu


class PlayerMenuTest(unittest.TestCase):
    def opened(self, button, track):
        """The menu shown when the button is pressed while track plays"""
        menu = track_menu.TrackMenu(Mock(), button, track, [])
        menu.prepare = Mock()
        with patch.object(track_menu.Gtk, "PopoverMenu") as popover:
            popover.new_from_model_full.side_effect = lambda model, _flags: Mock(
                get_menu_model=lambda: model
            )
            menu._on_button_opens()
            menu._on_button_opens()
        self.assertLessEqual(popover.new_from_model_full.call_count, 1)
        return menu.menu, button.get_popover().get_menu_model()

    def test_the_next_song_gets_its_own_menu(self):
        button = Mock()
        button.get_popover.return_value = None
        button.set_popover = lambda p: setattr(button.get_popover, "return_value", p)
        for song in (1, 2):
            own, shown = self.opened(button, SimpleNamespace(id=song))
            self.assertIs(shown, own)

    def test_an_open_menu_stays_about_its_song(self):
        win = Mock(_more_menu="the open one", _more_menu_signals=[])
        win.more_button.get_active.return_value = True
        with patch.object(window, "TrackMenu"):
            window.HighTideWindow._set_more_menu(win, SimpleNamespace(id=2))
        self.assertEqual(win._more_menu, "the open one")

    def test_once_closed_it_is_the_playing_songs(self):
        playing = SimpleNamespace(id=2)
        win = Mock(_more_menu=SimpleNamespace(track=SimpleNamespace(id=1)))
        win.player_object.playing_track = playing
        win.more_button.get_active.return_value = False
        with patch.object(window.GLib, "idle_add", lambda f: f()):
            window.HighTideWindow._on_more_button_active(win)
        win._set_more_menu.assert_called_once_with(playing)


if __name__ == "__main__":
    unittest.main()
