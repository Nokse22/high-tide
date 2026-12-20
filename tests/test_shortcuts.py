# The playback keys. What went wrong: Ctrl+S and Ctrl+R did nothing while a Cyrillic
# layout was in use, and holding Space played and paused many times a second.

import unittest
from unittest.mock import Mock

import support  # noqa: F401
from gi.repository import Gdk

from high_tide.window import HighTideWindow

CTRL = Gdk.ModifierType.CONTROL_MASK
SPACE, S, R = 65, 39, 27  # the keys' places on the keyboard


class Window:
    """The parts of the window that handle the playback keys"""

    _NAV_KEYS = HighTideWindow._NAV_KEYS
    _on_playback_key = HighTideWindow._on_playback_key
    _on_key_released = HighTideWindow._on_key_released
    _pressed_again = HighTideWindow._pressed_again
    _is_letter = staticmethod(HighTideWindow._is_letter)

    def __init__(self):
        self.is_logged_in = True
        self._held_key = None
        self._focus_by_keyboard = False
        self.player_object = Mock()
        self.shuffle_button = Mock()
        self.on_repeat_clicked = Mock()
        self.get_focus = lambda: None
        self._typing_in = lambda widget: False

    def press(self, keyval, keycode, mods=0, types=None):
        """types: the Latin letter on the pressed key, which GTK finds by its place"""
        event = Mock()
        event.matches = lambda letter, _mods: (
            Gdk.KeyMatch.PARTIAL if letter == types else Gdk.KeyMatch.NONE
        )
        controller = Mock()
        controller.get_current_event.return_value = event
        return self._on_playback_key(
            controller, keyval, keycode, Gdk.ModifierType(mods)
        )


class ShortcutsTest(unittest.TestCase):
    def setUp(self):
        self.win = Window()

    def test_letters_on_a_latin_layout(self):
        self.assertTrue(self.win.press(Gdk.KEY_s, S, CTRL, Gdk.KEY_s))
        self.win.shuffle_button.set_active.assert_called_once()
        self.assertTrue(self.win.press(Gdk.KEY_R, R, CTRL, Gdk.KEY_r))
        self.win.on_repeat_clicked.assert_called_once()

    def test_letters_on_a_cyrillic_layout(self):
        self.assertTrue(self.win.press(Gdk.KEY_Cyrillic_yeru, S, CTRL, Gdk.KEY_s))
        self.win.shuffle_button.set_active.assert_called_once()
        self.assertTrue(self.win.press(Gdk.KEY_Cyrillic_ka, R, CTRL, Gdk.KEY_r))
        self.win.on_repeat_clicked.assert_called_once()

    def test_another_latin_letter_on_the_same_key_is_left_alone(self):
        # Dvorak has O where S is on the other layout
        self.assertFalse(self.win.press(Gdk.KEY_o, S, CTRL, Gdk.KEY_s))
        self.win.shuffle_button.set_active.assert_not_called()

    def test_held_space_plays_or_pauses_once(self):
        for _ in range(30):
            self.assertTrue(self.win.press(Gdk.KEY_space, SPACE))
        self.win.player_object.play_pause.assert_called_once_with()

    def test_space_again_after_letting_go(self):
        self.win.press(Gdk.KEY_space, SPACE)
        self.win._on_key_released()
        self.win.press(Gdk.KEY_space, SPACE)
        self.assertEqual(self.win.player_object.play_pause.call_count, 2)

    def test_held_volume_key_goes_on(self):
        adjustment = self.win.volume_button = Mock()
        adjustment.get_adjustment.return_value.get_value.return_value = 0.5
        self.win._show_volume_briefly = Mock()
        for _ in range(3):
            self.win.press(Gdk.KEY_Up, 111, CTRL)
        self.assertEqual(self.win._show_volume_briefly.call_count, 3)


if __name__ == "__main__":
    unittest.main()
