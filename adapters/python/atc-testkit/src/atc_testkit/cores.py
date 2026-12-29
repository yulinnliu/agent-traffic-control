"""Windows may hold a process to the efficiency cores; a run's processes opt out (docs/TESTKIT.md § Processor use)."""
from __future__ import annotations

from collections.abc import Iterable
import contextlib
import ctypes
import os
import threading
import time

POWER_THROTTLING = 4  # ProcessPowerThrottling
EXECUTION_SPEED = 1
NORMAL, BELOW_NORMAL = 0x20, 0x4000
SET_INFORMATION = 0x0200  # PROCESS_SET_INFORMATION
QUERY_LIMITED = 0x1000  # PROCESS_QUERY_LIMITED_INFORMATION
CURRENT_PROCESS = -1  # the pseudo-handle GetCurrentProcess returns
PROCESS_ID_LIST = 3  # JobObjectBasicProcessIdList
COMPLETION_PORT = 7  # JobObjectAssociateCompletionPortInformation
NEW_PROCESS = 6  # JOB_OBJECT_MSG_NEW_PROCESS
WAIT_TIMEOUT = 258
SWEEP_SECONDS = 0.5
LISTED_MOST = 4096


def claim() -> bool:
    """Opt this process out of execution-speed throttling, and lower a ``Normal`` priority to ``BelowNormal``;
    whether the opt-out was accepted. Nothing changes outside Windows, and a failed call is ignored."""
    if os.name != "nt":
        return False
    from ctypes import wintypes
    try:
        kernel = _kernel()  # binds the declaration first: without it the priority stays too
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        kernel.GetPriorityClass.argtypes = [wintypes.HANDLE]
        kernel.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        process = kernel.GetCurrentProcess()
        if kernel.GetPriorityClass(process) == NORMAL:
            kernel.SetPriorityClass(process, BELOW_NORMAL)
        return _opt_out(kernel, process)
    except (OSError, AttributeError):
        return False


class _Throttling(ctypes.Structure):
    _fields_ = [("Version", ctypes.c_ulong), ("ControlMask", ctypes.c_ulong), ("StateMask", ctypes.c_ulong)]


def _kernel():
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.SetProcessInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(ctypes.c_uint64)] * 4
    kernel.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                                 ctypes.c_void_p]
    kernel.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
    return kernel


def opt_out(handle: int) -> bool:
    """Opt the process ``handle`` names (``PROCESS_SET_INFORMATION``) out of execution-speed throttling; whether
    Windows accepted it. False outside Windows and when the call is missing."""
    if os.name != "nt":
        return False
    try:
        return _opt_out(_kernel(), handle)
    except (OSError, AttributeError):
        return False


def _opt_out(kernel, handle: int) -> bool:
    from ctypes import wintypes
    state = _Throttling(1, EXECUTION_SPEED, 0)
    return bool(kernel.SetProcessInformation(wintypes.HANDLE(handle), POWER_THROTTLING, ctypes.byref(state),
                                             ctypes.sizeof(state)))


def members(kernel, job_handle: int) -> list[int]:
    """The process IDs the Job holds now; empty when it cannot be read."""
    from ctypes import wintypes
    listing = (ctypes.c_size_t * (LISTED_MOST + 1))()  # two DWORD counts in the first slot, then the IDs
    if not kernel.QueryInformationJobObject(wintypes.HANDLE(job_handle), PROCESS_ID_LIST, listing,
                                            ctypes.sizeof(listing), None):
        return []
    return [int(pid) for pid in listing[1:1 + (listing[0] >> 32)]]  # the slice stops at the buffer's end


def working_sets(job_handle: int) -> int | None:
    """The sum of the working sets of the Job's processes; ``None`` when none of them can be read."""
    sizes = process_working_sets(members(_kernel(), job_handle))
    return sum(sizes.values()) if sizes else None


def process_working_sets(pids: Iterable[int]) -> dict[int, int]:
    """The working set of each of ``pids`` that can be read."""
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                    *((name, ctypes.c_size_t) for name in (
                        "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage",
                        "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage"))]

    kernel = _kernel()
    kernel.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
    sizes = {}
    for pid in pids:
        handle = kernel.OpenProcess(QUERY_LIMITED, False, pid)
        if not handle:
            continue
        try:
            counters = Counters()
            if kernel.K32GetProcessMemoryInfo(handle, ctypes.byref(counters), ctypes.sizeof(counters)):
                sizes[pid] = int(counters.WorkingSetSize)
        finally:
            kernel.CloseHandle(handle)
    return sizes


class _Association(ctypes.Structure):
    _fields_ = [("CompletionKey", ctypes.c_void_p), ("CompletionPort", ctypes.c_void_p)]


def _completion_port(kernel, job_handle: int) -> int | None:
    """A completion port that receives the Job's notices, which the caller closes; ``None`` when it cannot be made."""
    from ctypes import wintypes
    try:
        kernel.CreateIoCompletionPort.restype = wintypes.HANDLE
        kernel.CreateIoCompletionPort.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.c_size_t, wintypes.DWORD]
        kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        kernel.GetQueuedCompletionStatus.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(ctypes.c_size_t),
            ctypes.POINTER(ctypes.c_void_p), wintypes.DWORD]
        kernel.PostQueuedCompletionStatus.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_size_t,
                                                      ctypes.c_void_p]
        port = kernel.CreateIoCompletionPort(wintypes.HANDLE(-1), None, 0, 1)
    except (OSError, AttributeError):
        return None
    if not port:
        return None
    association = _Association(None, port)
    if not kernel.SetInformationJobObject(job_handle, COMPLETION_PORT, ctypes.byref(association),
                                          ctypes.sizeof(association)):
        kernel.CloseHandle(port)
        return None
    return port


class Sweeper:
    """Opts every process of a Job out of execution-speed throttling: as soon as the Job reports it, and at the
    latest on the next pass over the Job's members, every ``SWEEP_SECONDS``. ``start`` opts out the calling
    process too.

    The caller owns ``job_handle`` and calls ``stop`` before it closes it: ``stop`` returns once the sweeper's
    thread has ended. Outside Windows it does nothing."""

    def __init__(self, job_handle: int) -> None:
        self.job_handle = job_handle
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._kernel = None
        self._port: int | None = None
        self._seen: set[tuple[int, int]] = set()

    def start(self) -> None:
        """Opt out the calling process, ask for the Job's notices and start the thread; its owner calls it once."""
        if os.name != "nt":
            return
        try:
            self._kernel = _kernel()
        except (OSError, AttributeError):
            return
        with contextlib.suppress(OSError, AttributeError):
            _opt_out(self._kernel, CURRENT_PROCESS)
        # before the thread's first pass, which lists what joined the Job earlier
        self._port = _completion_port(self._kernel, self.job_handle)
        self._thread = threading.Thread(target=self._run, args=(self._kernel, self._port), name="atc-testkit-sweeper",
                                        daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Return once the thread has ended; its owner calls it from another thread, and a second call does
        nothing."""
        self._stop.set()
        thread, self._thread = self._thread, None
        port, self._port = self._port, None
        if port is not None:
            self._kernel.PostQueuedCompletionStatus(port, 0, 0, None)  # wakes the wait
        if thread is not None:
            thread.join()
        if port is not None:
            self._kernel.CloseHandle(port)

    def _run(self, kernel, port: int | None) -> None:
        while True:  # a first pass even when stop comes at once
            self.sweep(kernel)
            deadline = time.monotonic() + SWEEP_SECONDS
            while not self._stop.is_set() and (left := deadline - time.monotonic()) > 0:
                if port is None:
                    self._stop.wait(left)
                elif not self._notice(kernel, port, left):
                    port = None  # stop closes it
            if self._stop.is_set():
                return

    def _notice(self, kernel, port: int, seconds: float) -> bool:
        """Wait for one notice of the Job and opt out the process it reports as new; False when the port failed."""
        from ctypes import wintypes
        message, key, pid = wintypes.DWORD(), ctypes.c_size_t(), ctypes.c_void_p()
        if not kernel.GetQueuedCompletionStatus(port, ctypes.byref(message), ctypes.byref(key), ctypes.byref(pid),
                                                int(seconds * 1000) + 1):
            return ctypes.get_last_error() == WAIT_TIMEOUT
        if message.value == NEW_PROCESS and pid.value and not self._stop.is_set():
            self.declare(kernel, pid.value)
        return True

    def sweep(self, kernel) -> None:
        """One pass: each member not seen yet is opted out; one that failed is tried again on the next pass."""
        for pid in members(kernel, self.job_handle):
            self.declare(kernel, pid)

    def declare(self, kernel, pid: int) -> None:
        """Opt out the process ``pid`` names, once by process ID and creation time; nothing happens when it cannot be
        opened, is not in the Job or refuses the call."""
        from ctypes import wintypes
        handle = kernel.OpenProcess(SET_INFORMATION | QUERY_LIMITED, False, pid)
        if not handle:
            return
        try:
            created, unused = ctypes.c_uint64(), ctypes.c_uint64()
            if not kernel.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(unused),
                                          ctypes.byref(unused), ctypes.byref(unused)):
                return
            key = (pid, created.value)
            if key in self._seen:
                return
            inside = wintypes.BOOL()
            if (kernel.IsProcessInJob(handle, self.job_handle, ctypes.byref(inside)) and inside.value
                    and _opt_out(kernel, handle)):
                self._seen.add(key)
        finally:
            kernel.CloseHandle(handle)
