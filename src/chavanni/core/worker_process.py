"""Launch Python workers that wait on stdin until the parent has installed their limits."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager

if os.name == "nt":
    import pywintypes
    import win32api
    import win32con
    import win32job
    import win32process

    _JOB_FLAGS = (
        win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        | win32job.JOB_OBJECT_LIMIT_ACTIVE_PROCESS
        | win32job.JOB_OBJECT_LIMIT_PROCESS_MEMORY
        | win32job.JOB_OBJECT_LIMIT_PROCESS_TIME
    )
    _TICKS_PER_SECOND = 10_000_000


class WorkerLimitError(RuntimeError):
    """The operation must not proceed without mandatory worker limits."""


_LIMIT_ERROR = "Windows could not enforce the worker's memory and CPU limits. The operation was refused."


def _assign_windows_job(stack: ExitStack, pid: int, memory_bytes: int, cpu_seconds: int) -> None:
    try:
        job = win32job.CreateJobObject(None, "")
        stack.callback(job.Close)
        info = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        info["BasicLimitInformation"].update(
            LimitFlags=_JOB_FLAGS,
            ActiveProcessLimit=1,
            PerProcessUserTimeLimit=cpu_seconds * _TICKS_PER_SECOND,
        )
        info["ProcessMemoryLimit"] = memory_bytes
        win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, info)
        access = win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE | win32con.PROCESS_QUERY_INFORMATION
        process = win32api.OpenProcess(access, False, pid)
        try:
            win32job.AssignProcessToJobObject(job, process)
            if not win32job.IsProcessInJob(process, job):
                raise WorkerLimitError(_LIMIT_ERROR)
        finally:
            process.Close()
    except (pywintypes.error, OSError, OverflowError, ValueError) as exc:
        raise WorkerLimitError(_LIMIT_ERROR) from exc


def verify_windows_limits(memory_bytes: int, cpu_seconds: int) -> None:
    """Check the actual interpreter's innermost job before loading a parser or Wasmtime."""
    try:
        info = win32job.QueryInformationJobObject(None, win32job.JobObjectExtendedLimitInformation)
    except pywintypes.error as exc:
        raise WorkerLimitError(_LIMIT_ERROR) from exc
    limits = info["BasicLimitInformation"]
    if not (
        limits["LimitFlags"] & _JOB_FLAGS == _JOB_FLAGS
        and limits["ActiveProcessLimit"] == 1
        and 0 < limits["PerProcessUserTimeLimit"] <= cpu_seconds * _TICKS_PER_SECOND
        and 0 < info["ProcessMemoryLimit"] <= memory_bytes
    ):
        raise WorkerLimitError(_LIMIT_ERROR)


def windows_process_usage(pid: int) -> tuple[int | None, int | None]:
    """Working-set bytes and whole user CPU seconds. Windows checks job time only periodically."""
    try:
        process = win32api.OpenProcess(win32con.PROCESS_QUERY_INFORMATION | win32con.PROCESS_VM_READ, False, pid)
        try:
            rss = win32process.GetProcessMemoryInfo(process)["WorkingSetSize"]
            user_time = win32process.GetProcessTimes(process)["UserTime"]
            return rss, user_time // _TICKS_PER_SECOND
        finally:
            process.Close()
    except pywintypes.error:
        return None, None  # The process can exit between the watchdog's poll and this query.


@contextmanager
def start_worker(
    args: list[str],
    *,
    env: dict[str, str],
    memory_bytes: int,
    cpu_seconds: int,
    stderr: int,
    start_new_session: bool = False,
) -> Iterator[subprocess.Popen[bytes]]:
    executable = sys.executable
    if os.name == "nt":
        try:
            env = {**env, "SYSTEMROOT": win32api.GetWindowsDirectory()}
        except pywintypes.error as exc:
            raise WorkerLimitError("Windows could not prepare the worker environment.") from exc
        # As in multiprocessing.popen_spawn_win32, avoid the venv redirector. Its child
        # could start before assignment, leaving the job attached only to the redirector.
        if os.path.normcase(sys.executable) != os.path.normcase(sys._base_executable):
            executable = sys._base_executable
            env["__PYVENV_LAUNCHER__"] = sys.executable
    with subprocess.Popen(
        [executable, *args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=stderr,
        env=env,
        close_fds=True,
        start_new_session=start_new_session and os.name != "nt",
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    ) as proc:
        try:
            with ExitStack() as stack:
                if os.name == "nt":
                    _assign_windows_job(stack, proc.pid, memory_bytes, cpu_seconds)
                yield proc
        finally:
            # Also reap a child that was never assigned or never received its stdin frame.
            if proc.poll() is None:
                proc.kill()
