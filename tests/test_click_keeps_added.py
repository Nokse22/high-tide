# A click on another song of the list that is playing keeps the songs added to the
# queue: Play next's right after the clicked song, Add to queue's after the list.
# They used to vanish, as when another album is started.

import unittest
from unittest.mock import Mock, patch

import support  # noqa: F401
from tidalapi.album import Album
from tidalapi.mix import Mix, MixV2
from tidalapi.playlist import Playlist, UserPlaylist

from high_tide.lib import player_object, regions
from high_tide.lib.player_object import RepeatType

from test_one_queue import Player
from test_skip_regions import song


def thing(kind, id):
    made = kind.__new__(kind)
    made.id = id
    return made


class ClickKeepsAddedTest(unittest.TestCase):
    def setUp(self):
        regions.set_skipped([], False)
        self.album = [song(i) for i in range(1, 7)]
        self.start(Player())

    def start(self, player):
        self.player = player
        for name, value in (("session", Mock()), ("player_object", player)):
            patcher = patch.object(player_object.utils, name, value, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)

    def click(self, id, album=7, kind=Album):
        # A page opened again has its own object for the album, and its own songs
        songs = [song(t.id) for t in self.album]
        self.player.play_clicked(songs, id - 1, thing(kind, album))

    def upcoming(self):
        return [t.id for t in self.player.tracks_to_play]

    def test_add_to_queue_stays_at_the_end(self):
        self.click(1)
        self.player.add_to_queue(song(5))
        self.click(2)
        self.assertEqual(self.upcoming(), [3, 4, 5, 6, 5])

    def test_play_next_stays_next(self):
        self.click(1)
        self.player.add_next(song(20))
        self.player.add_to_queue(song(10))
        self.click(4)
        self.assertEqual(self.upcoming(), [20, 5, 6, 10])
        self.click(2)
        self.assertEqual(self.upcoming(), [20, 3, 4, 5, 6, 10])

    def test_on_the_last_song(self):
        # None of the album's songs are left to tell them apart by their place
        self.click(6)
        self.player.add_to_queue(song(10))
        self.player.add_next(song(20))
        self.click(4)
        self.assertEqual(self.upcoming(), [20, 5, 6, 10])

    def test_heard_ones_do_not_come_back(self):
        self.click(1)
        self.player.add_next(song(20))
        self.player.play_next()
        self.assertEqual(self.player.playing_track.id, 20)
        self.click(4)
        self.assertEqual(self.upcoming(), [5, 6])

    def test_another_album_still_replaces_them(self):
        self.click(1)
        self.player.add_to_queue(song(10))
        self.click(2, album=8)
        self.assertEqual(self.upcoming(), [3, 4, 5, 6])
        # Nor is a playlist with the same number the same list
        self.player.add_to_queue(song(10))
        self.click(2, album=8, kind=Playlist)
        self.assertEqual(self.upcoming(), [3, 4, 5, 6])

    def test_the_play_button_still_replaces_them(self):
        self.click(1)
        self.player.add_to_queue(song(10))
        self.player.play_this(self.album, 0, source=thing(Album, 7))
        self.assertEqual(self.upcoming(), [2, 3, 4, 5, 6])

    def test_lists_known_by_their_kind_and_id(self):
        same = self.player._same_list
        self.assertTrue(same(thing(Playlist, "a"), thing(UserPlaylist, "a")))
        self.assertTrue(same(thing(Mix, "a"), thing(MixV2, "a")))
        self.assertFalse(same(thing(Mix, "a"), thing(Mix, "b")))
        self.assertTrue(same(self.album, self.album))
        self.assertFalse(same(self.album, list(self.album)))

    def test_on_the_page_of_the_radio_autoplay_plays(self):
        # A song on its own, then the songs of its radio
        self.click(6)
        radio = [song(i) for i in range(30, 35)]
        self.player._autoplay_sources = {t.id: thing(Mix, "radio") for t in radio}
        self.player._tracks_to_play.extend(radio)
        self.player.add_to_queue(song(10))
        self.player.add_next(song(20))
        # As set_track does once a song of the radio starts
        self.player.play_source = thing(Mix, "radio")
        self.player.play_clicked(list(radio), 1, thing(MixV2, "radio"))
        self.assertEqual(self.upcoming(), [20, 32, 33, 34, 10])

    def test_with_shuffle(self):
        self.start(Player(shuffle=True))
        self.click(1)
        self.player.add_to_queue(song(10))
        self.player.add_next(song(20))
        self.click(3)
        upcoming = self.upcoming()
        self.assertEqual((upcoming[0], upcoming[-1]), (20, 10))
        self.assertEqual(sorted(upcoming[1:-1]), [1, 2, 4, 5, 6])
        # And once shuffle is turned off
        self.assertEqual(
            [t.id for t in self.player._play_order], [1, 2, 3, 20, 4, 5, 6, 10]
        )

    def test_with_only_the_clicked_song(self):
        self.player.only_clicked = True
        self.click(1)
        self.player.add_to_queue(song(10))
        self.click(2)
        self.assertEqual(self.upcoming(), [10])

    def test_repeat_all_repeats_them(self):
        self.player._repeat_type = RepeatType.LIST
        self.click(1)
        self.player.add_to_queue(song(10))
        self.click(5)
        played = []
        for _ in range(9):
            self.player.play_next()
            played.append(self.player.playing_track.id)
        self.assertEqual(played, [6, 10, 1, 2, 3, 4, 5, 6, 10])


if __name__ == "__main__":
    unittest.main()
