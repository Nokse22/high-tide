# The queue panel's lists after a song change or a removal. What went wrong: each list was
# built again row by row every time, and with a long list of next songs the window froze for
# seconds after each song change or removed song. Only the rows of songs that changed may be
# built; the others are kept, in order, with their place in the list as their name. No window:
# the list boxes and rows are stand-ins.

import random
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import support  # noqa: F401

from high_tide import window  # noqa: F401
from high_tide.widgets import queue_widget
from high_tide.widgets.queue_widget import HTQueueWidget


class Row:
    def __init__(self, track):
        self.track = track
        self.name = None
        self.disconnected = False

    def set_name(self, name):
        self.name = name

    def disconnect_all(self):
        self.disconnected = True

    # What the panel sets up on its rows
    def hide_queue_button(self):
        pass

    def never_mark_playing(self):
        pass

    def hide_playing_icon(self):
        pass

    def add_remove_button(self, on_clicked):
        pass


class ListBox:
    def __init__(self):
        self.rows = []

    def get_row_at_index(self, index):
        return self.rows[index] if 0 <= index < len(self.rows) else None

    def remove(self, row):
        self.rows.remove(row)

    def insert(self, row, position):
        self.rows.insert(position, row)


class QueueRowsTest(unittest.TestCase):
    def setUp(self):
        self.built = []

        def build(track):
            row = Row(track)
            self.built.append(row)
            return row

        patcher = patch.object(queue_widget, "HTGenericTrackWidget", side_effect=build)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.focus = None
        root = Mock()
        root.get_focus.side_effect = lambda: self.focus
        self.panel = Mock()
        self.panel.get_root.return_value = root
        for name in ("_sync", "update_played_songs", "update_playing_song", "update_queue", "update_next_songs"):
            method = getattr(HTQueueWidget, name)
            setattr(self.panel, name, lambda *args, method=method: method(self.panel, *args))
        for name in ("played_songs_list", "playing_song_list", "queued_songs_list", "next_songs_list"):
            setattr(self.panel, name, ListBox())

        self.songs = [SimpleNamespace(id=i) for i in range(1000)]
        self.player = SimpleNamespace(
            played_songs=[], playing_track=self.songs[0], queue=[], tracks_to_play=self.songs[1:]
        )

    def show_all(self):
        HTQueueWidget.update_all(self.panel, self.player)

    def check(self, list_box, tracks):
        self.assertEqual([row.track for row in list_box.rows], tracks)
        self.assertEqual([row.name for row in list_box.rows], [str(i) for i in range(len(tracks))])

    def check_all(self):
        self.check(self.panel.played_songs_list, self.player.played_songs)
        playing = [self.player.playing_track] if self.player.playing_track else []
        self.assertEqual([row.track for row in self.panel.playing_song_list.rows], playing)
        self.check(self.panel.queued_songs_list, self.player.queue)
        self.check(self.panel.next_songs_list, self.player.tracks_to_play)

    def test_removing_a_song_builds_nothing(self):
        self.show_all()
        old = list(self.panel.next_songs_list.rows)
        self.built.clear()
        del self.player.tracks_to_play[500]
        HTQueueWidget.update_next_songs(self.panel, self.player)
        self.assertEqual(self.built, [])
        self.check_all()
        self.assertTrue(old[500].disconnected)
        self.assertEqual(sum(row.disconnected for row in old), 1)

    def test_next_song_builds_only_the_new_playing_and_played_rows(self):
        self.show_all()
        self.built.clear()
        self.player.played_songs.append(self.player.playing_track)
        self.player.playing_track = self.player.tracks_to_play.pop(0)
        self.show_all()
        self.assertEqual(len(self.built), 2)
        self.check_all()

    def test_a_full_history_builds_only_the_new_rows(self):
        # The history keeps its last 100 songs: each song change adds one at its end
        # and drops one at its start, and every row of it was built again
        self.player.played_songs = self.songs[100:200]
        self.show_all()
        old = list(self.panel.played_songs_list.rows)
        self.built.clear()
        self.player.played_songs = self.player.played_songs[1:] + [self.player.playing_track]
        self.player.playing_track = self.player.tracks_to_play.pop(0)
        self.show_all()
        self.assertEqual(len(self.built), 2)
        self.check_all()
        self.assertEqual(sum(row.disconnected for row in old), 1)

    def test_the_same_song_twice(self):
        song = self.songs[5]
        self.player.tracks_to_play = [song, self.songs[6], song, self.songs[7], song]
        self.show_all()
        del self.player.tracks_to_play[2]
        HTQueueWidget.update_next_songs(self.panel, self.player)
        self.check_all()

    def test_any_change_is_shown(self):
        rng = random.Random(4)
        self.player.tracks_to_play = self.songs[1:60]
        self.show_all()
        for _ in range(300):
            tracks = self.player.tracks_to_play
            change = rng.choice(["remove", "add", "move", "next", "queue", "shuffle", "drop"])
            if change == "remove" and tracks:
                del tracks[rng.randrange(len(tracks))]
            elif change == "add":
                tracks.insert(rng.randint(0, len(tracks)), rng.choice(self.songs))
            elif change == "move" and tracks:
                tracks.insert(rng.randint(0, len(tracks) - 1), tracks.pop(rng.randrange(len(tracks))))
            elif change == "next" and tracks:
                self.player.played_songs.append(self.player.playing_track)
                self.player.played_songs = self.player.played_songs[-20:]
                self.player.playing_track = tracks.pop(0)
            elif change == "queue":
                self.player.queue.insert(rng.randint(0, len(self.player.queue)), rng.choice(self.songs))
            elif change == "drop":
                del tracks[: rng.randint(1, 5)]
            elif change == "shuffle":
                rng.shuffle(tracks)
            self.show_all()
            self.check_all()
        everything = [
            row
            for name in ("played_songs_list", "playing_song_list", "queued_songs_list", "next_songs_list")
            for row in getattr(self.panel, name).rows
        ]
        self.assertFalse(any(row.disconnected for row in everything))

    def test_focus_is_dropped_only_when_its_row_goes(self):
        self.show_all()
        rows = self.panel.next_songs_list.rows
        kept = rows[10]
        self.focus = Mock()
        self.focus.is_ancestor.side_effect = lambda row: row is kept
        del self.player.tracks_to_play[20]
        HTQueueWidget.update_next_songs(self.panel, self.player)
        self.panel.get_root().set_focus.assert_not_called()

        self.focus.is_ancestor.side_effect = lambda row: row is rows[30]
        del self.player.tracks_to_play[30]
        HTQueueWidget.update_next_songs(self.panel, self.player)
        self.panel.get_root().set_focus.assert_called_once_with(None)


if __name__ == "__main__":
    unittest.main()
