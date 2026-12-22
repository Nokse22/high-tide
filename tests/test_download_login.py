# TIDAL lets only the browser login download: to TIDAL it's its phone app. A QR code
# login is its car app, which TIDAL never registers for downloads, so every download
# failed with "TIDAL didn't allow downloads on this device" and nothing said why.
# TIDAL is a stand-in here, nothing is downloaded.

import importlib
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import support  # noqa: F401
from gi.repository import GLib
from tidalapi.album import Album

from high_tide.lib import utils

downloads = importlib.import_module("high_tide.lib.downloads")


class DownloadLoginTest(unittest.TestCase):
    def setUp(self):
        folder = Path(tempfile.mkdtemp())
        self.said = []
        self.asked = []
        patcher = mock.patch.object(
            utils, "send_toast", lambda text, _seconds: self.said.append(text)
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.album = Album.__new__(Album)
        self.album.id, self.album.name = 42, "Horizon"
        session = SimpleNamespace(user=SimpleNamespace(id=7))
        self.manager = downloads.DownloadManager(
            SimpleNamespace(), session, folder / "downloads.json"
        )
        self.manager._request = self.request

    def request(self, method, path, **kwargs):
        self.asked.append((method, path))
        if method == "GET" and path == "sessions":
            return SimpleNamespace(
                ok=True, json=lambda: {"client": {"id": 5, "authorizedForOffline": False}}
            )
        # TIDAL refuses to register the device
        return SimpleNamespace(ok=False, text="refused")

    def download(self, times=1):
        context = GLib.MainContext.default()
        for _ in range(times):
            self.manager._set_up(self.album)
        end = time.monotonic() + 1
        while time.monotonic() < end:
            context.iteration(False)
            time.sleep(0.01)

    def set_login(self, qr):
        patcher = mock.patch.object(utils, "device_login", qr, create=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_qr_code_login_is_told_to_use_the_browser_login(self):
        self.set_login(True)
        self.download(times=2)
        self.assertEqual(len(self.said), 1)
        self.assertIn("browser login", self.said[0])
        self.assertIn("instead of the QR code", self.said[0])
        # TIDAL isn't asked: it always refuses this login
        self.assertEqual(self.asked, [])

    def test_a_browser_login_refused_says_so_as_before(self):
        self.set_login(False)
        self.download()
        self.assertEqual(self.said, ["TIDAL didn't allow downloads on this device"])
        self.assertIn(("POST", "users/7/clients/offline"), self.asked)


if __name__ == "__main__":
    unittest.main()
