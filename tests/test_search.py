# Explore's search field. What went wrong: Enter in the empty field opened a search for
# nothing, and a click on an empty part of the page left the suggestions open.
# The suggestions also stayed on top of every other window after switching to one.

import unittest
from unittest.mock import Mock

import support  # noqa: F401

from high_tide import window  # noqa: F401  (first: it loads the pages in order)
from high_tide.pages.explore_page import HTExplorePage
from high_tide.widgets.search_suggestions import SearchSuggestions


class EnterTest(unittest.TestCase):
    def enter(self, text):
        page, entry = Mock(), Mock()
        entry.get_text.return_value = text
        HTExplorePage.on_search_activated(page, entry)
        return page.search

    def test_nothing_typed(self):
        self.enter("").assert_not_called()
        self.enter("  ").assert_not_called()

    def test_something_typed(self):
        self.enter("nightwish").assert_called_once_with("nightwish")


class OtherWindowTest(unittest.TestCase):
    def suggestions(self, active):
        suggestions = Mock(generation=1)
        suggestions._in_active_window = lambda: SearchSuggestions._in_active_window(
            suggestions
        )
        root = suggestions.entry.get_root.return_value
        root.is_active.return_value = active
        # The field keeps the focus of its own window either way
        root.get_focus.return_value.is_ancestor.return_value = True
        return suggestions

    def test_switching_to_one_closes_them(self):
        for active in (True, False):
            suggestions = self.suggestions(active)
            SearchSuggestions._hide_unless_focused(suggestions)
            self.assertEqual(suggestions.hide.called, not active)

    def test_a_late_answer_doesnt_open_over_it(self):
        for active in (True, False):
            suggestions = self.suggestions(active)
            suggestions.entry.get_width.return_value = 300
            suggestions.list_box.get_row_at_index.side_effect = [None, Mock()]
            SearchSuggestions._show(suggestions, 1, (["nightwish"], [], []))
            self.assertEqual(suggestions.popover.popup.called, active)


class ClickTest(unittest.TestCase):
    def click(self, on_field=False, in_list=False):
        """Whether the suggestions were closed"""
        suggestions, clicks = Mock(), Mock()
        window = clicks.get_widget.return_value
        if not in_list:  # the list is a surface of its own
            event = clicks.get_current_event.return_value
            event.get_surface.return_value = window.get_surface.return_value
        window.pick.return_value.is_ancestor.return_value = on_field
        SearchSuggestions._on_click(suggestions, clicks, 1, 5, 5)
        return suggestions.hide.called

    def test_on_the_page_closes_them(self):
        self.assertTrue(self.click())

    def test_in_the_field_or_the_list_doesnt(self):
        self.assertFalse(self.click(on_field=True))
        self.assertFalse(self.click(in_list=True))


if __name__ == "__main__":
    unittest.main()
