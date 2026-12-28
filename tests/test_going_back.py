# Going back to a song in Played Songs: the history is everything played, so nothing
# leaves it, and the list goes on from that song. The songs played after it used to
# move into the queue, so after another click there they were gone from both.

import unittest
from unittest.mock import Mock, patch

import support  # noqa: F401
from tidalapi.album import Album

from high_tide.lib import player_object, regions

from test_click_keeps_added import thing
from test_queue_restart import Player
from test_skip_regions import song


class GoingBackTest(unittest.TestCase):
    def setUp(self):
        regions.set_skipped([], False)
        self.album = [song(i) for i in range(1, 9)]
        self.start(Player())

    def start(self, player):
        self.player = player
        for name, value in (("session", Mock()), ("player_object", player)):
            patcher = patch.object(player_object.utils, name, value, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)

    def play_album(self, until):
        self.player.play_this(self.album, 0, source=thing(Album, 7))
        for _ in range(until - 1):
            self.player.play_next(skip=True)

    def back_to(self, id):
        """Click the last play of this song in Played Songs"""
        songs = self.player.played_songs
        self.player.play_from_played_songs(
            max(i for i, t in enumerate(songs) if t.id == id)
        )
        self.assertEqual(self.player.playing_track.id, id)

    def lists(self):
        return (
            [t.id for t in self.player.played_songs],
            [t.id for t in self.player.tracks_to_play],
        )

    def test_the_history_stays_and_the_album_goes_on(self):
        self.play_album(5)
        self.back_to(2)
        self.assertEqual(self.lists(), ([1, 2, 3, 4, 5], [3, 4, 5, 6, 7, 8]))

    def test_going_back_again_repeats_nothing_in_the_queue(self):
        self.play_album(5)
        self.back_to(2)
        self.player.play_next(skip=True)
        self.back_to(2)
        self.assertEqual(self.lists(), ([1, 2, 3, 4, 5, 2, 3], [3, 4, 5, 6, 7, 8]))
        self.back_to(4)
        self.assertEqual(self.lists()[1], [5, 6, 7, 8])

    def test_songs_skipped_in_the_queue_come_back(self):
        """An album played to its end, then its radio: back to 2, on to 7, back to 2"""
        self.play_album(8)
        radio = [song(i) for i in (20, 21, 22)]
        self.player._tracks_to_play.extend(radio)
        self.player._play_order.extend(radio)
        self.player.play_next(skip=True)
        self.back_to(2)
        self.assertEqual(self.lists()[1], [3, 4, 5, 6, 7, 8, 20, 21, 22])
        self.player.play_from_next_songs(4)
        self.assertEqual(self.player.playing_track.id, 7)
        history, queue = self.lists()
        self.assertEqual(history, [1, 2, 3, 4, 5, 6, 7, 8, 20, 2])
        self.assertEqual(queue, [8, 20, 21, 22])
        self.back_to(3)
        self.assertEqual(self.lists()[1], [4, 5, 6, 7, 8, 20, 21, 22])

    def test_added_songs_stay_in_the_queue(self):
        self.play_album(3)
        self.player.add_to_queue(song(30))
        self.player.add_next(song(5))
        self.back_to(1)
        self.assertEqual(self.lists()[1], [2, 3, 5, 4, 5, 6, 7, 8, 30])

    def test_a_song_from_before_this_list(self):
        self.play_album(3)
        self.player.play_this([song(i) for i in (20, 21, 22)], 0)
        self.player.play_next(skip=True)
        self.back_to(2)
        self.assertEqual(self.lists(), ([1, 2, 3, 20, 21], [3, 20, 21, 22]))
        self.player.play_next(skip=True)
        self.back_to(2)
        self.assertEqual(self.lists()[1], [3, 20, 21, 22])

    def test_after_a_restart(self):
        """The history has its own copies of the songs then"""
        self.play_album(5)
        source = thing(Album, 7)
        self.player.played_songs = []
        self.player.restore_history([(song(i), source) for i in (1, 2, 3, 4)])
        self.back_to(2)
        self.assertEqual(self.lists(), ([1, 2, 3, 4, 5], [3, 4, 5, 6, 7, 8]))
        self.back_to(3)
        self.assertEqual(self.lists()[1], [4, 5, 6, 7, 8])

    def test_the_same_song_played_earlier_from_elsewhere(self):
        """Goes on with what was heard after it then, not with the album"""
        artist = thing(Album, 99)
        self.play_album(2)
        earlier = [(song(i), artist) for i in (4, 1, 40)]
        self.player.restore_history(earlier)
        self.player.play_from_played_songs(0)
        self.assertEqual(self.lists(), ([4, 1, 40, 1, 2], [1, 40, 2, 3, 5, 6, 7, 8]))

    def test_a_list_with_a_song_twice_keeps_both(self):
        self.album = [song(i) for i in (1, 2, 3, 2, 5)]
        self.play_album(3)
        self.back_to(1)
        self.assertEqual(self.lists()[1], [2, 3, 2, 5])

    def test_with_shuffle_the_order_heard_counts(self):
        self.start(Player(shuffle=True))
        self.play_album(4)
        heard = [t.id for t in self.player.played_songs]
        heard.append(self.player.playing_track.id)
        rest = self.lists()[1]
        self.back_to(heard[1])
        self.assertEqual(self.lists(), (heard, heard[2:] + rest))
        self.player.play_next(skip=True)
        self.back_to(heard[1])
        self.assertEqual(self.lists()[1], heard[2:] + rest)


if __name__ == "__main__":
    unittest.main()
