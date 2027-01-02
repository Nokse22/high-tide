# The tooltip with the whole name of a song, artist or album: only while it's cut off.

import unittest
from unittest.mock import Mock, patch

import support  # noqa: F401

from high_tide import window  # noqa: F401
from high_tide.widgets import link_label_widget


class FullNameTest(unittest.TestCase):
    def setUp(self):
        link_label_widget._ask_timer = 0
        glib = patch.object(link_label_widget, "GLib")
        self.glib = glib.start()
        self.glib.timeout_add.return_value = 7
        self.addCleanup(glib.stop)

    def label(self, cut_off):
        label = Mock()
        label.get_layout().is_ellipsized.return_value = cut_off
        label.get_text.return_value = "Spark Of The Everflame - Let Time Begin"
        # GTK asks at once
        label.trigger_tooltip_query.side_effect = lambda: self.ask(label)
        return label

    def ask(self, label):
        """What the tooltip says, None without one"""
        tooltip = Mock()
        if not link_label_widget._on_query_tooltip(label, 0, 0, False, tooltip):
            tooltip.set_text.assert_not_called()
            return None
        return tooltip.set_text.call_args.args[0]

    def test_a_name_cut_off(self):
        self.assertEqual(
            self.ask(self.label(True)), "Spark Of The Everflame - Let Time Begin"
        )

    def test_nothing_for_one_that_fits(self):
        self.assertIsNone(self.ask(self.label(False)))
        self.glib.timeout_add.assert_not_called()

    def test_asks_again_once_the_pointer_rests(self):
        label = self.label(True)
        self.ask(label)
        self.ask(label)
        # Only after the last move, and that one doesn't ask for another
        self.glib.source_remove.assert_called_once_with(7)
        self.assertEqual(self.glib.timeout_add.call_count, 2)
        link_label_widget._ask_again(label)
        label.trigger_tooltip_query.assert_called_once_with()
        self.assertEqual(self.glib.timeout_add.call_count, 2)
        self.assertFalse(link_label_widget._asking_again)


if __name__ == "__main__":
    unittest.main()
