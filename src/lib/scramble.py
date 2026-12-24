# scramble.py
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

"""Scrambles the songs in the music cache, so only High Tide can play them, like
TIDAL's own apps keep their downloads.

Each file is AES-256 in counter mode, which can be read from any position (for
seeking), with a key made for this install and kept in the keyring next to the
TIDAL login. The cipher is OpenSSL's, which is in every runtime High Tide runs on.
"""

import ctypes
import ctypes.util
import logging
import os
import secrets
import threading
from pathlib import Path

import gi

gi.require_version("Secret", "1")
from gi.repository import Secret  # noqa: E402

logger = logging.getLogger(__name__)

MAGIC = b"HTSCRAM1"
# Their own ending, so an older High Tide doesn't take them for music files it
# can play: it doesn't find them and streams the song instead
SUFFIX = ".scrambled"
HEADER = len(MAGIC) + 16  # then the starting counter (IV)

_schema = Secret.Schema.new(
    "io.github.nokse22.high-tide.music-key",
    Secret.SchemaFlags.NONE,
    {"purpose": Secret.SchemaAttributeType.STRING},
)
_attributes = {"purpose": "music-cache"}

_key: bytes | None = None
_key_lock = threading.Lock()
_crypto = None


def _lib():
    global _crypto
    if _crypto is None:
        name = ctypes.util.find_library("crypto") or "libcrypto.so.3"
        lib = ctypes.CDLL(name)
        lib.EVP_CIPHER_CTX_new.restype = ctypes.c_void_p
        lib.EVP_CIPHER_CTX_free.argtypes = [ctypes.c_void_p]
        lib.EVP_aes_256_ctr.restype = ctypes.c_void_p
        lib.EVP_EncryptInit_ex.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
            ctypes.c_char_p, ctypes.c_char_p,
        ]
        lib.EVP_EncryptUpdate.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.POINTER(ctypes.c_int),
            ctypes.c_char_p, ctypes.c_int,
        ]
        _crypto = lib
    return _crypto


def key() -> bytes:
    """This install's key, made the first time"""
    global _key
    with _key_lock:
        if _key is None:
            stored = Secret.password_lookup_sync(_schema, _attributes, None)
            if stored:
                _key = bytes.fromhex(stored)
            else:
                new = secrets.token_bytes(32)
                Secret.password_store_sync(
                    _schema, _attributes, Secret.COLLECTION_DEFAULT,
                    "High Tide music cache key", new.hex(), None,
                )
                _key = new
        return _key


def _counter_at(iv: bytes, offset: int) -> bytes:
    block = (int.from_bytes(iv, "big") + offset // 16) % (1 << 128)
    return block.to_bytes(16, "big")


def _xor(iv: bytes, offset: int, data: bytes) -> bytes:
    """Encrypt or decrypt (the same in counter mode) data found at offset"""
    if not data:
        return data
    lib = _lib()
    ctx = lib.EVP_CIPHER_CTX_new()
    try:
        lib.EVP_EncryptInit_ex(ctx, lib.EVP_aes_256_ctr(), None, key(), _counter_at(iv, offset))
        skip = offset % 16
        source = bytes(skip) + data
        out = ctypes.create_string_buffer(len(source) + 16)
        out_len = ctypes.c_int(0)
        lib.EVP_EncryptUpdate(ctx, out, ctypes.byref(out_len), source, len(source))
        return out.raw[skip : out_len.value]
    finally:
        lib.EVP_CIPHER_CTX_free(ctx)


def cache_file(track_id, quality) -> Path:
    """The music cache file of a song in a quality"""
    from . import utils

    return utils.MUSIC_DIR / f"{track_id}_{quality}{SUFFIX}"


def is_scrambled(path: Path) -> bool:
    try:
        with open(path, "rb") as f:
            return f.read(len(MAGIC)) == MAGIC
    except OSError:
        return False


def scramble_file(source: Path, target: Path) -> None:
    """Write a scrambled copy of source to target"""
    iv = secrets.token_bytes(16)
    tmp = target.with_name(target.name + ".part")
    with open(source, "rb") as src, open(tmp, "wb") as out:
        out.write(MAGIC + iv)
        offset = 0
        while chunk := src.read(1 << 20):
            out.write(_xor(iv, offset, chunk))
            offset += len(chunk)
    os.replace(tmp, target)


def unscramble_file(source: Path, target: Path) -> None:
    """Write a plain copy of a scrambled file to target (e.g. for ffmpeg)"""
    with ScrambledReader(source) as reader, open(target, "wb") as out:
        while chunk := reader.read(1 << 20):
            out.write(chunk)


class ScrambledReader:
    """Reads a scrambled file as the plain one, from any position"""

    def __init__(self, path: Path) -> None:
        self.file = open(path, "rb")
        header = self.file.read(HEADER)
        if header[: len(MAGIC)] != MAGIC:
            self.file.close()
            raise ValueError(f"{path} isn't scrambled")
        self.iv = header[len(MAGIC):]
        self.size = os.fstat(self.file.fileno()).st_size - HEADER
        self.position = 0

    def seek(self, position: int) -> None:
        self.position = max(0, min(position, self.size))

    def read(self, length: int) -> bytes:
        self.file.seek(HEADER + self.position)
        data = self.file.read(length)
        plain = _xor(self.iv, self.position, data)
        self.position += len(data)
        return plain

    def close(self) -> None:
        self.file.close()

    def __enter__(self):
        return self

    def __exit__(self, *args) -> None:
        self.close()


# How a song file starts: FLAC (or tags before one), or MP4, whose first box is
# named from the 5th byte (ftyp, or another for a stream's pieces)
_AUDIO_STARTS = (b"fLaC", b"ID3", b"OggS")
_MP4_BOXES = (b"ftyp", b"styp", b"moov", b"moof", b"free", b"skip", b"mdat", b"wide")


def unlocks(path: Path) -> bool:
    """Whether this install's key unlocks a scrambled file"""
    with ScrambledReader(path) as reader:
        head = reader.read(16)
    if len(head) < 8:
        # Too short to tell
        return True
    return head.startswith(_AUDIO_STARTS) or head[4:8] in _MP4_BOXES


def remove_locked(music_dir: Path) -> int:
    """Delete the songs scrambled with a key that is gone: they can never be
    played again and only take up space. Log Out removed the key before 1.15.1,
    and a new one was made at the next start. Returns how many were deleted."""
    removed = 0
    for path in music_dir.glob(f"*{SUFFIX}"):
        try:
            if not unlocks(path):
                path.unlink()
                removed += 1
        except (OSError, ValueError):
            continue
    if removed:
        logger.warning(f"Deleted {removed} cached songs scrambled with a lost key")
    return removed


def scramble_cache(music_dir: Path) -> None:
    """Scramble the songs cached before the cache was scrambled, in the background"""
    from . import utils

    done = 0
    for path in sorted(music_dir.glob("*.m4a")):
        if not utils.is_song_file(path.name):
            continue
        try:
            if is_scrambled(path):
                os.replace(path, path.with_suffix(SUFFIX))
            else:
                scramble_file(path, path.with_suffix(SUFFIX))
                path.unlink()
            done += 1
        except Exception:
            logger.exception(f"Couldn't scramble {path.name}")
            path.with_suffix(SUFFIX + ".part").unlink(missing_ok=True)
    if done:
        logger.info(f"Scrambled {done} songs cached before")
