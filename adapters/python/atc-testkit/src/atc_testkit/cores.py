"""Windows may hold a process to the efficiency cores; a run's processes opt out (docs/TESTKIT.md § Processor use)."""
from __future__ import annotations

from collections.abc import Iterable, Sequence
import contextlib
import ctypes
import os
import threading
import time
from typing import NamedTuple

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
EXTENDED_LIMITS = 9  # JobObjectExtendedLimitInformation
LIMIT_AFFINITY = 0x10  # JOB_OBJECT_LIMIT_AFFINITY
CPU_SET_INFORMATION = 0  # CpuSetInformation
LEAST_CORES = 4  # physical cores below which no part of them is set apart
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


def below_normal() -> int:
    """The creation flag that starts a process at ``BelowNormal`` when this one runs at ``Normal``; else, and outside
    Windows, 0. Without a flag Windows starts it at ``Normal``, or at this one's priority where that is lower."""
    if os.name != "nt":
        return 0
    from ctypes import wintypes
    kernel = _kernel()
    kernel.GetPriorityClass.argtypes = [wintypes.HANDLE]
    return BELOW_NORMAL if kernel.GetPriorityClass(CURRENT_PROCESS) == NORMAL else 0


def limit_structure():
    """``JOBOBJECT_EXTENDED_LIMIT_INFORMATION``."""
    from ctypes import wintypes

    class Basic(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class Extended(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", Basic), ("IoInfo", ctypes.c_uint64 * 6),
                    ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

    return Extended


class Processor(NamedTuple):
    """One logical processor: its group, its index and its core's within the group, and its efficiency class, which
    is higher for a faster core."""
    group: int
    index: int
    core: int
    efficiency: int


class Masks(NamedTuple):
    """Affinity masks: every processor, and those work keeps to at a ``low`` pace."""
    full: int
    low: int


def split(processors: Sequence[Processor]) -> Masks | None:
    """The masks of a machine with ``processors``: ``low`` is every core slower than the fastest kind, or the last
    third of the cores, rounded up, where all are alike. ``None`` with fewer than ``LEAST_CORES`` cores or more than
    one processor group."""
    cores = sorted({processor.core for processor in processors})
    if len(cores) < LEAST_CORES or len({processor.group for processor in processors}) != 1:
        return None
    fastest = max(processor.efficiency for processor in processors)
    low = ({processor.core for processor in processors if processor.efficiency < fastest}
           or set(cores[-len(cores) // 3:]))
    return Masks(sum(1 << processor.index for processor in processors),
                 sum(1 << processor.index for processor in processors if processor.core in low))


def _processors() -> list[Processor]:
    """The machine's processors, whatever this process is confined to; none outside Windows or when they cannot be
    read."""
    if os.name != "nt":
        return []
    from ctypes import wintypes

    class CpuSet(ctypes.Structure):
        _fields_ = [("Size", wintypes.DWORD), ("Type", wintypes.DWORD), ("Id", wintypes.DWORD), ("Group", wintypes.WORD),
                    *((name, ctypes.c_ubyte) for name in (
                        "LogicalProcessorIndex", "CoreIndex", "LastLevelCacheIndex", "NumaNodeIndex",
                        "EfficiencyClass", "AllFlags")),
                    ("Reserved", wintypes.DWORD), ("AllocationTag", ctypes.c_uint64)]

    try:
        kernel = _kernel()
        ask = kernel.GetSystemCpuSetInformation
        ask.argtypes = [ctypes.c_void_p, wintypes.ULONG, ctypes.POINTER(wintypes.ULONG), wintypes.HANDLE, wintypes.ULONG]
        length = wintypes.ULONG()
        ask(None, 0, ctypes.byref(length), None, 0)
        data = ctypes.create_string_buffer(length.value)
        if not length.value or not ask(data, length, ctypes.byref(length), None, 0):
            return []
    except (OSError, AttributeError):
        return []
    found, offset = [], 0
    while offset + ctypes.sizeof(CpuSet) <= length.value:
        entry = CpuSet.from_buffer_copy(data, offset)
        if entry.Type == CPU_SET_INFORMATION:
            found.append(Processor(entry.Group, entry.LogicalProcessorIndex, entry.CoreIndex, entry.EfficiencyClass))
        offset += max(entry.Size, 1)
    return found


def masks() -> Masks | None:
    """The machine's masks (``split``); ``None`` where it gives no answer."""
    return split(_processors())


def own_mask() -> int:
    """The processors this process may use; 0 when they cannot be read."""
    if os.name != "nt":
        return 0
    from ctypes import wintypes
    own, system = ctypes.c_size_t(), ctypes.c_size_t()
    try:
        kernel = _kernel()
        kernel.GetProcessAffinityMask.argtypes = [wintypes.HANDLE, *[ctypes.POINTER(ctypes.c_size_t)] * 2]
        if not kernel.GetProcessAffinityMask(CURRENT_PROCESS, ctypes.byref(own), ctypes.byref(system)):
            return 0
    except (OSError, AttributeError):
        return 0
    return own.value


def movable() -> bool:
    """Whether this process may move work: the machine has masks and the process is on all processors itself."""
    found = masks()
    return found is not None and own_mask() == found.full


def confine(job_handle: int, mask: int) -> bool:
    """Set the affinity of every process of the Job to ``mask`` and keep its other limits; whether Windows took it.

    Setting a Job's limits replaces all its flags, so they are read first: without its kill-on-close flag the tree
    would outlive its holder."""
    from ctypes import wintypes
    try:
        kernel = _kernel()
        kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        limits = limit_structure()()
        if not kernel.QueryInformationJobObject(job_handle, EXTENDED_LIMITS, ctypes.byref(limits),
                                                ctypes.sizeof(limits), None):
            return False
        limits.BasicLimitInformation.LimitFlags |= LIMIT_AFFINITY
        limits.BasicLimitInformation.Affinity = mask
        return bool(kernel.SetInformationJobObject(job_handle, EXTENDED_LIMITS, ctypes.byref(limits),
                                                   ctypes.sizeof(limits)))
    except (OSError, AttributeError):
        return False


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
