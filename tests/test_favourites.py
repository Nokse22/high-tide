# All liked songs, albums, artists and mixes are loaded, not only the first 50:
# python-tidal gives 50 unless it's asked for more, and TIDAL has a limit too.

import unittest
from types import SimpleNamespace
from unittest import mock

import support  # noqa: F401

from high_tide.lib import utils


class AllFavouritesTest(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(utils, "sort_order", lambda kind: ("DATE", "DESC"))
        patch.start()
        self.addCleanup(patch.stop)

    def load(self, kind, count, most):
        """Load count liked things from a TIDAL that gives at most most at once"""
        self.asked = []

        def fetch(limit=50, offset=0, order=None, order_direction=None):
            self.asked.append((limit, offset))
            end = min(count, offset + min(limit, most))
            return [SimpleNamespace(id=i) for i in range(offset, end)]

        return [i.id for i in utils.sorted_fetch(kind, fetch)()]

    def test_all_are_loaded(self):
        for count in (0, 1, 49, 50, 51, 130, 1000, 2345):
            with self.subTest(count=count):
                self.assertEqual(self.load("tracks", count, 1000), list(range(count)))

    def test_all_are_loaded_when_tidal_gives_fewer_than_asked(self):
        self.assertEqual(self.load("albums", 330, 100), list(range(330)))

    def test_any_page_size(self):
        for count in (0, 4, 5, 6, 10, 17):
            with self.subTest(count=count):
                liked = [SimpleNamespace(id=i) for i in range(count)]
                found = utils._fetch_all(
                    lambda limit, offset: liked[offset : offset + limit], 5
                )
                self.assertEqual(found, liked)

    def test_few_take_one_question(self):
        self.load("tracks", 17, 1000)
        self.assertEqual(self.asked, [(1000, 0)])

    def test_mixes_are_asked_50_at_a_time(self):
        # TIDAL answers more than 50 with an error
        self.assertEqual(self.load("mixes", 55, 50), list(range(55)))
        self.assertEqual({limit for limit, _offset in self.asked}, {50})

    def test_one_page_is_still_one_page(self):
        asked = []
        fetch = utils.sorted_fetch("tracks", lambda **kw: asked.append(kw) or [])
        fetch(limit=50, offset=100)
        self.assertEqual([(a["limit"], a["offset"]) for a in asked], [(50, 100)])


if __name__ == "__main__":
    unittest.main()
