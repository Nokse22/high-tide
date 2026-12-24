# downloads.py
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

"""Downloads for offline listening, done the way TIDAL's own apps do them.

This device is registered with TIDAL for offline use, each downloaded album or
playlist is listed on it (they show on the account's devices page, at most 5
devices), and every song is fetched in TIDAL's offline mode, which comes with
two dates: renew by the first (about a month), and the download stops being
allowed at the second (a week later) if it wasn't renewed.

Downloads live in the music cache with the songs cached from playing, so a song
is never stored twice: a download marks its songs as kept, which the cache
cleanup leaves alone. Removing a download only unmarks them.
"""

import json
import logging
import queue
import threading
import time
from gettext import gettext as _
from gettext import ngettext
from pathlib import Path
from typing import Any, Dict, List

import requests
from gi.repository import Gio, GLib, GObject
from tidalapi.album import Album
from tidalapi.media import Stream
from tidalapi.playlist import Playlist

from . import scramble, utils

logger = logging.getLogger(__name__)

# Renew a few days early, like the official apps checking in when they can
RENEW_EARLY = 3 * 24 * 3600
# How often the downloads are checked while High Tide stays open (seconds): a
# computer left on for weeks renews them and gets songs added to playlists too
CHECK_EVERY = 24 * 3600


def collection_key(item: Any) -> str | None:
    """The key of an album or playlist in the downloads, or None if it can't be
    downloaded"""
    if isinstance(item, Album):
        return f"album:{item.id}"
    if isinstance(item, Playlist):
        return f"playlist:{item.id}"
    return None


def _album_id(track: Any) -> str | None:
    album = getattr(track, "album", None)
    return str(album.id) if album is not None and getattr(album, "id", None) else None


class DownloadManager(GObject.Object):
    """Keeps the downloaded albums and playlists, and their songs, on this device"""

    __gsignals__ = {
        # Something was downloaded, removed or started downloading
        "changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(self, player: Any, session: Any, path: Path) -> None:
        super().__init__()
        self.player = player
        self.session = session
        # Each account that logs in has its own record next to this one
        # (use_account); path itself is the record from before that
        self.path = path
        self.plain_path = path
        self.account: str | None = None
        self.by_account = False
        # The music files and cover ids of the other accounts' downloads: kept
        # by the cache cleanup like this account's (_other_accounts)
        self._others: tuple | None = None
        self.lock = threading.RLock()
        self.collections: Dict[str, dict] = {}
        self.tracks: Dict[str, dict] = {}
        self.had_record = False
        # Albums and playlists TIDAL listed for this device when there was no
        # record here (the cache was cleared) that couldn't be fetched then, by
        # key: tried again at each check, and not unlisted on TIDAL meanwhile
        self.restore: set = set()
        self._load()
        self.jobs: queue.Queue = queue.Queue()
        # Songs waiting for or being downloaded, by id
        self.pending: set = set()
        # The ones among them that failed once and wait for their second try
        self.tried_again: set = set()
        # Albums and playlists chosen for download and still being set up (listed
        # on TIDAL, their songs fetched), by key: taken back meanwhile, they go
        self.starting: set = set()
        self.client_id = None
        # The albums and playlists themselves, once fetched, by key
        self.objects: Dict[str, Any] = {}
        # Albums and playlists the user just chose to download: a message says
        # when each is done (not for the ones brought in line at start)
        self.announce: set = set()
        # Their songs, once announced: the overall report leaves them out
        self._announced_tracks: set = set()
        # The ids of the downloaded songs, worked out once per change (is_saved)
        self._saved: frozenset | None = None
        # Downloading stopped for lack of disk space (said once, see _work)
        self.out_of_space = False
        # Said that the folder for the songs can't be reached: once, until it's
        # back (_folder_missing)
        self.folder_noticed = False
        # Said once a session: downloads can't work with a QR code login
        self.login_noticed = False
        # The ids whose covers the image cache keeps, worked out once per change
        self._cover_ids: frozenset | None = None
        # The daily check and the one when the connection comes back, see start
        self._check_timer: int | None = None
        self._check_lock = threading.Lock()
        self._was_online = True
        threading.Thread(target=self._work, daemon=True).start()

    # The record

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text())
        except FileNotFoundError:
            return
        except Exception:
            logger.exception("Couldn't read the downloads")
            return
        self.had_record = True
        self.collections = data.get("collections", {})
        self.tracks = data.get("tracks", {})
        self.restore = set(data.get("restore", []))

    def use_account(self, user_id: Any) -> None:
        """Whose downloads these are: who logs in has a record of their own, in
        the same folder, and at logout (None) nobody's is loaded. Nothing is
        deleted either way: the songs and covers of every account's downloads
        stay kept in the cache, and are back with their account. Without this,
        the next account was shown the last one's downloads, and they were
        listed on TIDAL as its own."""
        account = str(user_id) if user_id else None
        with self.lock:
            if self.by_account and account == self.account:
                return
            self.by_account = True
            self.account = account
            self.collections, self.tracks, self.restore = {}, {}, set()
            self.had_record = False
            self.objects.clear()
            self.starting.clear()
            self.announce.clear()
            # The device's id comes with the login
            self.client_id = None
            self._others = None
            self.path = self.plain_path
            if account is not None:
                self.path = self.plain_path.with_name(
                    f"{self.plain_path.stem}-{account}{self.plain_path.suffix}"
                )
                if not self.path.exists() and self.plain_path.exists():
                    # The record from before each account had its own is the
                    # first account's that logs in
                    try:
                        self.plain_path.rename(self.path)
                    except OSError:
                        logger.exception("Couldn't take over the downloads")
                self._load()
        self._changed()

    def _logged_out(self) -> bool:
        return self.by_account and self.account is None

    def _other_accounts(self) -> tuple:
        """The music files and the cover ids of the downloads in the folder's
        other records: the other accounts', and everybody's while logged out"""
        if self._others is None:
            files, covers = set(), set()
            plain = self.plain_path
            mine = None if self._logged_out() else self.path
            records = [plain, *plain.parent.glob(f"{plain.stem}-*{plain.suffix}")]
            for path in records:
                if path == mine:
                    continue
                try:
                    data = json.loads(path.read_text())
                    collections = data.get("collections", {})
                    kept = {t for c in collections.values() for t in c["tracks"]}
                    covers.update(k.split(":", 1)[1] for k in collections if ":" in k)
                    for tid, info in data.get("tracks", {}).items():
                        if tid in kept:
                            files.add(info["file"])
                            if info.get("album"):
                                covers.add(info["album"])
                except FileNotFoundError:
                    continue
                except Exception:
                    logger.exception(f"Couldn't read the downloads in {path.name}")
            self._others = (files, covers)
        return self._others

    def _save(self) -> None:
        with self.lock:
            if self._logged_out():
                return
            data = {
                "collections": self.collections,
                "tracks": self.tracks,
                "restore": sorted(self.restore),
            }
            try:
                tmp = self.path.with_suffix(".tmp")
                tmp.write_text(json.dumps(data))
                tmp.rename(self.path)
                self.had_record = True
            except Exception:
                logger.exception("Couldn't save the downloads")

    def _changed(self) -> None:
        def emit():
            self._saved = None
            self._cover_ids = None
            self.emit("changed")
            return False

        GLib.idle_add(emit)

    # What's downloaded

    def state(self, item: Any) -> str:
        """"none", "downloading", "partial" (stopped with songs missing, e.g.
        the disk was full; they're fetched at the next start or download) or
        "downloaded", for an album or playlist"""
        key = collection_key(item)
        with self.lock:
            collection = self.collections.get(key) if key else None
            if collection is None:
                # Chosen a moment ago: the menu's tick is on, and taking it off
                # takes the download back
                return "downloading" if key in self.starting else "none"
            if any(t in self.pending for t in collection["tracks"]):
                return "downloading"
            if any(t not in self.tracks for t in collection["tracks"]):
                return "partial"
            return "downloaded"

    def size(self) -> int:
        """Bytes the downloaded songs take on disk"""
        total = 0
        for name in self.kept_files():
            try:
                total += (utils.MUSIC_DIR / name).stat().st_size
            except OSError:
                pass
        return total

    def progress(self, item: Any) -> tuple:
        """(songs saved, songs in all) of a downloaded album or playlist"""
        key = collection_key(item)
        with self.lock:
            collection = self.collections.get(key) if key else None
            if collection is None:
                return 0, 0
            ids = collection["tracks"]
            saved = sum(
                1 for t in ids if t in self.tracks and t not in self.pending
            )
            return saved, len(ids)

    def is_saved(self, track_id: Any) -> bool:
        """Whether a song is downloaded (kept, and not still on its way)"""
        if self._saved is None:
            with self.lock:
                self._saved = frozenset(
                    t for t in self._kept_ids() if t in self.tracks and t not in self.pending
                )
        return str(track_id) in self._saved

    def items(self) -> List[Any]:
        """The downloaded albums and playlists fetched so far, newest first"""
        with self.lock:
            keys = sorted(
                self.collections, key=lambda k: self.collections[k]["added"], reverse=True
            )
            return [self.objects[k] for k in keys if k in self.objects]

    def _kept_ids(self) -> set:
        with self.lock:
            return {t for c in self.collections.values() for t in c["tracks"]}

    def _note_albums(self, tracks: List[Any]) -> None:
        """Remember the album of downloaded songs that don't have it yet
        (downloaded before songs remembered it): their covers are kept"""
        for track in tracks:
            info = self.tracks.get(str(track.id))
            if info is not None and not info.get("album"):
                info["album"] = _album_id(track)

    def keeps_cover(self, name: str) -> bool:
        """Whether a file in the image cache is the cover of a download: of a
        downloaded album or playlist, or of the album of a downloaded song.
        Kept by the cache cleanup, as offline it couldn't be fetched again."""
        if self._cover_ids is None:
            with self.lock:
                kept = self._kept_ids()
                # Albums and playlists ("album:<id>"; My Tracks has no cover)
                ids = {key.split(":", 1)[1] for key in self.collections if ":" in key}
                ids.update(
                    info["album"]
                    for tid, info in self.tracks.items()
                    if tid in kept and info.get("album")
                )
                ids.update(self._other_accounts()[1])
                self._cover_ids = frozenset(ids)
        # "<id>_<size>.jpg", .mp4 for moving covers, or "<id>_<picture>_<size>.jpg"
        # for playlists
        return name.split("_", 1)[0] in self._cover_ids

    def kept_files(self) -> set:
        """The names of the music cache files the cache cleanup must keep"""
        with self.lock:
            kept = self._kept_ids()
            return {
                info["file"] for tid, info in self.tracks.items() if tid in kept
            } | self._other_accounts()[0]

    def file_for(self, track_id: Any) -> Path | None:
        """The downloaded file of a song, in whatever quality it was downloaded"""
        with self.lock:
            info = self.tracks.get(str(track_id))
            if not info or str(track_id) not in self._kept_ids():
                return None
        path = utils.MUSIC_DIR / info["file"]
        if not path.exists() and path.suffix == ".m4a":
            # Scrambled since it was downloaded
            path = path.with_suffix(scramble.SUFFIX)
            if path.exists():
                with self.lock:
                    info["file"] = path.name
                    self._save()
        return path if path.exists() else None

    def is_expired(self, track_id: Any) -> bool:
        """Whether a downloaded song went past TIDAL's last date without renewing"""
        with self.lock:
            info = self.tracks.get(str(track_id))
            # A song that left its playlist, or isn't saved any more, keeps its
            # dates here but is an ordinary cached song again, without them
            if not info or str(track_id) not in self._kept_ids():
                return False
        return info.get("valid_until", 0) < time.time()

    # TIDAL

    def _request(self, method: str, path: str, **kwargs) -> requests.Response | None:
        try:
            return self.session.request.request(method, path, **kwargs)
        except requests.HTTPError as e:
            return e.response
        except Exception as e:
            response = getattr(e.__cause__, "response", None)
            if response is None:
                logger.warning(f"{method} {path} failed: {e}")
            return response

    def _register_device(self) -> bool:
        """Register this device for offline use, once"""
        if self.client_id is not None:
            return True
        if utils.device_login:
            # A QR code login is TIDAL's car app to TIDAL, which it never lets
            # download: only the browser login (its phone app) can
            if not self.login_noticed:
                self.login_noticed = True
                GLib.idle_add(
                    utils.send_toast,
                    _(
                        "TIDAL only allows downloads with the browser login. To "
                        "download, log out and log back in with the browser login "
                        "instead of the QR code."
                    ),
                    8,
                )
            return False
        response = self._request("GET", "sessions")
        if response is None or not response.ok:
            return False
        client = response.json().get("client", {})
        client_id = client.get("id")
        if client_id is None:
            return False
        if not client.get("authorizedForOffline"):
            uid = self.session.user.id
            response = self._request(
                "POST", f"users/{uid}/clients/offline", data={"clientId": client_id}
            )
            if response is None or not response.ok:
                logger.warning(
                    "TIDAL didn't register this device for offline: "
                    f"{getattr(response, 'text', '')[:200]}"
                )
                return False
            logger.info("Registered this device with TIDAL for offline use")
        self.client_id = client_id
        return True

    def _offline_path(self, kind: str) -> str:
        return f"users/{self.session.user.id}/clients/{self.client_id}/offline/{kind}s"

    def _listed(self, kind: str) -> List[str] | None:
        """The ids of the albums or playlists TIDAL lists on this device, or None
        if TIDAL didn't say"""
        response = self._request("GET", self._offline_path(kind), params={"limit": 1000})
        if response is None or not response.ok:
            return None
        items = response.json().get("items", [])
        key = "uuid" if kind == "playlist" else "id"
        return [str(i.get("item", {}).get(key)) for i in items]

    def _list_on_tidal(self, kind: str, item_id: str) -> bool:
        """List an album or playlist as downloaded on this device. TIDAL answers
        fine to fields it doesn't know too, so check that it's listed. A request
        can fail for a moment: it is tried again after 1 and 3 seconds. The list
        can also be behind for longer; when TIDAL said yes, it goes
        ahead all the same (the next check lists it again if it isn't)."""
        fields = ("albumId",) if kind == "album" else ("playlistUuid", "uuid")
        said = ""
        accepted = False
        for wait in (0, 1, 3):
            time.sleep(wait)
            for field in fields:
                response = self._request(
                    "POST", self._offline_path(kind), data={field: item_id}
                )
                listed = self._listed(kind)
                if item_id in (listed or ()):
                    return True
                accepted = accepted or (response is not None and response.ok)
                answer = (
                    "nothing"
                    if response is None
                    else f"{response.status_code} {response.text[:200]}".strip()
                )
                shows = (
                    "couldn't be read" if listed is None else f"has {len(listed)} other(s)"
                )
                said = f"{answer}, and its list {shows}"
        if accepted:
            logger.warning(
                f"TIDAL took {kind} {item_id} but doesn't list it as downloaded yet "
                f"({said}): downloading it all the same"
            )
            return True
        logger.warning(
            f"TIDAL didn't list {kind} {item_id} as downloaded. It answered {said}"
        )
        return False

    def _unlist_on_tidal(self, kind: str, item_id: str) -> None:
        self._request("DELETE", f"{self._offline_path(kind)}/{item_id}")

    def _offline_stream(self, track: Any) -> tuple:
        """The song as TIDAL hands it over for offline use, with its dates"""
        response = self.session.request.request(
            "GET",
            f"tracks/{track.id}/playbackinfopostpaywall",
            params={
                "playbackmode": "OFFLINE",
                "audioquality": self.session.config.quality,
                "assetpresentation": "FULL",
            },
        )
        data = response.json()
        stream = self.session.request.map_json(data, parse=Stream().parse)
        return stream, data.get("offlineRevalidateAt"), data.get("offlineValidUntil")

    # Adding and removing

    def add(self, item: Any) -> None:
        """Download an album or playlist"""
        key = collection_key(item)
        with self.lock:
            if key in self.starting:
                return
            self.starting.add(key)
        # Tried again: say so again if the disk is still too full
        self.out_of_space = False
        threading.Thread(target=self._add, args=(item,), daemon=True).start()

    def _add(self, item: Any) -> None:
        try:
            self._set_up(item)
        finally:
            with self.lock:
                self.starting.discard(collection_key(item))

    def _set_up(self, item: Any) -> None:
        key = collection_key(item)
        kind, item_id = key.split(":", 1)
        if not self._register_device():
            if not utils.device_login:
                GLib.idle_add(
                    utils.send_toast, _("TIDAL didn't allow downloads on this device"), 3
                )
            return
        if not self._list_on_tidal(kind, item_id):
            # TIDAL may have taken it all the same and only not shown it yet: left
            # listed, it would be downloaded at the next start after all
            self._unlist_on_tidal(kind, item_id)
            GLib.idle_add(utils.send_toast, _("Couldn't download {}").format(item.name), 3)
            return
        with self.lock:
            self.announce.add(key)
        fetched = self._fetch_collection(key, item, lambda: key in self.starting)
        with self.lock:
            known = key in self.collections
            taken_back = key not in self.starting
            if not known:
                self.announce.discard(key)
        if taken_back:
            # Removed again while it was being set up (remove found nothing to
            # remove yet): it went on and was downloaded all the same
            self._unlist_on_tidal(kind, item_id)
            return
        if not fetched:
            if not known:
                # Nothing of it is here: it isn't left listed on TIDAL either,
                # and it is said, where there was no word after "Downloading"
                self._unlist_on_tidal(kind, item_id)
                GLib.idle_add(
                    utils.send_toast, _("Couldn't download {}").format(item.name), 3
                )
                return
        # Everything already saved: nothing was queued, so say it here
        self._announce_finished()

    def _fetch_collection(self, key: str, item: Any, wanted: Any = None) -> bool:
        """Take the songs of an album or playlist as they are now and queue the
        ones to download. False if its songs couldn't be fetched. wanted says,
        once they are fetched, whether the download is still wanted: removed
        meanwhile, it isn't recorded again."""
        try:
            tracks = self.player.get_track_list(item) or []
        except Exception:
            logger.exception(f"Couldn't get the songs of {key}")
            return False
        # Songs not available in this country can't be played or downloaded
        tracks = [t for t in tracks if getattr(t, "available", True)]
        with self.lock:
            if wanted is not None and not wanted():
                return True
            self._note_albums(tracks)
            self.objects[key] = item
            self.collections[key] = {
                "title": item.name,
                "tracks": [str(t.id) for t in tracks],
                "added": self.collections.get(key, {}).get("added", int(time.time())),
            }
            self._save()
        self._changed()
        self._queue_missing(tracks)
        return True

    def _queue_missing(self, tracks: List[Any]) -> None:
        if self._folder_missing():
            # The songs aren't lost, only not here now
            return
        queued = False
        with self.lock:
            for track in tracks:
                tid = str(track.id)
                if tid in self.pending:
                    continue
                if self.file_for(tid) and not self._renew_due(tid):
                    continue
                self.pending.add(tid)
                self.jobs.put(track)
                queued = True
        if queued:
            self._changed()

    def remove(self, item: Any) -> None:
        """Remove the download of an album or playlist; its songs stay in the
        music cache like any played song, until the cache cleanup removes them"""
        key = collection_key(item)
        with self.lock:
            # Chosen a moment ago and not here yet: _set_up drops it
            self.starting.discard(key)
            if self.collections.pop(key, None) is None:
                return
            self.objects.pop(key, None)
            kept = self._kept_ids()
            for tid in [t for t in self.tracks if t not in kept]:
                del self.tracks[tid]
            self._save()
        self._changed()
        kind, item_id = key.split(":", 1)

        def unlist():
            if self._register_device():
                self._unlist_on_tidal(kind, item_id)

        threading.Thread(target=unlist, daemon=True).start()

    # My Tracks

    def on_my_tracks_setting(self, settings: Gio.Settings, key: str) -> None:
        """The setting to download My Tracks was turned on or off"""
        if settings.get_boolean(key):
            # Say again if the folder is missing: nothing would seem to happen
            self.folder_noticed = False
        threading.Thread(
            target=self.sync_my_tracks, args=(utils.favourite_tracks,), daemon=True
        ).start()

    def sync_my_tracks(self, tracks: List[Any]) -> None:
        """Download the saved songs too when that's on, or stop keeping them.
        TIDAL has no list of them per device: its apps only download them."""
        key = "my-tracks"
        settings = Gio.Settings.new("io.github.nokse22.high-tide")
        if not settings.get_boolean("download-my-tracks"):
            with self.lock:
                if self.collections.pop(key, None) is None:
                    return
                kept = self._kept_ids()
                for tid in [t for t in self.tracks if t not in kept]:
                    del self.tracks[tid]
                self._save()
            self._changed()
            return
        tracks = [t for t in tracks if getattr(t, "available", True)]
        if not tracks or self.player.monitor.get_network_metered():
            return
        with self.lock:
            self._note_albums(tracks)
            self.collections[key] = {
                "title": "My Tracks",
                "tracks": [str(t.id) for t in tracks],
                "added": self.collections.get(key, {}).get("added", int(time.time())),
            }
            self._save()
        self._changed()
        self._queue_missing(tracks)

    # Downloading and renewing

    def _renew_due(self, tid: str) -> bool:
        info = self.tracks.get(tid)
        return not info or info.get("revalidate", 0) - RENEW_EARLY < time.time()

    def _work(self) -> None:
        while True:
            track = self.jobs.get()
            tid = str(track.id)
            again = False
            try:
                if utils.song_folder is not None:
                    utils.song_folder.wait_for_move()
                if tid not in self._kept_ids():
                    pass
                elif self._folder_missing():
                    # Its disk went while an album was downloading
                    logger.warning(f"Not downloading {tid}: the music folder isn't there")
                elif not utils.disk_has_room(utils.MUSIC_DIR):
                    # Left missing: fetched at the next start or download
                    logger.warning(f"Not downloading {tid}: under 2 GB free on the disk")
                    if not self.out_of_space:
                        self.out_of_space = True
                        GLib.idle_add(
                            utils.send_toast,
                            _("Not enough disk space to download more songs"),
                            5,
                        )
                elif self._register_device():
                    again = True
                    self._download(track)
            except Exception:
                logger.exception(f"Couldn't download {tid}")
            finally:
                with self.lock:
                    if again and self._worth_another_try(tid):
                        # After the songs still waiting. It stays pending: "couldn't
                        # be downloaded" is only said once this fails too
                        self.tried_again.add(tid)
                        self.jobs.put(track)
                    else:
                        self.tried_again.discard(tid)
                        self.pending.discard(tid)
                    done = not self.pending
                self._changed()
                self._announce_finished()
                if done:
                    GLib.idle_add(self._report_done)

    def _folder_missing(self) -> bool:
        """Whether the folder for the songs can't be reached, e.g. its disk isn't
        connected. Says so the first time: downloads stop until it's back."""
        if not utils.music_dir_missing():
            self.folder_noticed = False
            return False
        if not self.folder_noticed:
            self.folder_noticed = True
            logger.warning(f"The music folder isn't there: {utils.MUSIC_DIR}")
            GLib.idle_add(utils.say_music_dir_missing)
        return True

    def _worth_another_try(self, tid: str) -> bool:
        """Whether a song that was just tried gets its one more try: it isn't here
        and still wanted. The next check of the downloads can be a day away."""
        return (
            tid not in self.tried_again
            and tid in self._kept_ids()
            and self.file_for(tid) is None
        )

    def _announce_finished(self) -> None:
        """Say so when an album or playlist the user chose to download is done"""
        finished = []
        with self.lock:
            for key in list(self.announce):
                collection = self.collections.get(key)
                if collection is None:
                    self.announce.discard(key)
                elif not any(t in self.pending for t in collection["tracks"]):
                    self.announce.discard(key)
                    self._announced_tracks.update(collection["tracks"])
                    missing = sum(1 for t in collection["tracks"] if not self.file_for(t))
                    finished.append((collection["title"], missing))
        for title, missing in finished:
            if missing and (self.out_of_space or utils.music_dir_missing()):
                # The message about the disk already said why
                continue
            if missing:
                text = ngettext(
                    "{} song of {} couldn't be downloaded",
                    "{} songs of {} couldn't be downloaded",
                    missing,
                ).format(missing, title)
            else:
                text = _("{} is downloaded").format(title)
            GLib.idle_add(utils.send_toast, text, 3)

    def _report_done(self) -> bool:
        """Songs still missing after the start-up sync or a renewal (the ones
        the user just downloaded get their own message)"""
        with self.lock:
            if self.announce or self.out_of_space or utils.music_dir_missing():
                return False
            missing = [
                t
                for t in self._kept_ids()
                if t not in self._announced_tracks and not self.file_for(t)
            ]
            self._announced_tracks.clear()
        if missing:
            text = ngettext(
                "{} song couldn't be downloaded", "{} songs couldn't be downloaded",
                len(missing),
            ).format(len(missing))
            utils.send_toast(text, 3)
        return False

    def _download(self, track: Any) -> None:
        """Download one song, or only renew it when it's in the music cache"""
        tid = str(track.id)
        account = self.account
        stream, revalidate, valid_until = self._offline_stream(track)
        quality = str(getattr(stream.audio_quality, "value", stream.audio_quality))
        with self.lock:
            info = self.tracks.get(tid)
        path = utils.MUSIC_DIR / info["file"] if info else None
        if not (path and path.exists()):
            path = scramble.cache_file(tid, quality)
        # Saved from playing it already: not removed before it's noted as a download
        utils.mark_used(path)
        if not path.exists() and not self.player.download_to_cache(track, stream, path):
            return
        with self.lock:
            if account != self.account:
                # Logged out meanwhile: not in the next account's record
                return
            self.tracks[tid] = {
                "file": path.name,
                "revalidate": revalidate or 0,
                "valid_until": valid_until or 0,
                # Its cover is kept with it, see keeps_cover
                "album": _album_id(track),
            }
            self._save()
        logger.info(f"Downloaded {tid} ({path.name}), renew by {revalidate}")

    def renew(self, track: Any) -> bool:
        """Renew one downloaded song now, e.g. before playing it past its last
        date. Returns whether it worked."""
        try:
            _, revalidate, valid_until = self._offline_stream(track)
        except Exception as e:
            logger.warning(f"Couldn't renew {track.id}: {e}")
            return False
        with self.lock:
            info = self.tracks.get(str(track.id))
            if info:
                info["revalidate"] = revalidate or 0
                info["valid_until"] = valid_until or 0
                self._save()
        return True

    # After logging in

    def start(self) -> None:
        """Bring the downloads in line with TIDAL and renew what's due, now, once
        a day while High Tide stays open, and when the connection comes back"""
        self._check()
        if self._check_timer is None:
            self._check_timer = GLib.timeout_add_seconds(CHECK_EVERY, self._on_check_timer)
            self._was_online = self.player.monitor.get_network_available()
            self.player.monitor.connect("network-changed", self._on_network_changed)

    def _check(self) -> None:
        threading.Thread(target=self._run_check, daemon=True).start()

    def folder_changed(self) -> None:
        """The songs are kept in another folder now: download what isn't there"""
        self.out_of_space = False
        self.folder_noticed = False
        self._changed()
        if self._check_timer is not None:
            self._check()

    def _run_check(self) -> None:
        # One at a time: a reconnect can come while the one at start still runs
        if self._logged_out() or not self._check_lock.acquire(blocking=False):
            return
        self._folder_missing()
        try:
            # Songs that can't be unlocked any more go first, so the downloads
            # among them are downloaded again by the check
            scramble.remove_locked(utils.MUSIC_DIR)
        except Exception:
            logger.exception("Couldn't check the music cache for locked songs")
        try:
            self._start()
            if self.collections.get("my-tracks") is not None:
                # Saved songs: renew what's due (the favourites list as loaded)
                self.sync_my_tracks(list(utils.favourite_tracks))
        except Exception:
            logger.exception("Couldn't check the downloads")
        finally:
            self._check_lock.release()

    def _on_check_timer(self) -> bool:
        logger.info("Checking the downloads (daily)")
        self._check()
        return True

    def _on_network_changed(self, monitor, available: bool) -> None:
        was_online, self._was_online = self._was_online, available
        if available and not was_online:
            logger.info("Back online: checking the downloads")
            self._check()

    def _restore(self, key: str) -> bool:
        """Download again an album or playlist that TIDAL lists for this device
        and that isn't here. False if it couldn't be fetched now."""
        kind, item_id = key.split(":", 1)
        try:
            item = (
                self.session.album(item_id)
                if kind == "album"
                else self.session.playlist(item_id)
            )
        except Exception:
            logger.warning(f"Couldn't get {key} that TIDAL lists as downloaded")
            return False
        if not self._fetch_collection(key, item):
            return False
        with self.lock:
            self.restore.discard(key)
            self._save()
        return True

    def _start(self) -> None:
        with self.lock:
            # Albums and playlists: TIDAL has no list of the saved songs (My Tracks),
            # which sync with the favourites instead
            have = {k: c for k, c in self.collections.items() if ":" in k}
        if not have and not self.restore and self.had_record:
            return
        # What TIDAL lists for this device, or None when it can't be asked (no
        # network): the downloads here are then shown from TIDAL's kept answers
        # (lib/answers.py), and brought in line with TIDAL another time
        listed = None
        if self._register_device():
            albums = self._listed("album")
            playlists = self._listed("playlist") if albums is not None else None
            if playlists is not None:
                listed = {f"album:{i}" for i in albums}
                listed.update(f"playlist:{i}" for i in playlists)
        if not self.had_record:
            if listed is None:
                return
            # First start, or the cache was cleared: TIDAL knows what's downloaded.
            # One that can't be fetched now is remembered and tried again: left
            # out of the record, the next check took it for one removed here and
            # unlisted it on TIDAL
            with self.lock:
                self.restore = set(listed)
            for key in sorted(listed):
                self._restore(key)
            return
        restored = set()
        for key in sorted(self.restore) if listed is not None else ():
            if key not in listed:
                with self.lock:
                    self.restore.discard(key)
                    self._save()
            elif self._restore(key):
                restored.add(key)
        # (a download removed while this check runs is left alone from here on)
        for key in have if listed is not None else ():
            kind, item_id = key.split(":", 1)
            if key not in listed and key in self.collections:
                self._list_on_tidal(kind, item_id)
        for key in (listed or set()) - set(have) - restored - self.restore:
            kind, item_id = key.split(":", 1)
            self._unlist_on_tidal(kind, item_id)
        # Songs added to a playlist since, or not downloaded yet, or due to renew
        for key, collection in have.items():
            kind, item_id = key.split(":", 1)
            try:
                item = (
                    self.session.album(item_id)
                    if kind == "album"
                    else self.session.playlist(item_id)
                )
            except Exception:
                logger.warning(f"Couldn't get {key} to check its download")
                continue
            self._fetch_collection(key, item, lambda key=key: key in self.collections)
