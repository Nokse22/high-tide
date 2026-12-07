import asyncio
import inspect
import logging
import queue
import threading
import time
from enum import Enum

import tidalapi.artist
from tidalapi.media import Track

from pypresence.presence import Presence
from pypresence.types import ActivityType

logger = logging.getLogger(__name__)

try:
    import pypresence

    has_pypresence = True
except ImportError:
    logger.warning("pypresence not found, skipping")
    has_pypresence = False


class State(Enum):
    DISCONNECTED = 0
    IDLE = 1
    PLAYING = 2


# The album art, title and artist link to TIDAL, with pypresence 4.6.2 or newer:
# an older one refuses the whole update over arguments it doesn't know
_has_links = "details_url" in inspect.signature(Presence.update).parameters
TIDAL_URL = "https://tidal.com/browse"
# python-tidal's grey microphone for an artist without a photo
NO_ARTIST_PICTURE = getattr(tidalapi.artist, "DEFAULT_ARTIST_IMG", None)


def _artist_photo(artist) -> str | None:
    """The artist's photo as the track has it, or None for none. Not fetched
    on its own: of 86 songs without one on the track, one artist had one"""
    picture = getattr(artist, "picture", None)
    if not picture or picture == NO_ARTIST_PICTURE:
        return None
    try:
        return artist.image(160)
    except Exception:
        return None

state: State = State.DISCONNECTED
disconnect_thread: threading.Thread | None = None

# Discord IPC calls can block for a long time (e.g. ~30s before Discord
# rejects an invalid client ID), so they run on a single daemon worker thread
# to keep the GTK main loop responsive while preserving call order.
_tasks: queue.SimpleQueue = queue.SimpleQueue()

# Set when Discord rejects the client ID; retrying would only block again.
_client_rejected = False


def th_run_tasks() -> None:
    """Run queued Discord IPC calls one at a time, in order."""
    while True:
        func, args = _tasks.get()
        try:
            func(*args)
        except Exception:
            logger.exception("Error while running a Discord IPC task")


def _submit(func, *args) -> None:
    _tasks.put((func, args))


CONNECT_TIMEOUT = 10


def _close_connection() -> None:
    """Close the previous connection, if any, before making a new one"""
    writer = rpc.sock_writer
    rpc.sock_writer = None
    if writer is None or rpc.loop.is_closed():
        return
    try:
        writer.close()
        rpc.loop.run_until_complete(writer.wait_closed())
    except Exception:
        pass


def _connect() -> bool:
    """Connect to Discord Rich Presence IPC.

    Attempts to establish a connection to Discord's IPC server for
    Rich Presence functionality.

    Returns:
        bool: True if connection successful, False otherwise
    """
    global state
    global _client_rejected

    if not has_pypresence or _client_rejected:
        return False

    try:
        _close_connection()
        if rpc.loop.is_closed():
            rpc.update_event_loop(asyncio.new_event_loop())
        # Discord sometimes never answers a new connection, and pypresence's
        # own connect() would then wait forever and hold up every later update
        rpc.loop.run_until_complete(
            asyncio.wait_for(rpc.handshake(), CONNECT_TIMEOUT)
        )
    except pypresence.exceptions.InvalidID:
        logger.warning("Discord rejected the client ID, disabling Rich Presence")
        _client_rejected = True
        state = State.DISCONNECTED
        return False
    except Exception:
        logger.debug(
            "Can't connect to discord IPC; usually means that the RPC server is closed."
        )
        state = State.DISCONNECTED
        return False
    else:
        logger.info("Connected to discord IPC")
        state = State.IDLE
        return True


def _disconnect() -> bool:
    """Disconnect from Discord Rich Presence IPC.

    Closes the connection to Discord's IPC server and updates the state.

    Returns:
        bool: True if disconnection successful, False otherwise
    """
    global state

    if not has_pypresence:
        return False

    try:
        rpc.close()
    except Exception:
        logger.debug("Can't disconnect from discord IPC")
        return False
    else:
        logger.info("Disconnected from discord IPC")
        state = State.DISCONNECTED
        return True


def _fit(text: str) -> str:
    """Discord rejects the whole update when a text is shorter than 2 or
    longer than 128 characters, and the previous song stays shown"""
    # Discord counts UTF-16 units, so an emoji counts as two
    if len(text.encode("utf-16-le")) > 256:
        while len(text.encode("utf-16-le")) > 254:
            text = text[:-1]
        text += "…"
    return text.ljust(2, "\u3000")


def _set_activity(track: Track | None = None, offset_ms: int = 0) -> None:
    """Set the Discord Rich Presence activity status.

    Updates Discord with the current playing track information and playback position.

    Args:
        track: The currently playing Track object, or None to clear activity
        offset_ms: Current playback position in milliseconds (default: 0)
    """
    global state
    global disconnect_thread

    if not has_pypresence:
        return

    if track is None:
        if state != State.DISCONNECTED:
            try:
                rpc.clear()
                state = State.IDLE
            except Exception:
                state = State.DISCONNECTED
        return

    if state == State.DISCONNECTED:
        if not _connect():
            return

    try:
        if track is not None:
            artists = (
                [artist.name for artist in track.artists if artist.name is not None]
                if track.artists
                else None
            )
            if artists is not None and len(artists) == 0:
                artists = None

            # Discord gives each line one link: the artists' goes to the first,
            # as does the small picture: their photo, or High Tide's logo
            first = next((a for a in track.artists or [] if a.name), None)
            photo = _artist_photo(first) if first else None
            links = {}
            if _has_links:
                links["details_url"] = f"{TIDAL_URL}/track/{track.id}"
                if track.album:
                    links["large_url"] = f"{TIDAL_URL}/album/{track.album.id}"
                if first:
                    links["state_url"] = f"{TIDAL_URL}/artist/{first.id}"
                if photo:
                    links["small_url"] = links["state_url"]

            rpc.update(
                activity_type=ActivityType.LISTENING,
                details=_fit(track.name or "Unknown Title"),
                state=_fit(", ".join(artists) if artists else "Unknown Artist"),
                large_image=track.album.image()
                if track.album
                else "hightide_x1024",
                large_text=_fit(track.album.name)
                if track.album and track.album.name
                else None,
                small_text=_fit(first.name) if photo else "High Tide",
                small_image=photo or "hightide_x1024",
                name=_fit(artists[0]) if artists else "High Tide",
                start=int(time.time() - offset_ms),
                end=int(
                    time.time() - offset_ms + track.duration
                ),
                **links,
            )
            state = State.PLAYING
    except pypresence.exceptions.ServerError as e:
        # Discord refused this update; the connection itself is still fine
        logger.warning(f"Discord refused the status update: {e}")
    except (pypresence.exceptions.PipeClosed, AssertionError) as e:
        if _connect():
            _set_activity(track, offset_ms)
        else:
            state = State.DISCONNECTED
            logger.debug(f"Connection with discord IPC lost: {e}")
    except Exception:
        state = State.DISCONNECTED
        logger.exception("Unknown error with discord IPC")


def connect() -> None:
    """Connect to Discord Rich Presence IPC in the background."""
    _submit(_connect)


def disconnect() -> None:
    """Disconnect from Discord Rich Presence IPC in the background."""
    _submit(_disconnect)


# Counts set_activity calls: a queued one replaced by a newer one is skipped, so
# skipping through songs fast sends Discord the last one, not every one (it limits
# how often the status may change)
_activity_count = 0


def _set_activity_if_newest(count: int, track, offset_ms: int) -> None:
    if count == _activity_count:
        _set_activity(track, offset_ms)


def set_activity(track: Track | None = None, offset_ms: int = 0) -> None:
    """Set the Discord Rich Presence activity status in the background.

    See _set_activity for details; this never blocks the caller.
    """
    global _activity_count
    _activity_count += 1
    _submit(_set_activity_if_newest, _activity_count, track, offset_ms)


if has_pypresence:
    rpc: Presence = Presence(client_id=1570037786474455050)
    threading.Thread(target=th_run_tasks, name="discord-rpc", daemon=True).start()
    connect()
