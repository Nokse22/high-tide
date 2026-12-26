# One queue: the songs still to play, with the ones added by hand among them. Before,
# added songs were kept in a second list that always played first: clicking a song
# further down played it, then the added songs again, and starting another album
# kept them in front of it.

import unittest
from unittest.mock import Mock, patch

import support  # noqa: F401
from gi.repository import GLib

from high_tide.lib import player_object, regions
from high_tide.lib.player_object import RepeatType

from test_skip_regions import GERMAN, song
from test_skip_regions import Player as ListsOnly


class Player(ListsOnly):
    def __init__(self, shuffle=False):
        super().__init__(shuffle)
        # As in the real player: one list until something is played
        self.tracks_to_play = self._tracks_to_play

    def pause(self, *args):
        pass


class OneQueueTest(unittest.TestCase):
    def setUp(self):
        regions.set_skipped([], False)
        self.album = [song(i, GERMAN) for i in range(1, 6)]
        self.player = Player()
        for name, value in (("session", Mock()), ("player_object", self.player)):
            patcher = patch.object(player_object.utils, name, value, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)

    def upcoming(self):
        return [t.id for t in self.player.tracks_to_play]

    def playing(self):
        return self.player.playing_track.id

    def test_add_to_queue_goes_at_the_end(self):
        self.player.play_this(self.album, 0)
        self.player.add_to_queue(song(10))
        self.player.add_to_queue(song(11))
        self.assertEqual(self.upcoming(), [2, 3, 4, 5, 10, 11])

    def test_play_next_goes_right_after_the_playing_song(self):
        self.player.play_this(self.album, 0)
        self.player.add_next(song(10))
        self.player.add_next(song(11))
        self.assertEqual(self.upcoming(), [11, 10, 2, 3, 4, 5])

    def test_next_plays_the_queue_in_its_order(self):
        self.player.play_this(self.album, 3)
        self.player.add_to_queue(song(10))
        self.player.add_next(song(11))
        played = []
        for _ in range(3):
            self.player.play_next(skip=True)
            played.append(self.playing())
        self.assertEqual(played, [11, 5, 10])
        self.player.play_next(skip=True)
        self.assertEqual(self.playing(), 10)  # the end: it stays

    def test_clicking_a_song_further_down_skips_the_added_ones_above_it(self):
        self.player.play_this(self.album, 0)
        self.player.add_next(song(10))
        self.player.add_next(song(11))
        self.assertEqual(self.upcoming(), [11, 10, 2, 3, 4, 5])
        self.player.play_from_next_songs(3)
        self.assertEqual(self.playing(), 3)
        self.assertEqual(self.upcoming(), [4, 5])

    def test_starting_another_album_replaces_everything(self):
        self.player.play_this(self.album, 0)
        self.player.add_to_queue(song(10))
        self.player.add_next(song(11))
        other = [song(i) for i in (20, 21, 22)]
        self.player.play_this(other, 0)
        self.assertEqual(self.playing(), 20)
        self.assertEqual(self.upcoming(), [21, 22])

    def test_added_before_anything_played(self):
        self.player.add_to_queue(song(10))
        self.player.add_to_queue(song(11))
        self.assertEqual(self.upcoming(), [10, 11])
        self.player.play_next(skip=True)
        self.assertEqual(self.playing(), 10)

    def test_added_songs_say_where_they_were_added_from(self):
        self.player.play_this(self.album, 0)
        mix = object()
        self.player.add_to_queue(self.album[0], mix)
        added = self.player.tracks_to_play[-1]
        self.assertIsNot(added, self.album[0])
        self.assertTrue(self.player.is_added(added))
        self.assertFalse(self.player.is_added(self.album[1]))
        self.assertIs(self.player.source_of(added), mix)

    def test_with_shuffle_added_songs_keep_their_place(self):
        self.player = Player(shuffle=True)
        with patch.object(player_object.utils, "player_object", self.player):
            self.player.play_this(self.album, 0)
            self.player.add_to_queue(song(10))
            self.player.add_next(song(11))
            self.assertEqual(self.upcoming()[0], 11)
            self.assertEqual(self.upcoming()[-1], 10)
            self.assertEqual(sorted(self.upcoming()[1:-1]), [2, 3, 4, 5])
            # Shuffle off: Play next's song next, the added one at the end
            self.player._shuffle = False
            self.player._continue_in_order()
            self.player._update_shuffle_queue()
            self.assertEqual(self.upcoming(), [11, 2, 3, 4, 5, 10])

    def test_repeat_all_repeats_the_added_songs_too(self):
        self.player.play_this(self.album[:2], 0)
        self.player.add_to_queue(song(10))
        self.player._repeat_type = RepeatType.LIST
        played = []
        for _ in range(4):
            self.player.play_next(skip=True)
            played.append(self.playing())
        self.assertEqual(played, [2, 10, 1, 2])

    def test_clear_empties_the_whole_queue(self):
        self.player.play_this(self.album, 0)
        self.player.add_to_queue(song(10))
        self.player.clear_next_songs()
        self.assertEqual(self.upcoming(), [])

    def test_after_a_restart_added_songs_go_back_where_they_were(self):
        self.player.play_this(self.album, 0)
        self.player.add_next(song(10))
        self.player.add_to_queue(song(11))
        before = self.upcoming()
        # As the window saves them: with how many of the list's songs come before
        saved, own = [], 0
        for t in self.player.tracks_to_play:
            if self.player.is_added(t):
                saved.append((t, None, own))
            else:
                own += 1
        # The album comes back from where it was, the added songs from what was saved
        self.player = Player()
        with patch.object(player_object.utils, "player_object", self.player):
            self.player.play_this(self.album, 0)
            self.player.restore_added(saved, False)
        self.assertEqual(self.upcoming(), before)

    def test_after_a_restart_during_an_added_song(self):
        self.player.play_this(self.album, 1)
        # Added and playing: the album's song 3 was saved as where it goes on
        self.player = Player()
        with patch.object(player_object.utils, "player_object", self.player):
            self.player.play_this(self.album, 2)
            self.player.restore_added([(song(10), None, 0), (song(11), None, 2)], True)
        self.assertEqual(self.playing(), 10)
        self.assertEqual(self.upcoming(), [3, 4, 11, 5])

    def test_a_saved_added_song_that_is_gone_moves_no_other(self):
        self.player.play_this(self.album, 0)
        self.player.restore_added([(song(11), None, 2)], False)
        self.assertEqual(self.upcoming(), [2, 3, 11, 4, 5])

    def test_turning_shuffle_on_keeps_added_songs_where_they_are(self):
        self.player.play_this(self.album, 0)
        self.player.add_next(song(10))
        self.player.add_to_queue(song(11))
        self.player._shuffle = True
        self.player._update_shuffle_queue()
        self.assertEqual(self.upcoming()[0], 10)
        self.assertEqual(self.upcoming()[-1], 11)
        self.assertEqual(sorted(self.upcoming()[1:-1]), [2, 3, 4, 5])

    def test_add_to_queue_goes_before_the_songs_autoplay_added(self):
        self.player.play_this(self.album[:2], 1)
        radio = [song(30), song(31)]
        for track in radio:
            self.player._autoplay_sources[track.id] = object()
        self.player._tracks_to_play.extend(radio)
        self.player._play_order.extend(radio)
        self.player.add_to_queue(song(10))
        self.assertEqual(self.upcoming(), [10, 30, 31])

    def test_the_rest_of_a_long_list_goes_before_added_songs(self):
        self.player.play_this(self.album[:2], 0)
        self.player.add_to_queue(song(10))
        self.player.add_rest_of_list(self.album[2:], self.player.list_request)
        self.assertEqual(self.upcoming(), [2, 3, 4, 5, 10])

    def test_the_rest_of_a_long_list_goes_after_play_next(self):
        # The last song loaded so far was clicked
        self.player.play_this(self.album[:2], 1)
        self.player.add_next(song(10))
        self.player.add_to_queue(song(11))
        self.player.add_rest_of_list(self.album[2:], self.player.list_request)
        self.assertEqual(self.upcoming(), [10, 3, 4, 5, 11])

    def test_shuffle_off_while_an_added_song_plays(self):
        self.player = Player(shuffle=True)
        with patch.object(player_object.utils, "player_object", self.player):
            self.player.play_this(self.album, 0)
            self.player.add_to_queue(song(10))
            self.player.move_in_next_songs(4, 0)
            self.player.play_next(skip=True)
            self.assertEqual(self.playing(), 10)
            self.player.played_songs.append(self.album[0])  # the stand-in keeps no history
            self.player._shuffle = False
            self.player._continue_in_order()
            self.player._update_shuffle_queue()
        self.assertEqual(self.upcoming(), [2, 3, 4, 5])

    def test_shuffle_off_after_a_restart_during_an_added_song(self):
        self.player = Player(shuffle=True)
        with patch.object(player_object.utils, "player_object", self.player):
            self.player.play_this(self.album, 2)
            self.player.restore_added([(song(10), None, 0)], True)
            self.assertEqual(self.playing(), 10)
            self.player._shuffle = False
            self.player._continue_in_order()
            self.player._update_shuffle_queue()
        self.assertEqual(self.upcoming(), [3, 4, 5])


if __name__ == "__main__":
    unittest.main()
