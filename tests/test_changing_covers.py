# TIDAL changes the picture of a playlist or mix, and the songs of a mix, while its
# id stays: High Tide went on showing the ones it saved first. Nothing is
# downloaded here.

import importlib
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import requests
import support  # noqa: F401
from tidalapi.exceptions import ObjectNotFound
from tidalapi.mix import ImageResponse, MixV2
from tidalapi.playlist import Playlist

from high_tide.lib import cache, utils

downloads = importlib.import_module("high_tide.lib.downloads")
LIST = "36ea71a8-445e-41a4-82ab-6628c581535d"


def playlist(picture: str) -> Playlist:
    item = Playlist.__new__(Playlist)
    item.id, item.square_picture, item.picture = LIST, picture, None
    item.image = lambda dimensions: f"https://pictures/{picture}/{dimensions}"
    return item


def mix(picture: str) -> MixV2:
    item = MixV2.__new__(MixV2)
    url = f"https://pictures/{picture}"
    item.id, item.images = "016b9cbf", ImageResponse(small=url, medium=url, large=url)
    return item


class CoversTest(unittest.TestCase):
    def setUp(self):
        self.dir = utils.IMG_DIR = Path(tempfile.mkdtemp())
        self.asked = []
        self.network = True
        patcher = mock.patch.object(utils.requests, "get", self.get)
        patcher.start()
        self.addCleanup(patcher.stop)

    def get(self, url, **_kwargs):
        if not self.network:
            raise requests.ConnectionError("no network")
        self.asked.append(url)
        return SimpleNamespace(status_code=200, content=url.encode())

    def shown(self, item) -> str | None:
        path = utils.get_image_url(item, 320)
        return path and Path(path).read_text()

    def age(self, days=2):
        """Make every saved picture last used this many days ago"""
        then = time.time() - days * 24 * 60 * 60
        for path in self.dir.iterdir():
            os.utime(path, (then, then))

    def test_a_new_picture_replaces_the_old_one(self):
        for make in (playlist, mix):
            with self.subTest(make.__name__):
                self.assertIn("first", self.shown(make("first")))
                self.age()
                self.assertIn("second", self.shown(make("second")))
        # One each: the old ones are gone
        self.assertEqual(len(list(self.dir.iterdir())), 2)

    def test_an_old_picture_still_being_shown_stays(self):
        # The mixes listed at start had yesterday's picture, Home got today's: the
        # card about to show yesterday's found its file deleted and showed it broken
        for make in (playlist, mix):
            with self.subTest(make.__name__):
                earlier = utils.get_image_url(make("yesterday"), 320)
                self.assertIn("today", self.shown(make("today")))
                self.assertIn("yesterday", Path(earlier).read_text())
                # And asked for again, it doesn't take today's away either
                self.assertIn("yesterday", self.shown(make("yesterday")))
                self.assertIn("today", self.shown(make("today")))

    def test_the_same_picture_is_downloaded_once(self):
        for make in (playlist, mix):
            self.asked.clear()
            self.shown(make("first"))
            self.shown(make("first"))
            self.assertEqual(len(self.asked), 1)

    def test_one_saved_by_an_older_version_is_replaced(self):
        (self.dir / f"{LIST}_320.jpg").write_text("saved in September")
        self.age()
        self.assertIn("now", self.shown(playlist("now")))
        self.assertEqual(len(list(self.dir.iterdir())), 1)

    def test_without_a_network_the_old_picture_stays(self):
        self.shown(playlist("first"))
        self.network = False
        self.assertIn("first", self.shown(playlist("second")))

    def test_without_a_network_the_last_one_used(self):
        self.shown(playlist("first"))
        self.age(0.5)
        self.shown(playlist("second"))
        self.network = False
        self.assertIn("second", self.shown(playlist("third")))
        self.network = True
        self.age(0.5)
        self.shown(playlist("first"))
        self.network = False
        self.assertIn("first", self.shown(playlist("third")))

    def test_other_sizes_are_left_alone(self):
        utils.get_image_url(playlist("first"), 640)
        self.shown(playlist("second"))
        self.assertEqual(len(list(self.dir.iterdir())), 2)

    def test_the_cover_of_a_downloaded_playlist_is_kept(self):
        manager = downloads.DownloadManager.__new__(downloads.DownloadManager)
        manager._cover_ids = frozenset({LIST, "123"})
        name = Path(utils.get_image_url(playlist("first"), 320)).name
        self.assertTrue(manager.keeps_cover(name))
        for kept in ("123_320.jpg", "123_640.mp4", f"{LIST}_320.jpg"):
            self.assertTrue(manager.keeps_cover(kept), kept)
        for other in ("124_320.jpg", "artist_123_320.jpg"):
            self.assertFalse(manager.keeps_cover(other), other)


class MixSongsTest(unittest.TestCase):
    def setUp(self):
        self.cache = cache.HTCache(None)
        self.cache.mixes = {}

    def ask(self, answer):
        with mock.patch.object(cache, "Mix", side_effect=[answer]):
            return self.cache.get_mix("016b9cbf")

    def test_todays_songs(self):
        self.ask("yesterday's")
        self.assertEqual(self.ask("today's"), "today's")

    def test_the_last_ones_when_tidal_cant_be_asked(self):
        self.ask("yesterday's")
        self.assertEqual(self.ask(requests.ConnectionError()), "yesterday's")

    def test_never_seen_and_tidal_cant_be_asked(self):
        with self.assertRaises(requests.ConnectionError):
            self.ask(requests.ConnectionError())

    def test_a_mix_that_is_gone(self):
        self.ask("yesterday's")
        with self.assertRaises(ObjectNotFound):
            self.ask(ObjectNotFound())


if __name__ == "__main__":
    unittest.main()
