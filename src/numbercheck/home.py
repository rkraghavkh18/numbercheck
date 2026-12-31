"""The folder where NumberCheck keeps files: ~/.numbercheck, or NUMBERCHECK_HOME."""

from __future__ import annotations

import os
import shutil
import signal
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path

_READING = "reading-"


def root() -> Path:
    """Only the owner may look inside."""
    path = Path(os.environ.get("NUMBERCHECK_HOME") or Path.home() / ".numbercheck")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


def lock(handle: int, wait: bool = True) -> bool:
    """Lock an open file or folder until it is closed, also by the end of the program. Without
    `wait`, the answer is no when another program holds the lock."""
    try:
        import fcntl
    except ImportError:  # Windows has no fcntl
        return True
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
    except BlockingIOError:
        return False
    return True


@contextmanager
def reading_folder() -> Iterator[Path]:
    """A folder for the copies that are needed while one file is read, and gone afterwards. It is
    locked as long as this program works in it. So the next program can tell what one that was
    stopped has left behind."""
    try:
        clear()
        folder = Path(tempfile.mkdtemp(dir=root(), prefix=_READING))
    except OSError:  # as in a container where only the system's temporary folder can be written
        folder = Path(tempfile.mkdtemp(prefix="numbercheck-"))
    handle = None if os.name == "nt" else os.open(folder, os.O_RDONLY)
    try:
        if handle is not None:
            lock(handle)
        with _ending_cleanly():
            yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)
        if handle is not None:
            os.close(handle)


@contextmanager
def _ending_cleanly() -> Iterator[None]:
    """A closed terminal or a `kill` ends the program like any other end, so that what is open is
    also removed. Only the main thread can arrange this; `clear` is there for the rest."""

    def stop(number: int, frame: object) -> None:
        sys.exit(128 + number)

    known = [getattr(signal, n) for n in ("SIGTERM", "SIGHUP") if hasattr(signal, n)]
    # a signal that is ignored stays ignored, as after `nohup`
    mine = [n for n in known if signal.getsignal(n) == signal.SIG_DFL]
    if threading.current_thread() is not threading.main_thread():
        mine = []
    for number in mine:
        signal.signal(number, stop)
    try:
        yield
    finally:
        for number in mine:
            signal.signal(number, signal.SIG_DFL)


def clear() -> None:
    """Remove what programs that were stopped while reading have left."""
    for folder in root().glob(f"{_READING}*"):
        with suppress(FileNotFoundError):  # its program has just finished with it
            if _left_behind(folder):
                shutil.rmtree(folder, ignore_errors=True)


def _left_behind(folder: Path) -> bool:
    if os.name == "nt":  # a folder can't be locked there, but no file takes an hour to read
        return time.time() - folder.stat().st_mtime > 3600
    handle = os.open(folder, os.O_RDONLY)
    try:
        # an empty one may have been made this moment, and is not locked yet
        return lock(handle, wait=False) and any(folder.iterdir())
    finally:
        os.close(handle)
