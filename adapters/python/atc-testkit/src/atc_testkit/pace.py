"""The pace of running work: full, or low while the user's programs or windows ask for it (docs/WORKFLOW.md § Sharing
the host).

A ``Pacer`` looks every ``LOOK`` seconds at what sets the pace, moves the Jobs of this process's work to the processors
of that pace, and keeps the paced clock by which limits on running work are judged. Processes share nothing but the hand
file: each looks for itself.
"""
from __future__ import annotations

from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
import json
import os
from pathlib import Path
import threading
import time
from typing import TYPE_CHECKING

from . import children, cores, locations

if TYPE_CHECKING:
    from . import host

FULL, LOW = "full", "low"
HAND, WINDOW, PROGRAM = "hand", "window", "program"
LOOK = 5.0  # seconds between two looks
LOW_RATE = 0.25  # what a second at a low pace counts toward a limit on running work
HAND_SECONDS = 3 * 3600
HAND_MOST = 48 * 3600  # further ahead than any clock time ``atc host --until`` takes: the file was not written by it
NOTED = 60.0  # slowed seconds from which a run's end names them
HAND_FILE = "pace-hand.json"
SHORT_LIMIT = "a test with a short time limit may fail for that alone"


@dataclass(frozen=True)
class Pace:
    """``cause`` is what sets it, ``until`` when that ends, ``entry`` the number of the program in the user's list."""
    pace: str
    cause: str | None = None
    until: float | None = None
    entry: int | None = None


def decide(hand: Pace | None, window: float | None, entry: int | None) -> Pace:
    """The pace set by hand, else ``low`` inside a quiet window that ends at ``window``, else ``low`` while the
    program ``entry`` runs, else ``full``."""
    if hand is not None:
        return hand
    if window is not None:
        return Pace(LOW, WINDOW, until=window)
    if entry is not None:
        return Pace(LOW, PROGRAM, entry=entry)
    return Pace(FULL)


def entry(names: Sequence[str], running: Collection[str]) -> int | None:
    """The number, from 1, of the first of ``names`` that runs; ``running`` holds lower-case file names."""
    return next((number for number, name in enumerate(names, 1) if name.lower() in running), None)


def running() -> frozenset[str] | None:
    """The file names of all processes, in lower case; ``None`` outside Windows or when they cannot be read."""
    if os.name != "nt":
        return None
    try:
        return frozenset(name.lower() for _pid, _parent, name in children._windows_entries())
    except OSError:
        return None


def program(settings: host.Settings, last: int | None = None) -> tuple[int | None, bool]:
    """The entry of the user's list that runs, and whether the programs were read. ``last`` is the entry found before,
    which stays when they were not; they are not listed when the user named none."""
    if not settings.programs:
        return None, True
    names = running()
    return (last, False) if names is None else (entry(settings.programs, names), True)


def at(directory: Path, settings: host.Settings, now: float, found: int | None) -> Pace:
    """The pace at ``now`` with the entry ``found`` running."""
    from . import host
    return decide(read_hand(directory, now), host.quiet_until(settings.quiet, now), found)


def look(directory: Path, settings: host.Settings, now: float) -> tuple[Pace, bool]:
    """One look on its own: the pace, and whether the running programs were read."""
    found, read = program(settings)
    return at(directory, settings, now, found), read


def read_hand(directory: Path, now: float) -> Pace | None:
    """What ``atc host --pace`` set; ``None`` when nothing is set, its time is over or the file cannot be read."""
    try:
        data = json.loads((directory / HAND_FILE).read_text(encoding="utf-8"))
        pace, until = data["pace"], float(data["until"])
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        return None
    return Pace(pace, HAND, until=until) if pace in (FULL, LOW) and now < until <= now + HAND_MOST else None


def put_hand(directory: Path, pace: str | None, until: float | None) -> None:
    """Set ``pace`` until ``until``; ``None`` goes back to the settings."""
    if pace is None:
        (directory / HAND_FILE).unlink(missing_ok=True)
        return
    temporary = directory / f"{HAND_FILE}.{os.getpid()}.tmp"
    try:
        temporary.write_text(json.dumps({"pace": pace, "until": until}), encoding="utf-8")
        os.replace(temporary, directory / HAND_FILE)
    finally:
        temporary.unlink(missing_ok=True)


def text(pace: Pace) -> str:
    """``low: quiet window to 09:30``, as ``PACE`` lines and ``atc host`` name it."""
    from . import host
    if pace.cause == HAND:
        return f"{pace.pace}: set by hand to {host.clock_time(pace.until)}"
    if pace.cause == WINDOW:
        return f"{pace.pace}: quiet window to {host.clock_time(pace.until)}"
    if pace.cause == PROGRAM:
        return f"{pace.pace}: a program of host_yield_programs runs (entry {pace.entry})"
    return pace.pace


class Held:
    """One process tree of the work. ``job`` is its Job, ``None`` without one; ``mask`` the affinity it was given
    last, ``None`` before any."""

    def __init__(self, job: int | None):
        self.job = job
        self.mask: int | None = None


class Pacer:
    """This process's view of the pace, and the process trees it moves by it.

    ``nested`` is for a process inside registered work, whose holder moves the whole tree and says the lines: it
    counts as slowed while its own processors lie within the ``low`` ones. One lock covers the trees, the pace and
    the clock; no line is said under it."""

    def __init__(self, directory: Path, settings: host.Settings, say: Callable[[str], None], nested: bool = False):
        self.directory, self.settings, self.say, self.nested = directory, settings, say, nested
        self.pace = Pace(FULL)
        self.masks = cores.masks()
        self.movable = not nested and cores.movable()
        self._confined = False
        self._entry: int | None = None
        self._held: list[Held] = []
        self._said: str | None = None
        self._lock, self._saying = threading.Lock(), threading.Lock()
        self._wall = self._paced = time.monotonic()
        self._slowed = 0.0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """The first look, then the thread that makes the later ones."""
        self.look()
        self._thread = threading.Thread(target=self._run, name="atc-testkit-pacer", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join()

    def _run(self) -> None:
        while not self._stop.wait(LOOK):
            self.look()

    def look(self) -> None:
        """One look; one that fails leaves the pace as it is."""
        with suppress(Exception):
            entry, _read = program(self.settings, self._entry)
            found = at(self.directory, self.settings, time.time(), entry)
            confined = self.nested and self.masks is not None and self._within_low()
            with self._lock:
                self._tick()
                self.pace, self._entry = found, entry
                self._confined = confined
                for held in self._held:
                    self._move(held)
        self._tell()

    def _within_low(self) -> bool:
        own = cores.own_mask()
        return own != 0 and own & ~self.masks.low == 0

    def _move(self, held: Held) -> None:
        """Give the tree the processors of the pace; one that was never at ``low`` is not touched."""
        if not self.movable or held.job is None:
            return
        wanted = self.masks.low if self.pace.pace == LOW else self.masks.full
        if held.mask == wanted or held.mask is None and self.pace.pace == FULL:
            return
        if cores.confine(held.job, wanted):
            held.mask = wanted

    def add(self, job: int | None) -> Held:
        """Take in a process tree of the work; ``job`` is ``None`` when it has no Job."""
        held = Held(job)
        with self._lock:
            self._tick()
            self._move(held)
            self._held.append(held)
        self._tell()
        return held

    def remove(self, held: Held) -> None:
        """Let the tree go; no call on its Job is under way or follows once this returns."""
        with self._lock:
            self._tick()
            self._held.remove(held)

    def _rate(self) -> float:
        if self.nested:
            return LOW_RATE if self._confined else 1.0
        slowed = (self.pace.pace == LOW and self.movable and bool(self._held)
                  and all(held.mask == self.masks.low for held in self._held))
        return LOW_RATE if slowed else 1.0

    def _tick(self) -> None:
        now, rate = time.monotonic(), self._rate()
        passed, self._wall = now - self._wall, now
        self._paced += passed * rate
        if rate < 1:
            self._slowed += passed

    def clock(self) -> float:
        """Paced seconds; it takes the place of ``time.monotonic`` where running work is timed."""
        with self._lock:
            self._tick()
            return self._paced

    def slowed(self) -> float:
        """The wall seconds that counted at ``LOW_RATE`` so far."""
        with self._lock:
            self._tick()
            return self._slowed

    def _tell(self) -> None:
        """Say the pace when it is another than the last line said, while a tree of the outermost process runs."""
        with self._saying:
            with self._lock:
                known = text(self.pace)
                if (self.nested or not self._held or known == self._said
                        or self._said is None and self.pace.pace == FULL):
                    return
                self._said = known
                tail = "" if self.pace.pace == FULL else (
                    "; time limits run at a quarter" if self._rate() < 1 else "; running work is not moved")
            with suppress(OSError, ValueError):
                self.say(f"PACE {known}{tail}")


_CURRENT: Pacer | None = None


@contextmanager
def following(environ: Mapping[str, str], say: Callable[[str], None], config: Path | None = None) -> Iterator[Pacer | None]:
    """Follow the pace for the block; inside another ``following`` of this process its pacer is given.

    ``None`` with ``CI`` set and inside a test run, where no rule of the pace applies, and when the host's settings
    are out of form: that is said once, and the run goes on at full speed by the wall clock."""
    global _CURRENT
    from . import host, stages, workers
    if _CURRENT is not None:
        yield _CURRENT
        return
    if environ.get("CI") or environ.get(workers.HELD):
        yield None
        return
    try:
        settings = host.settings(environ, config)
    except locations.Refusal as refusal:
        say(f"WARNING host settings not used, this run does not give way: {refusal.detail}")
        yield None
        return
    directory = stages.pool_directory(environ)
    pacer = Pacer(directory, settings, say, nested=host.enclosing(directory) is not None)
    pacer.start()
    _CURRENT = pacer
    try:
        yield pacer
    finally:
        _CURRENT = None
        pacer.stop()


def current() -> Pacer | None:
    return _CURRENT


def low() -> bool:
    return _CURRENT is not None and _CURRENT.pace.pace == LOW


def clock() -> float:
    """The paced clock; ``time.monotonic`` where nothing follows the pace."""
    return time.monotonic() if _CURRENT is None else _CURRENT.clock()


def slowed() -> float:
    return 0.0 if _CURRENT is None else _CURRENT.slowed()


def low_workers() -> int | None:
    """The most workers a run starts with at a ``low`` pace: its processors, or a third of the machine's where it
    gives no answer; ``None`` while the pace is ``full``."""
    if not low():
        return None
    from . import stages
    masks = _CURRENT.masks
    return -(-stages.most_host_workers() // 3) if masks is None else masks.low.bit_count()


def slowed_text(slowed: float, total: float) -> str:
    """``slowed 12m of 20m``; empty below ``NOTED``."""
    from . import workers
    return f"slowed {workers._minutes(slowed)} of {workers._minutes(total)}" if slowed >= NOTED else ""
