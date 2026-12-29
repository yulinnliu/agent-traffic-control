"""The stall watchdog of a logged run: no new output for a limit prints ``STALL`` and ends the run's process tree
(docs/TESTKIT.md § Running and logging)."""
from __future__ import annotations

import codecs
from collections.abc import Callable, Iterator, Mapping
import contextlib
import math
import os
from pathlib import Path
import signal
import sys
import threading
import time
from typing import TextIO

from . import children, desktop, pace

VARIABLE = "ATC_TEST_STALL_SECONDS"
HOST_KEY = "test_stall_seconds"
DEFAULT_SECONDS = 600
LEAST_SECONDS = 60
MOST_SECONDS = 86400
TOKEN = "STALL"
EXIT = 124
INVALID = "STALL_SECONDS_INVALID"
INVALID_EXIT = 9
STAGE_NAME = "ATC_TEST_STAGE_NAME"
REPORTED_LINES = 20
POLL_SECONDS = 1.0
DRAIN_SECONDS = 10.0
CHUNK = 65536


def seconds(env: Mapping[str, str]) -> float:
    """The limit a runner applies: ``ATC_TEST_STALL_SECONDS`` as its entry point exported it, a number of seconds
    from 0 (off); ``DEFAULT_SECONDS`` when unset or unreadable."""
    try:
        value = float(env.get(VARIABLE, ""))
    except ValueError:
        return DEFAULT_SECONDS
    return value if math.isfinite(value) and value >= 0 else DEFAULT_SECONDS


def faulthandler_seconds(limit: float) -> int:
    """pytest's ``faulthandler_timeout`` under ``limit``: half of it, at least 1; 0 when the watchdog is off."""
    return max(1, int(limit // 2)) if limit else 0


def valid(value: object) -> bool:
    """A setting's value: an integer 0 (off) or from ``LEAST_SECONDS`` to ``MOST_SECONDS``."""
    return (isinstance(value, int) and not isinstance(value, bool)
            and (value == 0 or LEAST_SECONDS <= value <= MOST_SECONDS))


def rule() -> str:
    return f"0 (off) or an integer from {LEAST_SECONDS} to {MOST_SECONDS}"


class Stalled(Exception):
    """A run that wrote nothing for ``silent`` seconds; its tree, the pids listed, has been ended."""

    def __init__(self, name: str, silent: float, pids: tuple[int, ...], log: Path):
        super().__init__(f"{TOKEN} {name}: no output for {int(silent)}s")
        self.name, self.silent, self.pids, self.log = name, silent, pids, log

    def detail(self) -> str:
        return f"{self.name} stage stalled: no output for {int(self.silent)}s; log {self.log}"


Created = Callable[[int], "int | None"]
Members = dict[int, tuple[int, "int | None"]]  # pid -> (parent pid, creation time)


def creation_clock() -> Created | None:
    """How a process's creation time is read: on Windows, where a parent ID can outlive its process and name a
    later one; ``None`` on POSIX, where a parent ID names the live parent, or the reaper after it ends."""
    return children._windows_created if os.name == "nt" else None


def _own_line() -> set[int]:
    """This process and the processes it descends from, which a tree walk never takes in."""
    try:
        return {os.getpid(), *children.ancestors()}
    except Exception:  # noqa: BLE001 - this process alone is still excluded
        return {os.getpid()}


def _child_of(pid: int, parent: int, created: Created | None, times: dict[int, int | None]) -> bool:
    """Whether ``parent`` really started ``pid``: with a creation clock, the child was created at or after it."""
    if created is None:
        return True
    for each in (pid, parent):
        if each not in times:
            times[each] = created(each)
    return times[pid] is not None and times[parent] is not None and times[pid] >= times[parent]


def snapshot(root: int, listed: list[children.HostProcess] | None = None,
             created: Created | None = None, own: set[int] | None = None) -> Members:
    """``root`` and every descendant, each with its parent and creation time; ``root`` alone when the processes
    cannot be listed. A process joins only under a parent created before it, and never this process or its
    ancestors (``children.ancestors`` applies the same rule upwards)."""
    created = creation_clock() if created is None else created
    own = _own_line() if own is None else own
    if listed is None:
        try:
            listed = children.list_processes()
        except Exception:  # noqa: BLE001 - a listing failure still ends the root
            return {root: (0, None)}
    parents = {process.pid: process.parent for process in listed}
    times: dict[int, int | None] = {}
    found: Members = {root: (parents.get(root, 0), created(root) if created else None)}
    added = True
    while added:
        added = False
        for pid, parent in parents.items():
            if (parent in found and pid not in found and pid != parent and pid not in own
                    and _child_of(pid, parent, created, times)):
                found[pid] = (parent, times.get(pid))
                added = True
    return found


def _signal(pid: int, number: int) -> None:
    try:
        os.kill(pid, number)
    except (OSError, SystemError):
        pass


def end_tree(root: int, members: Members, *, own_session: bool, job=None,
             listed: Callable[[], list[children.HostProcess]] = children.list_processes,
             created: Created | None = None, own: set[int] | None = None) -> None:
    """End ``root``'s tree so no member can start a replacement: on Windows the stage's Job, which also ends what
    was born after the snapshot (``taskkill /T /F`` without one); on POSIX the session's group when the stage owns
    one, then every member stopped before any is killed. A second listing then ends a member still there as the
    same process (one that broke away from the Job) and a child a member started, by ``snapshot``'s rule."""
    created = creation_clock() if created is None else created
    own = _own_line() if own is None else own
    if os.name == "nt":
        if job is not None and job.handle is not None:
            job.terminate()
        else:
            desktop.kill_tree(root)
        kill = signal.SIGTERM
    else:
        if own_session:
            try:
                os.killpg(root, signal.SIGKILL)
            except OSError:
                pass
        for pid in members:
            if pid not in own:
                _signal(pid, signal.SIGSTOP)
        for pid in members:
            if pid not in own:
                _signal(pid, signal.SIGKILL)
        kill = signal.SIGKILL
    try:
        now = listed()
    except Exception:  # noqa: BLE001 - the members are already ended
        return
    for process in now:
        if process.pid in own:
            continue
        member = members.get(process.pid)
        if member is not None:
            if member[0] == process.parent and (created is None or created(process.pid) == member[1]):
                _signal(process.pid, kill)
        elif process.parent in members and _left_by_member(process.pid, process.parent, members, created):
            _signal(process.pid, kill)


def _left_by_member(pid: int, parent: int, members: Members, created: Created | None) -> bool:
    """Whether ``pid``, whose parent ID names the member ``parent``, is that member's child: the parent ID does not
    now name a later process, and ``pid`` was created at or after the member."""
    if created is None:
        return True
    recorded = members[parent][1]
    if recorded is None:
        return False
    now = created(parent)
    if now is not None and now != recorded:
        return False
    child = created(pid)
    return child is not None and child >= recorded


_OUTPUT = threading.RLock()
_ECHOING: list[Watch] = []  # the watches whose echo a line said meanwhile must not cut in two


def say(line: str, stream: TextIO) -> None:
    """Write ``line`` to ``stream``; while an echoing ``Watch`` is inside a line, that one writes it at the line's
    end."""
    with _OUTPUT:
        inside = next((watch for watch in _ECHOING if watch.tail != b"\n"), None)
        if inside is None:
            print(line, file=stream, flush=True)
        else:
            inside.waiting.append((line, stream))


def say_error(line: str) -> None:
    """``say`` to stderr."""
    say(line, sys.stderr)


class Watch:
    """Read a process's output in chunks into ``log`` (opened for appending), echoed to stdout with ``echo``; end it as
    ``Stalled`` after ``limit`` seconds without a byte (0: never), by the paced clock (``pace``). ``own_session`` says
    the process leads its own session or process group, so an interrupt ends its tree here; otherwise the caller's group
    got the signal too and the process is given ``DRAIN_SECONDS`` to end on its own. ``lines`` holds the decoded output
    lines when ``keep_lines``."""

    def __init__(self, process, *, log: Path, name: str, limit: float, echo: bool, own_session: bool,
                 job=None, keep_lines: bool = False):
        self.process, self.log, self.name, self.limit = process, log, name, limit
        self.echo, self.own_session, self.job, self.keep_lines = echo, own_session, job, keep_lines
        self.last, self.heard = pace.clock(), time.monotonic()  # the last output, by the paced and the wall clock
        self.tail = b"\n"
        self.waiting: list[tuple[str, TextIO]] = []
        self.lines: list[str] = []
        self._partial = ""
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")

    def _pump(self) -> None:
        stream = self.process.stdout
        read = getattr(stream, "read1", None) or stream.read
        with self.log.open("ab") as sink, self._echoing():
            while True:
                chunk = read(CHUNK)
                if not chunk:
                    break
                sink.write(chunk)
                sink.flush()
                if self.echo:
                    self._echo(chunk)
                if self.keep_lines:
                    self._keep(self._decoder.decode(chunk))
                self.last, self.heard = pace.clock(), time.monotonic()
        if self.keep_lines:
            self._keep(self._decoder.decode(b"", final=True))
            if self._partial:
                self.lines.append(self._partial.rstrip("\r"))
                self._partial = ""

    @contextlib.contextmanager
    def _echoing(self) -> Iterator[None]:
        """Hold back what ``say`` gets inside an echoed line, to that line's end or this echo's."""
        if not self.echo:
            yield
            return
        with _OUTPUT:
            _ECHOING.append(self)
        try:
            yield
        finally:
            with _OUTPUT:
                _ECHOING.remove(self)
                if self.waiting:
                    self.line_start()
                    self._say_waiting()

    def _echo(self, chunk: bytes) -> None:
        with _OUTPUT:
            if self.waiting and b"\n" in chunk:
                end = chunk.index(b"\n") + 1
                sys.stdout.buffer.write(chunk[:end])
                sys.stdout.buffer.flush()
                self._say_waiting()
                chunk = chunk[end:]
                self.tail = b"\n"
            if chunk:
                sys.stdout.buffer.write(chunk)
                sys.stdout.buffer.flush()
                self.tail = chunk[-1:]

    def _say_waiting(self) -> None:
        waiting, self.waiting = self.waiting, []
        for line, stream in waiting:
            print(line, file=stream, flush=True)

    def _keep(self, text: str) -> None:
        pieces = (self._partial + text).split("\n")
        self._partial = pieces.pop()
        self.lines.extend(piece.rstrip("\r") for piece in pieces)

    def line_start(self) -> None:
        """A newline on stdout when the echoed output stopped mid-line, so the next line starts a line."""
        if self.echo and self.tail != b"\n":
            sys.stdout.buffer.write(b"\n")
            sys.stdout.buffer.flush()
            self.tail = b"\n"

    def _finish(self, reader: threading.Thread) -> int:
        reader.join(DRAIN_SECONDS)
        return self.process.wait()

    def run(self, timeout: float | None = None) -> int | None:
        """The exit code; ``None`` when ``timeout`` ended the run first. Raises ``Stalled`` and passes on an
        interrupt after the tree has ended."""
        reader = threading.Thread(target=self._pump, daemon=True)
        started = self.last = pace.clock()
        self.heard = time.monotonic()
        reader.start()
        try:
            while reader.is_alive():
                reader.join(POLL_SECONDS)
                if not reader.is_alive():
                    break
                now = pace.clock()
                if timeout is not None and now - started > timeout:
                    self._end(snapshot(self.process.pid))
                    self._finish(reader)
                    return None
                if self.limit and now - self.last > self.limit:
                    self._stall(reader, time.monotonic() - self.heard)
        except KeyboardInterrupt:
            if self.own_session:
                self._end(snapshot(self.process.pid))
            else:
                reader.join(DRAIN_SECONDS)
                if reader.is_alive():
                    self._end(snapshot(self.process.pid))
            self._finish(reader)
            raise
        return self.process.wait()

    def _end(self, pids: Mapping[int, int]) -> None:
        end_tree(self.process.pid, pids, own_session=self.own_session, job=self.job)

    def _stall(self, reader: threading.Thread, silent: float) -> None:
        pids = snapshot(self.process.pid)
        self.line_start()
        listed = " ".join(str(pid) for pid in pids)
        print(f"{TOKEN} {self.name}: no output for {int(silent)}s; pids {listed}; log {self.log}", flush=True)
        for line in tail(self.log):
            print(line, flush=True)
        self._end(pids)
        self._finish(reader)
        raise Stalled(self.name, silent, tuple(pids), self.log)


def tail(log: Path, count: int = REPORTED_LINES) -> list[str]:
    """The last ``count`` lines of ``log``; none when it cannot be read."""
    try:
        return log.read_text(encoding="utf-8", errors="replace").splitlines()[-count:]
    except OSError:
        return []
