# music_folder.py
#
# Copyright 2026 Petru101
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>.
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Where the songs saved on this device are kept: High Tide's own folder, or one
the user chose, for example on a bigger disk.

In a chosen folder the songs go into a "High Tide" folder of their own. It is
only made when it's chosen: missing later, its disk isn't connected, and nothing
is saved or given up until it's back.

A change copies the songs first and only then switches to the new folder and
deletes the old copies, so a move that fails or is cancelled loses nothing. One
cut short by closing High Tide goes on at the next start.
"""

import logging
import os
import shutil
import threading
import time
from gettext import gettext as _
from pathlib import Path

from gi.repository import GLib, GObject

from . import scramble, utils

logger = logging.getLogger(__name__)

FOLDER = "High Tide"


class _Cancelled(Exception):
    pass


class _NoRoom(Exception):
    pass


def real_path(path: Path) -> str:
    """Where a folder really is. The Flatpak gets a chosen folder under another
    path (/run/user/1000/doc/...), which says nothing to the user."""
    try:
        name = os.getxattr(path, "user.document-portal.host-path")
        return os.fsdecode(name.rstrip(b"\0"))
    except OSError:
        # Without the Flatpak it's the path itself; systems that don't say: what
        # follows /run/user/1000/doc/<id>/, the folder's name
        parts = path.parts
        if parts[1:3] == ("run", "user") and parts[4:5] == ("doc",) and len(parts) > 6:
            return str(Path(*parts[6:]))
        return str(path)


class MusicFolder(GObject.Object):
    """Keeps utils.MUSIC_DIR on the folder from the settings, and moves the songs
    when another one is chosen"""

    __gsignals__ = {
        # Another folder, or a move started, got further or ended
        "changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(self, player, settings, default: Path) -> None:
        super().__init__()
        self.player = player
        self.settings = settings
        self.default = default
        # Songs are being moved, and how far it is: (moved, in all)
        self.moving = False
        self.progress = (0, 0)
        self._cancel = False
        self._start_lock = threading.Lock()
        utils.MUSIC_DIR = self._find()

    def _find(self) -> Path:
        """The folder from the settings, whether it's there or not"""
        path = self.settings.get_string("music-folder")
        if not path:
            return self.default
        # The real path first: it's there without a Flatpak, or when the Flatpak
        # may see it, and older systems lose the other one when a disk gets
        # another number at a restart
        real = self.settings.get_string("music-folder-real-path")
        for folder in (real, path):
            if os.path.isabs(folder) and os.path.isdir(folder):
                return Path(folder)
        return Path(path)

    @property
    def is_default(self) -> bool:
        return not self.settings.get_string("music-folder")

    @property
    def shown_path(self) -> str:
        """The folder's path for the user"""
        return (
            self.settings.get_string("music-folder-real-path")
            or self.settings.get_string("music-folder")
            or str(self.default)
        )

    def _is_there(self) -> bool:
        if utils.MUSIC_DIR.is_dir():
            return True
        utils.MUSIC_DIR = self._find()
        if self.is_default:
            try:
                self.default.mkdir(exist_ok=True)
            except OSError:
                # A link to a disk that isn't connected
                return False
        return utils.MUSIC_DIR.is_dir()

    def ready(self) -> bool:
        """Whether songs can be saved now"""
        return not self.moving and self._is_there()

    def missing(self) -> bool:
        """Whether the folder can't be reached, e.g. its disk isn't connected"""
        return not self.moving and not self._is_there()

    def wait_for_move(self) -> None:
        while self.moving:
            time.sleep(0.5)

    # Choosing another folder

    def choose(self, picked: Path) -> None:
        """Keep the songs in a folder the user picked, and move them there"""
        real = Path(real_path(picked))
        if picked.name != FOLDER:
            # One used before can be picked itself, too
            picked, real = picked / FOLDER, real / FOLDER
        self._start(utils.MUSIC_DIR, picked, str(real))

    def use_default(self) -> None:
        self._start(utils.MUSIC_DIR, self.default, "")

    def cancel(self) -> None:
        self._cancel = True

    def resume(self) -> None:
        """At start: go on with a move that closing High Tide cut short"""
        going_to = self.settings.get_string("music-folder-next")
        if not self._is_there():
            return
        if going_to:
            real = self.settings.get_string("music-folder-next-real-path")
            if Path(going_to) == self.default or os.path.isdir(going_to):
                self._start(utils.MUSIC_DIR, Path(going_to), real)
        elif not self.is_default and self._songs(self.default):
            # Moved, but not all deleted from the old folder yet
            self._start(self.default, utils.MUSIC_DIR, self.shown_path)

    def _start(self, source: Path, target: Path, real: str) -> None:
        with self._start_lock:
            if self.moving:
                return
            self._cancel = False
            self.progress = (0, 0)
            # Under the lock that starts saving a song: after this none starts
            with self.player._cache_lock:
                self.moving = True
        self._changed()
        threading.Thread(
            target=self._move, args=(source, target, real), daemon=True
        ).start()

    def _move(self, source: Path, target: Path, real: str) -> None:
        message = None
        moved = False
        try:
            self._set("next", str(target), real)
            self._move_songs(source, target, real)
            moved = True
        except _Cancelled:
            logger.info("Moving the songs was cancelled")
        except _NoRoom:
            message = _("Not enough space in that folder for your songs")
        except Exception:
            logger.exception(f"Couldn't move the songs to {target}")
            message = _("Couldn't move your songs to that folder")
        finally:
            # Not reached when High Tide closes meanwhile: it goes on next time
            self._set("next", "", "")
            self.moving = False
            self._changed()
        if message:
            GLib.idle_add(utils.send_toast, message, 5)
        elif moved and utils.downloads is not None:
            utils.downloads.folder_changed()

    def _set(self, which: str, path: str, real: str) -> None:
        key = "music-folder-next" if which == "next" else "music-folder"
        self.settings.set_string(f"{key}-real-path", real)
        self.settings.set_string(key, path)

    def _changed(self) -> None:
        GLib.idle_add(lambda: (self.emit("changed"), False)[1])

    @staticmethod
    def _songs(folder: Path) -> list:
        """The saved songs in a folder, without the ones still being saved"""
        try:
            return sorted(
                f
                for f in folder.iterdir()
                if utils.is_song_file(f.name) and f.suffix in (scramble.SUFFIX, ".m4a")
            )
        except OSError:
            return []

    def _check_cancel(self) -> None:
        if self._cancel:
            raise _Cancelled

    def _move_songs(self, source: Path, target: Path, real: str) -> None:
        target.mkdir(exist_ok=True)
        # Can it be written to?
        probe = target / ".high-tide"
        probe.write_bytes(b"")
        probe.unlink()

        songs = []
        if not (source.is_dir() and source.samefile(target)):
            # Songs being saved right now are still going to the old folder
            while self.player._cache_downloads:
                self._check_cancel()
                time.sleep(0.2)
            songs = self._songs(source)

        sizes = {}
        for song in songs:
            try:
                sizes[song] = song.stat().st_size
            except FileNotFoundError:
                continue
        # Songs that are there already: moved before, or the folder was used before
        to_copy = [s for s in sizes if not self._is_copy(target / s.name, sizes[s])]
        needed = sum(sizes[s] for s in to_copy)
        if to_copy and shutil.disk_usage(target).free < needed + utils.DISK_MARGIN:
            raise _NoRoom

        logger.info(f"Moving {len(to_copy)} songs ({needed} bytes) to {target}")
        copied = []
        try:
            for number, song in enumerate(to_copy):
                self.progress = (number, len(to_copy))
                self._changed()
                try:
                    self._copy(song, target / song.name)
                except FileNotFoundError:
                    if song.exists() or not source.is_dir():
                        raise
                    # Removed by the cleanup meanwhile
                    continue
                copied.append(target / song.name)
            self._check_cancel()
        except BaseException:
            for path in copied:
                path.unlink(missing_ok=True)
            raise

        if target == self.default:
            self._set("now", "", "")
        else:
            self._set("now", str(target), real)
        utils.MUSIC_DIR = self._find()
        for song in sizes:
            try:
                song.unlink(missing_ok=True)
            except OSError:
                logger.exception(f"Couldn't remove {song.name} from the old folder")
        logger.info(f"The songs are in {target} now")

    @staticmethod
    def _is_copy(path: Path, size: int) -> bool:
        """Whether a song is in the new folder already, and this install's key
        opens it"""
        try:
            if path.stat().st_size != size:
                return False
            return not scramble.is_scrambled(path) or scramble.unlocks(path)
        except (OSError, ValueError):
            return False

    def _copy(self, song: Path, copy: Path) -> None:
        part = copy.with_name(copy.name + ".part")
        try:
            with open(song, "rb") as src, open(part, "wb") as out:
                used = os.fstat(src.fileno())
                while chunk := src.read(1 << 20):
                    self._check_cancel()
                    out.write(chunk)
                # The old one is deleted later: be sure this one is on the disk
                out.flush()
                os.fsync(out.fileno())
            os.replace(part, copy)
        except BaseException:
            part.unlink(missing_ok=True)
            raise
        try:
            # When it was played last: the cleanup goes by it
            os.utime(copy, ns=(used.st_atime_ns, used.st_mtime_ns))
        except OSError:
            pass
