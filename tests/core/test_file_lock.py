"""The process-lock helper behaves the same with flock on Unix and LockFileEx on Windows."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from chavanni.core import file_lock


@contextmanager
def _descriptor(path: Path) -> Iterator[int]:
    # A fresh descriptor, as each process or caller would get.
    fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0))
    try:
        yield fd
    finally:
        os.close(fd)


@pytest.fixture
def lock_path(tmp_path: Path) -> Path:
    return tmp_path / "x.lock"


def test_shared_locks_coexist_and_block_an_exclusive_one(lock_path: Path) -> None:
    with _descriptor(lock_path) as a, _descriptor(lock_path) as b, _descriptor(lock_path) as c:
        file_lock.acquire(a, exclusive=False)
        file_lock.acquire(b, exclusive=False)
        with pytest.raises(BlockingIOError):
            file_lock.acquire(c)
        file_lock.release(a)
        file_lock.release(b)
        file_lock.acquire(c)


def test_convert_upgrades_a_sole_reader_and_downgrades_back(lock_path: Path) -> None:
    with _descriptor(lock_path) as a, _descriptor(lock_path) as b:
        file_lock.acquire(a, exclusive=False)
        file_lock.convert(a, exclusive=True)
        with pytest.raises(BlockingIOError):
            file_lock.acquire(b, exclusive=False)
        file_lock.convert(a, exclusive=False)
        file_lock.acquire(b, exclusive=False)


def test_a_failed_upgrade_keeps_the_original_shared_lock(lock_path: Path) -> None:
    with _descriptor(lock_path) as a, _descriptor(lock_path) as b, _descriptor(lock_path) as c:
        file_lock.acquire(a, exclusive=False)
        file_lock.acquire(b, exclusive=False)
        with pytest.raises(BlockingIOError):
            file_lock.convert(a, exclusive=True)
        file_lock.release(b)
        # `a` must still be a reader, so nobody else can take the lock exclusively.
        with pytest.raises(BlockingIOError):
            file_lock.acquire(c)


def test_a_lock_held_by_another_process_is_refused_until_it_exits(lock_path: Path) -> None:
    code = (
        "import os, sys\n"
        "from chavanni.core import file_lock\n"
        "fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT | getattr(os, 'O_BINARY', 0))\n"
        "file_lock.acquire(fd)\n"
        "print('locked', flush=True)\n"
        "sys.stdin.read()\n"
    )
    holder = subprocess.Popen(
        [sys.executable, "-c", code, str(lock_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None and holder.stdin is not None
        assert holder.stdout.readline().strip() == "locked"
        with _descriptor(lock_path) as fd:
            with pytest.raises(BlockingIOError):
                file_lock.acquire(fd, exclusive=False)
            holder.stdin.close()
            holder.wait(timeout=30)
            file_lock.acquire(fd)
    finally:
        holder.kill()
        holder.wait()
        for stream in (holder.stdin, holder.stdout):
            if stream:
                stream.close()
