# utils.py
#
# Copyright 2025 Nokse <nokse@posteo.com>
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

import hashlib
import html
import os
import re
import shutil
import subprocess
import threading
import base64
from types import SimpleNamespace
import time
import unicodedata
import uuid
import logging
from gettext import gettext as _
from gettext import ngettext
from pathlib import Path
from typing import Any, Callable, Dict, List

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk

import tidalapi
from tidalapi.album import Album
from tidalapi.artist import Artist
from tidalapi.exceptions import ObjectNotFound
from tidalapi.mix import Mix, MixV2
from tidalapi.playlist import Folder, Playlist, UserPlaylist
from tidalapi.media import Track, Video

from ..pages import HTAlbumPage, HTArtistPage, HTMixPage, HTPlaylistPage
from . import ai, answers, regions
from .cache import HTCache

logger = logging.getLogger(__name__)

# The DownloadManager, set by the window
downloads = None

favourite_mixes: List[Mix] = []
favourite_tracks: List[Track] = []


class MyTracks:
    """The user's saved tracks, as what songs are played from (shown as Playing
    from in the player). Reported to TIDAL like songs played on their own."""

    id = "my-tracks"

    @property
    def name(self) -> str:
        return _("My Tracks")


MY_TRACKS = MyTracks()
favourite_artists: List[Artist] = []
favourite_albums: List[Album] = []
favourite_playlists: List[Playlist] = []
playlist_and_favorite_playlists: List[Playlist] = []
user_playlists: List[Playlist] = []
blocked_artists: List[Artist] = []
blocked_tracks: List[Track] = []
blocked_videos: List[Video] = []
blocked_loaded = threading.Event()
favourites_loaded = threading.Event()
# Kept, so changes to the sort settings keep being reported
_sort_settings = None
# The user's playlist folders seen so far, by id (their pages look them up here), and
# which ones were in each folder when it was last listed
folders: Dict[str, Any] = {}
_folders_in: Dict[str, set] = {}
# Pick clean over explicit album versions (the prefer-clean-versions setting)
prefer_clean_versions = False


def init() -> None:
    """Initialize the utils module by setting up cache directories and global objects.

    Sets up the cache directory structure, creates necessary directories,
    and initializes the global cache object for TIDAL API responses.
    """
    ai.install()
    _install_artist_cover_fallback()

    global _sort_settings
    _sort_settings = Gio.Settings.new("io.github.nokse22.high-tide")
    _sort_settings.connect("changed", _on_sort_setting_changed)
    _install_my_tracks_link()

    global CACHE_DIR
    CACHE_DIR = os.environ.get("XDG_CACHE_HOME")
    if CACHE_DIR == "" or CACHE_DIR is None or "high-tide" not in CACHE_DIR:
        CACHE_DIR = f"{os.environ.get('HOME')}/.cache/high-tide"

    CACHE_DIR = Path(CACHE_DIR)
    CACHE_DIR.mkdir(exist_ok=True)

    global IMG_DIR
    IMG_DIR = Path(CACHE_DIR, "images")
    IMG_DIR.mkdir(exist_ok=True)

    global MUSIC_DIR
    MUSIC_DIR = Path(CACHE_DIR, "music")
    try:
        MUSIC_DIR.mkdir(exist_ok=True)
    except FileExistsError:
        # A link to a disk that isn't connected (music_dir_missing)
        logger.warning("The music folder is a link that leads nowhere")

    global session
    global navigation_view
    global player_object
    global toast_overlay
    global cache
    global downloads
    global song_folder
    session = None
    cache = HTCache(session)
    downloads = None
    song_folder = None


COLOR_SCHEMES = {
    "default": Adw.ColorScheme.DEFAULT,
    "light": Adw.ColorScheme.FORCE_LIGHT,
    "dark": Adw.ColorScheme.FORCE_DARK,
}


def apply_color_scheme(settings: Gio.Settings, *args) -> None:
    """Follow the system, or always light or dark, from the color-scheme setting"""
    scheme = COLOR_SCHEMES.get(settings.get_string("color-scheme"), Adw.ColorScheme.DEFAULT)
    Adw.StyleManager.get_default().set_color_scheme(scheme)


def style_switcher(signals: list) -> Gtk.Widget:
    """Three round buttons for the main menu, as in GNOME's apps: follow the
    system, light, dark. They show and set the color-scheme setting; signals
    gets the connection to it, for the page to disconnect"""
    settings = Gio.Settings.new("io.github.nokse22.high-tide")
    box = Gtk.Box(halign=Gtk.Align.CENTER, spacing=12, css_classes=["style-switcher"])
    buttons = {}
    group = None
    for value, tooltip in (
        ("default", _("Follow System Style")),
        ("light", _("Light Style")),
        ("dark", _("Dark Style")),
    ):
        button = Gtk.CheckButton(tooltip_text=tooltip, css_classes=[value])
        button.update_property([Gtk.AccessibleProperty.LABEL], [tooltip])
        if group is None:
            group = button
        else:
            button.set_group(group)
        button.connect(
            "toggled",
            lambda b, v=value: b.get_active()
            and settings.get_string("color-scheme") != v
            and settings.set_string("color-scheme", v),
        )
        buttons[value] = button
        box.append(button)

    def show(*args):
        buttons.get(settings.get_string("color-scheme"), buttons["default"]).set_active(True)

    show()
    signals.append((settings, settings.connect("changed::color-scheme", show)))
    return box


# Icons High Tide takes from the desktop's icon theme, with its own copies (under
# names no theme has) for themes that only have full-colour versions of them.
# GTK also tries the plain names ("system-search" for "system-search-symbolic")
# in the theme before its own one-colour copies, so with such a theme (Oxygen
# without Breeze) the buttons got colourful pictures: binoculars, a house...
THEME_ICON_COPIES = {
    "user-home-symbolic": "ht-home-symbolic",
    "system-search-symbolic": "ht-search-symbolic",
    "help-about-symbolic": "ht-info-symbolic",
    "action-unavailable-symbolic": "ht-block-symbolic",
    "applications-system-symbolic": "ht-settings-symbolic",
    "media-playlist-shuffle-symbolic": "playlist-shuffle-symbolic",
}
# The name to use for each, for the current icon theme (see fix_theme_icons)
_theme_icon_choice: Dict[str, str] = {}
_theme_icon_roots: List[Any] = []


def _choose_theme_icons(display) -> None:
    """Keep the theme's icon where it has a one-colour version, so High Tide
    matches the desktop; otherwise use High Tide's own copy"""
    theme = Gtk.IconTheme.get_for_display(display)
    for name, own in THEME_ICON_COPIES.items():
        icon = theme.lookup_icon(name, None, 16, 1, Gtk.TextDirection.NONE, 0)
        file = icon.get_file()
        # Found in an icon theme's folder (not GTK's built-in copy), and that
        # icon itself: a theme without it gives its "image-missing" picture
        in_theme = (
            file is not None
            and file.get_uri_scheme() == "file"
            and file.get_basename().rsplit(".", 1)[0] == name
        )
        _theme_icon_choice[name] = name if in_theme else own
    logger.info(f"Icons from the theme or High Tide's own: {_theme_icon_choice}")


def _on_icon_theme_changed(*args) -> None:
    _theme_icon_choice.clear()
    for root in list(_theme_icon_roots):
        fix_theme_icons(root, remember=False)


def fix_theme_icons(root: Gtk.Widget, remember: bool = True) -> None:
    """Give the widgets in root (and an Adw.ViewStack's pages) the icon to use
    for the icon theme, from THEME_ICON_COPIES. Window-wide roots are kept
    (remember) and fixed again when the icon theme changes."""
    if root is None:
        return
    if not _theme_icon_choice:
        display = root.get_display()
        if display is None:
            return
        _choose_theme_icons(display)
        theme = Gtk.IconTheme.get_for_display(display)
        if not getattr(theme, "_ht_watched", False):
            theme._ht_watched = True
            theme.connect("changed", _on_icon_theme_changed)
    if remember and root not in _theme_icon_roots:
        _theme_icon_roots.append(root)

    def fix(obj) -> None:
        try:
            name = obj.get_property("icon-name")
        except TypeError:
            return
        # The name it was made with, also after it was swapped
        wanted = getattr(obj, "_ht_theme_icon", None)
        if wanted is None:
            if name not in THEME_ICON_COPIES:
                return
            wanted = name
            obj._ht_theme_icon = name
        use = _theme_icon_choice.get(wanted, wanted)
        if name != use:
            obj.set_property("icon-name", use)

    todo = [root]
    while todo:
        widget = todo.pop()
        fix(widget)
        if isinstance(widget, Adw.ViewStack):
            pages = widget.get_pages()
            for i in range(pages.get_n_items()):
                fix(pages.get_item(i))
        child = widget.get_first_child()
        while child is not None:
            todo.append(child)
            child = child.get_next_sibling()


def get_sink_rate(name: str | None) -> int | None:
    """The sample rate this PulseAudio (or PipeWire) output is running at, None if
    it isn't playing or can't be told"""
    if not name:
        return None
    try:
        result = subprocess.run(
            ["pactl", "list", "short", "sinks"],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            env={**os.environ, "LC_ALL": "C"},
            timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    for line in result.stdout.splitlines():
        # Example String: 56 alsa_output.usb-stereo PipeWire s32le 2ch 44100Hz RUNNING
        fields = line.split("\t")
        if len(fields) >= 5 and fields[1] == name and fields[4] == "RUNNING":
            match = re.search(r"(\d+)Hz", fields[3])
            return int(match.group(1)) if match else None
    return None


def get_alsa_devices() -> List[dict]:
    """Get ALSA devices"""
    try:
        alsa_devices = get_alsa_devices_from_aplay()
    except (
        subprocess.CalledProcessError,
        FileNotFoundError,
        subprocess.TimeoutExpired,
    ):
        try:
            alsa_devices = get_alsa_devices_from_proc()
        except OSError:
            # No sound card, so only the default output can be offered
            logger.info("No ALSA devices found")
            alsa_devices = [{"hw_device": "default", "name": _("Default")}]
    return alsa_devices


def get_alsa_devices_from_aplay() -> List[dict]:
    """Get ALSA devices from aplay -l"""
    result = subprocess.run(["aplay", "-l"], capture_output=True, text=True)

    devices = [
        {
            "hw_device": "default",
            "name": _("Default"),
        }
    ]
    for line in result.stdout.split("\n"):
        # Example String: card 3: KA13 [FiiO KA13], device 0: USB Audio [USB Audio]
        match = re.match(
            r"^card\s+\d+:\s+([^[]+)\s+\[([^\]]+)\],\s+device\s+(\d+):\s+([^[]+)\s+\[([^\]]+)\]",
            line,
        )
        if match:
            card_short_name = match.group(1).strip()  # "KA13"
            card_full_name = match.group(2).strip()  # "FiiO KA13"
            device = int(match.group(3))  # 0
            device_short_name = match.group(4).strip()  # "USB Audio"
            device_full_name = match.group(5).strip()  # "USB Audio"

            # Persistent device string
            hw_string = f"hw:CARD={card_short_name},DEV={device}"
            devices.append(
                {
                    "hw_device": hw_string,
                    "name": f"{card_full_name} - {device_full_name} ({hw_string})",
                }
            )

    return devices


def get_alsa_devices_from_proc() -> List[dict]:
    """Get ALSA devices from files in /proc/asound"""
    cards = {}
    card_names = {}
    with open("/proc/asound/cards", "r") as f:
        for line in f:
            # Example String:  3 [KA13           ]: USB-Audio - FiiO KA13
            match = re.match(r"^\s*(\d+)\s+\[([^\]]+)\]\s*:\s*.+?\s-\s(.+)$", line)
            if match:
                index = int(match.group(1))
                shortname = match.group(2).strip()
                fullname = match.group(3).strip()
                cards[index] = fullname
                card_names[index] = shortname

    devices = [
        {
            "hw_device": "default",
            "name": _("Default"),
        }
    ]
    with open("/proc/asound/devices", "r") as f:
        for line in f:
            # Example String:  19: [ 3- 0]: digital audio playback
            match = re.match(
                r"^\s*\d+:\s+\[\s*(\d+)-\s*(\d+)\]:\s*digital audio playback", line
            )
            if match:
                card, device = int(match.group(1)), int(match.group(2))
                card_name = cards.get(card, f"Card {card}")
                short_name = card_names.get(card, f"{card}")

                # Persistent device string
                hw_string = f"hw:CARD={short_name},DEV={device}"

                devices.append(
                    {
                        "hw_device": hw_string,
                        "name": f"{card_name} ({hw_string})",
                    }
                )

    return devices


def get_artist(artist_id: str) -> Artist:
    """Get an artist object by ID from the cache.

    Args:
        artist_id: The TIDAL artist ID

    Returns:
        Artist: The artist object from TIDAL API
    """
    global cache
    return cache.get_artist(artist_id)


def get_album(album_id: str) -> Album:
    """Get an album object by ID from the cache.

    Args:
        album_id: The TIDAL album ID

    Returns:
        Album: The album object from TIDAL API
    """
    global cache
    return cache.get_album(album_id)


def get_track(track_id: str) -> Track:
    """Get a track object by ID from the cache.

    Args:
        track_id: The TIDAL track ID

    Returns:
        Track: The track object from TIDAL API
    """
    global cache
    return cache.get_track(track_id)


def get_playlist(playlist_id: str, fresh: bool = False) -> Playlist:
    """Get a playlist object by ID from the cache.

    Args:
        playlist_id: The TIDAL playlist ID
        fresh: Ask TIDAL for it as it is now

    Returns:
        Playlist: The playlist object from TIDAL API
    """
    global cache
    return cache.get_playlist(playlist_id, fresh)


def get_mix(mix_id: str) -> Mix:
    """Get a mix by ID as it is now, or as it was last when TIDAL can't be asked.

    Args:
        mix_id: The TIDAL mix ID

    Returns:
        Mix: The mix object from TIDAL API
    """
    global cache
    return cache.get_mix(mix_id)


class HiddenAlbums(GObject.Object):
    """Albums hidden from an artist's page (#98), for albums TIDAL lists under
    the wrong artist. Saved on this computer: TIDAL can't hide albums. Each is
    (artist id, album id, album name, artist name); "changed" when one is hidden
    or shown again."""

    __gsignals__ = {"changed": (GObject.SignalFlags.RUN_FIRST, None, ())}

    def __init__(self) -> None:
        super().__init__()
        self._settings = None

    def _store(self) -> Gio.Settings:
        if self._settings is None:
            self._settings = Gio.Settings.new("io.github.nokse22.high-tide")
        return self._settings

    def entries(self) -> list:
        return list(self._store().get_value("hidden-albums").unpack())

    def ids_for(self, artist_id) -> set:
        return {album for artist, album, *_ in self.entries() if artist == str(artist_id)}

    def is_hidden(self, artist_id, album_id) -> bool:
        return str(album_id) in self.ids_for(artist_id)

    def hide(self, artist: Artist, album: Album) -> None:
        if not self.is_hidden(artist.id, album.id):
            entry = (str(artist.id), str(album.id), album.name or "", artist.name or "")
            self._save(self.entries() + [entry])

    def show(self, artist_id, album_id) -> None:
        key = (str(artist_id), str(album_id))
        self._save([e for e in self.entries() if (e[0], e[1]) != key])

    def _save(self, entries: list) -> None:
        self._store().set_value("hidden-albums", GLib.Variant("a(ssss)", entries))
        self.emit("changed")


hidden_albums = HiddenAlbums()


def album_release_ids(album: Album) -> set:
    """The ids of every version of a release that this album card stands for
    (set by AlbumVersionFilter), or its own id"""
    return getattr(album, "release_ids", None) or {str(album.id)}


def album_release_key(album: Album) -> tuple:
    """Albums with the same name and version that came out the same day are one
    release: TIDAL lists editions with a bonus song as separate albums"""
    released = album.release_date or album.num_tracks
    return (album.name.casefold(), album.version or "", released)


def _album_version_rank(album: Album) -> tuple:
    return (
        bool(album.explicit) != prefer_clean_versions,
        "STEREO" in (album.audio_modes or []),
        album.num_tracks or 0,
        "HIRES_LOSSLESS" in (album.media_metadata_tags or []),
    )


class AlbumVersionFilter:
    """Wraps an artist album request (like Artist.get_albums) so each release
    is listed once, picking the version TIDAL shows on its own artist page:
    explicit over clean (or the other way around with the prefer-clean-versions
    setting), then stereo over Dolby Atmos only, then the edition with the most
    songs (bonus tracks), then hi-res. TIDAL streams
    Dolby Atmos versions to High Tide in stereo, so an explicit version that only
    exists in Dolby Atmos still plays like the others.

    TIDAL lists every version (clean, explicit, Dolby Atmos) as a separate album,
    next to each other. Since the caller's offset counts deduplicated albums, the
    API offset is tracked here instead; an offset of 0 starts over.
    """

    page_size = 50

    def __init__(self, function, exclude=()) -> None:
        self.function = function
        # Releases (album_release_key) shown elsewhere, left out of this list
        self.exclude = set(exclude)
        self._reset()

    def _reset(self) -> None:
        self.api_offset = 0
        self.seen = set()
        self.pending = []
        self.done = False

    def __call__(self, limit: int | None = None, offset: int = 0) -> List[Album]:
        if offset == 0:
            self._reset()

        while not self.done and len(self.pending) < (limit or self.page_size):
            albums = self.function(limit=self.page_size, offset=self.api_offset)

            if len(albums) < self.page_size:
                self.done = True
            else:
                # Versions of the last release may continue on the next page
                last_key = album_release_key(albums[-1])
                complete = len(albums)
                while complete > 0 and album_release_key(albums[complete - 1]) == last_key:
                    complete -= 1
                if complete > 0:
                    albums = albums[:complete]
            self.api_offset += len(albums)

            best = {}
            versions = {}
            for album in albums:
                key = album_release_key(album)
                if key in self.seen or key in self.exclude:
                    continue
                versions.setdefault(key, set()).add(str(album.id))
                if key not in best or _album_version_rank(album) > _album_version_rank(best[key]):
                    best[key] = album
            for key, album in best.items():
                # Every version it stands for: hiding any of them hides the
                # release (album_release_ids)
                album.release_ids = versions[key]
            self.seen.update(best)
            self.pending.extend(best.values())

        albums, self.pending = self.pending[:limit], self.pending[limit:] if limit else []
        return albums


def forget_account() -> None:
    """Drop the favourites, playlists and blocked items of who was logged in,
    at logout. A list that can't be loaded keeps what it had (_load_favourites),
    so the next account could have been shown the last one's."""
    global favourite_mixes
    global favourite_tracks
    global favourite_artists
    global favourite_albums
    global favourite_playlists
    global playlist_and_favorite_playlists
    global user_playlists
    global blocked_artists
    global blocked_tracks
    global blocked_videos

    folders.clear()
    _folders_in.clear()
    favourite_mixes = []
    favourite_tracks = []
    favourite_artists = []
    favourite_albums = []
    favourite_playlists = []
    playlist_and_favorite_playlists = []
    user_playlists = []
    blocked_artists = []
    blocked_tracks = []
    blocked_videos = []


def get_favourites() -> None:
    """Load all user favorites from TIDAL API and cache them globally.

    Retrieves and caches the user's favorite mixes, tracks, artists, albums,
    playlists, and user-created playlists for quick access throughout the app.
    """
    global favourite_mixes
    global favourite_tracks
    global favourite_artists
    global favourite_albums
    global favourite_playlists

    user = session.user

    # Each list loads on its own: one that fails keeps what it had (empty at
    # first) without leaving the others empty
    favourite_artists = _load_favourites(
        "artists", sorted_fetch("artists", user.favorites.artists), favourite_artists
    )
    favourite_tracks = _load_favourites(
        "tracks", sorted_fetch("tracks", user.favorites.tracks), favourite_tracks
    )
    favourite_albums = _load_favourites(
        "albums", sorted_fetch("albums", user.favorites.albums), favourite_albums
    )
    favourite_playlists = _load_favourites(
        "playlists", _load_all_playlists, favourite_playlists
    )
    favourite_mixes = _load_favourites(
        "mixes", sorted_fetch("mixes", user.favorites.mixes), favourite_mixes
    )
    get_playlists()

    favourites_loaded.set()
    if downloads is not None:
        downloads.sync_my_tracks(favourite_tracks)

    logger.info(f"Favorite Artists: {len(favourite_artists)}")
    logger.info(f"Favorite Tracks: {len(favourite_tracks)}")
    logger.info(f"Favorite Albums: {len(favourite_albums)}")
    logger.info(f"Favorite Playlists: {len(favourite_playlists)}")
    logger.info(f"Favorite Mixes: {len(favourite_mixes)}")
    logger.info(
        f"Playlist and Favorite Playlists: {len(playlist_and_favorite_playlists)}"
    )
    logger.info(f"User Playlists: {len(user_playlists)}")


_favourites_refresh_lock = threading.Lock()
_favourites_refresh_again = False


def refresh_favourites() -> None:
    """Load the favourites again in the background, then show them on the
    Collection page. Asked again while loading, it loads once more after."""
    global _favourites_refresh_again
    _favourites_refresh_again = True
    threading.Thread(target=_th_refresh_favourites, daemon=True).start()


def _th_refresh_favourites() -> None:
    global _favourites_refresh_again
    while _favourites_refresh_again:
        if not _favourites_refresh_lock.acquire(blocking=False):
            return  # the thread already loading picks it up
        try:
            while _favourites_refresh_again:
                _favourites_refresh_again = False
                get_favourites()
        finally:
            _favourites_refresh_lock.release()
    GLib.idle_add(_on_favourites_refreshed)


def _on_favourites_refreshed() -> None:
    _update_collection_page()
    window = navigation_view.get_root()
    if hasattr(window, "update_in_my_collection_button"):
        window.update_in_my_collection_button()


def get_playlists() -> None:
    """Load the user's playlists, and their playlists plus favorite playlists."""
    global user_playlists
    global _user_playlists_loaded_at

    user = session.user

    user_playlists = _load_favourites("user playlists", user.playlists, user_playlists)
    _user_playlists_loaded_at = time.monotonic()
    _load_playlists_and_favorite_playlists()


# How each Collection list can be sorted: the sort-<kind> setting's value, its label,
# TIDAL's order name and the direction it's shown in unless reversed. The defaults
# keep the orders shown before (TIDAL's default for albums and artists is by name).
SORTS = {
    "playlists": [
        ("created", _("Created date"), "DATE", "DESC"),
        ("updated", _("Updated date"), "DATE_UPDATED", "DESC"),
        ("name", _("Alphabetical"), "NAME", "ASC"),
    ],
    "albums": [
        ("date", _("Date added"), "DATE", "DESC"),
        ("name", _("Alphabetical"), "NAME", "ASC"),
        ("artist", _("Artist"), "ARTIST", "ASC"),
        ("release", _("Release date"), "RELEASE_DATE", "DESC"),
    ],
    "tracks": [
        ("date", _("Date added"), "DATE", "DESC"),
        ("name", _("Title"), "NAME", "ASC"),
        ("artist", _("Artist"), "ARTIST", "ASC"),
        ("album", _("Album"), "ALBUM", "ASC"),
        ("length", _("Length"), "LENGTH", "ASC"),
    ],
    "artists": [
        ("date", _("Date added"), "DATE", "DESC"),
        ("name", _("Alphabetical"), "NAME", "ASC"),
    ],
    "mixes": [
        ("date", _("Date added"), "DATE", "DESC"),
        ("name", _("Alphabetical"), "NAME", "ASC"),
        ("type", _("Mix type"), "MIX_TYPE", "ASC"),
    ],
}


def sort_order(kind: str) -> tuple:
    """TIDAL's order and direction names for a Collection list, as chosen"""
    settings = Gio.Settings.new("io.github.nokse22.high-tide")
    value = settings.get_string(f"sort-{kind}")
    order, direction = next(
        ((o, d) for v, _label, o, d in SORTS[kind] if v == value),
        SORTS[kind][0][2:],
    )
    if settings.get_boolean(f"sort-{kind}-reversed"):
        direction = "ASC" if direction == "DESC" else "DESC"
    return order, direction


def _fetch_all(fetch: Callable, page_size: int) -> list:
    """Everything in one of TIDAL's lists, asked for page_size at a time"""
    items = {}
    offset = 0
    while True:
        page = fetch(limit=page_size, offset=offset)
        offset += len(page)
        # By id: what was liked or unliked meanwhile moves the rest along
        items.update((item.id, item) for item in page if item.id not in items)
        # TIDAL may give fewer than asked for, but not fewer than 50 before the end
        if len(page) < min(page_size, 50):
            return list(items.values())


def sorted_fetch(kind: str, fetch: Callable) -> Callable:
    """fetch (a python-tidal favorites call) asking for the chosen order. Without a
    limit it gets all of them: python-tidal alone gives the first 50."""

    def fetch_sorted(*args, **kwargs):
        if "limit" not in kwargs:
            # The most TIDAL takes: more than 50 mixes is an error
            return _fetch_all(fetch_sorted, 50 if kind == "mixes" else 1000)
        order, direction = sort_order(kind)
        # python-tidal only reads .value from its order enums, and they don't
        # have every order TIDAL takes (e.g. RELEASE_DATE)
        kwargs["order"] = SimpleNamespace(value=order)
        kwargs["order_direction"] = SimpleNamespace(value=direction)
        return fetch(*args, **kwargs)

    return fetch_sorted


def _parse_collection_item(item: dict) -> Any:
    """A playlist or folder from TIDAL's playlist folder listing"""
    data = item.get("data") or {}
    if item.get("itemType") == "FOLDER":
        folder = Folder(session, None).parse(item)
        folder.name = folder.name or data.get("name")
        folders[str(folder.id)] = folder
        return folder
    # This listing sends the creator's missing name as null, which python-tidal
    # shows as "TIDAL"; the old one left it out ("me")
    creator = data.get("creator")
    if isinstance(creator, dict):
        for key in [k for k, v in creator.items() if v is None]:
            del creator[key]
    # It also says whether a playlist is public in other words than the old one
    if "publicPlaylist" not in data and data.get("sharingLevel"):
        data["publicPlaylist"] = data["sharingLevel"] == "PUBLIC"
    return session.parse_playlist(data)


def _playlist_listing(path: str, **params) -> list:
    """All of one of TIDAL's listings of the user's playlists, as TIDAL sends them
    (it pages them with a cursor)"""
    items = []
    cursor = None
    while True:
        if cursor:
            params["cursor"] = cursor
        json_obj = session.request.request(
            "GET",
            path,
            base_url=session.config.api_v2_location,
            params={"limit": 50, **params},
        ).json()
        page = json_obj.get("items") or []
        items.extend(page)
        cursor = json_obj.get("cursor")
        if not cursor or not page:
            return items


def _parse_collection_items(items: list) -> list:
    parsed = []
    for item in items:
        try:
            parsed.append(_parse_collection_item(item))
        except Exception:
            logger.exception("Could not read an item of a playlist folder")
    return parsed


def folder_contents(folder_id: str = "root") -> list:
    """The playlists and folders in one of the user's playlist folders ("root" for
    the top level), in the chosen order (TIDAL sorts them). Like TIDAL, a playlist
    in a folder is only listed in that folder."""
    order, direction = sort_order("playlists")
    contents = _parse_collection_items(
        _playlist_listing(
            "my-collection/playlists/folders",
            folderId=folder_id,
            order=order,
            orderDirection=direction,
        )
    )
    # Folders deleted in another app aren't offered to move playlists into
    found = {str(item.id) for item in contents if isinstance(item, Folder)}
    for gone in _folders_in.get(folder_id, set()) - found:
        folders.pop(gone, None)
    _folders_in[folder_id] = found
    return contents


def _load_all_playlists() -> list:
    """The user's own and saved playlists, also those in folders"""
    return _parse_collection_items(
        _playlist_listing(
            "my-collection/playlists/folders/flattened",
            includeOnly="PLAYLIST",
            order="DATE",
            orderDirection="DESC",
        )
    )


def _load_sorted_playlists() -> list:
    return folder_contents("root")


_playlists_load_lock = threading.Lock()
_playlists_load_count = 0


def _load_playlists_and_favorite_playlists() -> None:
    """Load the user's playlists plus favorite playlists (the Collection's row)"""
    global playlist_and_favorite_playlists, _playlists_load_count

    with _playlists_load_lock:
        _playlists_load_count += 1
        this_load = _playlists_load_count
    playlists = _load_favourites(
        "playlists and favorite playlists",
        _load_sorted_playlists,
        playlist_and_favorite_playlists,
    )
    # Loads can overlap (the order changed twice in a row): the last one started
    # has the current order, so an older one finishing later is dropped
    with _playlists_load_lock:
        if this_load == _playlists_load_count:
            playlist_and_favorite_playlists = playlists


def sort_menu(kind: str) -> tuple:
    """A "Sort by" menu for a Collection list and the actions it uses (prefix
    "sort"): its orders, then Reverse order. Insert the actions on the widget
    showing the menu."""
    settings = Gio.Settings.new("io.github.nokse22.high-tide")
    actions = Gio.SimpleActionGroup()
    actions.add_action(settings.create_action(f"sort-{kind}"))
    actions.add_action(settings.create_action(f"sort-{kind}-reversed"))
    actions.settings = settings  # kept alive with the actions
    menu = Gio.Menu()
    orders = Gio.Menu()
    for value, label, _order, _direction in SORTS[kind]:
        orders.append(label, f"sort.sort-{kind}::{value}")
    menu.append_section(None, orders)
    reverse = Gio.Menu()
    reverse.append(_("Reverse order"), f"sort.sort-{kind}-reversed")
    menu.append_section(None, reverse)
    return menu, actions


_resort_counts: dict = {}


def new_folder() -> None:
    """Ask for a name and create a playlist folder at the top level"""
    ask_folder_name(
        _("New Folder"),
        _("Create"),
        "",
        lambda name: threading.Thread(
            target=th_create_folder, args=(name,), daemon=True
        ).start(),
    )


def th_create_folder(name: str) -> None:
    """Thread function to create a playlist folder at the top level"""
    try:
        session.user.create_folder(title=name)
    except Exception:
        logger.exception(f"Failed to create the folder {name}")
        GLib.idle_add(send_toast, _("Failed to create the folder"), 2)
        return
    GLib.idle_add(send_toast, _("Created {}").format(name), 2)
    GLib.idle_add(_on_folders_changed)


# Called on the main thread after playlists, folders or what's in them changed (open
# lists of them load again)
folder_listeners: List[Callable[[], None]] = []


def reload_when_playlists_change(page: Any, get_title: Callable | None = None) -> None:
    """Load a page listing playlists (a folder's, the Collection's Playlists) again
    after one was made, renamed, moved or deleted, as long as it's open"""

    def on_changed():
        if page not in _navigation_pages():
            folder_listeners.remove(on_changed)
            return
        if get_title is not None:
            page.set_title(get_title())
        page.load_again()

    folder_listeners.append(on_changed)


def _on_folders_changed() -> None:
    resort("playlists")
    _tell_folder_listeners()


def _tell_folder_listeners() -> None:
    for listener in list(folder_listeners):
        listener()


def _trn(item: Any) -> str:
    if isinstance(item, Folder):
        return item.trn or f"trn:folder:{item.id}"
    return f"trn:playlist:{item.id}"


# TIDAL moves at most this many playlists at once
MOVE_AT_ONCE = 20


def _move_to_folder(trns: List[str], folder_id: str) -> None:
    for start in range(0, len(trns), MOVE_AT_ONCE):
        session.request.request(
            "PUT",
            "my-collection/playlists/folders/move",
            base_url=session.config.api_v2_location,
            params={
                "folderId": folder_id,
                "trns": ",".join(trns[start : start + MOVE_AT_ONCE]),
            },
        )


def th_move_to_folder(item: Any, folder_id: str) -> None:
    """Thread function to move a playlist or folder into a folder ("root" for none)

    Args:
        item: The playlist or folder to move
        folder_id: The folder to move it into, or "root"
    """
    try:
        _move_to_folder([_trn(item)], folder_id)
    except Exception:
        logger.exception(f"Failed to move {item.id} to folder {folder_id}")
        GLib.idle_add(send_toast, _("Failed to move {}").format(item.name), 2)
        return
    folder = folders.get(folder_id)
    if folder is None:
        message = _("Moved {} out of its folder").format(item.name)
    else:
        message = _("Moved {} to {}").format(item.name, folder.name)
    GLib.idle_add(send_toast, message, 2)
    GLib.idle_add(_on_folders_changed)


def th_rename_folder(folder: Any, name: str, callback: Any = None) -> None:
    """Thread function to rename one of the user's playlist folders"""
    try:
        if not folder.rename(name):
            raise RuntimeError("rename failed")
    except Exception:
        logger.exception(f"Failed to rename folder {folder.id}")
        GLib.idle_add(send_toast, _("Failed to rename the folder"), 2)
        return
    folder.name = name
    GLib.idle_add(send_toast, _("Renamed to {}").format(name), 2)
    if callback:
        GLib.idle_add(callback)
    GLib.idle_add(_on_folders_changed)


def th_delete_folder(folder: Any, callback: Any = None) -> None:
    """Thread function to delete one of the user's playlist folders. What's in it
    is moved to the top level first, so no playlist goes with it."""
    try:
        # As TIDAL lists it, also what High Tide can't read: what's left in a deleted
        # folder is gone from the collection
        answers.ask_again()
        contents = _playlist_listing(
            "my-collection/playlists/folders",
            folderId=folder.id,
            order="DATE",
            orderDirection="DESC",
        )
        _move_to_folder([item["trn"] for item in contents], "root")
        if not folder.remove():
            raise RuntimeError("remove failed")
    except Exception:
        logger.exception(f"Failed to delete folder {folder.id}")
        GLib.idle_add(send_toast, _("Failed to delete the folder"), 2)
        GLib.idle_add(_on_folders_changed)
        return
    folders.pop(str(folder.id), None)
    GLib.idle_add(send_toast, _("Deleted {}").format(folder.name), 2)
    if callback:
        GLib.idle_add(callback)
    GLib.idle_add(_on_folders_changed)


def _when_answered(dialog: Adw.AlertDialog, on_response: Callable) -> None:
    """Call on_response(response) with the dialog's answer, only once: its buttons can
    still be clicked while it closes"""

    def answered(_dialog, response):
        dialog.disconnect(handler)
        on_response(response)

    handler = dialog.connect("response", answered)


def ask_folder_name(heading: str, response_label: str, name: str, on_name: Callable) -> None:
    """Ask for a folder name; on_name(name) is called with it"""
    entry = Gtk.Entry(
        placeholder_text=_("Name"),
        activates_default=True,
        text=name,
        max_length=250,  # the longest TIDAL takes
    )
    dialog = Adw.AlertDialog(heading=heading, extra_child=entry)
    dialog.add_response("cancel", _("Cancel"))
    dialog.add_response("ok", response_label)
    dialog.set_response_appearance("ok", Adw.ResponseAppearance.SUGGESTED)
    dialog.set_default_response("ok")
    dialog.set_close_response("cancel")

    def update(*_args):
        text = entry.get_text().strip()
        dialog.set_response_enabled("ok", bool(text) and text != name)

    entry.connect("changed", update)
    update()

    def on_response(response):
        text = entry.get_text().strip()
        if response == "ok" and text:
            on_name(text)

    _when_answered(dialog, on_response)
    dialog.present(navigation_view.get_root())


def folder_menu(folder: Any, on_deleted: Callable | None = None) -> tuple:
    """The menu of a playlist folder (rename, delete, a new playlist in it) and
    its actions (prefix "folder"); insert them on the widget showing the menu"""
    actions = Gio.SimpleActionGroup()

    def rename(*_args):
        ask_folder_name(
            _("Rename Folder"),
            _("Rename"),
            folder.name or "",
            lambda name: threading.Thread(
                target=th_rename_folder, args=(folder, name), daemon=True
            ).start(),
        )

    def delete(*_args):
        dialog = Adw.AlertDialog(
            heading=_("Delete {}?").format(folder.name),
            body=_("The playlists in it move to the top level."),
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("delete", _("Delete"))
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_close_response("cancel")

        def on_response(response):
            if response == "delete":
                threading.Thread(
                    target=th_delete_folder, args=(folder, on_deleted), daemon=True
                ).start()

        _when_answered(dialog, on_response)
        dialog.present(navigation_view.get_root())

    for name, callback in (
        ("rename", rename),
        ("delete", delete),
        ("new-playlist", lambda *_: new_playlist(folder_id=folder.id)),
    ):
        action = Gio.SimpleAction.new(name, None)
        action.connect("activate", callback)
        actions.add_action(action)

    menu = Gio.Menu()
    menu.append(_("Rename folder…"), "folder.rename")
    menu.append(_("Delete folder…"), "folder.delete")
    menu.append(_("New playlist…"), "folder.new-playlist")
    return menu, actions


def resort(kind: str) -> None:
    """Load a Collection list again in its chosen order, and show it"""

    def load():
        global favourite_albums, favourite_tracks, favourite_artists, favourite_mixes
        if kind == "playlists":
            _load_playlists_and_favorite_playlists()
        else:
            # Only the last one started may set the list (the order changed twice)
            with _playlists_load_lock:
                _resort_counts[kind] = _resort_counts.get(kind, 0) + 1
                this_load = _resort_counts[kind]
            user = session.user
            current = globals()[f"favourite_{kind}"]
            items = _load_favourites(
                kind, sorted_fetch(kind, getattr(user.favorites, kind)), current
            )
            with _playlists_load_lock:
                if this_load == _resort_counts[kind]:
                    globals()[f"favourite_{kind}"] = items
        GLib.idle_add(_update_collection_page)

    threading.Thread(target=load, daemon=True).start()


def _on_sort_setting_changed(settings, key: str) -> None:
    if key.startswith("sort-"):
        resort(key.removeprefix("sort-").removesuffix("-reversed"))


# Reloading the user's playlists when a song menu opens, so ones made in other
# apps show up: every time, unless they were loaded less than this many seconds
# ago (opening several menus in a row asks once)
USER_PLAYLISTS_RELOAD_INTERVAL = 3
_user_playlists_loaded_at = 0.0
_user_playlists_reloading = False
_user_playlists_reloaded_callbacks: List[Callable[[], None]] = []


def reload_user_playlists(on_reloaded: Callable[[], None]) -> None:
    """Load the user's playlists again in the background, unless that was done in
    the last USER_PLAYLISTS_RELOAD_INTERVAL seconds. on_reloaded is called on the
    main thread once they are loaded (not at all when they're recent enough)."""
    global _user_playlists_reloading
    if _user_playlists_reloading:
        _user_playlists_reloaded_callbacks.append(on_reloaded)
        return
    since = time.monotonic() - _user_playlists_loaded_at
    if since < USER_PLAYLISTS_RELOAD_INTERVAL:
        logger.info(f"User playlists loaded {since:.1f} s ago, not loading them again")
        return
    _user_playlists_reloading = True
    _user_playlists_reloaded_callbacks.append(on_reloaded)

    def reload():
        global user_playlists, _user_playlists_loaded_at
        playlists = _load_favourites(
            "user playlists", session.user.playlists, user_playlists
        )
        _user_playlists_loaded_at = time.monotonic()
        GLib.idle_add(done, playlists)

    logger.info("Loading the user playlists again")

    def done(playlists):
        global user_playlists, _user_playlists_reloading
        logger.info(f"User playlists: {len(playlists)} (was {len(user_playlists)})")
        changed = [p.id for p in playlists] != [p.id for p in user_playlists]
        user_playlists = playlists
        _user_playlists_reloading = False
        if changed:
            # Made or deleted in another app: the Collection page shows them too
            threading.Thread(target=_on_user_playlists_reloaded, daemon=True).start()
        callbacks = list(_user_playlists_reloaded_callbacks)
        _user_playlists_reloaded_callbacks.clear()
        for callback in callbacks:
            callback()
        return False

    threading.Thread(target=reload, daemon=True).start()


def _load_favourites(name: str, load: Callable[[], list], current: list) -> list:
    try:
        return load()
    except Exception:
        logger.exception(f"Error while getting the favorite {name}")
        return current


def is_favourited(item: Any) -> bool:
    """Check if a TIDAL item is in the user's favorites.

    Args:
        item: A TIDAL object (Track, Mix, Album, Artist, or Playlist)

    Returns:
        bool: True if the item is favorited, False otherwise
    """
    global favourite_mixes
    global favourite_tracks
    global favourite_artists
    global favourite_albums
    global favourite_playlists

    if isinstance(item, Track):
        for fav in favourite_tracks:
            if fav.id == item.id:
                return True
    elif isinstance(item, Mix):
        for fav in favourite_mixes:
            if fav.id == item.id:
                return True
    elif isinstance(item, Album):
        for fav in favourite_albums:
            if fav.id == item.id:
                return True
    elif isinstance(item, Artist):
        for fav in favourite_artists:
            if fav.id == item.id:
                return True
    elif isinstance(item, Playlist):
        if is_own_playlist(item):
            return True  # always in the collection, as long as it exists
        for fav in favourite_playlists:
            if fav.id == item.id:
                return True

    return False


def get_blocked() -> None:
    """Load the artists, tracks and videos the user blocked from TIDAL API.

    TIDAL leaves blocked items out of mixes and radio, but they still show up
    everywhere else, so High Tide keeps the lists to show and undo blocks.
    """
    global blocked_artists
    global blocked_tracks
    global blocked_videos

    try:
        blocked_artists = _get_blocked_items("artists", session.parse_artist)
        blocked_tracks = _get_blocked_items("tracks", session.parse_track)
        blocked_videos = _get_blocked_items("videos", session.parse_video)
    except Exception:
        logger.exception("Error while getting blocked items")

    blocked_loaded.set()

    logger.info(f"Blocked Artists: {len(blocked_artists)}")
    logger.info(f"Blocked Tracks: {len(blocked_tracks)}")
    logger.info(f"Blocked Videos: {len(blocked_videos)}")


def _get_blocked_items(item_type: str, parse: Any) -> List[Any]:
    items = []
    offset = 0
    limit = 50

    while True:
        page = session.request.request(
            "GET",
            f"users/{session.user.id}/blocks/{item_type}",
            params={"limit": limit, "offset": offset},
        ).json()
        items += [parse(entry["item"]) for entry in page["items"]]
        offset += limit
        if offset >= page["totalNumberOfItems"]:
            return items


def _get_block_type(item: Any) -> str | None:
    if isinstance(item, Track):
        return "track"
    if isinstance(item, Video):
        return "video"
    if isinstance(item, Artist):
        return "artist"
    return None


def _get_blocked_list(item: Any) -> List[Any]:
    if isinstance(item, Track):
        return blocked_tracks
    if isinstance(item, Video):
        return blocked_videos
    return blocked_artists


def is_blocked(item: Any) -> bool:
    """Check if an artist, track or video was blocked by the user.

    Args:
        item: A TIDAL Artist, Track or Video

    Returns:
        bool: True if the item itself is blocked
    """
    if _get_block_type(item) is None:
        return False

    return any(blocked.id == item.id for blocked in _get_blocked_list(item))


def is_blocked_by_artist(item: Any) -> bool:
    """Check if a track or video is blocked, directly or through one of its artists.

    Args:
        item: A TIDAL Track or Video

    Returns:
        bool: True if the item or any of its artists is blocked
    """
    if is_blocked(item):
        return True

    artists = getattr(item, "artists", None) or []
    return any(is_blocked(artist) for artist in artists)


_queued_toast = None


def show_queued_toast() -> None:
    """"Added to queue", one toast shown again on each click instead of a pile"""
    global _queued_toast
    if _queued_toast is None:
        _queued_toast = Adw.Toast(title=_("Added to queue"), timeout=2)
        _queued_toast.connect("dismissed", lambda *_: _forget_queued_toast())
    toast_overlay.add_toast(_queued_toast)


def _forget_queued_toast() -> None:
    global _queued_toast
    _queued_toast = None


def queue_menu(item) -> tuple:
    """A menu section with Play next and Add to queue for a whole album,
    playlist or mix (#259), and its actions (prefix "queue")"""
    menu = Gio.Menu()
    menu.append(_("Play next"), "queue.play-next")
    menu.append(_("Add to queue"), "queue.add-to-queue")
    actions = Gio.SimpleActionGroup()
    for name, where in (("play-next", "next"), ("add-to-queue", "queue")):
        action = Gio.SimpleAction.new(name, None)
        action.connect("activate", lambda *_args, w=where: queue_whole(item, w))
        actions.add_action(action)
    if downloads is not None and isinstance(item, (Album, Playlist)):
        section = Gio.Menu()
        section.append(_("Download"), "queue.download")
        menu.append_section(None, section)
        action = Gio.SimpleAction.new_stateful(
            "download", None, GLib.Variant.new_boolean(downloads.state(item) != "none")
        )
        action.connect("change-state", _on_download_changed, item)
        actions.add_action(action)
    return menu, actions


def refresh_queue_menu(actions, item) -> None:
    """Show the current download state in a menu from queue_menu, before it opens
    (a download can start or end elsewhere meanwhile)"""
    action = actions.lookup_action("download")
    if action is not None:
        action.set_state(GLib.Variant.new_boolean(downloads.state(item) != "none"))


def _on_download_changed(action, value, item) -> None:
    if value.get_boolean() and music_dir_missing():
        say_music_dir_missing()
        return
    action.set_state(value)
    if value.get_boolean():
        downloads.add(item)
        send_toast(_("Downloading {}").format(item.name), 2)
    else:
        downloads.remove(item)
        send_toast(_("Removed the download of {}").format(item.name), 2)


def queue_whole(item, where: str) -> None:
    """Add every song of an album, playlist or mix to the queue, the songs Play
    would play: where is "next" (at the start of the queue) or "queue" (at its
    end)"""

    def fetch():
        tracks = []
        try:
            if item is MY_TRACKS:
                tracks = list(favourite_tracks)
            else:
                thing = get_mix(item.id) if type(item).__name__ == "MixV2" else item
                tracks = player_object.get_track_list(thing) or []
        except Exception:
            logger.exception(f"Couldn't get the songs of {item} to queue them")
        tracks = [
            t for t in tracks if not ai.is_hidden(t) and not is_hidden_by_block(t)
        ]
        GLib.idle_add(done, tracks)

    def done(tracks):
        if not tracks:
            send_toast(_("Couldn't add the songs to the queue"), 3)
            return False
        count = len(tracks)
        player_object.add_tracks_to_queue(tracks, where == "next", item)
        if where == "next":
            text = ngettext("{} song plays next", "{} songs play next", count)
        else:
            text = ngettext("{} song added to the queue", "{} songs added to the queue", count)
        send_toast(text.format(count), 2)
        return False

    threading.Thread(target=fetch, daemon=True).start()


def is_hidden_by_block(item: Any) -> bool:
    """Check if an item should be left out of suggestions because of a block.

    Args:
        item: A TIDAL object

    Returns:
        bool: True for blocked artists, and tracks, videos and albums that are
            blocked or by a blocked artist
    """
    if isinstance(item, Artist):
        return is_blocked(item)
    if isinstance(item, (Track, Video)):
        return is_blocked_by_artist(item)
    if isinstance(item, Album):
        artists = item.artists or [item.artist]
        return any(artist and is_blocked(artist) for artist in artists)
    return False


def is_hidden_track(track: Any) -> bool:
    """Check if the player should leave a track out of playback.

    Args:
        track: A TIDAL Track

    Returns:
        bool: True if the track is blocked, or AI-generated and set to be hidden
    """
    return is_blocked_by_artist(track) or ai.is_hidden(track)


def filter_ai_items(items: List[Any]) -> List[Any]:
    """Leave out AI-generated items when the preference hides them.

    Args:
        items: TIDAL tracks or albums

    Returns:
        list: The items that should be shown
    """
    return ai.filter_items(items)


def th_block(item: Any, callback: Any = None) -> None:
    """Thread function to block an artist, track or video on TIDAL.

    Args:
        item: A TIDAL Artist, Track or Video
        callback: Called on the main thread with True after the item is blocked
    """
    item_type = _get_block_type(item)

    try:
        session.request.request(
            "POST",
            f"users/{session.user.id}/blocks/{item_type}s",
            data={f"{item_type}Id": item.id},
        )
    except Exception:
        logger.exception(f"Failed to block {item_type} {item.id}")
        GLib.idle_add(send_toast, _("Failed to block"), 2)
        return

    GLib.idle_add(_on_blocked_changed, item, True, callback)


def th_unblock(item: Any, callback: Any = None) -> None:
    """Thread function to unblock an artist, track or video on TIDAL.

    Args:
        item: A TIDAL Artist, Track or Video
        callback: Called on the main thread with False after the item is unblocked
    """
    item_type = _get_block_type(item)

    try:
        session.request.request(
            "DELETE", f"users/{session.user.id}/blocks/{item_type}s/{item.id}"
        )
    except Exception:
        logger.exception(f"Failed to unblock {item_type} {item.id}")
        GLib.idle_add(send_toast, _("Failed to unblock"), 2)
        return

    GLib.idle_add(_on_blocked_changed, item, False, callback)


def _on_blocked_changed(item: Any, blocked: bool, callback: Any) -> None:
    blocked_list = _get_blocked_list(item)
    blocked_list[:] = [other for other in blocked_list if other.id != item.id]

    if blocked:
        blocked_list.append(item)
        send_toast(_("Blocked {}").format(item.name), 2)
        player_object.skip_hidden()
    else:
        send_toast(_("Unblocked {}").format(item.name), 2)

    if callback:
        callback(blocked)


def fill_block_menu(menu: Gio.Menu, track: Track, action_prefix: str) -> None:
    """Fill a menu with block/unblock items for a track and its artists.

    The items use the actions {action_prefix}.toggle-block-track (no target) and
    {action_prefix}.toggle-block-artist (int16 index into the track's artists).

    Args:
        menu: The menu to fill, its items are replaced
        track: The track the items are for
        action_prefix: The action group prefix, e.g. "win"
    """
    menu.remove_all()

    menu.append(
        _("Unblock track") if is_blocked(track) else _("Block track"),
        f"{action_prefix}.toggle-block-track",
    )

    artists = get_track_artists(track)
    if not artists:
        return
    if len(artists) == 1:
        item = Gio.MenuItem.new(
            _("Unblock artist") if is_blocked(artists[0]) else _("Block artist"),
            None,
        )
        item.set_action_and_target_value(
            f"{action_prefix}.toggle-block-artist", GLib.Variant.new_int16(0)
        )
        menu.append_item(item)
        return

    artists_submenu = Gio.Menu()
    for index, artist in enumerate(artists):
        label = _("Unblock {}") if is_blocked(artist) else _("Block {}")
        item = Gio.MenuItem.new(label.format(menu_label(artist.name)), None)
        item.set_action_and_target_value(
            f"{action_prefix}.toggle-block-artist", GLib.Variant.new_int16(index)
        )
        artists_submenu.append_item(item)
    menu.append_submenu(_("Block artist"), artists_submenu)


def get_track_artists(track: Track) -> List[Artist]:
    """Get the artists of a track, falling back to its main artist. Empty when
    TIDAL lists it without one."""
    if track.artists:
        return track.artists
    return [track.artist] if track.artist else []


def toggle_blocked(item: Any, callback: Any = None) -> None:
    """Block or unblock an item depending on its current state.

    Args:
        item: A TIDAL Artist, Track or Video
        callback: Called on the main thread with the new blocked state
    """
    target = th_unblock if is_blocked(item) else th_block
    threading.Thread(target=target, args=(item, callback)).start()


# Logged in with a QR code (TIDAL's device login) rather than in the browser. Its
# songs come from TIDAL's newer address: the older one gives that login only AAC
# for CD-quality songs (since April 2026), the newer one FLAC without DRM. The
# browser login keeps the older address: the newer one gives it DRM-locked audio.
device_login = False

# What a quality setting may ask the newer address for, best last
_MANIFEST_FORMATS = {
    "LOW": "HEAACV1",
    "HIGH": "HEAACV1,AACLC",
    "LOSSLESS": "HEAACV1,AACLC,FLAC",
    "HI_RES_LOSSLESS": "HEAACV1,AACLC,FLAC,FLAC_HIRES",
}
_QUALITY_OF_FORMAT = {
    "FLAC_HIRES": "HI_RES_LOSSLESS",
    "FLAC": "LOSSLESS",
    "AACLC": "HIGH",
    "HEAACV1": "LOW",
}
_QUALITY_RANK = {"LOW": 0, "HIGH": 1, "LOSSLESS": 2, "HI_RES_LOSSLESS": 3}


def _quality_name(quality: Any) -> str:
    return str(getattr(quality, "value", quality) or "LOSSLESS")


def get_stream(track: Track) -> Any:
    """The stream of a track to play: from TIDAL's newer address for a QR login,
    as python-tidal's Stream (DASH), so the player treats both the same."""
    if not device_login:
        return track.get_stream()
    from tidalapi.media import Stream

    quality = _quality_name(session.audio_quality)
    json_obj = session.request.request(
        "GET",
        f"trackManifests/{track.id}",
        base_url="https://openapi.tidal.com/v2/",
        params={
            "manifestType": "MPEG_DASH",
            "formats": _MANIFEST_FORMATS.get(quality, _MANIFEST_FORMATS["LOSSLESS"]),
            "uriScheme": "HTTPS",
            "usage": "PLAYBACK",
            "adaptive": "false",
        },
    ).json()
    attributes = json_obj["data"]["attributes"]
    if attributes.get("drmData"):
        raise RuntimeError(f"TIDAL sent {track.id} with DRM, it can't be played")
    uri = attributes["uri"]
    if uri.startswith("data:"):
        mpd = base64.b64decode(uri.split(",", 1)[1]).decode()
    else:
        response = session.request_session.get(uri, timeout=20)
        response.raise_for_status()
        mpd = response.text
    formats = attributes.get("formats") or []
    best = max(
        (_QUALITY_OF_FORMAT.get(f, "LOW") for f in formats),
        key=lambda q: _QUALITY_RANK[q],
        default="LOW",
    )
    rates = re.findall(r'audioSamplingRate="(\d+)"', mpd)
    track_norm = attributes.get("trackAudioNormalizationData") or {}
    album_norm = attributes.get("albumAudioNormalizationData") or {}
    return Stream().parse(
        {
            "trackId": track.id,
            "audioMode": "STEREO",
            "audioQuality": best,
            "manifestMimeType": "application/dash+xml",
            "manifestHash": attributes.get("hash"),
            "manifest": base64.b64encode(mpd.encode()).decode(),
            "albumReplayGain": album_norm.get("replayGain", 1.0),
            "albumPeakAmplitude": album_norm.get("peakAmplitude", 1.0),
            "trackReplayGain": track_norm.get("replayGain", 1.0),
            "trackPeakAmplitude": track_norm.get("peakAmplitude", 1.0),
            "bitDepth": 24 if best == "HI_RES_LOSSLESS" else 16,
            "sampleRate": int(rates[0]) if rates else 44100,
        }
    )


_lower_quality_noticed = False


def check_stream_quality(track: Track, stream: Any) -> None:
    """Say so, once a session, when TIDAL sends a song in lower quality than both
    the quality setting and the best the song comes in"""
    global _lower_quality_noticed
    chosen = _quality_name(session.audio_quality)
    tags = set(getattr(track, "media_metadata_tags", None) or [])
    if "HIRES_LOSSLESS" in tags:
        best = "HI_RES_LOSSLESS"
    elif "LOSSLESS" in tags or getattr(track, "audio_quality", None) in (
        "LOSSLESS",
        "HI_RES_LOSSLESS",
    ):
        best = "LOSSLESS"
    else:
        return  # nothing to compare with
    expected = min(chosen, best, key=lambda q: _QUALITY_RANK.get(q, 2))
    sent = _quality_name(getattr(stream, "audio_quality", None))
    if _QUALITY_RANK.get(sent, 2) >= _QUALITY_RANK.get(expected, 2):
        return
    logger.warning(
        f"TIDAL sent {track.id} as {sent}, chosen {chosen}, the song has {best}"
    )
    if _lower_quality_noticed:
        return
    _lower_quality_noticed = True
    if device_login:
        message = _(
            "TIDAL sent this song in lower quality than chosen. To get full "
            "quality again, log out and log back in with the browser login "
            "instead of the QR code."
        )
    else:
        message = _("TIDAL sent this song in lower quality than chosen")
    GLib.idle_add(send_toast, message, 8)


def send_toast(toast_title: str, timeout: int) -> None:
    """Display a toast notification to the user.

    Args:
        toast_title (str): The message to display in the toast
        timeout (int): Duration in seconds before the toast disappears
    """
    # Not markup: a name with & or < in it would leave the message empty
    toast_overlay.add_toast(
        Adw.Toast(title=toast_title, timeout=timeout, use_markup=False)
    )


def menu_label(name: str | None) -> str:
    """A name (a playlist's, an artist's) as a menu item's label: an underscore in
    one marks the letter to press, so a name's own have to be doubled"""
    return (name or "").replace("_", "__")


def th_add_to_my_collection(btn: Any, item: Any) -> None:
    """Thread function to add a TIDAL item to the user's favorites.

    Args:
        btn: The favorite button widget (for UI updates), or None
        item: The TIDAL item to add to favorites
    """
    favorites = session.user.favorites
    result = False
    try:
        if isinstance(item, Track):
            result = favorites.add_track(str(item.id))
        elif isinstance(item, Mix):
            return  # still not supported
        elif isinstance(item, Album):
            result = favorites.add_album(str(item.id))
        elif isinstance(item, Artist):
            result = favorites.add_artist(str(item.id))
        elif isinstance(item, Playlist):
            result = favorites.add_playlist(str(item.id))
    except Exception:
        logger.exception(f"Failed to add {item.id} to the collection")

    if result:
        if btn is not None:
            GLib.idle_add(set_in_my_collection_button, btn, True)
        GLib.idle_add(send_toast, _("Successfully added to my collection"), 2)
        refresh_favourites()
    else:
        GLib.idle_add(send_toast, _("Failed to add item to my collection"), 2)


def th_remove_from_my_collection(btn: Any, item: Any) -> None:
    """Thread function to remove a TIDAL item from the user's favorites.

    Args:
        btn: The favorite button widget (for UI updates), or None
        item: The TIDAL item to remove from favorites
    """
    favorites = session.user.favorites
    result = False
    try:
        if isinstance(item, Track):
            result = favorites.remove_track(str(item.id))
        elif isinstance(item, Mix):
            return  # still not supported
        elif isinstance(item, Album):
            result = favorites.remove_album(str(item.id))
        elif isinstance(item, Artist):
            result = favorites.remove_artist(str(item.id))
        elif isinstance(item, Playlist):
            result = favorites.remove_playlist(str(item.id))
    except Exception:
        logger.exception(f"Failed to remove {item.id} from the collection")

    if result:
        if btn is not None:
            GLib.idle_add(set_in_my_collection_button, btn, False)
        GLib.idle_add(send_toast, _("Successfully removed from my collection"), 2)
        refresh_favourites()
    else:
        GLib.idle_add(send_toast, _("Failed to remove item from my collection"), 2)


def set_in_my_collection_button(btn: Any, in_collection: bool) -> None:
    """Show on a heart button whether its item is in the user's collection.

    Args:
        btn: The heart button
        in_collection: True if the item is in the collection
    """
    if in_collection:
        btn.set_icon_name("heart-filled-symbolic")
        btn.set_tooltip_text(_("Remove from My Collection"))
    else:
        btn.set_icon_name("heart-outline-thick-symbolic")
        btn.set_tooltip_text(_("Add to My Collection"))


def on_in_to_my_collection_button_clicked(btn: Any, item: Any) -> None:
    """Handle favorite/unfavorite button clicks by starting appropriate thread.

    Args:
        btn: The favorite button that was clicked
        item: The TIDAL item to add or remove from favorites
    """
    if is_own_playlist(item):
        # One of the user's own playlists out of the collection is gone for good:
        # TIDAL deletes it
        ask_delete_playlist(item)
        return
    if btn.get_icon_name() == "heart-outline-thick-symbolic":
        threading.Thread(target=th_add_to_my_collection, args=(btn, item)).start()
    else:
        threading.Thread(target=th_remove_from_my_collection, args=(btn, item)).start()


def is_own_playlist(playlist: Any) -> bool:
    """Check if a playlist was made by the logged in user, so it can be edited.

    Args:
        playlist: A TIDAL Playlist

    Returns:
        bool: True if the user created the playlist
    """
    if isinstance(playlist, UserPlaylist):
        return True
    if not isinstance(playlist, Playlist) or playlist.creator is None:
        return False
    return str(playlist.creator.id) == str(session.user.id)


# Playlists are changed one at a time: TIDAL turns down a change made from how the
# playlist was before another one (two songs removed right after each other)
_playlist_change_lock = threading.Lock()


class _ChangedPlaylist(UserPlaylist):
    """A playlist being changed. python-tidal loads it again after a change: when
    only that fails, the change was still made, so it isn't an error."""

    def _reparse(self) -> None:
        try:
            super()._reparse()
        except Exception:
            logger.exception(f"Couldn't load playlist {self.id} after changing it")
            cache.playlists.pop(str(self.id), None)


def _get_fresh_user_playlist(playlist: Playlist) -> UserPlaylist:
    # Loads the playlist again, so edits use its current etag and track count
    # (add() inserts at num_tracks, so an old count puts tracks in the middle)
    answers.ask_again()
    fresh = _ChangedPlaylist(session, playlist.id)
    cache.playlists[str(playlist.id)] = fresh
    return fresh


def _add_at_the_end(playlist: Playlist, track: Track) -> bool:
    """Add a track to one of the user's playlists; False if it's already in it"""
    fresh = _get_fresh_user_playlist(playlist)
    # add() counts only the songs: the playlist's videos would stay after the new one
    fresh.num_tracks += max(0, fresh.num_videos)
    return bool(fresh.add([str(track.id)]))


def _remove_from_playlist(
    playlist: Playlist, track: Track, index: int | None, copy: int
) -> bool:
    """Remove a track from one of the user's playlists, see th_remove_from_playlist"""
    fresh = _get_fresh_user_playlist(playlist)
    at_index = fresh.tracks(limit=1, offset=index) if index is not None else []
    if not at_index or at_index[0].id != track.id:
        places = [i for i, t in enumerate(fresh.tracks()) if t.id == track.id]
        if not places:
            return False
        index = places[max(-len(places), min(copy, len(places) - 1))]
    return fresh.remove_by_index(index)


def _on_user_playlists_reloaded() -> None:
    _load_playlists_and_favorite_playlists()
    GLib.idle_add(_update_collection_page)


def _on_playlists_changed() -> None:
    answers.ask_again()
    get_playlists()
    GLib.idle_add(_update_collection_page)
    GLib.idle_add(_tell_folder_listeners)


def _playlist_pages(playlist_id: Any) -> list:
    """The open pages of a playlist, also further back"""
    return _pages_with_key(f"playlist-{playlist_id}")


def _show_added_track(playlist_id: Any, track: Track) -> None:
    for page in _playlist_pages(playlist_id):
        page.on_track_added(track)


def _show_changed_playlist(playlist: Playlist) -> None:
    for page in _playlist_pages(playlist.id):
        page._on_playlist_changed(playlist)


def _update_collection_page() -> None:
    page = navigation_view.find_page("collection")
    if page:
        page.update_items()


def th_add_to_playlist(playlist: Playlist, track: Track) -> None:
    """Thread function to add a track at the end of one of the user's playlists.

    Args:
        playlist: The playlist to add the track to
        track: The track to add
    """
    try:
        with _playlist_change_lock:
            added = _add_at_the_end(playlist, track)
    except Exception:
        logger.exception(f"Failed to add {track.id} to playlist {playlist.id}")
        GLib.idle_add(send_toast, _("Failed to add to playlist"), 2)
        return

    if added:
        GLib.idle_add(_show_added_track, playlist.id, track)
        GLib.idle_add(send_toast, _("Added to {}").format(playlist.name), 2)
    else:
        GLib.idle_add(send_toast, _("Already in {}").format(playlist.name), 2)


def th_remove_from_playlist(
    playlist: Playlist,
    track: Track,
    index: int | None,
    callback: Any = None,
    copy: int = 0,
) -> None:
    """Thread function to remove a track from one of the user's playlists.

    Args:
        playlist: The playlist to remove the track from
        track: The track to remove
        index: The position of the track in the playlist, if known
        callback: Called on the main thread after the track is removed
        copy: Which one to remove when the track isn't at index and is in the
            playlist more than once: 0 for the first, -1 for the last
    """
    removed = False
    try:
        with _playlist_change_lock:
            try:
                removed = _remove_from_playlist(playlist, track, index, copy)
            except requests.HTTPError as e:
                if e.response is None or e.response.status_code != 412:
                    raise
                # Changed in another app at that very moment: from how it is now
                removed = _remove_from_playlist(playlist, track, index, copy)
    except Exception:
        logger.exception(f"Failed to remove {track.id} from playlist {playlist.id}")

    if not removed:
        GLib.idle_add(send_toast, _("Failed to remove from playlist"), 2)
        return

    GLib.idle_add(send_toast, _("Removed from {}").format(playlist.name), 2)
    if callback:
        GLib.idle_add(callback)


def new_playlist(track: Track | None = None, folder_id: str = "root") -> None:
    """Ask for a name and description and create a new playlist.

    Args:
        track: A track to add to the new playlist
        folder_id: The folder to make it in (the top level by default)
    """
    from ..new_playlist import NewPlaylistWindow

    dialog = NewPlaylistWindow()

    def on_create(dialog, title, description):
        # Enter or Create pressed again while the dialog closes: not another playlist
        dialog.disconnect_by_func(on_create)
        dialog.close()
        threading.Thread(
            target=th_create_playlist, args=(title, description, track, folder_id)
        ).start()

    dialog.connect("create-playlist", on_create)
    dialog.present(navigation_view.get_root())


def th_create_playlist(
    title: str,
    description: str,
    track: Track | None = None,
    folder_id: str = "root",
) -> None:
    """Thread function to create a playlist and optionally add a track to it.

    Args:
        title: The playlist title
        description: The playlist description
        track: A track to add to the new playlist
        folder_id: The folder to make it in, or "root"
    """
    try:
        # Not python-tidal's create_playlist: it loads the playlist once more, and
        # fails when only that fails
        answer = session.request.request(
            "PUT",
            "my-collection/playlists/folders/create-playlist",
            base_url=session.config.api_v2_location,
            params={"name": title, "description": description, "folderId": folder_id},
        )
        playlist = session.parse_playlist(answer.json()["data"])
    except Exception:
        logger.exception("Failed to create playlist")
        GLib.idle_add(send_toast, _("Failed to create playlist"), 2)
        # TIDAL may have made it all the same (its answer got lost): then it shows
        _on_playlists_changed()
        return

    message = _("Created {}").format(title)
    if track:
        try:
            with _playlist_change_lock:
                _add_at_the_end(playlist, track)
            message = _("Added to {}").format(title)
        except Exception:
            logger.exception(f"Failed to add {track.id} to playlist {playlist.id}")
            message = _("Failed to add to playlist")
    GLib.idle_add(send_toast, message, 2)
    _on_playlists_changed()
    if folder_id != "root":
        GLib.idle_add(_on_folders_changed)


def th_edit_playlist(
    playlist: Playlist, title: str, description: str, callback: Any = None
) -> None:
    """Thread function to change the title and description of a playlist.

    Args:
        playlist: The playlist to edit
        title: The new title
        description: The new description
        callback: Called on the main thread with the edited playlist
    """
    try:
        with _playlist_change_lock:
            fresh = _get_fresh_user_playlist(playlist)
            # Not python-tidal's edit(): it keeps the old description when the new
            # one is empty
            session.request.request(
                "POST",
                f"playlists/{playlist.id}",
                data={"title": title, "description": description},
            )
            fresh.name, fresh.description = title, description
            fresh._reparse()
    except Exception:
        logger.exception(f"Failed to edit playlist {playlist.id}")
        GLib.idle_add(send_toast, _("Failed to save the playlist"), 2)
        return

    GLib.idle_add(_show_changed_playlist, fresh)
    if callback:
        GLib.idle_add(callback, fresh)
    _on_playlists_changed()


def th_set_playlist_public(
    playlist: Playlist, public: bool, callback: Any = None
) -> None:
    """Thread function to make a playlist public or private.

    Args:
        playlist: The playlist to change
        public: True to make it public, False to make it private
        callback: Called on the main thread with the changed playlist
    """
    try:
        with _playlist_change_lock:
            fresh = _get_fresh_user_playlist(playlist)
            if public:
                fresh.set_playlist_public()
            else:
                fresh.set_playlist_private()
    except Exception:
        logger.exception(f"Failed to change playlist {playlist.id} visibility")
        GLib.idle_add(send_toast, _("Failed to change the playlist"), 2)
        return

    if public:
        GLib.idle_add(send_toast, _("{} is now public").format(fresh.name), 2)
    else:
        GLib.idle_add(send_toast, _("{} is now private").format(fresh.name), 2)
    GLib.idle_add(_show_changed_playlist, fresh)
    if callback:
        GLib.idle_add(callback, fresh)
    _on_playlists_changed()


def ask_delete_playlist(playlist: Playlist) -> None:
    """Ask whether to delete one of the user's playlists, and delete it on a yes"""
    dialog = Adw.AlertDialog(
        heading=_("Delete {}?").format(playlist.name),
        body=_("The playlist will be deleted from your TIDAL account."),
    )
    dialog.add_response("cancel", _("Cancel"))
    dialog.add_response("delete", _("Delete"))
    dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
    dialog.set_default_response("cancel")
    dialog.set_close_response("cancel")

    def on_response(response):
        if response == "delete":
            threading.Thread(target=th_delete_playlist, args=(playlist,)).start()

    _when_answered(dialog, on_response)
    dialog.present(navigation_view.get_root())


def _close_playlist_pages(playlist_id: str) -> None:
    """Close the page of a playlist that was deleted, also one further back"""
    for page in _pages_with_key(f"playlist-{playlist_id}"):
        if navigation_view.get_visible_page() is page:
            navigation_view.pop()
        else:
            navigation_view.replace([p for p in _navigation_pages() if p is not page])
            page.disconnect_all()


def th_delete_playlist(playlist: Playlist) -> None:
    """Thread function to delete one of the user's playlists, and close its page.

    Args:
        playlist: The playlist to delete
    """
    try:
        if not _get_fresh_user_playlist(playlist).delete():
            raise RuntimeError("delete failed")
    except ObjectNotFound:
        pass  # deleted in another app already: it goes from here too
    except Exception:
        logger.exception(f"Failed to delete playlist {playlist.id}")
        GLib.idle_add(send_toast, _("Failed to delete the playlist"), 2)
        return

    cache.playlists.pop(str(playlist.id), None)
    if downloads is not None:
        downloads.remove(playlist)
    GLib.idle_add(send_toast, _("Deleted {}").format(playlist.name), 2)
    GLib.idle_add(_close_playlist_pages, str(playlist.id))
    _on_playlists_changed()


def share_this(item: Any) -> None:
    """Copy a TIDAL item's share URL to the system clipboard.

    Args:
        item: A TIDAL object with a share_url attribute
    """
    clipboard: Gdk.Clipboard = Gdk.Display().get_default().get_clipboard()

    share_url: str | None = None

    if isinstance(item, Track):
        share_url = item.share_url
    elif isinstance(item, Album):
        share_url = item.share_url
    elif isinstance(item, Artist):
        share_url = item.share_url
    elif isinstance(item, Playlist):
        share_url = item.share_url
    else:
        return

    if share_url:
        clipboard.set(share_url + "?u")

        send_toast(_("Copied share URL in the clipboard"), 2)


def mix_tracks(mix: Any) -> List[Track]:
    """The songs of a mix. A mix can hold videos too (TIDAL's video mixes hold
    nothing else): they are left out, High Tide plays music only. With regions or
    genres to skip, TIDAL is also asked where each song is from and its genres."""
    tracks = [item for item in mix.items() if isinstance(item, Track)]
    regions.fill_details(session, mix.id, tracks)
    return tracks


def get_type(item: Any) -> str:
    """Get the string type identifier for a TIDAL item.

    Args:
        item: A TIDAL object (Track, Mix, Album, Artist, or Playlist)

    Returns:
        str: The type as a lowercase string ("track", "mix", "album", "artist", or "playlist")
    """
    if isinstance(item, Track):
        return "track"
    elif isinstance(item, (Mix, MixV2)):
        return "mix"
    elif isinstance(item, Album):
        return "album"
    elif isinstance(item, Artist):
        return "artist"
    elif isinstance(item, Playlist):
        return "playlist"
    elif isinstance(item, Folder):
        return "folder"


# Letters of their own rather than accented ones, and curly apostrophes, as they're
# typed on a keyboard without them
TYPED_AS = str.maketrans(
    {"ø": "o", "ł": "l", "đ": "d", "ð": "d", "þ": "th", "æ": "ae", "œ": "oe", "ı": "i"}
    | dict.fromkeys("’‘ʼ", "'")
)
ACCENTS = re.compile("[\u0300-\u036f]")


def search_text(text: str | None) -> str:
    """Text as searches in the app compare it: without capitals and accents, so
    "the marias" finds "The Marías" (#690)"""
    text = (text or "").casefold()
    if text.isascii():
        return text
    text = unicodedata.normalize("NFKD", text.translate(TYPED_AS))
    # Put together again: other alphabets have marks that make another letter
    return unicodedata.normalize("NFC", ACCENTS.sub("", text))


def matches_search(item: Any, query: str) -> bool:
    """Whether a list search for query (from search_text) finds item: by its name or
    title, its artists, a song's album, a playlist's creator or a mix's subtitle"""
    names = [
        getattr(item, "full_name", None),
        getattr(item, "name", None),
        getattr(item, "title", None),
        getattr(item, "sub_title", None),
    ]
    names += [getattr(a, "name", None) for a in (getattr(item, "artists", None) or [])]
    for attribute in ("album", "creator"):
        related = getattr(item, attribute, None)
        if related is not None:
            names.append(getattr(related, "name", None))
    return any(query in search_text(name) for name in names if isinstance(name, str))


def before_page_opens() -> None:
    """Called when a page is asked for; the window puts in its own"""


def push_page(key: str, make_page) -> None:
    """Open a page, unless the same page is already the one shown.

    If the same page is further back, that page is moved to the top instead of
    opening a new copy, so going back and forth between pages (a song's album and
    artist, say) doesn't pile up copies of them, and the page shows at once,
    already loaded. Nothing opened in between is closed.

    Args:
        key: Identifies the page (type and id, e.g. "album-123")
        make_page: Builds and returns the page to push
    """
    before_page_opens()
    if getattr(navigation_view.get_visible_page(), "page_key", None) == key:
        return

    older = _pages_with_key(key)
    if older:
        page = older[-1]
        # Take it out of the stack (the page shown stays the same), then push it
        # again, so it slides in like a new page
        navigation_view.replace([p for p in _navigation_pages() if p not in older])
        for other in older[:-1]:
            other.disconnect_all()
        navigation_view.push(page)
        return

    page = make_page()
    page.page_key = key
    navigation_view.push(page)


def _navigation_pages() -> list:
    stack = navigation_view.get_navigation_stack()
    return [stack.get_item(i) for i in range(stack.get_n_items())]


def _pages_with_key(key: str) -> list:
    return [p for p in _navigation_pages() if getattr(p, "page_key", None) == key]


def open_uri(label: str, uri: str) -> bool:
    """Open a URI by navigating to the appropriate page in the application.

    Args:
        label: Display label for the URI (currently unused)
        uri: A URI string in format "type:id" (e.g., "artist:123456")
    """
    uri_parts = uri.split(":")

    match uri_parts[0]:
        case "artist":
            artist_id = uri_parts[1]
            push_page(
                f"artist-{artist_id}",
                lambda: HTArtistPage.new_from_id(artist_id).load(),
            )
        case "album":
            album_id = uri_parts[1]
            push_page(
                f"album-{album_id}",
                lambda: HTAlbumPage.new_from_id(album_id).load(),
            )

    # TODO implement the rest?
    return True


def open_tidal_uri(uri: str) -> None:
    """Handles opening uri like tidal://track/1234"""

    if not uri.startswith("tidal://"):
        raise ValueError("Invalid URI format: URI must start with 'tidal://'")

    uri_parts = uri[8:].split("/")

    if len(uri_parts) < 2:
        raise ValueError(f"Invalid URI format: {uri}")

    content_type = uri_parts[0].lower()
    content_id = uri_parts[1]

    if not content_id:
        raise ValueError(f"Invalid content ID in URI: {uri}")

    match content_type:
        case "artist":
            push_page(
                f"artist-{content_id}",
                lambda: HTArtistPage.new_from_id(content_id).load(),
            )
        case "album":
            push_page(
                f"album-{content_id}",
                lambda: HTAlbumPage.new_from_id(content_id).load(),
            )
        case "track":
            threading.Thread(target=th_play_track, args=(content_id,)).start()
        case "mix":
            push_page(
                f"mix-{content_id}",
                lambda: HTMixPage.new_from_id(content_id).load(),
            )
        case "playlist":
            push_page(
                f"playlist-{content_id}",
                lambda: HTPlaylistPage.new_from_id(content_id).load(),
            )
        case _:
            logger.warning(f"Unsupported content type: {content_type}")
            return False


def th_play_track(track_id: str) -> None:
    """Thread function to play a specific track by ID.

    Args:
        track_id: The TIDAL track ID to play
    """
    track: Track = session.track(track_id)

    GLib.idle_add(player_object.play_this, [track])


def format_date(date) -> str:
    """A date as the system's region settings write it (LC_TIME), like the rest
    of the desktop: 21.06.2026, 21/06/2026, 06/21/2026..., always with the whole
    year. Without any region settings (the C locale, whose own format is
    06/21/26), year first."""
    import locale

    try:
        region = locale.setlocale(locale.LC_TIME)
    except locale.Error:
        region = "C"
    if region in ("C", "POSIX") or region.startswith("C."):
        return date.strftime("%Y-%m-%d")
    try:
        # The region's order and separators, with the whole year: en_GB writes
        # 01/06/75, which could be any century for an album
        pattern = locale.nl_langinfo(locale.D_FMT).replace("%y", "%Y")
    except (AttributeError, locale.Error):
        pattern = "%x"
    return GLib.DateTime.new_local(date.year, date.month, date.day, 0, 0, 0).format(
        pattern
    )


def pretty_duration(secs: int | None) -> str:
    """Format a duration in seconds to a human-readable string.

    Args:
        secs (int): Duration in seconds

    Returns:
        str: Formatted duration string (MM:SS or HH:MM:SS for durations over an hour)
    """
    if not secs:
        return "00:00"

    hours = secs // 3600
    minutes = (secs % 3600) // 60
    seconds = secs % 60

    if hours > 0:
        return f"{int(hours)}:{int(minutes):02}:{int(seconds):02}"
    else:
        return f"{int(minutes):02}:{int(seconds):02}"

    return "00:00"


def get_best_dimensions(widget: Any, least: int = 0) -> int:
    """Determine the best image dimensions for a widget.

    Args:
        widget: A GTK widget to measure
        least: The size to count on when the widget is smaller right now

    Returns:
        int: The best image dimension from available sizes (80, 160, 320, 640, 1280)
    """
    edge = max(widget.get_height(), least)
    dimensions = [80, 160, 320, 640, 1280]
    # The function for fractional scaling is not available in GTKWidget
    scale = 1.0
    native = widget.get_native()
    if native:
        surface = native.get_surface()
        if surface:
            scale = surface.get_scale()
    return next((x for x in dimensions if x > (edge * scale)), dimensions[-1])


def _install_my_tracks_link() -> None:
    """Show the "My Tracks" card TIDAL puts in home rows like Recently played.

    TIDAL sends it as a DEEP_LINK item (to tidal://my-collection/tracks), which
    python-tidal skips, so people missed their liked songs there (#179).
    It becomes MY_TRACKS, shown as a card opening the saved tracks.
    """
    try:
        from tidalapi.page import SimpleList
    except ImportError:
        return
    if getattr(SimpleList.get_item, "with_my_tracks", False):
        return
    get_item = SimpleList.get_item

    def get_item_with_my_tracks(self, json_obj):
        if json_obj.get("type") == "DEEP_LINK":
            data = json_obj.get("data") or {}
            if (data.get("url") or data.get("id")) == "tidal://my-collection/tracks":
                return MY_TRACKS
        return get_item(self, json_obj)

    get_item_with_my_tracks.with_my_tracks = True
    SimpleList.get_item = get_item_with_my_tracks


def _install_artist_cover_fallback() -> None:
    """Show one of an artist's album covers when TIDAL has no picture of them.

    TIDAL sends the cover in selectedAlbumCoverFallback and its own apps show it,
    but python-tidal ignores it and uses a placeholder picture instead.
    """
    if getattr(Artist.parse_artist, "with_cover_fallback", False):
        return
    original_parse = Artist.parse_artist

    def parse(self, json_obj, *args, **kwargs):
        artist = original_parse(self, json_obj, *args, **kwargs)
        fallback = json_obj.get("selectedAlbumCoverFallback")
        if not json_obj.get("picture") and fallback:
            # Artist(session, id) keeps itself and drops the copy parse returns
            self.picture = artist.picture = fallback
        return artist

    parse.with_cover_fallback = True
    Artist.parse_artist = parse


def search_playlists(query: str, limit: int = 10) -> List[Playlist] | None:
    """Search playlists the way tidal.com does, so playlists people made show
    up next to TIDAL's (#216). The search tidalapi uses only finds TIDAL's.

    Returns:
        The playlists, or None if TIDAL's search couldn't be used
    """
    try:
        json_obj = session.request.request(
            "GET",
            "search/",
            params={
                "query": query,
                "limit": limit,
                "types": "PLAYLISTS",
                "includeUserPlaylists": "true",
                "countryCode": session.country_code,
                "locale": session.locale,
                "deviceType": "BROWSER",
                "platform": "WEB",
            },
            base_url=session.config.api_v2_location,
        ).json()
        items = json_obj["playlists"]["items"]
    except Exception:
        logger.exception("Could not search playlists made by people")
        return None

    playlists = []
    for item in items:
        # Named a little differently than in the search tidalapi reads
        item.setdefault("numberOfVideos", item.get("numberOfVideoTracks", 0))
        if item.get("type") == "USER" and not item.get("creator"):
            item["creator"] = {"id": item.get("userId")}
            if item.get("profileName"):
                item["creator"]["name"] = item["profileName"]
        try:
            playlists.append(session.parse_playlist(item))
        except Exception:
            logger.exception(f"Could not read playlist {item.get('uuid')}")
    return playlists


# Seconds to wait for a picture's server to answer, and between parts of it
DOWNLOAD_TIMEOUT = (10, 30)


def _download_cached(
    file_path: Path, get_url: Callable[[], str], what: str
) -> str | None:
    """Download a picture or video cover to the cache, unless it's there already.

    Returns:
        str: The file's path, or None if it couldn't be downloaded
    """
    if file_path.is_file():
        mark_used(file_path)
        return str(file_path)

    try:
        response = requests.get(get_url(), timeout=DOWNLOAD_TIMEOUT)
    except Exception:
        logger.exception(f"Could not get {what}")
        return None
    if response.status_code != 200:
        logger.warning(f"Could not get {what}: HTTP {response.status_code}")
        return None

    # Written under another name and renamed once complete, so a file that is
    # there is whole: all the rows of an album ask for its cover at once
    part_path = file_path.with_name(f".{file_path.name}.{uuid.uuid4().hex}.part")
    try:
        part_path.write_bytes(response.content)
        os.replace(part_path, file_path)
    except OSError:
        logger.exception(f"Could not save {what}")
        part_path.unlink(missing_ok=True)
        return None
    return str(file_path)


# python-tidal's stand-in for an artist without a picture: a grey microphone
NO_ARTIST_PICTURE = getattr(tidalapi.artist, "DEFAULT_ARTIST_IMG", None)


def _use_own_picture(artist: Artist) -> None:
    """Some lists (an artist's similar artists) leave out both an artist's
    picture and the album cover shown when they have none, so python-tidal puts
    in its microphone. The artist itself has them: use what it has."""
    if artist.picture and artist.picture != NO_ARTIST_PICTURE:
        return
    try:
        # Kept once fetched (the artist page uses it too)
        own = get_artist(artist.id).picture
    except Exception:
        return
    if own and own != NO_ARTIST_PICTURE:
        artist.picture = own


def _picture_name(item: Any) -> str | None:
    """Which picture a playlist or mix has now: TIDAL changes it when the songs
    change, while the id stays. None for the rest, whose picture stays."""
    if isinstance(item, Playlist):
        return item.square_picture or item.picture
    if isinstance(item, (Mix, MixV2)) and item.images:
        return hashlib.sha1(item.images.small.encode()).hexdigest()[:16]
    return None


# Seconds an earlier picture of a playlist or mix is kept after it was last used
KEEP_EARLIER_PICTURE = 24 * 60 * 60


def _get_changing_picture(item: Any, name: str, dimensions: int) -> str | None:
    """The picture of a playlist or mix as it is now. Until that can be downloaded
    (no network), the one it had before."""
    path = IMG_DIR / f"{item.id}_{name}_{dimensions}.jpg"
    if path.is_file():
        mark_used(path)
        return str(path)
    # Older versions saved it by its id alone
    before = [IMG_DIR / f"{item.id}_{dimensions}.jpg"]
    before += IMG_DIR.glob(f"{item.id}_*_{dimensions}.jpg")
    before = [old for old in before if old != path and old.is_file()]
    found = _download_cached(path, lambda: item.image(dimensions=dimensions), "image")
    if found is None:
        if not before:
            return None
        return str(max(before, key=lambda old: old.stat().st_mtime))
    # Not the ones used lately: TIDAL can still give the earlier picture elsewhere
    # (the mixes listed at start, while Home has today's), and a cover being shown
    # from a file deleted under it was broken
    for old in before:
        try:
            if time.time() - old.stat().st_mtime > KEEP_EARLIER_PICTURE:
                old.unlink()
        except OSError:
            pass
    return found


def get_image_url(item: Any, dimensions: int = 320) -> str | None:
    """Get the local file path for an item's image, downloading if necessary.

    Args:
        item: A TIDAL object with image data
        dimensions (int): The desired image dimensions (default: 320)

    Returns:
        str: Path to the local image file, or None if download failed
    """
    if isinstance(item, Artist):
        _use_own_picture(item)
    picture = _picture_name(item)
    if picture:
        return _get_changing_picture(item, picture, dimensions)
    if isinstance(item, Artist) and item.picture:
        # Named after the picture, so a placeholder saved before is replaced when
        # TIDAL gets a picture or an album cover for the artist
        file_path = IMG_DIR / f"artist_{item.picture}_{dimensions}.jpg"
    elif hasattr(item, "id"):
        file_path = IMG_DIR / f"{item.id}_{dimensions}.jpg"
    else:
        file_path = IMG_DIR / f"{uuid.uuid4()}_{dimensions}.jpg"

    return _download_cached(
        file_path, lambda: item.image(dimensions=dimensions), "image"
    )


def add_picture(
    widget: Any,
    item: Any,
    dimensions: int,
    cancellable: Gio.Cancellable = Gio.Cancellable.new(),
) -> None:
    """Retrieve and set an image for a widget from a TIDAL item.

    Downloads the image if necessary and sets it on the widget using set_filename().

    Args:
        widget: A GTK widget that supports set_filename()
        item: A TIDAL object with image data
        dimensions (int): The image dimensions to download
        cancellable: Optional GCancellable for canceling the operation
    """

    if cancellable is None:
        cancellable = Gio.Cancellable.new()

    def _add_picture(widget, file_path, cancellable):
        if file_path and not cancellable.is_cancelled():
            widget.set_filename(file_path)

    GLib.idle_add(
        _add_picture,
        widget,
        get_image_url(item, dimensions),
        cancellable,
    )


def add_image(
    widget: Any, item: Any, cancellable: Gio.Cancellable = Gio.Cancellable.new()
) -> None:
    """Retrieve and set an image for a widget from a TIDAL item.

    Downloads the image if necessary and sets it on the widget using set_from_file().

    Args:
        widget: A GTK widget that supports set_from_file()
        item: A TIDAL object with image data
        cancellable: Optional GCancellable for canceling the operation
    """

    def _add_image(
        widget: Any, file_path: str | None, cancellable: Gio.Cancellable
    ) -> None:
        if file_path and not cancellable.is_cancelled():
            widget.set_from_file(file_path)

    GLib.idle_add(_add_image, widget, get_image_url(item), cancellable)


def get_video_cover_url(item: Any, dimensions: int = 320) -> str | None:
    """Get the local file path for an item's video cover, downloading if necessary.

    Args:
        item: A TIDAL object with video data
        dimensions (int): The desired video dimensions (default: 640)

    Returns:
        str: Path to the local video file, or None if download failed
    """
    if hasattr(item, "id"):
        file_path = IMG_DIR / f"{item.id}_{dimensions}.mp4"
    else:
        file_path = IMG_DIR / f"{uuid.uuid4()}_{dimensions}.mp4"

    return _download_cached(
        file_path, lambda: item.video(dimensions=dimensions), "video"
    )


def add_video_cover(
    widget: Any,
    videoplayer: Any,
    item: Any,
    dimensions: int,
    can_show: Callable[[], bool],
    shown: Callable[[], None],
    cancellable: Gio.Cancellable = Gio.Cancellable.new(),
) -> None:
    """Retrieve and set a video cover for a video player widget from a TIDAL item.

    Downloads the video if necessary and configures the video player.

    Args:
        widget: The container widget
        videoplayer: The GtkMediaFile
        item: A TIDAL object with video data
        dimensions (int): The video dimensions to download
        can_show: Asked once the video is there, whether to show it now
        shown: Called once it's shown, to start it
        cancellable: Optional GCancellable for canceling the operation
    """

    if cancellable is None:
        cancellable = Gio.Cancellable.new()

    def _add_video_cover(
        widget: Any,
        videoplayer: Any,
        file_path: str | None,
        cancellable: Gio.Cancellable,
    ) -> None:
        if not cancellable.is_cancelled() and file_path and can_show():
            videoplayer.set_loop(True)
            videoplayer.set_filename(file_path)
            widget.set_paintable(getattr(videoplayer, "paintable", videoplayer))
            shown()

    GLib.idle_add(
        _add_video_cover,
        widget,
        videoplayer,
        get_video_cover_url(item, dimensions),
        cancellable,
    )


def add_image_to_avatar(
    widget: Any, item: Any, cancellable: Gio.Cancellable = Gio.Cancellable.new()
) -> None:
    """Retrieve and set an image for an Adwaita Avatar widget from a TIDAL item.

    Args:
        widget: An Adw.Avatar widget
        item: A TIDAL object with image data
        cancellable: Optional GCancellable for canceling the operation
    """

    def _add_image_to_avatar(
        avatar_widget: Any, file_path: str | None, cancellable: Gio.Cancellable
    ) -> None:
        if file_path and not cancellable.is_cancelled():
            file = Gio.File.new_for_path(file_path)
            image = Gdk.Texture.new_from_file(file)
            widget.set_custom_image(image)

    GLib.idle_add(_add_image_to_avatar, widget, get_image_url(item), cancellable)


def replace_links(text: str) -> str:
    """Replace TIDAL wimpLink tags in text with clickable HTML links.

    Converts [wimpLink artistId="123"]Artist Name[/wimpLink] format links
    to proper HTML anchor tags for display in markup-enabled widgets.

    Args:
        text (str): Input text containing wimpLink tags

    Returns:
        str: HTML-escaped text with wimpLink tags converted to anchor tags
    """
    # Define regular expression pattern to match [wimpLink ...]...[/wimpLink] tags
    pattern = r"\[wimpLink (artistId|albumId)=&quot;(\d+)&quot;\]([^[]+)\[\/wimpLink\]"

    # Escape HTML in the entire text
    escaped_text = html.escape(text)

    # Define a function to replace the matched pattern with the desired format
    def replace(match_obj: Any) -> str:
        link_type = match_obj.group(1)
        id_value = match_obj.group(2)
        label = match_obj.group(3)

        if link_type == "artistId":
            return f'<a href="artist:{id_value}">{label}</a>'
        elif link_type == "albumId":
            return f'<a href="album:{id_value}">{label}</a>'
        else:
            return label

    # Replace <br/> with two periods
    escaped_text = escaped_text.replace("&lt;br/&gt;", "\n")

    # Use re.sub() to perform the replacement
    replaced_text = re.sub(pattern, replace, escaped_text)

    return replaced_text


# How long a request to TIDAL waits to connect, and for the answer to go on
TIDAL_TIMEOUT = (5, 15)


class _TimeLimitAdapter(HTTPAdapter):
    """Gives a request the time limit it didn't ask for: without one, a
    connection that is taken and then stays silent was waited on for good"""

    def send(self, request, **kwargs):
        if kwargs.get("timeout") is None:
            kwargs["timeout"] = TIDAL_TIMEOUT
        return super().send(request, **kwargs)


def create_tidal_session():
    tidal_session = tidalapi.Session()
    # Three more tries in all, one of them for an answer that stops coming: the
    # library's own ten, with waits that double, kept a page loading for minutes.
    # Only questions are asked twice: a change whose answer got lost may have been
    # made, and a new playlist would be made twice
    retry = Retry(
        total=3,
        connect=3,
        read=1,
        backoff_factor=0.5,
        allowed_methods=["GET", "HEAD", "OPTIONS"],
    )
    adapter = _TimeLimitAdapter(max_retries=retry)
    tidal_session.request_session.mount("https://", adapter)
    return tidal_session


def setup_logging():
    global CACHE_DIR

    log_to_file = os.getenv("LOG_TO_FILE")
    log_level = os.getenv("LOG_LEVEL", "INFO").upper()

    handlers = []
    if log_to_file:
        handlers.append(logging.FileHandler(Path(CACHE_DIR, "high-tide.log")))
    handlers.append(logging.StreamHandler())

    logging.basicConfig(
        level=getattr(logging, log_level, logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=handlers,
    )

# Free space to leave on the disk: below it nothing more is downloaded or cached,
# so High Tide never fills the disk the whole system uses
DISK_MARGIN = 2 * 1024 ** 3


def disk_has_room(path) -> bool:
    """Whether the disk holding path has more than DISK_MARGIN free"""
    try:
        return shutil.disk_usage(path).free >= DISK_MARGIN
    except OSError:
        return True


# The MusicFolder that keeps MUSIC_DIR on the folder chosen in Preferences
song_folder = None


def music_dir_ready() -> bool:
    """Whether songs can be saved now: MUSIC_DIR is there, and they aren't being
    moved to another folder"""
    return song_folder is None or song_folder.ready()


def music_dir_missing() -> bool:
    """Whether MUSIC_DIR can't be reached, e.g. its disk isn't connected"""
    return song_folder is not None and song_folder.missing()


def say_music_dir_missing() -> None:
    send_toast(
        _(
            "The folder with your songs can't be reached. Connect its disk, or "
            "choose the folder again in Preferences."
        ),
        8,
    )


# The songs in MUSIC_DIR, "<id>_<quality>.scrambled" (.m4a before they were
# scrambled), and the files made while one is saved
_SONG_FILE = re.compile(r"\d+_[A-Z_]+\.(scrambled|m4a|tmp|mpd)(\.part)?")


def is_song_file(name: str) -> bool:
    """Whether a file in MUSIC_DIR is one High Tide made. In a folder the user
    chose there can be others, which are never touched. In its own folder they
    all are, whatever the first versions called them."""
    if song_folder is None or song_folder.is_default:
        return True
    return _SONG_FILE.fullmatch(name) is not None


# How much the songs saved from playing may take, downloads aside: the
# "music-cache-gb" setting, 0 to keep none
MUSIC_CACHE_GB = 5
# The choices in Preferences, in GB
MUSIC_CACHE_CHOICES = (0, 1, 2, 5, 10)


def mark_used(path: Path) -> None:
    """Note that a cached file was used now: evict_cache goes by this. The time the
    system keeps itself (atime) also changes when a file is only looked into, and
    for most disks not at all when it already did that day."""
    try:
        os.utime(path)
    except OSError:
        pass


def trim_music_cache() -> None:
    """Keep the songs saved from playing under MUSIC_CACHE_GB. Downloads don't
    count and are never removed."""
    if downloads is None:
        # Not known yet which songs are downloads
        return
    kept = downloads.kept_files()
    evict_cache(
        MUSIC_DIR,
        MUSIC_CACHE_GB,
        lambda name: name in kept or not is_song_file(name),
    )


def music_cache_size() -> int:
    """How many bytes the songs saved from playing take, downloads and songs
    still being saved aside (what Clear removes)"""
    music_dir = globals().get("MUSIC_DIR")
    if downloads is None or music_dir is None or not music_dir.exists():
        return 0
    kept = downloads.kept_files()
    total = 0
    for f in music_dir.iterdir():
        if f.name in kept or f.name.endswith(".tmp") or not is_song_file(f.name):
            continue
        try:
            total += f.stat().st_size
        except OSError:
            pass
    return total


def clear_music_cache() -> None:
    """Remove the songs saved from playing, never the downloads. A song being
    saved right now (a .tmp file) is left to finish."""
    if downloads is None:
        return
    kept = downloads.kept_files()
    evict_cache(
        MUSIC_DIR,
        0,
        lambda name: name in kept or name.endswith(".tmp") or not is_song_file(name),
    )


def evict_cache(cache_dir, max_gb, keep=()):
    """Remove the least recently used files (mark_used) over max_gb, apart from the
    ones kept for downloads, which don't count towards it either: keep holds their
    names, or is a function that says whether a name is kept"""
    if not cache_dir or not cache_dir.exists():
        return

    kept = keep if callable(keep) else (lambda name: name in keep)
    # The GB that GLib.format_size shows in Preferences
    max_bytes = max_gb * 1000 ** 3
    files = []
    for f in cache_dir.iterdir():
        if kept(f.name):
            continue
        try:
            info = f.stat()
        except OSError:
            # Gone since the folder was listed: a cover saved right now is
            # renamed once it's complete
            continue
        files.append((info.st_mtime, info.st_size, f))
    files.sort(key=lambda file: file[0])
    total = sum(size for _used, size, _f in files)
    for _used, size, f in files:
        if total <= max_bytes:
            break
        try:
            f.unlink(missing_ok=True)
        except OSError:
            logger.exception(f"Couldn't remove {f.name} from the cache")
            continue
        total -= size
        logger.info(f"Evicted from cache: {f.name}")
