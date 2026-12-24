# The folder the saved songs are kept in: choosing another moves them there without
# losing any, a disk that isn't connected loses nothing, and the user's own files in
# a chosen folder are never touched.

import os
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import support  # noqa: F401

from high_tide.lib import music_folder, scramble, utils
from high_tide.lib.downloads import DownloadManager, Gio
from high_tide.lib.music_folder import MusicFolder
from high_tide.lib.player_object import PlayerObject


MISSING = (
    "The folder with your songs can't be reached. Connect its disk, or choose the "
    "folder again in Preferences."
)


class Settings(dict):
    def get_string(self, key):
        return self.get(key, "")

    def set_string(self, key, value):
        self[key] = value


class MusicFolderTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.default = self.root / "cache" / "music"
        self.default.mkdir(parents=True)
        self.disk = self.root / "disk"
        self.disk.mkdir()
        scramble._key = bytes(range(32))
        for name in ("song_folder", "downloads"):
            self.addCleanup(setattr, utils, name, getattr(utils, name, None))
        self.toasts = []
        for patch in (
            mock.patch.object(utils, "send_toast", lambda text, *_: self.toasts.append(text)),
            mock.patch.object(utils, "DISK_MARGIN", 0),
            mock.patch.object(
                music_folder.GLib, "idle_add", lambda f, *args: f(*args) and None
            ),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        utils.downloads = None
        self.player = SimpleNamespace(
            _cache_lock=threading.Lock(),
            _closing=False,
            _cache_downloads={},
            _play_caching={},
            _cache_stopped=set(),
        )
        self.settings = Settings()
        for n in range(5):
            self.save_song(self.default, n)
        self.open()

    def open(self) -> MusicFolder:
        """High Tide starts"""
        self.folder = MusicFolder(self.player, self.settings, self.default)
        utils.song_folder = self.folder
        return self.folder

    def save_song(self, folder: Path, n: int) -> None:
        plain = self.root / "plain"
        plain.write_bytes(b"fLaC" + bytes([n]) * 5000)
        song = folder / f"{n}_LOSSLESS{scramble.SUFFIX}"
        scramble.scramble_file(plain, song)
        os.utime(song, (1000 + n, 1000 + n))

    def songs(self, folder: Path) -> list:
        if not folder.is_dir():
            return []
        return sorted(int(f.name.split("_")[0]) for f in folder.iterdir())

    def wait(self) -> None:
        deadline = time.monotonic() + 10
        while self.folder.moving:
            self.assertLess(time.monotonic(), deadline, "still moving")
            time.sleep(0.01)

    def choose(self, folder: Path) -> None:
        self.folder.choose(folder)
        self.wait()

    def test_the_songs_move(self):
        self.choose(self.disk)
        mine = self.disk / "High Tide"
        self.assertEqual(utils.MUSIC_DIR, mine)
        self.assertEqual(self.songs(mine), [0, 1, 2, 3, 4])
        self.assertEqual(self.songs(self.default), [])
        # They still play, and the cleanup still knows which was played last
        song = mine / "3_LOSSLESS.scrambled"
        with scramble.ScrambledReader(song) as reader:
            self.assertEqual(reader.read(6), b"fLaC\x03\x03")
        self.assertEqual(int(song.stat().st_mtime), 1003)
        # Also after a restart
        self.open()
        self.assertEqual(utils.MUSIC_DIR, mine)
        self.assertTrue(self.folder.ready())

    def test_and_back(self):
        self.choose(self.disk)
        self.folder.use_default()
        self.wait()
        self.assertTrue(self.folder.is_default)
        self.assertEqual(utils.MUSIC_DIR, self.default)
        self.assertEqual(self.songs(self.default), [0, 1, 2, 3, 4])
        self.assertEqual(self.songs(self.disk / "High Tide"), [])

    def test_other_files_in_the_chosen_folder_stay(self):
        mine = self.disk / "High Tide"
        mine.mkdir()
        others = [
            self.disk / "Holiday.m4a",
            mine / "Holiday.m4a",
            mine / "01 Intro.m4a",
            mine / "7_LOSSLESS live.flac",
            mine / "notes.tmp",
        ]
        for path in others:
            path.write_bytes(b"mine" * 1000)
        self.choose(self.disk)
        utils.downloads = SimpleNamespace(
            kept_files=lambda: set(), folder_changed=lambda: None
        )
        scramble.scramble_cache(utils.MUSIC_DIR)
        size = utils.music_cache_size()
        with mock.patch.object(utils, "MUSIC_CACHE_GB", 0):
            utils.trim_music_cache()
        utils.clear_music_cache()
        self.folder.use_default()
        self.wait()
        self.assertEqual([p.read_bytes() for p in others], [b"mine" * 1000] * 5)
        # Nor do they count as played songs
        self.assertLess(size, 5 * 6000)

    def test_songs_of_the_first_versions_in_its_own_folder(self):
        # They had only the number
        (self.default / "119314839.m4a").write_bytes(b"\0\0\0\x20ftyp" * 100)
        scramble.scramble_cache(self.default)
        self.assertTrue((self.default / "119314839.scrambled").exists())

    def test_a_disk_that_isnt_connected(self):
        self.choose(self.disk)
        self.disk.rename(self.root / "unplugged")
        self.open()
        self.assertTrue(self.folder.missing())
        self.assertFalse(self.folder.ready())
        self.folder.resume()
        self.wait()
        # Nothing is made in its place: the songs would go to the wrong disk
        self.assertFalse(self.disk.exists())
        self.disk.mkdir()
        self.assertTrue(self.folder.missing())
        self.disk.rmdir()
        # Back, without a restart
        (self.root / "unplugged").rename(self.disk)
        self.assertTrue(self.folder.ready())
        self.assertEqual(self.songs(utils.MUSIC_DIR), [0, 1, 2, 3, 4])

    def test_downloads_wait_for_a_disk_that_isnt_connected(self):
        self.choose(self.disk)
        self.disk.rename(self.root / "unplugged")
        manager = DownloadManager(None, None, self.root / "downloads.json")
        manager.collections = {"album:1": {"title": "A", "tracks": ["1"], "added": 1}}
        manager.tracks = {"1": {"file": "1_LOSSLESS.scrambled", "valid_until": 0}}
        track = SimpleNamespace(id=1)
        with mock.patch.object(manager, "_download") as download:
            manager._queue_missing([track])
            self.assertEqual(manager.pending, set())
            # One that was waiting already when the disk went
            manager.pending.add("1")
            manager.jobs.put(track)
            deadline = time.monotonic() + 5
            while manager.pending and time.monotonic() < deadline:
                time.sleep(0.01)
            time.sleep(0.05)
        download.assert_not_called()
        self.assertIn("1", manager.tracks)
        # Said once, and not that songs couldn't be downloaded
        self.assertEqual(self.toasts, [MISSING])

        # Again after it was back meanwhile
        (self.root / "unplugged").rename(self.disk)
        self.assertFalse(manager._folder_missing())
        self.disk.rename(self.root / "unplugged")
        manager._queue_missing([track])
        self.assertEqual(self.toasts, [MISSING] * 2)

    def test_download_says_that_the_disk_isnt_connected(self):
        self.choose(self.disk)
        self.disk.rename(self.root / "unplugged")
        utils.downloads = mock.Mock()
        action, value = mock.Mock(), mock.Mock(get_boolean=lambda: True)
        utils._on_download_changed(action, value, SimpleNamespace(name="An Album"))
        self.assertEqual(self.toasts, [MISSING])
        # Not started, and its tick stays off
        utils.downloads.add.assert_not_called()
        action.set_state.assert_not_called()

    def test_download_my_tracks_says_that_the_disk_isnt_connected(self):
        self.choose(self.disk)
        self.disk.rename(self.root / "unplugged")
        player = mock.Mock()
        player.monitor.get_network_metered.return_value = False
        manager = DownloadManager(player, None, self.root / "downloads.json")
        manager.folder_noticed = True  # said at the start already
        settings = mock.Mock(get_boolean=lambda key: True)
        with (
            mock.patch.object(Gio.Settings, "new", return_value=settings),
            mock.patch.object(utils, "favourite_tracks", [SimpleNamespace(id=1)]),
        ):
            manager.on_my_tracks_setting(settings, "download-my-tracks")
            deadline = time.monotonic() + 5
            while not self.toasts and time.monotonic() < deadline:
                time.sleep(0.01)
        self.assertEqual(self.toasts, [MISSING])

    def test_picking_the_folder_again_uses_the_songs_in_it(self):
        self.choose(self.disk)
        # The system forgot the folder: it's picked again, under another path
        again = self.root / "again"
        self.disk.rename(again)
        self.choose(again / "High Tide")
        self.assertEqual(utils.MUSIC_DIR, again / "High Tide")
        self.assertEqual(self.songs(utils.MUSIC_DIR), [0, 1, 2, 3, 4])

    def test_the_same_folder_again(self):
        self.choose(self.disk)
        self.choose(self.disk)
        self.assertEqual(self.songs(self.disk / "High Tide"), [0, 1, 2, 3, 4])

    def test_a_failed_move_loses_nothing(self):
        copy = MusicFolder._copy

        def fail(folder, song, target):
            if song.name.startswith("3"):
                raise OSError(28, "No space left on device")
            copy(folder, song, target)

        with mock.patch.object(MusicFolder, "_copy", fail), self.assertLogs(level="ERROR"):
            self.choose(self.disk)
        self.assertEqual(utils.MUSIC_DIR, self.default)
        self.assertEqual(self.songs(self.default), [0, 1, 2, 3, 4])
        self.assertEqual(self.songs(self.disk / "High Tide"), [])
        self.assertEqual(self.toasts, ["Couldn't move your songs to that folder"])
        self.assertTrue(self.folder.ready())

    def test_not_enough_space(self):
        with mock.patch.object(utils, "DISK_MARGIN", 1 << 60):
            self.choose(self.disk)
        self.assertEqual(self.songs(self.default), [0, 1, 2, 3, 4])
        self.assertEqual(self.toasts, ["Not enough space in that folder for your songs"])

    def test_cancelling(self):
        copy = MusicFolder._copy

        def cancel(folder, song, target):
            copy(folder, song, target)
            folder.cancel()

        with mock.patch.object(MusicFolder, "_copy", cancel):
            self.choose(self.disk)
        self.assertEqual(utils.MUSIC_DIR, self.default)
        self.assertEqual(self.songs(self.default), [0, 1, 2, 3, 4])
        self.assertEqual(self.songs(self.disk / "High Tide"), [])
        self.assertEqual(self.toasts, [])

    def test_closing_high_tide_meanwhile(self):
        # Two are copied already, and the third was cut off
        mine = self.disk / "High Tide"
        mine.mkdir()
        for n in (0, 1):
            shutil.copy(self.default / f"{n}_LOSSLESS.scrambled", mine)
        (mine / "2_LOSSLESS.scrambled").write_bytes(b"half")
        self.settings["music-folder-next"] = str(mine)
        self.settings["music-folder-next-real-path"] = str(mine)
        self.open().resume()
        self.wait()
        self.assertEqual(utils.MUSIC_DIR, mine)
        self.assertEqual(self.songs(self.default), [])
        for n in range(5):
            with scramble.ScrambledReader(mine / f"{n}_LOSSLESS.scrambled") as reader:
                self.assertEqual(reader.read(6), b"fLaC" + bytes([n, n]))
        self.assertEqual(self.settings["music-folder-next"], "")

    def test_closing_before_the_old_ones_were_deleted(self):
        self.choose(self.disk)
        self.save_song(self.default, 9)
        self.open().resume()
        self.wait()
        self.assertEqual(self.songs(self.default), [])
        self.assertEqual(self.songs(utils.MUSIC_DIR), [0, 1, 2, 3, 4, 9])
        self.assertEqual(self.folder.shown_path, str(self.disk / "High Tide"))

    def test_nothing_is_saved_while_moving(self):
        started = threading.Event()
        go_on = threading.Event()
        copy = MusicFolder._copy

        def slow(folder, song, target):
            started.set()
            go_on.wait(5)
            copy(folder, song, target)

        saved = []
        track = SimpleNamespace(id=7)
        with mock.patch.object(MusicFolder, "_copy", slow):
            self.folder.choose(self.disk)
            started.wait(5)
            PlayerObject._start_caching(
                self.player, track, "LOSSLESS", lambda *args: saved.append(args), None
            )
            path = scramble.cache_file(7, "LOSSLESS")
            self.assertFalse(PlayerObject.download_to_cache(self.player, track, None, path))
            go_on.set()
            self.wait()
        self.assertEqual(saved, [])
        self.assertEqual(self.player._cache_downloads, {})

    def test_a_song_loaded_before_the_move_still_opens(self):
        # The one shown paused after a start: its file is only opened at Play
        uri = PlayerObject.cached_uri(self.default / "3_LOSSLESS.scrambled")
        self.choose(self.disk)
        source = mock.Mock(get_uri=lambda: uri)
        PlayerObject._on_source_setup(self.player, None, source)
        self.assertEqual(source.reader.read(6), b"fLaC\x03\x03")
        source.reader.close()

    def test_a_song_being_saved_is_waited_for(self):
        self.player._cache_downloads["5"] = None
        self.folder.choose(self.disk)
        time.sleep(0.3)
        self.assertTrue(self.folder.moving)
        self.save_song(self.default, 5)
        self.player._cache_downloads.clear()
        self.wait()
        self.assertEqual(self.songs(utils.MUSIC_DIR), [0, 1, 2, 3, 4, 5])

    def test_a_link_that_leads_nowhere(self):
        shutil.rmtree(self.default)
        self.default.symlink_to(self.root / "nowhere")
        self.open()
        self.assertTrue(self.folder.missing())
        (self.root / "nowhere").mkdir()
        self.assertTrue(self.folder.ready())

    def test_high_tide_starts_with_a_link_that_leads_nowhere(self):
        cache = self.root / "high-tide"
        cache.mkdir()
        (cache / "music").symlink_to(self.root / "nowhere")
        before = {
            name: getattr(utils, name, None)
            for name in ("CACHE_DIR", "IMG_DIR", "MUSIC_DIR", "session", "cache")
        }
        self.addCleanup(lambda: [setattr(utils, k, v) for k, v in before.items()])
        with (
            mock.patch.dict(os.environ, {"XDG_CACHE_HOME": str(cache)}),
            self.assertLogs(level="WARNING"),
        ):
            utils.init()

    def test_the_path_shown(self):
        # Where the system doesn't say where the folder really is
        path = Path("/run/user/1000/doc/ab12cd34/Big Disk")
        self.assertEqual(music_folder.real_path(path), "Big Disk")
        self.assertEqual(music_folder.real_path(self.disk), str(self.disk))


if __name__ == "__main__":
    unittest.main()
