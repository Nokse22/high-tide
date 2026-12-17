# answers.py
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

"""TIDAL's answers, kept for when it can't be reached.

Songs in the music cache play without a network, but everything around them is
asked of TIDAL: who is logged in, the collection, an album's page and songs,
the songs lined up last time. The answers to those questions are kept in the
cache folder and used when TIDAL can't be reached, so High Tide starts and
downloaded albums and playlists open without a network.
"""

import hashlib
import json
import logging
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import requests
import tidalapi

from .tidal_compat import TidalBackoffError

logger = logging.getLogger(__name__)

# The questions whose answers are kept (GET only): the collection, albums and
# playlists with their songs, single songs and their lyrics and credits. Not who
# is logged in (see keep_login), and nothing about streams.
KEPT = re.compile(
    r"v1/users/\d+(/(favorites/\w+|playlists|blocks/\w+))?$"
    r"|v2/(my-collection/playlists/folders(/flattened)?|favorites/mixes)$"
    r"|v1/(albums/\d+|playlists/[\w-]+)(/[\w/]+)?$"
    r"|v1/tracks/\d+(/(lyrics|credits))?$"
)
# After a request didn't reach TIDAL, kept answers are used without asking
# first for this long (seconds): every request that fails takes a few seconds
QUIET = 30
LOGIN = "login.json"

_folder: Path | None = None
_unreachable_until = 0.0


def unreachable() -> bool:
    """Whether a request didn't reach TIDAL a moment ago. Only what requests
    really did counts, not what the system says about the network: taken wrongly
    for offline, High Tide would show old answers for good."""
    return time.monotonic() < _unreachable_until


def ask_again() -> None:
    """Ask TIDAL itself the next question, also if it couldn't be reached a moment
    ago: something is about to change there or just did, so kept answers are old"""
    global _unreachable_until
    _unreachable_until = 0.0


def install(session: Any, folder: Path) -> None:
    """Keep the answers session gets from TIDAL in folder, and use them when
    TIDAL can't be reached"""
    global _folder
    folder.mkdir(exist_ok=True)
    _folder = folder
    ask = session.request.basic_request

    def basic_request(
        method, path, params=None, data=None, headers=None, base_url=None
    ):
        global _unreachable_until
        url = urljoin(base_url or session.config.api_v1_location, path)
        what = _what(method, url)
        if what and unreachable():
            kept = _read(what, params, url)
            if kept is not None:
                return kept
        try:
            response = ask(method, path, params, data, headers, base_url)
        except (requests.ConnectionError, requests.Timeout):
            _unreachable_until = time.monotonic() + QUIET
            kept = _read(what, params, url) if what else None
            if kept is None:
                raise
            return kept
        except TidalBackoffError:
            # TIDAL asked to slow down: python-tidal asks nothing for a while
            kept = _read(what, params, url) if what else None
            if kept is None:
                raise
            return kept
        _unreachable_until = 0.0
        if what and response.status_code == 200:
            _write(what, params, response.text)
        elif what and response.status_code >= 500:
            # An error of TIDAL's own: its last good answer, if there is one
            kept = _read(what, params, url)
            if kept is not None:
                return kept
        return response

    session.request.basic_request = basic_request


def _what(method: str, url: str) -> str | None:
    """The question a request asks ("v1/albums/123/tracks"), if its answer is kept"""
    if method != "GET":
        return None
    what = urlparse(url).path.strip("/")
    return what if KEPT.match(what) else None


def _params(params: dict | None) -> dict:
    return {k: str(v) for k, v in sorted((params or {}).items()) if v is not None}


def _stem(what: str) -> str:
    return re.sub(r"\W+", "_", what)[:80]


def _path(what: str, params: dict | None) -> Path:
    digest = hashlib.sha1(json.dumps([what, _params(params)]).encode()).hexdigest()
    return _folder / f"{_stem(what)}-{digest[:16]}.json"


def _write(what: str, params: dict | None, text: str) -> None:
    try:
        fd, tmp = tempfile.mkstemp(dir=_folder, suffix=".tmp")
        with os.fdopen(fd, "w") as file:
            json.dump({"what": what, "params": _params(params), "text": text}, file)
        os.replace(tmp, _path(what, params))
    except Exception:
        logger.exception(f"Couldn't keep TIDAL's answer to {what}")


def _load(path: Path, what: str) -> dict | None:
    try:
        kept = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return kept if kept.get("what") == what else None


def _read(what: str, params: dict | None, url: str) -> requests.Response | None:
    path = _path(what, params)
    kept = _load(path, what)
    text = kept["text"] if kept else _part_of_a_whole(what, _params(params))
    if text is None:
        return None
    if kept:
        # Used: among the last to go when the folder is trimmed
        try:
            os.utime(path)
        except OSError:
            pass
    logger.info(f"No answer from TIDAL: using its last answer to {what}")
    response = requests.Response()
    response.status_code = 200
    response.encoding = "utf-8"
    response._content = text.encode()
    # python-tidal reads a playlist's version from here, and can't go on without one.
    # None known: TIDAL turns down a change to a playlist that isn't there as it was
    response.headers["etag"] = ""
    response.url = url
    response.request = requests.Request("GET", url).prepare()
    return response


def _part_of_a_whole(what: str, params: dict) -> str | None:
    """A part of a list (limit and offset) cut out of a kept answer that holds
    more of the same list: a page shows an album's songs 50 at a time, a
    download asks for all of them at once"""
    if "limit" not in params:
        return None
    try:
        limit, offset = int(params["limit"]), int(params.get("offset", 0))
    except ValueError:
        return None
    rest = {k: v for k, v in params.items() if k not in ("limit", "offset")}
    for path in _folder.glob(f"{_stem(what)}-*.json"):
        kept = _load(path, what)
        if not kept:
            continue
        theirs = kept["params"]
        if {k: v for k, v in theirs.items() if k not in ("limit", "offset")} != rest:
            continue
        try:
            whole = json.loads(kept["text"])
            items, start = whole["items"], int(whole.get("offset", 0))
            total = int(whole.get("totalNumberOfItems", start + len(items)))
        except (ValueError, KeyError, TypeError):
            continue
        end = min(offset + limit, total)
        if not isinstance(items, list) or offset < start or end > start + len(items):
            continue
        whole.update(
            limit=limit, offset=offset, items=items[offset - start : end - start]
        )
        return json.dumps(whole)
    return None


def keep_login(session: Any) -> None:
    """Remember who is logged in, for a start without a network. Not the login
    itself: that stays in the keyring."""
    if _folder is None or session.user is None:
        return
    try:
        (_folder / LOGIN).write_text(
            json.dumps({"user": session.user.id, "country": session.country_code})
        )
    except Exception:
        logger.exception("Couldn't keep who is logged in")


def login_from_kept(session: Any) -> bool:
    """Log in without TIDAL, as the user of the last login that reached it.
    The saved login is already set on the session; it is used as it is once
    TIDAL can be reached again."""
    try:
        kept = json.loads((_folder / LOGIN).read_text())
        user_id, country = kept["user"], kept["country"]
    except (OSError, ValueError, KeyError, TypeError):
        return False
    session.session_id = None
    session.country_code = country
    session.locale = "en_US"
    try:
        session.user = tidalapi.user.User(session, user_id=user_id).factory()
    except Exception:
        session.user = tidalapi.user.LoggedInUser(session, user_id)
    return True


def forget() -> None:
    """Remove everything kept (logging out: it is one account's collection)"""
    if _folder is None:
        return
    for path in _folder.iterdir():
        try:
            path.unlink()
        except OSError:
            pass
