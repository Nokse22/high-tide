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


if __name__ == "__main__":
    unittest.main()
