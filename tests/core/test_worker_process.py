"""Windows Job Object limits on workers, tested without any parser or plugin runtime."""

from __future__ import annotations

import os
import subprocess

import pytest

from chavanni.core.worker_process import (
    WorkerLimitError,
    start_worker,
    verify_windows_limits,
)

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Job Objects are Windows only")

MEMORY = 200 * 1024 * 1024


def _run(code: str, *, memory: int = MEMORY, cpu: int = 30, timeout: float = 30) -> tuple[bytes, int]:
    with start_worker(
        ["-P", "-B", "-c", code],
        env=dict(os.environ),
        memory_bytes=memory,
        cpu_seconds=cpu,
        stderr=subprocess.DEVNULL,
    ) as proc:
        out, _ = proc.communicate(timeout=timeout)
        return out, proc.returncode


def test_worker_runs_in_a_job_with_the_requested_limits() -> None:
    code = (
        "from chavanni.core.worker_process import verify_windows_limits; "
        f"verify_windows_limits({MEMORY}, 30); print('limited')"
    )
    assert _run(code) == (b"limited\r\n", 0)


def test_a_worker_over_its_memory_limit_is_refused_memory() -> None:
    code = "\n".join(
        [
            "try:",
            "    bytearray(600 * 1024 * 1024)",
            "    print('allocated')",
            "except MemoryError:",
            "    print('refused')",
        ]
    )
    assert _run(code)[0].strip() == b"refused"


def test_leaving_the_block_kills_a_worker_that_never_finishes() -> None:
    with start_worker(
        ["-P", "-B", "-c", "import time; time.sleep(60)"],
        env=dict(os.environ),
        memory_bytes=MEMORY,
        cpu_seconds=30,
        stderr=subprocess.DEVNULL,
    ) as proc:
        assert proc.poll() is None
    assert proc.poll() is not None


def test_an_unlimited_process_does_not_pass_verification() -> None:
    with pytest.raises(WorkerLimitError):
        verify_windows_limits(MEMORY, 30)
