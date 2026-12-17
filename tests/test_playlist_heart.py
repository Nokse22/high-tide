# TIDAL deletes one of the user's own playlists when it's taken out of the collection,
# so the heart on its page asks first, like Delete playlist. Nothing is sent.

import unittest
from types import SimpleNamespace
from unittest import mock

import support  # noqa: F401
import tidalapi

from high_tide.lib import utils


def playlist(creator_id):
    made = tidalapi.playlist.Playlist(tidalapi.Session(), None)
    made.id, made.name = "a-playlist", "Mine"
    made.creator = SimpleNamespace(id=creator_id)
    return made


class HeartTest(unittest.TestCase):
    def setUp(self):
        self.removed = []
        self.asked = []
        for name, stand_in in (
            ("session", SimpleNamespace(user=SimpleNamespace(id=1))),
            ("favourite_playlists", []),
            ("th_add_to_my_collection", lambda btn, item: None),
            ("th_remove_from_my_collection", lambda btn, item: self.removed.append(item)),
            ("ask_delete_playlist", self.asked.append),
        ):
            patch = mock.patch.object(utils, name, stand_in, create=True)
            patch.start()
            self.addCleanup(patch.stop)

    def press(self, item):
        filled = SimpleNamespace(get_icon_name=lambda: "heart-filled-symbolic")
        with mock.patch.object(utils.threading, "Thread") as thread:
            thread.side_effect = lambda target, args, **kw: SimpleNamespace(
                start=lambda: target(*args)
            )
            utils.on_in_to_my_collection_button_clicked(filled, item)

    def test_my_own_playlist_is_asked_about_first(self):
        mine = playlist(1)
        self.press(mine)
        self.assertEqual((self.removed, self.asked), ([], [mine]))

    def test_a_saved_playlist_just_leaves_the_collection(self):
        saved = playlist(2)
        self.press(saved)
        self.assertEqual((self.removed, self.asked), ([saved], []))

    def test_my_own_playlist_is_always_in_the_collection(self):
        self.assertTrue(utils.is_favourited(playlist(1)))
        self.assertFalse(utils.is_favourited(playlist(2)))


if __name__ == "__main__":
    unittest.main()
