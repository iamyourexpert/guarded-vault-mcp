"""Private files in the state folder, and one lock for all servers that use the same vault."""

from __future__ import annotations

import contextlib
import os
import time
from pathlib import Path
from typing import Iterator

_WAIT = 20.0                # seconds


def private_folder(folder: Path) -> Path:
    """Make the folder, and each one above it that is not there, for the owner only."""
    if not folder.is_dir():
        private_folder(folder.parent)
        folder.mkdir(exist_ok=True, mode=0o700)
    return folder


def private_open(path: Path, flags: int) -> int:
    """An opener for open(): only the owner of the file can read it."""
    return os.open(path, flags, 0o600)


def write_private(path: Path, text: str) -> None:
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8", newline="", opener=private_open) as f:
            f.write(text)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _try_lock(fd: int) -> bool:
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


@contextlib.contextmanager
def one_server(folder: Path) -> Iterator[None]:
    """Two servers for one vault, for example from two apps, take turns. Closing the file ends the lock, also after a crash."""
    fd = os.open(private_folder(folder) / "lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        until = time.monotonic() + _WAIT
        while not _try_lock(fd):
            if time.monotonic() > until:
                raise TimeoutError
            time.sleep(0.02)
        yield
    finally:
        os.close(fd)
