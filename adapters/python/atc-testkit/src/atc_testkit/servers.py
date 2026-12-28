"""What a server that stays up outside ``atc run`` takes for the work that uses it (docs/WORKFLOW.md § Sharing the
host): the memory it holds above the least it held since the work started."""
from __future__ import annotations

from collections.abc import Callable, Iterable
import ctypes
from dataclasses import dataclass
import os
from pathlib import Path
import struct
from typing import NamedTuple, Protocol

from . import children, cores, locations

NOT_FOUND = "HOST_SERVER_NOT_FOUND"
NOT_FOUND_EXIT = 1
UNREADABLE = (OSError, AttributeError, ValueError)
LISTENERS_ONLY = 3  # TCP_TABLE_OWNER_PID_LISTENER
INSUFFICIENT_BUFFER = 122
TABLE_TRIES = 5


class System(Protocol):
    """What a ``Server`` asks of the host. A call that cannot answer raises one of ``UNREADABLE``."""

    def listeners(self, port: int) -> set[int]:
        """The processes that listen on the TCP port ``port``, on any address."""

    def parents(self) -> dict[int, int]:
        """Every live process with its parent; called first, it is the reading the other calls are about."""

    def born(self, pid: int) -> int | None:
        """When the process was created, in a unit of the system's own; ``None`` when it cannot be read."""

    def sizes(self, pids: Iterable[int]) -> dict[int, int]:
        """The working set of each process that can be read."""

    def tree(self, tree) -> set[int]:
        """The processes of a ``host.Tree``."""


class Windows:
    def listeners(self, port: int) -> set[int]:
        # a row is six DWORDs for IPv4; for IPv6 two addresses of 16 bytes stand among them
        return {owner for family, row, local, pid in ((2, 24, 8, 20), (23, 56, 20, 52))
                for number, owner in self._rows(family, row, local, pid) if number == port}

    @staticmethod
    def _rows(family: int, row: int, local: int, pid: int) -> list[tuple[int, int]]:
        """The local port and the process of each listening socket of an address family."""
        table = ctypes.WinDLL("iphlpapi").GetExtendedTcpTable
        size, code = ctypes.c_ulong(0), INSUFFICIENT_BUFFER
        buffer = ctypes.create_string_buffer(4)
        for _attempt in range(TABLE_TRIES):  # a socket opened between two calls makes the table larger
            code = table(buffer, ctypes.byref(size), False, family, LISTENERS_ONLY, 0)
            if code != INSUFFICIENT_BUFFER:
                break
            buffer = ctypes.create_string_buffer(size.value)
        if code:
            raise OSError(code, "GetExtendedTcpTable")
        (count,) = struct.unpack_from("<I", buffer)
        starts = range(4, 4 + count * row, row)
        return [(struct.unpack_from(">H", buffer, at + local)[0], struct.unpack_from("<I", buffer, at + pid)[0])
                for at in starts]

    def parents(self) -> dict[int, int]:
        return children._windows_parents()

    def born(self, pid: int) -> int | None:
        return children._windows_created(pid)

    def sizes(self, pids: Iterable[int]) -> dict[int, int]:
        return cores.process_working_sets(pids)

    def tree(self, tree) -> set[int]:
        return set() if tree.job is None else set(cores.members(cores._kernel(), tree.job))


class _Stat(NamedTuple):
    parent: int
    group: int
    born: int
    pages: int


class Proc:
    """Linux, by ``/proc``; on a system without one every reading raises ``OSError``."""

    def __init__(self, proc: Path = Path("/proc"), page: int | None = None,
                 link: Callable[[Path], str] = os.readlink) -> None:
        self.proc, self.page, self.link = proc, page, link
        self.stats: dict[int, _Stat] = {}

    def listeners(self, port: int) -> set[int]:
        sockets = self._sockets("tcp", port)
        try:
            sockets |= self._sockets("tcp6", port)
        except FileNotFoundError:  # IPv6 is turned off
            pass
        if not sockets:
            return set()
        held = [(self._target(entry), int(entry.parent.parent.name)) for entry in self.proc.glob("[0-9]*/fd/*")]
        if sockets - {name for name, _pid in held}:
            raise PermissionError(f"a process that listens on port {port} cannot be read")
        return {pid for name, pid in held if name in sockets}

    def _sockets(self, table: str, port: int) -> set[str]:
        """The names of the sockets that listen on ``port``, as a process's ``fd`` links give them."""
        rows = [line.split() for line in (self.proc / "net" / table).read_text(encoding="ascii").splitlines()[1:]]
        return {f"socket:[{row[9]}]" for row in rows
                if row[3] == "0A" and int(row[1].rpartition(":")[2], 16) == port}  # 0A is LISTEN

    def _target(self, entry: Path) -> str | None:
        try:
            return self.link(entry)
        except OSError:  # it was closed
            return None

    def parents(self) -> dict[int, int]:
        self.stats = {}
        for entry in self.proc.iterdir():
            if not entry.name.isdigit():
                continue
            try:
                fields = (entry / "stat").read_text(encoding="utf-8", errors="replace").rpartition(")")[2].split()
            except OSError:  # it ended
                continue
            if fields[0] != "Z":
                self.stats[int(entry.name)] = _Stat(int(fields[1]), int(fields[2]), int(fields[19]), int(fields[21]))
        return {pid: stat.parent for pid, stat in self.stats.items()}

    def born(self, pid: int) -> int | None:
        return self.stats[pid].born if pid in self.stats else None

    def sizes(self, pids: Iterable[int]) -> dict[int, int]:
        page = os.sysconf("SC_PAGE_SIZE") if self.page is None else self.page
        return {pid: self.stats[pid].pages * page for pid in pids if pid in self.stats}

    def tree(self, tree) -> set[int]:
        return {pid for pid, stat in self.stats.items() if stat.group == tree.pid}


@dataclass
class _Listener:
    born: int
    least: int  # what it held at the least since the work started; 0 for one that came later


class Server:
    """The processes that listen on a TCP port of this host, each with its descendants and the least memory they held
    since ``begin``. Each is known by process ID and creation time, so a restarted one is another. A known one counts
    while it lives, also when it stopped listening."""

    def __init__(self, port: int, system: System | None = None) -> None:
        self.port = port
        self.system = system or (Windows() if os.name == "nt" else Proc())
        self.measured = False  # whether ``begin`` could read what the server holds; else no growth is known
        self._known: dict[int, _Listener] = {}

    def begin(self) -> None:
        """Take what the server holds now as its least; refuse a port on which nothing listens."""
        self._known, self.measured = {}, False
        try:
            if not self.system.listeners(self.port):
                raise locations.Refusal(NOT_FOUND, f"nothing listens on port {self.port} of this host", NOT_FOUND_EXIT)
            held = self._held(None)
        except UNREADABLE:
            return
        if held is not None:
            for pid, size in held.items():
                self._known[pid].least = size
            self.measured = True

    def growth(self, tree) -> int | None:
        """What the server holds above its least since ``begin``, summed over its listeners, the processes of ``tree``
        left out, for they are counted there; ``None`` when it cannot be read."""
        if not self.measured:
            return None
        try:
            held = self._held(tree)
        except UNREADABLE:
            return None
        if held is None:
            return None
        for pid, size in held.items():
            self._known[pid].least = min(self._known[pid].least, size)
        return sum(size - self._known[pid].least for pid, size in held.items())

    def _held(self, tree) -> dict[int, int] | None:
        """What each listener holds with its descendants; ``None`` when one of them cannot be read."""
        parents = self.system.parents()
        self._known = {pid: known for pid, known in self._known.items()
                       if pid in parents and self.system.born(pid) == known.born}
        for pid in self.system.listeners(self.port) - set(self._known):
            born = self.system.born(pid)
            if born is None:
                return None
            self._known[pid] = _Listener(born, 0)  # nothing it holds was there at the start
        owners = self._owners(parents)
        apart = set() if tree is None else self.system.tree(tree)
        sizes = self.system.sizes(set(owners) - apart)
        if set(self._known) - apart - set(sizes):
            return None
        held = dict.fromkeys(self._known, 0)
        for pid, size in sizes.items():
            held[owners[pid]] += size
        return held

    def _owners(self, parents: dict[int, int]) -> dict[int, int]:
        """Each listener and descendant of one, with the nearest listener above it. A parent ID can outlive its process
        and name a later one, so a child is one only when it was created after its parent."""
        below: dict[int, list[int]] = {}
        for pid, parent in parents.items():
            below.setdefault(parent, []).append(pid)
        born = {pid: known.born for pid, known in self._known.items()}
        owners, left = {pid: pid for pid in born}, list(born)
        while left:
            parent = left.pop()
            for pid in below.get(parent, ()):
                created = None if pid in owners else self.system.born(pid)
                if created is not None and created >= born[parent]:
                    owners[pid], born[pid] = owners[parent], created
                    left.append(pid)
        return owners
