# "See all" of a row on an artist's page shows the whole row: TIDAL gives 50 at a time.

import unittest
from types import SimpleNamespace
from unittest import mock

import support
import tidalapi

from high_tide.lib import utils
from high_tide.pages.artist_page import HTArtistPage

TOTAL = 126


class ArtistRowTest(unittest.TestCase):
    def setUp(self):
        self.asked = []
        self.offline = False
        session = tidalapi.Session()
        session.locale = "en_US"
        session.request.request = self.request
        patch = mock.patch.object(utils, "session", session, create=True)
        patch.start()
        self.addCleanup(patch.stop)
        more = SimpleNamespace(api_path="pages/see-all", title="View all")
        self.row = SimpleNamespace(title="Appears On", _more=more)

    def request(self, method, path, params=None):
        self.asked.append((path, params.get("offset")))
        if self.offline:
            raise ConnectionError("no network")
        self.assertTrue(params["deviceType"] and params["locale"])
        start = params.get("offset", 0)
        albums = [
            {**support.sample("album"), "id": i}
            for i in range(start, min(start + 50, TOTAL))
        ]
        answer = {"items": albums, "totalNumberOfItems": TOTAL, "limit": 50}
        if path == "pages/see-all":
            paged = {**answer, "dataApiPath": "pages/data/rest"}
            module = {"type": "ALBUM_LIST", "title": "Appears On", "pagedList": paged}
            answer = {"rows": [{"modules": [module]}]}
        return SimpleNamespace(json=lambda: answer)

    def ids(self, full, **where):
        return [album.id for album in full(**where)]

    def test_scrolling_loads_the_whole_row(self):
        full = HTArtistPage._full_row(self.row, [])
        found = []
        while page := self.ids(full, limit=50, offset=len(found)):
            found += page
        self.assertEqual(found, list(range(TOTAL)))
        self.assertEqual([offset for _path, offset in self.asked], [None, 50, 100])

    def test_the_whole_row_at_once(self):
        full = HTArtistPage._full_row(self.row, [])
        self.assertEqual(self.ids(full), list(range(TOTAL)))

    def test_a_failure_is_not_the_end(self):
        full = HTArtistPage._full_row(self.row, [])
        self.ids(full, limit=50, offset=0)
        self.offline = True
        with self.assertRaises(ConnectionError):
            full(limit=50, offset=50)
        self.offline = False
        self.assertEqual(self.ids(full, limit=50, offset=50), list(range(50, 100)))

    def test_what_the_page_has_is_shown_when_it_cannot_be_loaded(self):
        self.offline = True
        full = HTArtistPage._full_row(self.row, ["shown"])
        self.assertEqual(full(limit=50, offset=0), ["shown"])
        self.assertEqual(full(limit=50, offset=1), [])


if __name__ == "__main__":
    unittest.main()
