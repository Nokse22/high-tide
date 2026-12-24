# A moving cover takes many times the processor time playing the music does. It went on
# moving on the Lyrics tab, where nobody saw it, and while the music was paused.

import unittest
from types import SimpleNamespace
from unittest import mock

import support  # noqa: F401

from high_tide.window import HighTideWindow


class MovingCoverTest(unittest.TestCase):
    def setUp(self):
        self.active = True
        self.album = SimpleNamespace(id=1, video_cover="cover")
        win = self.win = SimpleNamespace(
            is_active=lambda: self.active,
            in_background=False,
            cover_on_screen=True,
            player_object=SimpleNamespace(playing=True, song_album=self.album),
            video_covers_enabled=True,
            video_cover_pending=None,
            video_cover_timer=1,
            image_canc=mock.Mock(),
            videoplayer=mock.Mock(),
            _load_video_cover=mock.Mock(),
        )
        for name in ("_video_cover_can_move", "_update_video_cover"):
            setattr(win, name, getattr(HighTideWindow, name).__get__(win))

    def moves(self) -> bool:
        """What the video was told last"""
        return self.win.videoplayer.method_calls[-1] == mock.call.play()

    def set_playing(self, playing):
        self.win.player_object.playing = playing
        self.win._update_video_cover(self.win.player_object, None)

    def set_on_screen(self, on_screen):
        HighTideWindow._on_cover_on_screen(self.win, None, on_screen)

    def set_active(self, active):
        self.active = active
        HighTideWindow.stop_video_in_background(self.win, None, None)

    def test_moves_only_while_seen_and_playing(self):
        for change in (self.set_playing, self.set_on_screen, self.set_active):
            with self.subTest(change.__name__):
                change(False)
                self.assertFalse(self.moves())
                change(True)
                self.assertTrue(self.moves())

    def test_every_reason_has_to_be_gone(self):
        self.set_on_screen(False)
        self.set_playing(False)
        self.set_on_screen(True)
        self.assertFalse(self.moves())
        self.set_playing(True)
        self.assertTrue(self.moves())

    def test_a_new_cover_waits_until_it_can_move(self):
        for change in (self.set_playing, self.set_on_screen, self.set_active):
            with self.subTest(change.__name__):
                self.win._load_video_cover.reset_mock()
                change(False)
                HighTideWindow._load_video_cover_if_still_playing(self.win, self.album)
                self.assertFalse(HighTideWindow._can_show_video_cover(self.win, self.album))
                self.win._load_video_cover.assert_not_called()
                change(True)
                self.win._load_video_cover.assert_called_once_with(self.album)
                self.assertIsNone(self.win.video_cover_pending)

    def test_nothing_to_move_without_a_moving_cover(self):
        self.album.video_cover = None
        self.set_playing(False)
        self.set_playing(True)
        self.assertEqual(self.win.videoplayer.method_calls, [])


if __name__ == "__main__":
    unittest.main()
