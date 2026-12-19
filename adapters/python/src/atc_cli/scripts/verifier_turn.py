"""The host's verifier turn: one integration verifier at a time across every project of the host
(docs/TESTKIT.md § Host worker budget)."""
from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
import json
import os
from pathlib import Path
import time

from atc_testkit import children, locations, stages, workers as host_workers

from integration_stop import stop

LOCK_FILE = "verifier.lock"
ROWS = "verifier-turn"
LOCK_OFFSET = 0
TIMEOUT = "VERIFIER_TURN_TIMEOUT"


@dataclass(frozen=True)
class TurnRow:
    """One run's row as another process reads it."""
    pid: int
    project: str
    task: str
    candidate: str
    log: str
    waiting_since: float | None
    held_since: float | None

    def name(self) -> str:
        return f"{self.project or '-'} {self.task or '-'} pid {self.pid}"

    def held_line(self, now: float) -> str:
        return f"held by {self.name()} for {host_workers._minutes(now - (self.held_since or now))}"

    def waiting_line(self, now: float) -> str:
        return f"{self.name()} waiting {host_workers._minutes(now - (self.waiting_since or now))}"


class _TurnRow(host_workers._OwnRow):
    """This run's row: the pool's locked, rewritten and removed row, with the turn's keys alone."""

    def __init__(self, rows: Path, values: dict) -> None:
        super().__init__(rows, "")
        self.data = {"pid": os.getpid(), "project": "", "task": "", "candidate": "", "log": "",
                     "waiting_since": None, "held_since": None, **values}
        self.update()


def _read(path: Path) -> TurnRow | None:
    try:
        with path.open("rb") as handle:
            data = json.loads(handle.read(host_workers.ROW_BYTES).decode("utf-8").strip() or "null")
        return TurnRow(int(data["pid"]), str(data["project"]), str(data["task"]), str(data["candidate"]),
                       str(data["log"]), data.get("waiting_since"), data.get("held_since"))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def rows(directory: Path, prune: bool) -> list[TurnRow]:
    """The live rows, oldest first; with ``prune`` a row nobody holds is removed."""
    found = []
    for path in sorted((directory / ROWS).glob("*.json")):
        row = _read(path) if host_workers._row_alive(path, prune=prune) else None
        if row is not None:
            found.append(row)
    return sorted(found, key=lambda row: row.held_since or row.waiting_since or 0.0)


def _holder(found: list[TurnRow]) -> TurnRow | None:
    return next((row for row in found if row.held_since is not None), None)


def _directory(environ: Mapping[str, str]) -> Path:
    directory = stages.pool_directory(environ)
    not_real = locations.not_a_real_directory(directory)
    if not_real:
        raise locations.Refusal(host_workers.POOL_UNSUITABLE, not_real, host_workers.POOL_EXIT)
    return directory


def _nested(holder: TurnRow | None) -> bool:
    """Whether this process or one of its ancestors holds the turn."""
    if holder is None:
        return False
    if holder.pid == os.getpid():
        return True
    try:
        return holder.pid in children.ancestors()
    except OSError:
        return False


@contextmanager
def turn(environ: Mapping[str, str], *, project: str, task: str, candidate: str, log: Path, timeout: float,
         say: Callable[[str], None], clock: Callable[[], float] = time.monotonic,
         sleep: Callable[[float], None] = time.sleep) -> Iterator[float]:
    """Hold the host's verifier turn for the block; yield the seconds waited for it. A run whose own process or an
    ancestor holds the turn is nested and takes none. Past ``timeout`` seconds of waiting it stops with
    ``VERIFIER_TURN_TIMEOUT`` (exit 3)."""
    directory = _directory(environ)
    try:
        (directory / ROWS).mkdir(parents=True, exist_ok=True)
        shared = host_workers._shared(directory / LOCK_FILE)
        # checked once: a nested run's ancestor already holds the turn, since a run that waits starts no verifier
        nested = _nested(_holder(rows(directory, prune=False)))
        if not nested:
            row = _TurnRow(directory / ROWS, {"project": project, "task": task, "candidate": candidate,
                                              "log": str(log)})
    except OSError as error:
        raise host_workers.unavailable(directory, error) from error
    if nested:
        yield 0.0
        return
    try:
        began, reported = clock(), None
        while not _take(shared):
            now = clock()
            if row.data["waiting_since"] is None:
                row.update(waiting_since=time.time())
            found = rows(directory, prune=True)
            holder = _holder(found)
            if now - began >= timeout:
                held = holder.name() if holder else "another run"
                raise stop(TIMEOUT, f"candidate verification for {candidate} waited {now - began:.0f}s for the "
                                    f"host's verifier turn, held by {held}; the candidate was not judged, run it "
                                    "again when the host is free", after_candidate=True)
            if reported is None or now - reported >= host_workers.REPORT_SECONDS:
                waiting = sum(1 for other in found if other.held_since is None)
                held = holder.held_line(time.time()) if holder else "held by another run"
                say(f"WAIT verifier turn: {held}; {waiting} waiting")
                reported = now
            sleep(host_workers.POLL_SECONDS)
        waited = clock() - began
        row.update(waiting_since=None, held_since=time.time())
        rows(directory, prune=True)  # a holder that ended since the last pass leaves its row
        try:
            yield waited
        finally:
            _give(shared)
    finally:
        row.remove()


def _take(shared: host_workers._Shared) -> bool:
    """Take the lock byte, unless a thread of this process holds it: a POSIX lock never conflicts with its own
    process, so the process tracks its own hold."""
    with shared.guard:
        if LOCK_OFFSET in shared.held or not host_workers._try_lock(shared.fd, LOCK_OFFSET):
            return False
        shared.held.add(LOCK_OFFSET)
        return True


def _give(shared: host_workers._Shared) -> None:
    with shared.guard:
        shared.held.discard(LOCK_OFFSET)
        host_workers._unlock(shared.fd, LOCK_OFFSET)


def status(environ: Mapping[str, str]) -> dict:
    """The turn as the `verifier_turn` field of `atc doctor --json`; it reads the rows and removes nothing."""
    now = time.time()
    try:
        directory = _directory(environ)
        found = rows(directory, prune=False) if (directory / ROWS).is_dir() else []
    except locations.Refusal as refusal:
        return {"state": "error", "token": refusal.token, "detail": f"{refusal.token} {refusal.detail}"}
    holder = _holder(found)
    waiters = [row for row in found if row.held_since is None]

    def shown(row: TurnRow, key: str, since: float | None, line: str) -> dict:
        return {"project": row.project, "task": row.task, "candidate": row.candidate, "pid": row.pid,
                key: round(now - since) if since else 0, "line": line}

    if holder is None:
        detail = f"free ({directory})" if not waiters else f"free, {len(waiters)} waiting ({directory})"
    else:
        detail = f"{holder.held_line(now)}, {len(waiters)} waiting ({directory})"
    return {"state": "free" if holder is None else "held", "directory": str(directory),
            "holder": None if holder is None else shown(holder, "held_seconds", holder.held_since,
                                                        holder.held_line(now)),
            "waiters": [shown(row, "waiting_seconds", row.waiting_since, row.waiting_line(now)) for row in waiters],
            "detail": detail}
