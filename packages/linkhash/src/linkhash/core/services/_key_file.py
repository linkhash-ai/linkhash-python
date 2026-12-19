"""An instance's key, in a file only its owner can read: made here on first use, and never sent anywhere.

    {"seed": "<hex>", "next": "<hex, only while a rotation is under way>"}

This is the one file the client writes. The engine certifies an instance's key for a few days and the instance
replaces it before that runs out, so the key can't be a setting the developer writes once: the file is where the
instance keeps it. One file is one instance: two processes never share one (the engine would see one key in two
places, and say so to its people).

A change to the file is made whole or not at all: written beside it, flushed to the disk, then moved into its place,
and the folder flushed too, so a crash or a power cut leaves the old file or the new one, never half of one. Each
read-then-write (making the key, starting a rotation, finishing one) is done by one thread of one process at a time,
under a lock file beside it (<name>.lock; this process's own lock where the system has no file locks), so two that
start together make one key, not two.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import threading
from collections.abc import Iterator
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ._instance_keys import InstanceKey

try:  # file locks between processes: POSIX's; elsewhere this process's own lock is all there is
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]

log = logging.getLogger("linkhash.core")

RAW = (serialization.Encoding.Raw, serialization.PublicFormat.Raw)
_changing = threading.RLock()  # one change to any key file at a time, in this process


def public_hex(key: InstanceKey) -> str:
    """Return a key's public half, 32 bytes in hex: what is given to whoever must know the key.

    Args:
        key: The key.
    """
    return key.public_key().public_bytes(*RAW).hex()


class KeyFile:
    """The instance's keys in one file, the default store of an instance's keys.

    Args:
        path: The file. Made, with its folder, on first use; readable by its owner only.
    """

    def __init__(self, path: str | os.PathLike) -> None:
        self.path = Path(path)

    @property
    def name(self) -> str:
        """What the instance's requests are numbered under: the file, wherever it is named from."""
        return str(self.path.expanduser().resolve())

    def _read(self) -> dict:
        """What the file holds; {} when there is none yet. Raises ValueError, naming the file and never its
        contents, for one that isn't a key file: it is left as it is, not written over."""
        try:
            text = self.path.read_text()
        except FileNotFoundError:
            return {}
        try:
            data = json.loads(text)
        except ValueError:
            data = None
        if not isinstance(data, dict) or not all(_is_seed(data[k]) for k in ("seed", "next") if k in data):
            raise ValueError(f"{self.path}: not an instance's key file (it is left as it is)")
        return data

    def _write(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(self.path.suffix + ".new")
        # Made afresh, by this writer alone: one left by a write that stopped part way is removed first, and a link
        # put in its place is never followed (the key never goes where the link points).
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NO_FOLLOW, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(data, f)
            f.flush()
            os.fsync(f.fileno())  # on the disk before it takes the old file's place
        os.replace(temporary, self.path)
        _flush_folder(self.path.parent)

    @contextlib.contextmanager
    def _change(self) -> Iterator[None]:
        """Held for one read-then-write of the file: by one thread of this process, and one process, at a time."""
        with _changing:
            if fcntl is None:
                yield
                return
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(self.path.with_suffix(self.path.suffix + ".lock"), os.O_WRONLY | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                yield
            finally:
                os.close(fd)  # closing it lets the lock go

    def key(self) -> Ed25519PrivateKey:
        """Return the instance's key, made on first use."""
        data = self._read()
        if "seed" not in data:
            with self._change():
                data = self._read()  # another may have made it while this one waited
                if "seed" not in data:
                    data["seed"] = os.urandom(32).hex()
                    self._write(data)
                    log.info("made this instance's key, kept in %s", self.path)
        return Ed25519PrivateKey.from_private_bytes(bytes.fromhex(data["seed"]))

    def next_key(self) -> Ed25519PrivateKey:
        """Return the key a replacement is moving to: kept in the file before the engine is asked, so that a
        replacement the engine made and this side didn't hear of can be finished."""
        data = self._read()
        if "next" not in data:
            with self._change():
                data = self._read()
                if "next" not in data:
                    data["next"] = os.urandom(32).hex()
                    self._write(data)
        return Ed25519PrivateKey.from_private_bytes(bytes.fromhex(data["next"]))

    def has_next(self) -> bool:
        """Return whether a key replacement is under way."""
        return "next" in self._read()

    def promote(self) -> None:
        """Make the next key the instance's key: the replacement is done. Done already, it changes nothing."""
        with self._change():
            data = self._read()
            if "next" in data:
                self._write({"seed": data["next"]})
                log.info("this instance's key in %s was replaced by the one its rotation moved to", self.path)


_NO_FOLLOW = getattr(os, "O_NOFOLLOW", 0)  # none on Windows, where O_EXCL alone refuses what is there


def _is_seed(value: object) -> bool:
    """Whether value is a key as the file keeps one: 32 bytes, in hex."""
    if not isinstance(value, str) or len(value) != 64:
        return False
    try:
        bytes.fromhex(value)
    except ValueError:
        return False
    return True


def _flush_folder(folder: Path) -> None:
    """The folder's own record of a file moved into it, on the disk too. Where a folder can't be opened or flushed
    (Windows, some network file systems) the move stands as the system made it."""
    try:
        fd = os.open(folder, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)
