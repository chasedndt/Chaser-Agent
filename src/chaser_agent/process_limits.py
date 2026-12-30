"""Put a process and its children under a memory ceiling, or put one process ahead of background work.

A runaway agent, tool or test should fail alone rather than exhaust the machine. On
Windows this uses a job object, which child processes join automatically. Elsewhere
it sets the address-space limit, which children inherit.

    python -m chaser_agent.process_limits --process-mb 2048 --total-mb 4096 -- command args
"""

from __future__ import annotations

import argparse
import ctypes
import os
import signal
import subprocess
import sys
from ctypes import wintypes

LIMIT_PROCESS_MEMORY = 0x100
LIMIT_JOB_MEMORY = 0x200
LIMIT_BREAKAWAY_OK = 0x800
LIMIT_KILL_ON_JOB_CLOSE = 0x2000
EXTENDED_LIMIT_INFORMATION = 9
QUERY_LIMITED_INFORMATION = 0x1000
SYNCHRONIZE = 0x100000
# For a program someone is waiting for, which needs the processor only for a moment. At normal priority a search with two seconds of work waited 45 for
# its turn behind other programs. The work is the same either way, only the order changes. Windows doesn't pass this on, so each such program is given it.
# One started through a launcher, as a virtual environment's python.exe is, has to call go_ahead() itself.
AHEAD = getattr(subprocess, "ABOVE_NORMAL_PRIORITY_CLASS", 0)
_held_jobs: list[object] = []
_held_ancestors: list[int] = []


class _BasicLimits(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_longlong),
        ("PerJobUserTimeLimit", ctypes.c_longlong),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _IoCounters(ctypes.Structure):
    _fields_ = [(name, ctypes.c_ulonglong) for name in ("Read", "Write", "Other", "ReadBytes", "WriteBytes", "OtherBytes")]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimits),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def _limit_windows(process_mb: int, total_mb: int) -> None:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        raise OSError(ctypes.get_last_error(), "A memory-limit job could not be created")
    limits = _ExtendedLimits()
    limits.BasicLimitInformation.LimitFlags = LIMIT_PROCESS_MEMORY | LIMIT_JOB_MEMORY
    limits.ProcessMemoryLimit = process_mb * 1024 * 1024
    limits.JobMemoryLimit = total_mb * 1024 * 1024
    if not kernel32.SetInformationJobObject(job, EXTENDED_LIMIT_INFORMATION, ctypes.byref(limits), ctypes.sizeof(limits)):
        raise OSError(ctypes.get_last_error(), "The memory limit could not be set")
    if not kernel32.AssignProcessToJobObject(job, kernel32.GetCurrentProcess()):
        raise OSError(ctypes.get_last_error(), "This process could not join the memory-limit job")
    # Closing the last handle would end the job's limits, so it is held for the process's life.
    _held_jobs.append(job)


class ProcessTree:
    """One command and everything it starts, so all of it can be ended together.

    On Windows this is a job object, which child processes join by themselves. It never goes by parent process
    numbers: Windows reuses those, so a kill by number can hit a program that has nothing to do with the command.
    If this process is itself killed first, Windows ends the command too, so nothing keeps running for nobody.
    Elsewhere it is the command's own process group (start it with start_new_session=True)."""

    def __init__(self, process: subprocess.Popen) -> None:
        self._process, self._job, self._kernel32 = process, None, None
        if os.name == "nt":
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateJobObjectW.restype = wintypes.HANDLE
            kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
            kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
            kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
            kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            self._kernel32, self._job = kernel32, kernel32.CreateJobObjectW(None, None)
            self._allow(LIMIT_KILL_ON_JOB_CLOSE | LIMIT_BREAKAWAY_OK)
            if self._job and not kernel32.AssignProcessToJobObject(self._job, int(process._handle)):
                self.close()  # It ended already, or can't be grouped: ending the command alone still works.

    def end(self) -> None:
        if self._job:
            self._kernel32.TerminateJobObject(self._job, 1)
        elif os.name != "nt":
            try:
                os.killpg(self._process.pid, signal.SIGKILL)
            except OSError:
                pass
        self._process.kill()

    def _allow(self, flags: int) -> None:
        if self._job:
            limits = _ExtendedLimits()
            limits.BasicLimitInformation.LimitFlags = flags
            self._kernel32.SetInformationJobObject(self._job, EXTENDED_LIMIT_INFORMATION, ctypes.byref(limits), ctypes.sizeof(limits))

    def close(self) -> None:
        """The command has finished. Anything it meant to leave running, such as a server other programs share, carries on."""
        if self._job:
            self._allow(0)
            self._kernel32.CloseHandle(self._job)
            self._job = None


def hold_ancestors() -> int:
    """Keep the process numbers of the programs that started this one from being used again while it runs. Returns how many.

    Windows gives a finished program's number to the next one that starts. "Kill this and everything it started", as in a time
    limit in Git Bash or taskkill /T, goes by those numbers alone, so a service whose launcher had finished was killed along
    with whichever program had the launcher's old number. While a finished process is held open its number stays taken, and
    it isn't listed any more, so no kill can pass through it."""
    if os.name != "nt" or _held_ancestors:
        return len(_held_ancestors)
    kernel32, ntdll = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.WinDLL("ntdll")
    kernel32.GetCurrentProcess.restype = kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE, *[ctypes.POINTER(ctypes.c_ulonglong)] * 4]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    ntdll.NtQueryInformationProcess.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.ULONG, ctypes.c_void_p]

    def parent_and_start(process: int) -> tuple[int, int]:
        basic, times = (ctypes.c_size_t * 6)(), [ctypes.c_ulonglong() for _ in range(4)]
        if ntdll.NtQueryInformationProcess(process, 0, basic, ctypes.sizeof(basic), None):
            return 0, 0
        kernel32.GetProcessTimes(process, *[ctypes.byref(value) for value in times])
        return basic[5], times[0].value

    parent, started = parent_and_start(kernel32.GetCurrentProcess())
    while parent and len(_held_ancestors) < 32:
        process = kernel32.OpenProcess(SYNCHRONIZE | QUERY_LIMITED_INFORMATION, False, parent)
        if not process:
            break
        parent, its_start = parent_and_start(process)
        if not its_start or its_start > started:  # The number already belongs to a newer program.
            kernel32.CloseHandle(process)
            break
        _held_ancestors.append(process)
        started = its_start
    return len(_held_ancestors)


def go_ahead() -> bool:
    """Put this process ahead of background work. Task Scheduler starts programs below normal unless told otherwise, and what they start is below normal too."""
    if os.name != "nt":
        return False
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    kernel32.SetPriorityClass.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    return bool(kernel32.SetPriorityClass(kernel32.GetCurrentProcess(), AHEAD))


def limit_memory(*, process_mb: int, total_mb: int | None = None) -> None:
    """Cap this process and every child it starts. Allocations beyond the cap fail."""
    if process_mb <= 0:
        raise ValueError("A memory limit must be positive")
    total = total_mb or process_mb
    if os.name == "nt":
        _limit_windows(process_mb, total)
        return
    import resource

    resource.setrlimit(resource.RLIMIT_AS, (process_mb * 1024 * 1024, process_mb * 1024 * 1024))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--process-mb", type=int, required=True)
    parser.add_argument("--total-mb", type=int)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("Name a command after --")
    limit_memory(process_mb=args.process_mb, total_mb=args.total_mb)
    return subprocess.run(command, check=False).returncode


if __name__ == "__main__":
    sys.exit(main())
