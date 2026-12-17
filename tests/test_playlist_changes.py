# Changing a playlist when something goes wrong in the middle: the network, another app
# changing it at the same moment, the same song in it twice. A stand-in plays TIDAL;
# the only connections are to this computer.

import http.server
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

import support  # noqa: F401
import requests
from gi.repository import GObject

from high_tide.lib import answers, utils
from high_tide.widgets.auto_load_widget import HTAutoLoadWidget

on_playlists_changed = utils._on_playlists_changed  # ChangesTest replaces it


def song(song_id):
    return SimpleNamespace(id=song_id)


class StandInPlaylist:
    """What utils asks of a playlist being changed, on a plain list of song ids"""

    def __init__(self, ids, turned_down=0):
        self.ids = ids
        self.turned_down = turned_down

    def tracks(self, limit=None, offset=0):
        ids = self.ids[offset:]
        return [song(i) for i in (ids if limit is None else ids[:limit])]

    def remove_by_index(self, index):
        if self.turned_down:
            self.turned_down -= 1
            raise requests.HTTPError(response=SimpleNamespace(status_code=412))
        del self.ids[index]
        return True


class ChangesTest(unittest.TestCase):
    def setUp(self):
        self.said = []
        for name, stand_in in (
            ("send_toast", lambda text, seconds: self.said.append(text)),
            ("GLib", SimpleNamespace(idle_add=lambda function, *args: function(*args))),
            ("_on_playlists_changed", lambda: None),
        ):
            patch = mock.patch.object(utils, name, stand_in)
            patch.start()
            self.addCleanup(patch.stop)

    def remove(self, ids, song_id, turned_down=0, **where):
        playlist = StandInPlaylist(ids, turned_down)
        with mock.patch.object(utils, "_get_fresh_user_playlist", lambda p: playlist):
            utils.th_remove_from_playlist(
                SimpleNamespace(id="a", name="Mine"), song(song_id), **where
            )
        return playlist.ids

    def test_the_chosen_copy_of_a_song_is_removed(self):
        self.assertEqual(self.remove([1, 2, 1, 3], 1, index=None, copy=1), [1, 2, 3])
        self.assertEqual(self.remove([1, 2, 1, 3], 1, index=None, copy=-2), [2, 1, 3])
        self.assertEqual(self.remove([1, 2, 1, 3], 1, index=2), [1, 2, 3])

    def test_a_song_that_moved_is_found(self):
        self.assertEqual(self.remove([9, 1, 2, 3], 2, index=1), [9, 1, 3])

    def test_changed_by_another_app_at_that_moment(self):
        self.assertEqual(self.remove([1, 2, 3], 2, turned_down=1, index=1), [1, 3])
        self.assertEqual(self.said, ["Removed from Mine"])

    def test_a_playlist_made_without_its_song_is_not_a_failed_playlist(self):
        answer = SimpleNamespace(json=lambda: {"data": {}})
        session = SimpleNamespace(
            request=SimpleNamespace(request=lambda *a, **k: answer),
            config=SimpleNamespace(api_v2_location=""),
            parse_playlist=lambda data: SimpleNamespace(id="new"),
        )
        with mock.patch.object(utils, "session", session, create=True):
            with mock.patch.object(utils, "_add_at_the_end", side_effect=OSError):
                utils.th_create_playlist("New", "", song(1))
        self.assertEqual(self.said, ["Failed to add to playlist"])


    def test_the_lists_are_asked_of_tidal_after_a_change(self):
        # Not taken from the answers kept for when there is no network
        with (
            mock.patch.object(answers, "_unreachable_until", float("inf")),
            mock.patch.object(utils, "_update_collection_page", lambda: None),
            mock.patch.object(
                utils, "get_playlists", lambda: self.said.append(answers.unreachable())
            ),
        ):
            on_playlists_changed()
        self.assertEqual(self.said, [False])

    def test_create_pressed_twice_makes_one_playlist(self):
        class Dialog(GObject.Object):
            __gsignals__ = {
                "create-playlist": (GObject.SignalFlags.RUN_FIRST, None, (str, str))
            }
            close = present = lambda *args: None

        dialog, made, done = Dialog(), [], threading.Event()

        def make(title, *args):
            made.append(title)
            done.set()

        with (
            mock.patch("high_tide.new_playlist.NewPlaylistWindow", lambda: dialog),
            mock.patch.object(utils, "navigation_view", mock.Mock(), create=True),
            mock.patch.object(utils, "th_create_playlist", make),
        ):
            utils.new_playlist()
            dialog.emit("create-playlist", "New", "")
            dialog.emit("create-playlist", "New", "")
            done.wait(5)
            for thread in threading.enumerate():
                if thread is not threading.current_thread() and not thread.daemon:
                    thread.join(5)
        self.assertEqual(made, ["New"])


class LostAnswerTest(unittest.TestCase):
    """TIDAL made the change, but its answer got lost: asking again made a second
    playlist"""

    def test_a_change_is_sent_once(self):
        asked = []

        class Server(http.server.BaseHTTPRequestHandler):
            def answer(self):
                asked.append(self.command)
                self.connection.close()

            do_GET = do_PUT = do_POST = do_DELETE = answer

            def log_message(self, *args):
                pass

            def handle_one_request(self):
                try:
                    super().handle_one_request()
                except (OSError, ValueError):
                    self.close_connection = True

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Server)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        session = utils.create_tidal_session().request_session
        session.trust_env = False
        session.mount("http://", session.get_adapter("https://api.tidal.com"))
        for method in ("PUT", "POST", "DELETE", "GET"):
            with self.assertRaises(requests.RequestException):
                session.request(method, f"http://127.0.0.1:{server.server_port}/")
        self.assertEqual(asked, ["PUT", "POST", "DELETE", "GET", "GET"])


class PlaceTest(unittest.TestCase):
    def test_where_a_row_is_in_the_playlist(self):
        shown = SimpleNamespace(
            items=[song(1), song(2), song(1)], playlist_order="playlist"
        )
        last = SimpleNamespace(index=2, track=song(1))
        self.assertEqual(HTAutoLoadWidget._place_of(shown, last), (2, 1))
        shown.playlist_order = None  # sorted or searched
        self.assertEqual(HTAutoLoadWidget._place_of(shown, last), (None, 1))
        shown.playlist_order = "reversed"  # the newest first
        self.assertEqual(HTAutoLoadWidget._place_of(shown, last), (None, -2))


if __name__ == "__main__":
    unittest.main()
