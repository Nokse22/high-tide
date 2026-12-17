# Playlist folders: deleting one with many playlists in it, or one High Tide can't read,
# and folders that are gone. A stand-in plays TIDAL; nothing is sent.

import unittest
from types import SimpleNamespace
from unittest import mock

import support  # noqa: F401
import tidalapi

from high_tide.lib import answers, utils


def folder_item(folder_id):
    return {
        "itemType": "FOLDER",
        "trn": f"trn:folder:{folder_id}",
        "name": folder_id,
        "data": {"id": folder_id, "totalNumberOfItems": 0},
    }


def unreadable_item(number):
    return {"itemType": "PLAYLIST", "trn": f"trn:playlist:{number}", "data": {}}


class FoldersTest(unittest.TestCase):
    def setUp(self):
        self.listed = []
        self.moves = []

        def request(method, path, base_url=None, params=None):
            if method == "PUT":
                trns = params["trns"].split(",")
                # What TIDAL answers: "trns: size must be between 0 and 20"
                self.assertLessEqual(len(trns), 20)
                self.moves += trns
                return None
            start = int(params.get("cursor") or 0)
            end = start + params["limit"]
            more = str(end) if end < len(self.listed) else None
            answer = {"items": self.listed[start:end], "cursor": more}
            return SimpleNamespace(json=lambda: answer)

        session = tidalapi.Session()
        session.request.request = request
        glib = SimpleNamespace(idle_add=lambda *args: None)
        for name, stand_in in (
            ("session", session),
            ("GLib", glib),
            ("sort_order", lambda kind: ("DATE", "DESC")),
        ):
            patch = mock.patch.object(utils, name, stand_in, create=True)
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(utils.forget_account)

    def test_everything_leaves_a_folder_before_it_is_deleted(self):
        self.listed = [unreadable_item(number) for number in range(65)]
        removed = []
        # Not as it was listed before the network was gone for a moment
        answers._unreachable_until = float("inf")
        self.addCleanup(answers.ask_again)
        folder = SimpleNamespace(
            id="a", name="a", remove=lambda: removed.append(len(self.moves)) or True
        )
        utils.th_delete_folder(folder)
        self.assertEqual(self.moves, [item["trn"] for item in self.listed])
        self.assertEqual(removed, [65])
        self.assertFalse(answers.unreachable())

    def test_a_folder_deleted_in_another_app_is_forgotten(self):
        self.listed = [folder_item("a"), folder_item("b")]
        utils.folder_contents()
        self.listed = [folder_item("b")]
        utils.folder_contents()
        self.assertEqual(list(utils.folders), ["b"])

    def test_folders_are_forgotten_at_logout(self):
        self.listed = [folder_item("a")]
        utils.folder_contents()
        utils.forget_account()
        self.assertEqual(utils.folders, {})


if __name__ == "__main__":
    unittest.main()
