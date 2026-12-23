# "Play only the song you click": with the setting on, a click on a song in a list
# plays that song alone, so repeat all repeats it (and the songs added to the queue)
# instead of its whole album. Off, the list goes on after the song, as always.

import unittest
from unittest.mock import Mock, patch

import support  # noqa: F401

from high_tide.lib import player_object, regions
from high_tide.lib.player_object import RepeatType
from high_tide.widgets.auto_load_widget import HTAutoLoadWidget
from high_tide.widgets.tracks_list_widget import HTTracksListWidget

from test_one_queue import Player
from test_skip_regions import song


class PlayOnlyClickedTest(unittest.TestCase):
    def setUp(self):
        regions.set_skipped([], False)
        self.album = [song(i) for i in range(1, 6)]
        self.source = object()
        self.player = Player()
        for name, value in (("session", Mock()), ("player_object", self.player)):
            patcher = patch.object(player_object.utils, name, value, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)

    def upcoming(self):
        return [t.id for t in self.player.tracks_to_play]

    def play_on(self, songs):
        played = []
        for _ in range(songs):
            self.player.play_next()
            played.append(self.player.playing_track.id)
        return played

    def test_off_the_list_goes_on(self):
        self.assertTrue(self.player.play_clicked(self.album, 2, self.source))
        self.assertEqual(self.player.playing_track.id, 3)
        self.assertEqual(self.upcoming(), [4, 5])
        self.assertFalse(self.player.is_alone(self.album[2]))

    def test_on_only_the_clicked_song_plays(self):
        self.player.only_clicked = True
        self.assertFalse(self.player.play_clicked(self.album, 2, self.source))
        self.assertEqual(self.player.playing_track.id, 3)
        self.assertEqual(self.upcoming(), [])
        # It still says which album it's played from
        self.assertIs(self.player.play_source, self.source)
        self.assertTrue(self.player.is_alone(self.album[2]))

    def test_repeat_all_repeats_only_that_song(self):
        self.player.only_clicked = True
        self.player._repeat_type = RepeatType.LIST
        self.player.play_clicked(self.album, 2, self.source)
        self.assertEqual(self.play_on(3), [3, 3, 3])

    def test_repeat_all_repeats_it_with_the_added_songs(self):
        self.player.only_clicked = True
        self.player._repeat_type = RepeatType.LIST
        self.player.play_clicked(self.album, 2, self.source)
        self.player.add_to_queue(song(10))
        self.assertEqual(self.play_on(4), [10, 3, 10, 3])

    def test_known_by_the_time_the_song_starts(self):
        # The window saves what's playing then, to bring it back after a restart
        alone = []
        self.player.only_clicked = True
        self.player.play_track = lambda track: alone.append(self.player.is_alone(track))
        self.player.play_clicked(self.album, 2, self.source)
        self.assertEqual(alone, [True])

    def test_with_shuffle_too(self):
        self.player = Player(shuffle=True)
        self.player.only_clicked = True
        with patch.object(player_object.utils, "player_object", self.player):
            self.player.play_clicked(self.album, 2, self.source)
        self.assertEqual(self.upcoming(), [])

    def test_the_play_button_still_plays_everything(self):
        self.player.only_clicked = True
        self.player.play_clicked(self.album, 2, self.source)
        self.player.play_this(self.album, 0, source=self.source)
        self.assertEqual(self.upcoming(), [2, 3, 4, 5])
        self.assertFalse(self.player.is_alone(self.album[0]))

    def test_the_rest_of_a_long_list_is_not_loaded(self):
        function = Mock()
        self.player.load_rest_of_list = Mock()
        row = Mock(index=1)
        row.get_name.return_value = "1"
        shown = Mock(
            items=self.album, tracks=self.album, source=self.source, offset=5,
            function=function, get_function=function, complete=False,
        )
        for widget in (HTAutoLoadWidget, HTTracksListWidget):
            with self.subTest(widget=widget.__name__):
                self.player.load_rest_of_list.reset_mock()
                self.player.only_clicked = True
                widget._on_tracks_row_selected(shown, None, row)
                self.assertEqual(self.upcoming(), [])
                self.player.load_rest_of_list.assert_not_called()
                self.player.only_clicked = False
                widget._on_tracks_row_selected(shown, None, row)
                self.assertEqual(self.upcoming(), [3, 4, 5])
                self.player.load_rest_of_list.assert_called_once_with(function, 5)


if __name__ == "__main__":
    unittest.main()
