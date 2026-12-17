"""Windows may hold a process to the efficiency cores; a test process opts out (docs/TESTKIT.md § Processor use)."""
from __future__ import annotations

import ctypes
import os

POWER_THROTTLING = 4  # ProcessPowerThrottling
EXECUTION_SPEED = 1
NORMAL, BELOW_NORMAL = 0x20, 0x4000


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
