# Names shown as they are, whatever is in them: in the messages at the bottom of the
# window and in menus.

import unittest
from types import SimpleNamespace
from unittest import mock

import support  # noqa: F401

from high_tide.lib import utils


class NamesTest(unittest.TestCase):
    def test_a_message_is_not_read_as_markup(self):
        shown = []
        overlay = SimpleNamespace(add_toast=shown.append)
        with mock.patch.object(utils, "toast_overlay", overlay, create=True):
            utils.send_toast("Deleted Rock & Roll <3", 2)
        self.assertFalse(shown[0].get_use_markup())
        self.assertEqual(shown[0].get_title(), "Deleted Rock & Roll <3")

    def test_underscores_stay_in_menus(self):
        self.assertEqual(utils.menu_label("my_gym_mix"), "my__gym__mix")
        self.assertEqual(utils.menu_label(None), "")


if __name__ == "__main__":
    unittest.main()
