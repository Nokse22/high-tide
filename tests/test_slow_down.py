# When TIDAL asks to slow down (a 429, or a 403 for suspected abuse), python-tidal
# asks it nothing for a while and every question fails at once. That pause says
# nothing about the login, so the start doesn't drop it, and pages TIDAL answered
# before come from the saved answers meanwhile. Nothing is sent.

import tempfile
import unittest
from pathlib import Path

import support  # noqa: F401
import requests
import tidalapi

from high_tide.lib import answers
from high_tide.lib.tidal_compat import AbuseDetected, TidalBackoffError
from high_tide.window import HighTideWindow

ALBUM = "albums/1"


def answered(text):
    response = requests.Response()
    response.status_code = 200
    response.encoding = "utf-8"
    response._content = text.encode()
    return response


class SavedAnswersTest(unittest.TestCase):
    def setUp(self):
        self.session = tidalapi.Session()
        self.reply = lambda *args: answered('{"id": 1}')
        self.session.request.basic_request = lambda *args: self.reply(*args)
        answers.install(self.session, Path(tempfile.mkdtemp()))

    def test_a_page_seen_before_comes_from_the_saved_answer(self):
        self.session.request.basic_request("GET", ALBUM)

        def paused(*args):
            raise TidalBackoffError(60, "rate limited (HTTP 429)")

        self.reply = paused
        kept = self.session.request.basic_request("GET", ALBUM)
        self.assertEqual(kept.json(), {"id": 1})

    def test_a_page_never_seen_still_fails(self):
        def paused(*args):
            raise TidalBackoffError(60, "rate limited (HTTP 429)")

        self.reply = paused
        with self.assertRaises(TidalBackoffError):
            self.session.request.basic_request("GET", "albums/2")


class LoginKeptTest(unittest.TestCase):
    def test_the_pause_says_nothing_about_the_login(self):
        self.assertTrue(HighTideWindow._no_answer(TidalBackoffError(60, "429")))
        self.assertTrue(HighTideWindow._no_answer(AbuseDetected("abuse")))

    def test_a_login_turned_down_still_counts(self):
        self.assertFalse(
            HighTideWindow._no_answer(tidalapi.exceptions.AuthenticationError())
        )


if __name__ == "__main__":
    unittest.main()
