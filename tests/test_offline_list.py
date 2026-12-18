# Downloading an album or playlist first lists it on TIDAL for this device. TIDAL's
# list can take a while to show it: when TIDAL said yes, the download goes ahead.
# A stand-in for TIDAL, nothing is sent.

import importlib
import unittest
from types import SimpleNamespace
from unittest import mock

import support  # noqa: F401

# high_tide.lib also has a downloads attribute (the running download manager)
downloads = importlib.import_module("high_tide.lib.downloads")


class FakeTidal:
    def __init__(self, status, shows_after=None):
        self.status, self.shows_after, self.posts = status, shows_after, 0

    def request(self, method, path, **kwargs):
        self.posts += 1
        if self.status is None:
            return None
        return SimpleNamespace(
            status_code=self.status, ok=200 <= self.status < 300, text=""
        )

    def listed(self, kind):
        shown = self.shows_after is not None and self.posts >= self.shows_after
        return ["111", "42"] if shown else ["111"]


class ListOnTidalTest(unittest.TestCase):
    def run_with(self, tidal, kind="album"):
        manager = downloads.DownloadManager.__new__(downloads.DownloadManager)
        manager._request = tidal.request
        manager._listed = tidal.listed
        manager._offline_path = lambda kind: "offline"
        with mock.patch.object(downloads.time, "sleep"):
            return manager._list_on_tidal(kind, "42")

    def test_shown_at_once(self):
        tidal = FakeTidal(204, shows_after=1)
        self.assertTrue(self.run_with(tidal))
        self.assertEqual(tidal.posts, 1)

    def test_shown_on_a_later_try(self):
        self.assertTrue(self.run_with(FakeTidal(204, shows_after=2)))

    def test_taken_but_not_shown_yet(self):
        # TIDAL answered 204 every time, its list stayed behind: still downloaded
        tidal = FakeTidal(204)
        self.assertTrue(self.run_with(tidal))
        self.assertEqual(tidal.posts, 3)

    def test_playlist_taken_but_not_shown_yet(self):
        self.assertTrue(self.run_with(FakeTidal(204), kind="playlist"))

    def test_refused(self):
        self.assertFalse(self.run_with(FakeTidal(500)))

    def test_no_answer(self):
        self.assertFalse(self.run_with(FakeTidal(None)))


if __name__ == "__main__":
    unittest.main()
