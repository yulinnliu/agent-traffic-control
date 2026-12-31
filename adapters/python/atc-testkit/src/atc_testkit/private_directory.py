"""Private directories in a Windows sandbox that restricts its process's token (docs/TESTKIT.md § Isolated environment).

Python gives a directory made with mode ``0o700`` an access list of SYSTEM, Administrators and OWNER RIGHTS. A token
with restricting SIDs passes an access check only when they are granted the access too, so such a process cannot use
the directory it just made. pytest and ``tempfile`` make all their directories so.
"""
from __future__ import annotations

import os
from collections.abc import Callable, Iterable, Sequence

PRIVATE_MODE = 0o700
ACCOUNT_PREFIX = "S-1-5-21-"
TOKEN_QUERY = 0x0008
TOKEN_USER, TOKEN_GROUPS, TOKEN_RESTRICTED_SIDS = 1, 2, 11
SDDL_REVISION = 1


def _own(restricting: Iterable[str], members: Iterable[str]) -> tuple[str, ...]:
    """The SIDs of ``restricting`` that look like an account's and are none of ``members``."""
    known = set(members)
    return tuple(dict.fromkeys(sid for sid in restricting if sid.startswith(ACCOUNT_PREFIX) and sid not in known))


def _token_sids(kind: int) -> list[str]:
    """The SIDs of one information class of this process's token: its user, its groups or its restricting SIDs."""
    import ctypes
    from ctypes import wintypes

    class SidAndAttributes(ctypes.Structure):
        _fields_ = [("sid", ctypes.c_void_p), ("attributes", wintypes.DWORD)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    security = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    security.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    security.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                             ctypes.POINTER(wintypes.DWORD)]
    security.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]

    def checked(result: int) -> None:
        if not result:
            raise ctypes.WinError(ctypes.get_last_error())

    token = wintypes.HANDLE()
    checked(security.OpenProcessToken(kernel.GetCurrentProcess(), TOKEN_QUERY, ctypes.byref(token)))
    try:
        size = wintypes.DWORD()
        security.GetTokenInformation(token, kind, None, 0, ctypes.byref(size))
        buffer = ctypes.create_string_buffer(max(size.value, ctypes.sizeof(SidAndAttributes)))
        checked(security.GetTokenInformation(token, kind, buffer, len(buffer), ctypes.byref(size)))
    finally:
        kernel.CloseHandle(token)
    if kind == TOKEN_USER:
        entries = [SidAndAttributes.from_buffer(buffer)]
    else:
        count = wintypes.DWORD.from_buffer(buffer).value
        entries = list((SidAndAttributes * count).from_buffer(buffer, ctypes.alignment(SidAndAttributes))) if count else []
    sids = []
    for entry in entries:
        text = ctypes.c_void_p()
        checked(security.ConvertSidToStringSidW(entry.sid, ctypes.byref(text)))
        try:
            sids.append(ctypes.wstring_at(text.value))
        finally:
            kernel.LocalFree(text)
    return sids


def sandbox_sids() -> tuple[str, ...]:
    """The SIDs that only this process's sandbox has: the token's restricting SIDs of the form ``S-1-5-21-*``, without
    those among the token's user and groups. Empty for a token without restricting SIDs, for one that cannot be read
    and outside Windows."""
    if os.name != "nt":
        return ()
    try:
        restricting = _token_sids(TOKEN_RESTRICTED_SIDS)
        return _own(restricting, [*_token_sids(TOKEN_USER), *_token_sids(TOKEN_GROUPS)]) if restricting else ()
    except OSError:
        return ()


def descriptor(user: str, sandbox: Sequence[str]) -> str:
    """The security descriptor of a private directory, as SDDL: nothing inherited; full control for SYSTEM,
    Administrators and ``user``; Modify and deleting children for each SID of ``sandbox``."""
    return (f"D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;{user})"
            + "".join(f"(A;OICI;0x1301ff;;;{sid})" for sid in sandbox))


def _mkdir(sddl: str, python: Callable[..., None]) -> Callable[..., None]:
    """``os.mkdir`` with ``sddl`` for a directory of mode ``0o700``, and ``python``, Python's own, for every other."""
    import ctypes
    from ctypes import wintypes

    class SecurityAttributes(ctypes.Structure):
        _fields_ = [("length", wintypes.DWORD), ("descriptor", ctypes.c_void_p), ("inherit", wintypes.BOOL)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    security = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.CreateDirectoryW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(SecurityAttributes)]
    convert = security.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
    # Raises the error `os.mkdir` raises, by the same function: Python words the system's message in its own way.
    fail = ctypes.PYFUNCTYPE(ctypes.py_object, ctypes.py_object, ctypes.c_int, ctypes.py_object)(
        ("PyErr_SetExcFromWindowsErrWithFilenameObject", ctypes.pythonapi))

    def mkdir(path, mode=0o777, *, dir_fd=None):
        name = os.fsdecode(path)
        if mode != PRIVATE_MODE or dir_fd is not None or "\0" in name:  # ctypes would cut the name at a NUL
            return python(path, mode, dir_fd=dir_fd)
        pointer = ctypes.c_void_p()
        if not convert(sddl, SDDL_REVISION, ctypes.byref(pointer), None):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            attributes = SecurityAttributes(ctypes.sizeof(SecurityAttributes), pointer, False)
            code = 0 if kernel.CreateDirectoryW(name, ctypes.byref(attributes)) else ctypes.get_last_error()
        finally:
            kernel.LocalFree(pointer)
        if code:
            fail(OSError, code, os.fspath(path))
        return None

    return mkdir


def install() -> bool:
    """In a sandbox with SIDs of its own, make ``os.mkdir`` with mode ``0o700`` create the directory with
    `descriptor`; say whether it did. Every other mode, and every other process, keeps Python's own ``os.mkdir``."""
    sandbox = sandbox_sids()
    if not sandbox:
        return False
    try:
        user, = _token_sids(TOKEN_USER)
    except OSError:
        return False
    os.mkdir = _mkdir(descriptor(user, sandbox), os.mkdir)
    return True
