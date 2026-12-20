# Explore's search field. What went wrong: Enter in the empty field opened a search for
# nothing, and a click on an empty part of the page left the suggestions open.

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
