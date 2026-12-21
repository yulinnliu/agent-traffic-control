"""Keeps Git Bash's ``/tmp`` at the user's own temporary directory during a run (docs/TESTKIT.md § Git Bash's /tmp).

The first msys process of a Git installation maps ``/tmp`` from its own ``TEMP``, and every msys process of the user
shares that mapping until the last one ends. ``hold`` starts one idle msys process with the user's own ``TEMP``.
"""
from __future__ import annotations

import atexit
from collections.abc import Mapping
import ctypes
import os
from pathlib import Path
import shutil
import subprocess
import threading

CREATE_NO_WINDOW = 0x08000000
TOKEN_DUPLICATE_AND_QUERY = 0xA
START_SECONDS = 10.0
END_SECONDS = 5.0
RUNTIME = Path("usr", "bin", "msys-2.0.dll")
IDLE = Path("usr", "bin", "cat.exe")

_held: dict[Path, subprocess.Popen] = {}


def installation(environ: Mapping[str, str]) -> Path | None:
    """The Git for Windows installation the ``git`` on ``environ``'s PATH lies in, or ``None``."""
    git = shutil.which("git", path=environ.get("PATH", ""))
    if git is None:
        return None
    parents = Path(os.path.realpath(git)).parents
    return next((root for root in parents if (root / RUNTIME).is_file() and (root / IDLE).is_file()), None)


def user_temporary_directory() -> str | None:
    """The ``TEMP`` a new logon of the user gets, whatever this process's own environment says, or ``None``."""
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    userenv = ctypes.WinDLL("userenv", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    advapi.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    userenv.CreateEnvironmentBlock.argtypes = [ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.BOOL]
    userenv.DestroyEnvironmentBlock.argtypes = [ctypes.c_void_p]
    token, block = wintypes.HANDLE(), ctypes.c_void_p()
    if not advapi.OpenProcessToken(kernel.GetCurrentProcess(), TOKEN_DUPLICATE_AND_QUERY, ctypes.byref(token)):
        return None
    try:
        if not userenv.CreateEnvironmentBlock(ctypes.byref(block), token, False):
            return None
    finally:
        kernel.CloseHandle(token)
    try:
        at = block.value
        while entry := ctypes.wstring_at(at):
            name, _, value = entry.partition("=")
            if name.upper() == "TEMP":
                return value if os.path.isdir(value) else None
            at += (len(entry) + 1) * ctypes.sizeof(ctypes.c_wchar)
        return None
    finally:
        userenv.DestroyEnvironmentBlock(block)


def _start(root: Path, temporary: str) -> subprocess.Popen | None:
    """An idle msys process of ``root`` that has mapped ``/tmp``; ``None`` when it does not answer. Its input is a
    pipe only this process holds, so it ends when this process does, however that ends."""
    environ = {name: value for name, value in os.environ.items() if name.upper() not in ("TEMP", "TMP", "TMPDIR")}
    process = subprocess.Popen([str(root / IDLE)], cwd=root / IDLE.parent, stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW,
                               env={**environ, "TEMP": temporary, "TMP": temporary}, bufsize=0)
    answers: list[bytes] = []
    reader = threading.Thread(target=lambda: answers.append(process.stdout.read(1)), daemon=True)
    reader.start()
    try:
        process.stdin.write(b"\n")
    except OSError:
        pass
    reader.join(START_SECONDS)
    if answers == [b"\n"]:
        return process
    process.kill()
    process.wait()
    return None


def hold(environ: Mapping[str, str]) -> None:
    """Keep ``/tmp`` of the Git Bash on ``environ``'s PATH mapped to the user's own temporary directory until this
    process ends; once per installation. Without Git Bash, elsewhere than on Windows, or when the process cannot
    start, nothing changes."""
    if os.name != "nt":
        return
    root = installation(environ)
    if root is None or (root in _held and _held[root].poll() is None):
        return
    temporary = user_temporary_directory()
    if temporary is None:
        return
    try:
        process = _start(root, temporary)
    except OSError:
        return
    if process is not None:
        _held[root] = process


@atexit.register
def release() -> None:
    """End every process ``hold`` started."""
    while _held:
        _root, process = _held.popitem()
        process.stdin.close()
        try:
            process.wait(END_SECONDS)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        process.stdout.close()
