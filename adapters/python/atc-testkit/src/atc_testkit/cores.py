"""Windows may hold a process to the efficiency cores; a run's processes opt out (docs/TESTKIT.md § Processor use)."""
from __future__ import annotations

import ctypes
import os
import threading

POWER_THROTTLING = 4  # ProcessPowerThrottling
EXECUTION_SPEED = 1
NORMAL, BELOW_NORMAL = 0x20, 0x4000
SET_INFORMATION = 0x0200  # PROCESS_SET_INFORMATION
QUERY_LIMITED = 0x1000  # PROCESS_QUERY_LIMITED_INFORMATION
PROCESS_ID_LIST = 3  # JobObjectBasicProcessIdList
SWEEP_SECONDS = 0.5
LISTED_MOST = 4096


def claim() -> bool:
    """Opt this process out of execution-speed throttling, and lower a ``Normal`` priority to ``BelowNormal``;
    whether the opt-out was accepted. Nothing changes outside Windows, and a failed call is ignored."""
    if os.name != "nt":
        return False
    from ctypes import wintypes

    class Throttling(ctypes.Structure):
        _fields_ = [("Version", wintypes.ULONG), ("ControlMask", wintypes.ULONG), ("StateMask", wintypes.ULONG)]

    try:
        kernel = ctypes.WinDLL("kernel32")
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        kernel.GetPriorityClass.argtypes = [wintypes.HANDLE]
        kernel.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.SetProcessInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        process = kernel.GetCurrentProcess()
        if kernel.GetPriorityClass(process) == NORMAL:
            kernel.SetPriorityClass(process, BELOW_NORMAL)
        state = Throttling(1, EXECUTION_SPEED, 0)
        return bool(kernel.SetProcessInformation(process, POWER_THROTTLING, ctypes.byref(state),
                                                 ctypes.sizeof(state)))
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
    return kernel


def opt_out(handle: int) -> bool:
    """Opt the process ``handle`` names (``PROCESS_SET_INFORMATION``) out of execution-speed throttling; whether
    Windows accepted it. False outside Windows and when the call is missing."""
    if os.name != "nt":
        return False
    from ctypes import wintypes
    try:
        state = _Throttling(1, EXECUTION_SPEED, 0)
        return bool(_kernel().SetProcessInformation(wintypes.HANDLE(handle), POWER_THROTTLING, ctypes.byref(state),
                                                    ctypes.sizeof(state)))
    except (OSError, AttributeError):
        return False


def members(kernel, job_handle: int) -> list[int]:
    """The process IDs the Job holds now; empty when it cannot be read."""
    from ctypes import wintypes
    listing = (ctypes.c_size_t * (LISTED_MOST + 1))()  # two DWORD counts in the first slot, then the IDs
    if not kernel.QueryInformationJobObject(wintypes.HANDLE(job_handle), PROCESS_ID_LIST, listing,
                                            ctypes.sizeof(listing), None):
        return []
    listed = listing[0] >> 32
    return [int(pid) for pid in listing[1:1 + min(listed, LISTED_MOST)]]


class Sweeper:
    """Opts every process of a Job out of execution-speed throttling, every ``SWEEP_SECONDS``.

    The caller owns ``job_handle`` and calls ``stop`` before it closes it: only the sweeper's thread queries the
    handle, and ``stop`` returns once that thread has ended. Outside Windows it does nothing."""

    def __init__(self, job_handle: int) -> None:
        self.job_handle = job_handle
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._seen: set[tuple[int, int]] = set()

    def start(self) -> None:
        if os.name != "nt" or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="atc-testkit-sweeper", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join()

    def _run(self) -> None:
        try:
            kernel = _kernel()
        except (OSError, AttributeError):
            return
        while not self._stop.is_set():
            self.sweep(kernel)
            self._stop.wait(SWEEP_SECONDS)

    def sweep(self, kernel) -> None:
        """One pass: each member not seen yet, by process ID and creation time, is opted out; a member that cannot be
        opened or refuses the call is tried again on the next pass."""
        for pid in members(kernel, self.job_handle):
            handle = kernel.OpenProcess(SET_INFORMATION | QUERY_LIMITED, False, pid)
            if not handle:
                continue
            try:
                created, unused = ctypes.c_uint64(), ctypes.c_uint64()
                if not kernel.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(unused),
                                              ctypes.byref(unused), ctypes.byref(unused)):
                    continue
                key = (pid, created.value)
                if key in self._seen:
                    continue
                state = _Throttling(1, EXECUTION_SPEED, 0)
                if kernel.SetProcessInformation(handle, POWER_THROTTLING, ctypes.byref(state), ctypes.sizeof(state)):
                    self._seen.add(key)
            finally:
                kernel.CloseHandle(handle)
