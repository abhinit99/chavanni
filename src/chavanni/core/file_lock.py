"""Process locks held on dedicated, otherwise unused files until release or close."""

from __future__ import annotations

import os

if os.name == "nt":
    import msvcrt

    import pywintypes
    import win32con
    import win32file
    import winerror
else:
    import fcntl


def acquire(fd: int, *, exclusive: bool = True, blocking: bool = False) -> None:
    if os.name != "nt":
        mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
        fcntl.flock(fd, mode if blocking else mode | fcntl.LOCK_NB)
        return
    flags = win32con.LOCKFILE_EXCLUSIVE_LOCK if exclusive else 0
    if not blocking:
        flags |= win32con.LOCKFILE_FAIL_IMMEDIATELY
    # Lock byte zero even on an empty file, independently of the append position.
    try:
        win32file.LockFileEx(msvcrt.get_osfhandle(fd), flags, 1, 0, pywintypes.OVERLAPPED())
    except pywintypes.error as exc:
        if exc.winerror == winerror.ERROR_LOCK_VIOLATION:
            raise BlockingIOError(exc.strerror) from exc
        raise OSError(None, exc.strerror, None, exc.winerror) from exc


def release(fd: int) -> None:
    if os.name != "nt":
        fcntl.flock(fd, fcntl.LOCK_UN)
        return
    try:
        win32file.UnlockFileEx(msvcrt.get_osfhandle(fd), 1, 0, pywintypes.OVERLAPPED())
    except pywintypes.error as exc:
        raise OSError(None, exc.strerror, None, exc.winerror) from exc


def convert(fd: int, *, exclusive: bool) -> None:
    """Change a database lock under the restore mutex, retaining a reader on failed upgrade."""
    if os.name == "nt":
        # Unlike flock, LockFileEx cannot replace an existing shared lock.
        release(fd)
    try:
        acquire(fd, exclusive=exclusive, blocking=not exclusive)
    except OSError:
        if exclusive:
            # A failed flock upgrade can also drop the original lock.
            acquire(fd, exclusive=False, blocking=True)
        raise
