# Reading playlists from TIDAL's answers: one kept for when there's no network, and the
# folder listing, which says in its own words whether a playlist is public. Nothing is
# sent.

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import support  # noqa: F401
import requests
import tidalapi

from high_tide.lib import answers, utils
from high_tide.pages.track_list_page import TrackListPage

PLAYLIST = {
    "uuid": "a-playlist",
    "title": "Mine",
    "numberOfTracks": 1,
    "numberOfVideos": 0,
    "creator": {"id": 1},
    "description": "",
    "duration": 60,
    "type": "USER",
    "image": "a",
    "squareImage": "b",
    "promotedArtists": [],
}


class KeptPlaylistTest(unittest.TestCase):
    def test_a_playlist_seen_before_opens_without_a_network(self):
        session = tidalapi.Session()
        network = [True]

        def ask(*args):
            if not network:
                raise requests.ConnectionError
            response = requests.Response()
            response.status_code = 200
            response._content = json.dumps(PLAYLIST).encode()
            response.headers["etag"] = "1"
            response.request = requests.Request("GET", "https://a").prepare()
            return response

        session.request.basic_request = ask
        answers.install(session, Path(tempfile.mkdtemp()))
        tidalapi.playlist.Playlist(session, "a-playlist")
        network.clear()
        self.addCleanup(setattr, answers, "_unreachable_until", 0.0)
        kept = tidalapi.playlist.Playlist(session, "a-playlist")
        self.assertEqual(kept.name, "Mine")


class FolderListingTest(unittest.TestCase):
    def read(self, sharing_level):
        item = {"itemType": "PLAYLIST", "data": {**PLAYLIST, "sharingLevel": sharing_level}}
        with mock.patch.object(utils, "session", tidalapi.Session(), create=True):
            return utils._parse_collection_item(item)

    def test_whether_a_playlist_is_public(self):
        self.assertTrue(self.read("PUBLIC").public)
        self.assertFalse(self.read("PRIVATE").public)


class LengthTest(unittest.TestCase):
    def test_videos_are_in_the_list_but_not_in_the_number_of_tracks(self):
        playlist = tidalapi.playlist.Playlist(tidalapi.Session(), None)
        playlist.num_tracks, playlist.num_videos = 50, 5
        page = SimpleNamespace(item=playlist, original_tracks=[None] * 50)
        page._whole_length = lambda: TrackListPage._whole_length(page)
        self.assertFalse(TrackListPage._all_loaded(page))
        page.original_tracks += [None] * 5
        self.assertTrue(TrackListPage._all_loaded(page))


if __name__ == "__main__":
    unittest.main()
