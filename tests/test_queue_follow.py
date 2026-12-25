# The queue panel going to the playing song. What went wrong: it waits 10 seconds after the list
# was scrolled by hand, also when a song was picked then: it ended up above what was in view.

import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import support  # noqa: F401

from high_tide import window  # noqa: F401
from high_tide.widgets import queue_widget
from high_tide.widgets.queue_widget import HTQueueWidget


class QueueFollowTest(unittest.TestCase):
    def setUp(self):
        self.player = SimpleNamespace(list_request=1)
        patcher = patch.object(
            queue_widget.utils, "player_object", self.player, create=True
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.panel = Mock(_shown_request=1, scrolled_by_hand_at=time.monotonic())
        self.panel._waits_for_menu.return_value = False

    def shown_after_a_song_change(self):
        HTQueueWidget.follow_playing(self.panel)
        return self.panel.scroll_to_playing.called

    def test_left_alone_while_looking_through_it(self):
        self.assertFalse(self.shown_after_a_song_change())

    def test_shown_again_later(self):
        self.panel.scrolled_by_hand_at -= queue_widget.FOLLOW_PAUSE + 1
        self.assertTrue(self.shown_after_a_song_change())

    def test_a_clicked_song_is_shown(self):
        self.panel._index_of.return_value = 3
        play = Mock()
        HTQueueWidget._play_row(self.panel, Mock(), [], play)
        play.assert_called_once_with(3)
        self.assertTrue(self.shown_after_a_song_change())

    def test_something_new_started_is_shown(self):
        self.player.list_request += 1
        self.assertTrue(self.shown_after_a_song_change())


class Popover:
    """A song's menu, open until close()"""

    def __init__(self):
        self.mapped, self.handler = True, None

    def get_mapped(self):
        return self.mapped

    def connect(self, signal, handler):
        assert signal == "unmap"
        self.handler = handler
        return 1

    def disconnect(self, _handler):
        self.handler = None

    def close(self):
        self.mapped = False
        self.handler(self)


class QueueMenuTest(unittest.TestCase):
    """The queue moved, and could close the menu, when the song changed while a
    song's menu was open in it"""

    def setUp(self):
        self.player = SimpleNamespace(
            list_request=1, played_songs=[], playing_track=None, tracks_to_play=[]
        )
        for patcher in (
            patch.object(queue_widget.utils, "player_object", self.player, create=True),
            patch.object(queue_widget.GLib, "idle_add", lambda f, **_k: f()),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.panel = Mock(
            _shown_request=1,
            scrolled_by_hand_at=0.0,
            _open_menu=None,
            _changed_under_menu=False,
        )
        for name in (
            "_on_menu_opened",
            "_waits_for_menu",
            "_catch_up",
            "follow_playing",
            "update_all",
            "update_played_songs",
            "update_next_songs",
        ):
            method = getattr(HTQueueWidget, name)
            setattr(self.panel, name, lambda *a, method=method: method(self.panel, *a))

    def song_changes(self):
        self.panel.update_all(self.player)
        self.panel.follow_playing()

    def test_nothing_moves_until_the_menu_closes(self):
        menu = Popover()
        self.panel._on_menu_opened(menu)
        self.song_changes()
        self.panel.update_next_songs(self.player)
        self.panel.update_played_songs(self.player)
        self.panel._sync.assert_not_called()
        self.panel.scroll_to_playing.assert_not_called()

        menu.close()
        self.assertEqual(self.panel._sync.call_count, 2)
        self.panel.update_playing_song.assert_called_once_with(self.player)
        self.panel.scroll_to_playing.assert_not_called()

    def test_a_menu_closed_without_a_change_does_nothing(self):
        menu = Popover()
        self.panel._on_menu_opened(menu)
        menu.close()
        self.panel._sync.assert_not_called()
        self.assertEqual(self.panel.scrolled_by_hand_at, 0.0)
        self.song_changes()
        self.panel.scroll_to_playing.assert_called_once()

    def test_another_menu_opened_right_after(self):
        first, second = Popover(), Popover()
        self.panel._on_menu_opened(first)
        self.song_changes()
        self.panel._on_menu_opened(second)
        first.close()
        self.panel._sync.assert_not_called()
        second.close()
        self.assertEqual(self.panel._sync.call_count, 2)

    def test_something_new_started_is_shown_once_the_menu_closes(self):
        menu = Popover()
        self.panel._on_menu_opened(menu)
        self.player.list_request += 1
        self.song_changes()
        self.panel.scroll_to_playing.assert_not_called()
        menu.close()
        self.panel.scroll_to_playing.assert_called_once()


if __name__ == "__main__":
    unittest.main()
