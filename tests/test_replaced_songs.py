# Songs TIDAL marks as not streamable: often an old copy of a song (from an earlier
# edition of an album) in a playlist made by another app. TIDAL sends a newer copy's
# stream for it, as its own apps play it, so it's played instead of skipped.

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import support  # noqa: F401

from high_tide.lib import player_object
from high_tide.lib.player_object import PlayerObject

# The player's own: other tests can swap the module
utils = player_object.utils


def song(name, available):
    return SimpleNamespace(id=name, name=name, available=available, __dict__={})


class ReplacedSongTest(unittest.TestCase):
    def setUp(self):
        for name, value in (("downloads", None), ("session", MagicMock())):
            patcher = patch.object(utils, name, value, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)

    def player(self):
        player = MagicMock(shuffle=False, play_request=1)
        player._current_track.return_value = None
        player._cached_music_path.return_value = None
        player._is_outdated.return_value = False
        return player

    def test_picked_from_a_list_it_plays(self):
        player = self.player()
        old, other = song("old copy", False), song("other", True)
        with patch.object(utils, "filter_ai_items", side_effect=lambda t: t):
            PlayerObject.play_this(player, [old, other], 0, [old, other])
        player.play_track.assert_called_once_with(old)

    def test_its_stream_is_asked_for(self):
        player = self.player()
        old = song("old copy", False)
        with patch.object(utils, "get_stream") as get_stream, patch.object(
            utils, "check_stream_quality"
        ), patch("high_tide.lib.player_object.GLib") as glib:
            PlayerObject._play_track_thread(player, old, request=1)
        get_stream.assert_called_once_with(old)
        self.assertEqual(glib.idle_add.call_args.args[:2], (player._play_track_url, old))

    def test_skipped_quietly_when_tidal_has_nothing(self):
        for available, told in ((False, False), (True, True)):
            player = self.player()
            track = song("a song", available)
            with patch.object(utils, "get_stream", side_effect=RuntimeError), patch(
                "high_tide.lib.player_object.GLib"
            ) as glib:
                PlayerObject._play_track_thread(player, track, request=1)
            glib.idle_add.assert_called_once_with(player._on_load_failed, track, told)


if __name__ == "__main__":
    unittest.main()
