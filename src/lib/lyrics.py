# lyrics.py
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Lyrics from TIDAL, and from LRCLIB when TIDAL has none.

Sources, in priority order:
 1. TIDAL itself: line-synced LRC, or plain text
 2. LRCLIB: line-synced LRC, or plain text

LRCLIB is asked only when TIDAL has no lyrics, and only with external=True.
"""

import logging
import re
import threading
from collections import OrderedDict
from dataclasses import dataclass

import requests

logger = logging.getLogger(__name__)

TIMEOUT = 6
HEADERS = {"User-Agent": "HighTide"}

LINE, PLAIN = "line", "plain"


@dataclass
class Line:
    time_ms: int
    text: str


# ---- parsing -----------------------------------------------------------------

_LRC_TAG = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\]")


def parse_lrc(text: str) -> tuple[str, list[Line]] | None:
    """LRC to lines. A line sung more than once can carry all its times in
    front of it ("[00:12.00][01:30.00]Chorus"): it becomes a line per time."""
    lines = []
    for raw in text.splitlines():
        raw = raw.strip()
        times = []
        while match := _LRC_TAG.match(raw):
            times.append(round((int(match[1]) * 60 + float(match[2])) * 1000))
            raw = raw[match.end():]
        lines += [Line(ms, raw.strip()) for ms in times]
    return (LINE, lines) if lines else None


def parse_plain(text: str) -> tuple[str, list[Line]] | None:
    lines = [Line(0, line.strip()) for line in text.splitlines() if line.strip()]
    return (PLAIN, lines) if lines else None


# ---- sources -----------------------------------------------------------------


def _get(url, params=None):
    response = requests.get(url, params=params, headers=HEADERS, timeout=TIMEOUT)
    return response if response.ok else None


def _tidal(track):
    lyrics = track.lyrics()
    if not lyrics:
        return None
    return (lyrics.subtitles and parse_lrc(lyrics.subtitles)) or (
        lyrics.text and parse_plain(lyrics.text)) or None


def _lrclib(track):
    params = {
        "track_name": track.name,
        "artist_name": track.artist.name if track.artist else "",
    }
    if track.album and track.album.name:
        params["album_name"] = track.album.name
    if track.duration:
        params["duration"] = track.duration
    response = _get("https://lrclib.net/api/get", params)
    if not response:
        return None
    body = response.json()
    return (body.get("syncedLyrics") and parse_lrc(body["syncedLyrics"])) or (
        body.get("plainLyrics") and parse_plain(body["plainLyrics"])) or None


# ---- lookup ------------------------------------------------------------------

_cache: OrderedDict = OrderedDict()
_CACHE_SIZE = 50
# Songs skipped through fast are looked up on several threads at once
_cache_lock = threading.Lock()


def _attempt(source, track):
    try:
        return source(track)
    except Exception as e:
        logger.info(f"lyrics: {source.__name__} failed: {e}")
        return None


def fetch(track, external=False) -> tuple[str, list[Line]] | None:
    """(kind, lines) for track, or None. Blocking; call it from a thread.

    external: ask LRCLIB when TIDAL has no lyrics."""
    key = (track.id, external)
    with _cache_lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]

    found = _attempt(_tidal, track)
    if not found and external:
        found = _attempt(_lrclib, track)

    # Only answers are kept: a miss may be a network blip, so it is asked again
    if found:
        # The widget finds the line being sung by bisecting the start times:
        # keep them in order, as an LRC line sung more than once is listed
        # once. Stable, so lines starting together keep their order
        found[1].sort(key=lambda line: line.time_ms)
        logger.info(f"lyrics: {found[0]}, {len(found[1])} lines")
        with _cache_lock:
            _cache[key] = found
            if len(_cache) > _CACHE_SIZE:
                _cache.popitem(last=False)
    return found


if __name__ == "__main__":
    kind, lines = parse_lrc("[00:12.34] Hello\n[01:02.5]World\n\nnot a line")
    assert kind == LINE
    assert [(l.time_ms, l.text) for l in lines] == [(12340, "Hello"), (62500, "World")]
    # A line with several times becomes one per time
    _, lines = parse_lrc("[00:01.00][00:03.00]Chorus\n[00:02.00]Verse")
    assert [(l.time_ms, l.text) for l in lines] == [
        (1000, "Chorus"), (3000, "Chorus"), (2000, "Verse")]

    # LRCLIB only when TIDAL has nothing, and only if allowed; a miss isn't cached
    class _Track:
        id = 1
    asked = []
    _tidal = lambda t: asked.append("tidal") or None
    _lrclib = lambda t: asked.append("lrclib") or (PLAIN, [Line(0, "x")])
    assert fetch(_Track) is None and asked == ["tidal"] and not _cache
    asked.clear()
    assert fetch(_Track, external=True)[0] == PLAIN and asked == ["tidal", "lrclib"]
    unsorted = [Line(5000, "b"), Line(1000, "a"), Line(5000, "c")]
    _tidal = lambda t: asked.append("tidal") or (LINE, unsorted)
    asked.clear()
    _cache.clear()
    _, lines = fetch(_Track, external=True)
    assert asked == ["tidal"]
    # Lines out of order come back sorted by start, stable for equal starts
    assert [l.text for l in lines] == ["a", "b", "c"]
    print("ok")
