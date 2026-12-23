# The queue after a restart: the songs, what plays next and what repeat all repeats
# are the same as before. Only the list played and the songs added to it came back, so
# looping a few songs lost some of them, and going Back brought a whole album along.

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import support  # noqa: F401

from high_tide.lib import player_object, regions
from high_tide.lib.player_object import PlayerObject, RepeatType
from high_tide.window import HighTideWindow

from test_one_queue import Player as ListsOnly
from test_skip_regions import song


class Player(ListsOnly):
    """With its history"""

    _remember_source = PlayerObject._remember_source
    _add_to_history = PlayerObject._add_to_history

    def query_position(self, *args):
        return 0


class Settings(dict):
    def __getattr__(self, name):
        if name.startswith("set_"):
            return self.__setitem__
        empty = {"get_int": 0, "get_boolean": False, "get_string": "", "get_strv": []}
        return lambda key: self.get(key, empty[name])


class QueueRestartTest(unittest.TestCase):
    def setUp(self):
        regions.set_skipped([], False)
        self.albums = {
            name: SimpleNamespace(id=name, songs=[song(i) for i in ids])
            for name, ids in (("a", range(1, 6)), ("b", range(20, 25)))
        }
        self.settings = Settings()
        self.start(Player())

    def start(self, player):
        self.player = player
        for name, value in (("session", Mock()), ("player_object", player)):
            patcher = patch.object(player_object.utils, name, value, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)

    def click(self, album, index, alone=True):
        self.player.only_clicked = alone
        source = self.albums[album]
        self.player.play_clicked(source.songs, index, source)

    def add(self, id, album="b"):
        self.player.add_to_queue(song(id), self.albums[album])

    def ids(self):
        return self.player.playing_track.id, [t.id for t in self.player.tracks_to_play]

    def play_on(self, songs):
        played = []
        for _ in range(songs):
            self.player.play_next()
            played.append(self.player.playing_track.id)
        return played

    def restart(self):
        """Save, and have a new player restore it, as the window does"""
        window = SimpleNamespace(
            player_object=self.player,
            settings=self.settings,
            queue_restored=True,
            session=SimpleNamespace(
                album=lambda id: SimpleNamespace(
                    id=id, tracks=lambda: [song(t.id) for t in self.albums[id].songs]
                ),
                track=lambda id: song(int(id)),
            ),
            _source_ref=lambda source: (
                ("album", source.id) if isinstance(source, SimpleNamespace) else ("", "")
            ),
            _fetch_source=lambda kind, id: self.albums.get(id),
        )
        window._fetch_saved_queue = lambda: HighTideWindow._fetch_saved_queue(window)
        window.save_queue = lambda: HighTideWindow.save_queue(window)
        window.save_history = lambda: None
        HighTideWindow.save_last_playing_thing(window)
        self.settings["shuffle"] = self.player.shuffle
        repeat = self.player._repeat_type
        self.start(Player())
        self.player._repeat_type = repeat
        window.player_object = self.player
        # The setter needs the whole player
        type(self.player).shuffle = property(
            lambda self: self._shuffle, lambda self, on: setattr(self, "_shuffle", on)
        )
        with patch("high_tide.window.GLib.idle_add", lambda f, *args: f(*args)):
            HighTideWindow.th_set_last_playing_song(window)

    def test_a_few_songs_on_repeat(self):
        for played in range(5):
            with self.subTest(played=played):
                self.player = Player()
                self.start(self.player)
                self.player._repeat_type = RepeatType.LIST
                self.click("a", 2)
                self.add(20)
                self.add(21)
                self.play_on(played)
                before = self.ids()
                self.restart()
                self.assertEqual(self.ids(), before)
                order = [3, 20, 21] * 4
                self.assertEqual(self.play_on(6), order[played + 1 : played + 7])

    def test_an_added_song_at_the_end_of_an_album_on_repeat(self):
        self.player._repeat_type = RepeatType.LIST
        self.click("a", 3, alone=False)
        self.add(20)
        self.play_on(2)
        self.assertEqual(self.ids(), (20, []))
        self.restart()
        self.assertEqual(self.ids(), (20, []))
        self.assertEqual(self.play_on(7), [1, 2, 3, 4, 5, 20, 1])

    def test_an_added_song_played_earlier_stays_in_the_loop(self):
        self.player._repeat_type = RepeatType.LIST
        self.click("a", 0, alone=False)
        self.player.add_next(song(20), self.albums["b"])
        self.play_on(2)
        self.assertEqual(self.ids(), (2, [3, 4, 5]))
        self.restart()
        self.assertEqual(self.ids(), (2, [3, 4, 5]))
        self.assertEqual(self.play_on(6), [3, 4, 5, 1, 20, 2])

    def test_back_to_a_song_clicked_before(self):
        self.click("b", 1)
        self.click("a", 2)
        self.player.play_previous()
        self.assertEqual(self.ids(), (21, [3]))
        self.restart()
        self.assertEqual(self.ids(), (21, [3]))
        self.assertEqual(self.player.get_playing_source().id, "b")
        self.restart()
        self.assertEqual(self.ids(), (21, [3]))

    def test_back_from_an_album_to_a_song_before_it(self):
        self.click("b", 1, alone=False)
        self.click("a", 2, alone=False)
        self.player.play_previous()
        self.restart()
        self.assertEqual(self.ids(), (21, [3, 4, 5]))

    def test_back_within_an_album_goes_on_as_before(self):
        self.click("a", 1, alone=False)
        self.play_on(2)
        self.player.play_previous()
        self.assertEqual(self.ids(), (3, [4, 5]))
        self.restart()
        self.assertEqual(self.ids(), (3, [4, 5]))

    def test_a_song_no_longer_in_its_list(self):
        self.click("a", 2)
        del self.albums["a"].songs[2]
        self.restart()
        self.assertEqual(self.ids(), (3, []))

    def test_an_added_song_before_the_songs_of_autoplay(self):
        self.click("a", 2)
        self.albums["radio"] = SimpleNamespace(id="radio", songs=[song(i) for i in (30, 31)])
        radio = list(self.albums["radio"].songs)
        for track in radio:
            self.player._autoplay_sources[track.id] = self.albums["radio"]
        self.player._tracks_to_play.extend(radio)
        self.player._play_order.extend(radio)
        self.add(20)
        self.play_on(1)
        self.assertEqual(self.ids(), (20, [30, 31]))
        self.restart()
        self.assertEqual(self.ids(), (20, [30, 31]))

    def test_with_shuffle(self):
        self.player = Player(shuffle=True)
        self.start(self.player)
        self.player._repeat_type = RepeatType.LIST
        self.click("a", 2, alone=False)
        self.add(20)
        self.play_on(2)
        before = self.ids()
        self.restart()
        self.assertEqual(self.ids(), before)
        self.play_on(3)
        self.assertEqual(sorted(self.play_on(6)), [1, 2, 3, 4, 5, 20])

    def test_after_clear_the_album_stays_away(self):
        self.click("a", 2, alone=False)
        self.player.clear_next_songs()
        self.restart()
        self.assertEqual(self.ids(), (3, []))

    def test_only_added_songs(self):
        self.player._repeat_type = RepeatType.LIST
        self.add(20)
        self.add(21)
        self.play_on(2)
        self.assertEqual(self.ids(), (21, []))
        self.restart()
        self.assertEqual(self.ids(), (21, []))
        self.assertEqual(self.play_on(3), [20, 21, 20])

    def test_a_queue_saved_by_an_older_version(self):
        self.click("a", 1, alone=False)
        self.restart()
        self.settings["queue-songs"] = ["1\t20\talbum\tb\t0", "0\t21\talbum\tb\t2"]
        saved = dict(self.settings)
        with patch.object(HighTideWindow, "save_queue", lambda window: None):
            self.settings.update(saved)
            self.restart()
        self.assertEqual(self.ids(), (20, [2, 3, 21, 4, 5]))

    def test_one_song_on_repeat_is_one_entry(self):
        self.click("b", 1)
        self.click("a", 2)
        self.player._repeat_type = RepeatType.LIST
        self.play_on(150)
        self.assertEqual([t.id for t in self.player.played_songs], [21])
        self.click("a", 4)
        self.assertEqual([t.id for t in self.player.played_songs], [21, 3])


class UnplayableTest(unittest.TestCase):
    """A song that can't be loaded isn't asked for again and again"""

    def setUp(self):
        regions.set_skipped([], False)
        self.songs = [song(i) for i in range(1, 5)]
        self.player = player = ListsOnly()
        for name, value in (("session", Mock()), ("player_object", player)):
            patcher = patch.object(player_object.utils, name, value, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)
        toast = patch.object(player_object.utils, "send_toast")
        toast.start()
        self.addCleanup(toast.stop)
        player.renderer = None
        player.played_songs = []
        player._failed_tracks, player._tried_tracks = [], []
        player._song_ended = False
        player.pipeline = Mock(get_state=lambda timeout: (None, None, None))
        player.notify = Mock()
        player.only_clicked = True
        player._repeat_type = RepeatType.LIST
        self.asked = []
        player.play_track = self.ask

    def ask(self, track, *args):
        self.asked.append(track.id)
        self.player._asked_track = track
        self.assertLess(len(self.asked), 50, "asked for without end")

    def loading_fails(self, available, playable=()):
        while self.player._asked_track and self.player._asked_track.id not in playable:
            self.player._on_load_failed(self.player._asked_track, available)

    def test_a_song_alone_is_asked_for_once(self):
        for available in (False, True):
            with self.subTest(available=available):
                self.asked.clear()
                self.player.play_clicked(self.songs, 1)
                self.loading_fails(available)
                self.assertEqual(self.asked, [2])

    def test_a_list_with_nothing_to_play_is_asked_for_once(self):
        self.player.play_this(self.songs, 1)
        self.loading_fails(False)
        self.assertEqual(self.asked, [2, 3, 4, 1])

    def test_the_others_still_play(self):
        self.player.play_this(self.songs, 2)
        self.loading_fails(False, playable=(2,))
        self.assertEqual(self.asked, [3, 4, 1, 2])
        self.assertEqual(self.player._asked_track.id, 2)


if __name__ == "__main__":
    unittest.main()
