# Searching a long playlist loads the rest of its songs first: the loading indicator
# shows until they are here, so an empty list means that nothing matches (#693).

import unittest
from types import SimpleNamespace
from unittest import mock

import support  # noqa: F401

from high_tide.lib import utils  # noqa: F401  (before the pages, which need it)
from high_tide.pages import track_list_page
from high_tide.pages.track_list_page import TrackListPage


class Spinner:
    visible = False

    def set_visible(self, visible):
        self.visible = visible


class AutoLoad:
    items_limit = 50
    function = None

    def __init__(self):
        self.spinner = Spinner()
        self.items = []

    def set_function(self, function):
        self.function = function

    def set_items(self, items):
        self.spinner.set_visible(False)
        self.items = items


class Page:
    """What a playlist's page needs for a search, without its window"""

    current_sort = 0
    search_query = ""
    loading_all = False
    changed_while_loading = False

    def __getattr__(self, name):
        return getattr(TrackListPage, name).__get__(self)

    def __init__(self, songs):
        self.item = SimpleNamespace(
            tracks=lambda limit=50, offset=0: songs[offset : offset + limit]
        )
        self.songs = songs
        self.original_tracks = songs[:50]
        self.auto_load = AutoLoad()
        self.sort_dropdown = SimpleNamespace(get_selected=lambda: 0)

    def _whole_length(self):
        return len(self.songs)

    def search(self, text):
        self._on_search_changed(SimpleNamespace(get_text=lambda: text))


class PlaylistSearchSpinnerTest(unittest.TestCase):
    def setUp(self):
        self.loads = []
        thread = mock.patch.object(
            track_list_page.threading,
            "Thread",
            lambda target, daemon: SimpleNamespace(
                start=lambda: self.loads.append(target)
            ),
        )
        idle = mock.patch.object(track_list_page.GLib, "idle_add", lambda f, *a: f(*a))
        for patch in (thread, idle):
            patch.start()
            self.addCleanup(patch.stop)

    def page(self, length):
        return Page(
            [
                SimpleNamespace(id=n, name=f"Song {n}", artists=[], album=None)
                for n in range(length)
            ]
        )

    def test_shows_until_the_whole_playlist_is_searched(self):
        page = self.page(300)
        page.search("song 299")
        self.assertTrue(page.auto_load.spinner.visible)
        page.search("song 298")
        self.assertTrue(page.auto_load.spinner.visible)
        self.loads.pop()()
        self.assertFalse(page.auto_load.spinner.visible)
        self.assertEqual([t.id for t in page.auto_load.items], [298])

    def test_goes_away_when_nothing_matches(self):
        page = self.page(300)
        page.search("nothing like it")
        self.assertTrue(page.auto_load.spinner.visible)
        self.loads.pop()()
        self.assertFalse(page.auto_load.spinner.visible)
        self.assertEqual(page.auto_load.items, [])

    def test_not_shown_with_every_song_here(self):
        page = self.page(20)
        page.search("song 1")
        self.assertFalse(page.auto_load.spinner.visible)
        self.assertEqual(self.loads, [])

    def test_goes_away_when_the_search_is_cleared(self):
        page = self.page(300)
        page.search("song 299")
        page.search("")
        self.assertFalse(page.auto_load.spinner.visible)

    def test_a_song_removed_meanwhile(self):
        page = self.page(51)
        page.search("song 1")
        # The last one, which isn't among the songs kept: there's nothing left to load
        page.songs.pop()
        page.changed_while_loading = True
        self.loads.pop()()
        self.assertFalse(page.auto_load.spinner.visible)


if __name__ == "__main__":
    unittest.main()
