"""Who may start on this host, and when (docs/WORKFLOW.md § Sharing the host): settings, registry, rules and claim.

Registered work, a verification or ``atc run``, writes the same ledger row a test run writes (``workers``), with the
keys of ``entry`` more; a row without ``kind`` is a test run. ``startable`` decides from one reading alone. A reading
and what is decided by it happen under the decision byte (``deciding``), so two passes never use the same room.
``claim`` registers work, waits for its start and holds what it took until it ends.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import threading
import time
from typing import NamedTuple

from . import card, children, cores, elapsed, locations, pace, servers, workers

RUN = "run"
VERIFICATION = "verification"
MEMORY = "memory"
PROCESSORS = "processors"
GRAPHICS = "graphics"
CARD = "card"
SERVER = "server"
QUIET = "quiet"
ORDER = "order"
TOKENS = "tokens"

NESTED = "HOST_NESTED"
NESTED_EXIT = 9
TOO_LATE = "HOST_TOO_LATE"
WAIT_TIMEOUT = "HOST_WAIT_TIMEOUT"
TURN_TIMEOUT = "VERIFIER_TURN_TIMEOUT"
INTERRUPTED = "INTERRUPTED"
STOP_EXIT = 1
FIRST_FILE = "host-first.json"
RECORD_FILE = "host.jsonl"
REPORT_SECONDS = 600
SAMPLE_SECONDS = 5.0
ROW_TRIES = 5
ROW_SECONDS = 0.02
DECISION = 1 << 21
DECISION_TRIES = 25
DECISION_SECONDS = 0.02
SMALL = 2
DAY = 24 * 60
WEEK = 7 * DAY
GAP_SLACK = 10  # minutes after a quiet window in which work that just fits the time to the next one can start

RESERVE_KEY = "host_memory_reserve_gib"
GRAPHICS_KEY = "host_graphics_memory_gib"
KEEP_KEY = "host_keep_place_minutes"
VERIFICATION_WAIT_KEY = "host_verification_max_wait_minutes"
RUN_WAIT_KEY = "host_run_max_wait_minutes"
QUIET_KEY = "host_quiet"
QUIET_WORKERS_KEY = "host_quiet_workers"
OUTSIDE_KEY = "host_outside_pool"
PROGRAMS_KEY = "host_yield_programs"
DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
EVERY_DAY = frozenset(range(len(DAYS)))
_SPAN = rf"(?:{'|'.join(DAYS)})(?:-(?:{'|'.join(DAYS)}))?"
WINDOW = re.compile(rf"(?:({_SPAN}(?:,{_SPAN})*) )?([01]\d|2[0-3]):([0-5]\d)-([01]\d|2[0-3]):([0-5]\d)")


@dataclass(frozen=True)
class Window:
    """A quiet window in minutes of the local day; one whose end is before its start crosses midnight. ``days`` are
    those it starts on, Monday first, and ``workers`` is the most a test run that starts inside it takes, 0 for none."""
    start: int
    end: int
    days: frozenset[int] = EVERY_DAY
    workers: int = 2

    @property
    def minutes(self) -> int:
        return (self.end - self.start) % DAY


@dataclass(frozen=True)
class Settings:
    """The host's settings (docs/ATC_HOME.md § Host settings), in bytes and seconds."""
    pool: int  # test_worker_pool, or its default size when that is 0
    tokens: bool  # false with test_worker_pool = 0: none are taken
    cpus: int
    reserve: int
    graphics: int | None
    keep_seconds: float
    verification_wait: float
    run_wait: float
    quiet: tuple[Window, ...]
    outside: Mapping[str, int]
    programs: tuple[str, ...] = ()  # those the user wants work to give way to while they run


@dataclass(frozen=True)
class Need:
    """What a piece of registered work claims."""
    kind: str
    project: str
    task: str
    memory: int
    processors: int  # 0 for a pooled verification
    pooled: bool
    gpu_memory: int
    minutes: int
    finish_by: float | None = None
    server: int | None = None  # the TCP port of a server outside the work's own processes

    @property
    def small(self) -> bool:
        return self.kind != VERIFICATION and self.processors <= SMALL

    def name(self) -> str:
        return f"{self.project} {self.task}"


@dataclass(frozen=True)
class Work:
    """One registered row; ``since`` is when its wait began, or its run once it runs."""
    id: str
    pid: int
    need: Need
    since: float
    used: int | None = None
    blocks: frozenset[str] = frozenset()
    card: str | None = None  # what a waiting drawing says of the graphics card (``card.Card.judge``)


@dataclass(frozen=True)
class TestRun:
    """One test run that holds tokens; ``inside`` is the running verification it descends from."""
    __test__ = False  # no test class, whatever its name

    pid: int
    label: str
    reserved: int
    granted_at: float
    inside: str | None = None
    workers: int = 0


@dataclass(frozen=True)
class Host:
    """One reading of the host."""
    available: int | None
    tokens_free: int
    turnstile_free: bool  # the reader holds the turnstile, so no test run waits for tokens before it
    running: tuple[Work, ...] = ()
    waiting: tuple[Work, ...] = ()
    tests: tuple[TestRun, ...] = ()
    first: str | None = None


@dataclass(frozen=True)
class Verdict:
    """What the rules say of one waiter."""
    start: bool
    lacks: frozenset[str]
    blocks: frozenset[str]  # what its kept place blocks for later waiters
    pauses: frozenset[str]  # of MEMORY and TOKENS: what its row's ``blocks`` says to test runs
    tight: bool = False  # it starts with less memory free than it claims
    takes: bool = False  # its room is gone for the later waiters: it starts, or waits only for readings of the card


# Settings

def settings(environ: Mapping[str, str], config: Path | None = None) -> Settings:
    """The host file's settings; one out of its form or range raises ``ATC_CONFIG_INVALID``."""
    from . import stages
    table, path = stages.host_table(environ, config), stages.host_config() if config is None else config

    def whole(key: str, default: int | None, least: int, most: int) -> int | None:
        value = stages._host_integer(table, key, least, most, config)
        return default if value is None else value

    cpus = stages.most_host_workers()
    size = stages.pool_size(table, config)
    pool = size or workers.default_pool_size(cpus)
    graphics = whole(GRAPHICS_KEY, None, 1, 1024)
    return Settings(pool, bool(size), cpus, whole(RESERVE_KEY, 3, 0, 1024) * workers.GIB,
                    None if graphics is None else graphics * workers.GIB, whole(KEEP_KEY, 20, 1, DAY) * 60.0,
                    whole(VERIFICATION_WAIT_KEY, 120, 1, DAY) * 60.0, whole(RUN_WAIT_KEY, 480, 1, DAY) * 60.0,
                    _windows(table.get(QUIET_KEY, []), path, whole(QUIET_WORKERS_KEY, min(2, cpus), 1, cpus), cpus),
                    _outside(table.get(OUTSIDE_KEY, {}), pool, path), _programs(table.get(PROGRAMS_KEY, []), path))


def _invalid(path: Path, key: str, value: object, rule: str) -> locations.Refusal:
    from . import stages
    return locations.Refusal(stages.CONFIG_INVALID, f"{path}: {key} = {value!r} is not {rule}", stages.CONFIG_EXIT)


def _windows(value: object, path: Path, workers_default: int, cpus: int) -> tuple[Window, ...]:
    rule = ('a list of local times such as ["03:00-03:30", "Mon-Fri 21:00-21:30"] or '
            f'{{ time = "Mon 08:45-09:30", workers = 0 }}, workers from 0 to {cpus}')
    windows = [_window(each, workers_default, cpus) for each in value] if isinstance(value, list) else [None]
    if None in windows:
        raise _invalid(path, QUIET_KEY, value, rule)
    if windows and not longest_gap(windows):
        raise _invalid(path, QUIET_KEY, value, "a list of windows with time between them")
    return tuple(windows)


def _window(value: object, count: int, cpus: int) -> Window | None:
    """One entry of ``host_quiet``, a time or a table with a worker count of its own; ``None`` for any other form."""
    if isinstance(value, dict):
        if not {"time"} <= value.keys() <= {"time", "workers"}:
            return None
        count = value.get("workers", count)
        if not isinstance(count, int) or isinstance(count, bool) or not 0 <= count <= cpus:
            return None
        value = value["time"]
    found = WINDOW.fullmatch(value) if isinstance(value, str) else None
    if found is None or found.group(2, 3) == found.group(4, 5):
        return None
    first, second, third, fourth = map(int, found.group(2, 3, 4, 5))
    return Window(first * 60 + second, third * 60 + fourth, _days(found.group(1)), count)


def _days(text: str | None) -> frozenset[int]:
    """The days of ``Mon,Wed-Fri``; a range may wrap over Sunday."""
    if text is None:
        return EVERY_DAY
    days: set[int] = set()
    for part in text.split(","):
        first, _, last = part.partition("-")
        start = DAYS.index(first)
        length = (DAYS.index(last or first) - start) % len(DAYS)
        days |= {(start + offset) % len(DAYS) for offset in range(length + 1)}
    return frozenset(days)


def _programs(value: object, path: Path) -> tuple[str, ...]:
    """The programs of ``host_yield_programs``; a refusal names the entry by its number and shows no value."""
    from . import stages

    def refused(which: str) -> locations.Refusal:
        return locations.Refusal(stages.CONFIG_INVALID, f"{path}: {PROGRAMS_KEY}{which}", stages.CONFIG_EXIT)

    if not isinstance(value, list):
        raise refused(' is not a list of program file names such as ["render.exe"]')
    for number, name in enumerate(value, 1):
        if not isinstance(name, str) or not name.strip() or "/" in name or "\\" in name:
            raise refused(f', entry {number}, is not a program file name without a folder such as "render.exe"')
    return tuple(value)


def _outside(value: object, pool: int, path: Path) -> dict[str, int]:
    if not isinstance(value, dict) or not all(
            isinstance(count, int) and not isinstance(count, bool) and 1 <= count <= pool for count in value.values()):
        raise _invalid(path, OUTSIDE_KEY, value, f"a table of projects with 1 to {pool} processors each")
    return dict(value)


# Quiet windows

def longest_gap(windows: Sequence[Window]) -> int:
    """The longest time between two windows, in minutes of the week; 0 when they leave none."""
    spans = sorted((day * DAY + window.start, day * DAY + window.start + window.minutes)
                   for window in windows for day in window.days)
    if not spans:
        return WEEK
    longest, reached = 0, max(end for _, end in spans) - WEEK
    for start, end in spans:
        longest, reached = max(longest, start - reached), max(reached, end)
    return longest


def _spans(windows: Sequence[Window], now: float) -> list[tuple[float, float]]:
    """The windows that start within a week of ``now`` as timestamps."""
    day, spans = time.localtime(now), []
    for window in windows:
        for offset in range(-7, 8):
            if (day.tm_wday + offset) % 7 not in window.days:
                continue
            ends = offset + (window.end < window.start)
            spans.append(tuple(time.mktime((day.tm_year, day.tm_mon, day.tm_mday + days, 0, minute, 0, 0, 0, -1))
                               for days, minute in ((offset, window.start), (ends, window.end))))
    return sorted(spans)


def quiet_until(windows: Sequence[Window], now: float) -> float | None:
    """The end of the window ``now`` is in, that of one that follows without a gap included; ``None`` outside."""
    until = None
    for start, end in _spans(windows, now):
        if start <= (now if until is None else until) < end:
            until = end
    return until


def window_workers(windows: Sequence[Window], now: float) -> int | None:
    """The most workers of a test run that starts now, the least of the windows ``now`` is in; ``None`` outside."""
    return min((window.workers for window in windows if quiet_until((window,), now) is not None), default=None)


def next_quiet(windows: Sequence[Window], now: float) -> float | None:
    """The start of the next window after ``now``."""
    return min((start for start, _ in _spans(windows, now) if start > now), default=None)


def clock_time(moment: float) -> str:
    return time.strftime("%H:%M", time.localtime(moment))


# The registry

def entry(need: Need) -> dict:
    """The keys registered work adds to its ledger row. ``reserved`` stays 0: the test runner inside a verification
    subtracts every other row's for its first minute, so a claim there would cut that verification's own workers."""
    return {"kind": need.kind, "project": need.project, "task": need.task, "memory": need.memory, "used": None,
            "processors": need.processors, "pooled": need.pooled, "gpu_memory": need.gpu_memory,
            "minutes": need.minutes, "finish_by": need.finish_by, "server": need.server,
            "blocks": [], "reserved": 0}


def _work(path: Path, data: dict) -> Work:
    finish_by, used, server = data.get("finish_by"), data.get("used"), data.get("server")
    need = Need(str(data["kind"]), str(data["project"]), str(data["task"]), int(data["memory"]),
                int(data["processors"]), bool(data["pooled"]), int(data["gpu_memory"]), int(data["minutes"]),
                None if finish_by is None else float(finish_by), None if server is None else int(server))
    since = data["waiting_since"] if data.get("granted_at") is None else data["granted_at"]
    return Work(path.stem, int(data["pid"]), need, float(since), None if used is None else int(used),
                frozenset(map(str, data.get("blocks") or ())), data.get("card"))


def _rows(directory: Path, prune: bool) -> Iterator[tuple[Path, dict]]:
    """Every live row's data; only the row's lock says that its process lives."""
    for path in sorted((directory / workers.ROWS).glob("*.json")):
        data = _settled(path) if workers._row_alive(path, prune=prune) else None
        if data is not None:
            yield path, data


def _settled(path: Path) -> dict | None:
    """What a live row says. One read in the middle of a write, or before its first, is read again: left out, its
    claim would count as free. ``None`` for a row that is gone, or that says nothing after ``ROW_TRIES`` reads."""
    for attempt in range(ROW_TRIES):
        if attempt:
            time.sleep(ROW_SECONDS)
        try:
            data = workers._row_data(path)
        except OSError:
            return None
        except ValueError:
            continue
        if isinstance(data, dict):
            return data
    return None


def _registry(directory: Path, prune: bool) -> tuple[list[Work], list[Work], list[TestRun]]:
    running, waiting, tests = [], [], []
    for path, data in _rows(directory, prune):
        try:
            if data.get("kind"):
                work = _work(path, data)
                (waiting if data.get("granted_at") is None else running).append(work)
            elif data["tokens"]:
                tests.append(TestRun(int(data["pid"]), str(data["label"]), int(data["reserved"]),
                                     float(data["granted_at"] or 0), workers=len(data["tokens"])))
        except (KeyError, TypeError, ValueError):  # no row of this registry
            continue
    return running, waiting, tests


def _lineage(pid: int) -> list[int]:
    """``pid`` and its live ancestors, nearest first; only itself when they cannot be read."""
    try:
        return [pid, *children.ancestors(pid)]
    except OSError:
        return [pid]


def named_first(directory: Path, now: float) -> tuple[str, float] | None:
    """What ``atc host --first`` names and when that ends; ``None`` when nothing is named or its time is over."""
    try:
        data = json.loads((directory / FIRST_FILE).read_text(encoding="utf-8"))
        name, until = str(data["name"]), float(data["until"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return (name, until) if until > now else None


def put_first(directory: Path, name: str, now: float) -> None:
    """Name what goes first until the local day ends."""
    day = time.localtime(now)
    until = time.mktime((day.tm_year, day.tm_mon, day.tm_mday + 1, 0, 0, 0, 0, 0, -1))
    temporary = directory / f"{FIRST_FILE}.{os.getpid()}.tmp"
    try:
        temporary.write_text(json.dumps({"name": name, "until": until}), encoding="utf-8")
        os.replace(temporary, directory / FIRST_FILE)
    finally:
        temporary.unlink(missing_ok=True)


def clear_first(directory: Path) -> None:
    (directory / FIRST_FILE).unlink(missing_ok=True)


def read(pool: workers.Pool, *, turnstile: bool, prune: bool = True) -> Host:
    """One reading of ``pool``'s host. ``turnstile`` says whether the caller holds the turnstile."""
    running, waiting, tests = _registry(pool.directory, prune)
    verifications = {work.pid: work.id for work in running if work.need.kind == VERIFICATION}
    if verifications:
        tests = [replace(run, inside=next((verifications[pid] for pid in _lineage(run.pid) if pid in verifications),
                                          None)) for run in tests]
    first = named_first(pool.directory, time.time())
    return Host(workers.available_memory(), pool.free(), turnstile, tuple(running), tuple(waiting), tuple(tests),
                None if first is None else first[0])


def look(environ: Mapping[str, str], settings: Settings) -> Host:
    """One reading for a person: it removes no row and makes no directory."""
    from . import stages
    directory = stages.pool_directory(environ)
    not_real = locations.not_a_real_directory(directory)
    if not_real:
        raise locations.Refusal(workers.POOL_UNSUITABLE, not_real, workers.POOL_EXIT)
    if not (directory / workers.POOL_FILE).exists():
        return Host(workers.available_memory(), settings.pool, True)
    pool = workers.Pool(directory, settings.pool)
    with deciding(pool) as decides:
        turnstile = decides and pool.try_take(0)
        try:
            return read(pool, turnstile=turnstile or not decides, prune=False)
        finally:
            if turnstile:
                pool.give([0])


@contextmanager
def deciding(pool: workers.Pool) -> Iterator[bool]:
    """Hold the decision byte for one pass; false when another pass held it all along, and then nothing is decided."""
    held = False
    for attempt in range(DECISION_TRIES):
        if attempt:
            time.sleep(DECISION_SECONDS)
        if held := pool.try_take(DECISION):
            break
    try:
        yield held
    finally:
        if held:
            pool.give([DECISION])


def enclosing(directory: Path) -> Work | TestRun | None:
    """The running work, or the test run that holds tokens, this process is inside of; the nearest one."""
    running, _, tests = _registry(directory, prune=False)
    if not running and not tests:
        return None
    around = {found.pid: found for found in (*tests, *running)}
    return next((around[pid] for pid in _lineage(os.getpid()) if pid in around), None)


def refuse_nested(label: str, around: Work | TestRun | None) -> None:
    """Stop a test run that would queue for the host while the ``atc run`` around it holds a part of it."""
    if inside_run(around):
        raise locations.Refusal(NESTED, f"{_nested_text(label, around)}; run it on its own", NESTED_EXIT)


def inside_run(around: Work | TestRun | None) -> bool:
    return isinstance(around, Work) and around.need.kind == RUN


def _nested_text(label: str, around: Work) -> str:
    return f"{label} is inside atc run of {around.need.name()}, pid {around.pid}"


# The rules

def untaken(host: Host, now: float, inside: str | None = None) -> int:
    """Bytes that count as available and are claimed: what each running claim has not taken yet, and what each test
    run granted within ``workers.RAMP_SECONDS`` reserves. A test run inside a verification is in that one's claim;
    for a caller ``inside`` a verification its claim is left out and the test runs in it are counted."""
    claimed = sum(max(0, work.need.memory - (work.used or 0)) for work in host.running if work.id != inside)
    return claimed + sum(run.reserved for run in host.tests
                         if run.inside in (None, inside) and now - run.granted_at < workers.RAMP_SECONDS)


def blocked(host: Host) -> Work | None:
    """The kept place a test run pauses for: the longest wait whose row blocks test runs."""
    return min((work for work in host.waiting if work.blocks), key=lambda work: work.since, default=None)


def _long_wait(work: Work, settings: Settings, now: float) -> bool:
    return now - work.since >= settings.keep_seconds


def _named(work: Work, host: Host) -> bool:
    return host.first in (work.need.project, work.need.task)


def is_kept(work: Work, host: Host, settings: Settings, now: float) -> bool:
    """Whether the place of a waiter is kept: it waited long enough, or ``--first`` names it."""
    return _long_wait(work, settings, now) or _named(work, host)


def in_order(host: Host, settings: Settings, now: float) -> list[Work]:
    """The waiters, the one that goes first at the front."""
    return sorted(host.waiting, key=lambda work: _rank(work, host, settings, now))


def _rank(work: Work, host: Host, settings: Settings, now: float) -> tuple:
    need, kept = work.need, _long_wait(work, settings, now)
    return (not _named(work, host),
            need.finish_by is None, 0 if need.finish_by is None else need.finish_by - need.minutes * 60,
            not kept, work.since if kept else 0, need.minutes, work.since, work.id)


class _Room:
    """What one walk over the waiters has left to give."""

    def __init__(self, host: Host, settings: Settings, now: float):
        self.settings, self.now = settings, now
        self.available = None if host.available is None else host.available - untaken(host, now)
        self.tokens, self.turnstile = host.tokens_free, host.turnstile_free
        self.small = self.heavy = 0
        self.pooled = False
        self.registered = False
        self.graphics: list[int] = []
        self.servers: set[int] = set()
        self.tests = sum(run.reserved for run in host.tests if run.inside is None)
        self.kept = -(-2 * settings.pool // 3)  # the workers kept for a pooled verification
        self.small_limit = max(SMALL, settings.cpus - settings.pool)
        self.quiet = quiet_until(settings.quiet, now) is not None
        self.until = next_quiet(settings.quiet, now)
        self.longest = longest_gap(settings.quiet)
        for work in host.running:
            self._occupy(work.need)

    def _occupy(self, need: Need) -> None:
        self.registered = True
        if need.pooled:
            self.pooled = True
        elif need.small:
            self.small += need.processors
        else:
            self.heavy += need.processors
        if need.gpu_memory:
            self.graphics.append(need.gpu_memory)
        if need.server is not None:
            self.servers.add(need.server)

    def take(self, need: Need) -> None:
        self._occupy(need)
        if self.available is not None:
            self.available -= need.memory
        if not need.pooled and not need.small:
            self.tokens -= need.processors

    def missing(self, need: Need) -> int:
        """Bytes of memory ``need`` lacks; 0 when it fits, or memory is unknown."""
        return 0 if self.available is None else max(0, need.memory + self.settings.reserve - self.available)

    def held_back(self, need: Need) -> bool:
        """Whether a quiet window holds ``need`` back."""
        if need.small and not need.gpu_memory:
            return False
        return self.quiet or need.minutes <= self.longest - GAP_SLACK and self.reaches_window(need)

    def reaches_window(self, need: Need) -> bool:
        return self.until is not None and self.now + need.minutes * 60 > self.until

    def lacks_processors(self, need: Need) -> tuple[bool, bool]:
        """Whether ``need`` lacks processors, and whether free tokens or the turnstile are all it lacks of them."""
        pool, kept = self.settings.pool, self.kept
        if need.pooled:
            return self.pooled or self.heavy > pool - kept, False
        if need.small:
            return self.small + need.processors > self.small_limit, False
        if self.spoken_for() + need.processors > pool:
            return True, False
        waits = self.settings.tokens and (not self.turnstile or self.tokens < need.processors)
        return waits, waits

    def spoken_for(self) -> int:
        """The pool's workers registered work holds, and those kept for a pooled verification that runs."""
        return self.heavy + (self.kept if self.pooled else 0)

    def lacks_graphics(self, need: Need) -> bool:
        if not need.gpu_memory:
            return False
        most = self.settings.graphics
        return bool(self.graphics) if most is None else sum(self.graphics) + need.gpu_memory > most


def _uses(need: Need) -> set[tuple[str, int | None]]:
    """The resources ``need`` takes a part of, each with which part: whether it is that of small work, for a kept place
    that lacks processors blocks its own kind of work only, and the port of a server."""
    return {(MEMORY, 0), (PROCESSORS, int(need.small)), (SERVER, need.server),
            *([(GRAPHICS, 0)] if need.gpu_memory else ())}


def startable(host: Host, settings: Settings, now: float, low: bool = False) -> dict[str, Verdict]:
    """The verdict on every waiter, by its row's id (docs/WORKFLOW.md § Sharing the host).

    The walk takes the waiters in order, and what one that starts needs is gone for the next. One that does not fit is
    passed over; once its place is kept, nothing after it starts that needs what it lacks. ``low`` is the host's pace:
    then missing memory is waived for a verification whose place is kept and for nothing else, and other work that
    lacks memory keeps nothing from the others."""
    room, verdicts, blocked_uses = _Room(host, settings, now), {}, set()
    alone = not host.running and not host.tests
    for work in in_order(host, settings, now):
        need, lacks = work.need, set()
        drawing = work.card if need.gpu_memory else None
        if room.held_back(need):
            lacks.add(QUIET)
        if drawing == card.TAKEN:
            lacks.add(CARD)
        held, kept = bool(lacks), is_kept(work, host, settings, now)
        without_processors, only_tokens = room.lacks_processors(need)
        if without_processors:
            lacks.add(PROCESSORS)
        if room.lacks_graphics(need):
            lacks.add(GRAPHICS)
        if need.server in room.servers:  # what it grows by cannot be divided between two
            lacks.add(SERVER)
        missing = room.missing(need)
        tight = room.available is not None and need.memory > room.available
        # alone, waiting would free no memory the registry knows of; at a low pace another program may hold it
        waived = not held and (kept and need.kind == VERIFICATION if low else alone)
        if waived:
            alone = False
        elif missing:
            lacks.add(MEMORY)
        if _uses(need) & blocked_uses:
            lacks.add(ORDER)
        blocks, pauses = set(), set()
        if takes := not lacks:
            room.take(need)
            if drawing == card.UNREAD:  # it would start: its room is set aside until the card is read
                lacks.add(CARD)
        elif kept and not held and not (low and MEMORY in lacks):
            blocks = lacks & {MEMORY, PROCESSORS, GRAPHICS, SERVER}
            blocked_uses |= {use for use in _uses(need) if use[0] in blocks}
            if only_tokens:
                pauses.add(TOKENS)
            if MEMORY in lacks and (not room.registered or room.tests >= missing):
                pauses.add(MEMORY)
        verdicts[work.id] = Verdict(not lacks, frozenset(lacks), frozenset(blocks), frozenset(pauses),
                                    waived and not lacks and tight, takes)
    return verdicts


# What a wait says

def gib(size: int) -> str:
    return f"{size / workers.GIB:.1f}"


def describe(work: Work) -> str:
    return f"{work.need.name()} {work.need.kind}"


def running_text(host: Host, now: float) -> str:
    """The registered work and the test runs that run, each with what a waiter wants to know of it."""
    parts = []
    for work in host.running:
        left = work.since + work.need.minutes * 60 - now
        parts.append(f"{describe(work)}, " + (f"about {-int(-left // 60)}m left" if left > 0
                                              else f"past its {work.need.minutes}m"))
    parts += [f"{run.label}, {run.workers} workers" for run in host.tests]
    return ", ".join(parts) or "nothing registered"


def reasons(work: Work, host: Host, settings: Settings, verdicts: Mapping[str, Verdict],
            now: float) -> list[tuple[str, str]]:
    """Why ``work`` waits, each with the part of it that stays the same while its numbers change."""
    room, need, lacks = _Room(host, settings, now), work.need, verdicts[work.id].lacks
    holder = None
    for other in in_order(host, settings, now):
        if other.id == work.id:
            break
        if verdicts[other.id].takes:
            room.take(other.need)
        elif holder is None and _uses(need) & {use for use in _uses(other.need)
                                               if use[0] in verdicts[other.id].blocks}:
            holder = other
    found = []
    if MEMORY in lacks and room.available is not None:
        found.append((MEMORY, f"memory, needs {gib(need.memory)} GiB and {gib(settings.reserve)} kept back, "
                              f"{gib(max(0, room.available))} free"))
    if PROCESSORS in lacks:
        found.append(_processors_reason(need, room))
    if GRAPHICS in lacks:
        found.append((GRAPHICS, "graphics card, in use"))
    if CARD in lacks:
        text = "graphics card, another program uses it" if work.card == card.TAKEN \
            else f"graphics card, reading its use for {card.READ * (card.RISE - 1):.0f}s"
        found.append((text, text))
    if SERVER in lacks:
        found.append((SERVER, f"server on port {need.server}, in use"))
    if QUIET in lacks:
        until = quiet_until(settings.quiet, now)
        text = f"quiet window to {clock_time(until)}" if until is not None \
            else f"would run into the quiet window at {clock_time(room.until)}"
        found.append((text, text))
    if ORDER in lacks and holder is not None:
        text = f"order, the place of {holder.need.name()} is kept"
        found.append((text, text))
    return found


def _processors_reason(need: Need, room: _Room) -> tuple[str, str]:
    pool, only_tokens = room.settings.pool, room.lacks_processors(need)[1]
    if need.pooled and room.pooled:
        key = text = "processors, another verification runs"
    elif need.small:
        key, text = "small", f"processors, small work uses {room.small} of {room.small_limit}"
    elif only_tokens and room.tokens < need.processors:
        key, text = "tokens", f"processors, needs {need.processors}, {max(0, room.tokens)} free"
    elif only_tokens:
        key = text = "processors, a test run waits for workers before it"
    else:
        key, text = "heavy", (f"processors, needs {room.kept if need.pooled else need.processors}, registered work "
                              f"holds {room.spoken_for()} of {pool}")
    return key, text


# The claim

class Tree(NamedTuple):
    """The process tree of running work: its Job on Windows, elsewhere the process group ``pid`` leads."""
    job: int | None
    pid: int


def used_memory(tree: Tree) -> int | None:
    """The sum of the working sets of the tree's processes; ``None`` where it cannot be measured."""
    try:
        if os.name == "nt":
            return None if tree.job is None else cores.working_sets(tree.job)
        return _group_memory(tree.pid, Path("/proc"), os.sysconf("SC_PAGE_SIZE"))
    except (OSError, AttributeError, ValueError):
        return None


def _group_memory(group: int, proc: Path, page: int) -> int | None:
    """The resident memory of the process group ``group``, as Linux lists it; ``None`` for a group without any, whose
    processes have only started or have ended and are not collected yet."""
    total = 0
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            fields = (entry / "stat").read_text(encoding="utf-8", errors="replace").rpartition(")")[2].split()
        except OSError:  # it ended
            continue
        if int(fields[2]) == group:
            total += int(fields[21]) * page
    return total or None


@dataclass
class Claim:
    """Work that may run now, registered or not; what it used is known once it ends."""
    need: Need
    waited: float = 0.0
    queued: bool = False  # it did not start on its first look, so what it read before may have changed
    peak: int | None = None
    seconds: float | None = None
    paced: float = 0.0  # its length by the paced clock
    slowed: float = 0.0  # the seconds of it at a low pace
    ended: float | None = None  # when, as a timestamp
    code: int | None = None
    _row: workers._OwnRow | None = None
    _clock: Callable[[], float] = time.monotonic
    _began: float = 0.0
    _marks: tuple[float, float] = field(default_factory=lambda: (pace.clock(), pace.slowed()))
    _done: threading.Event = field(default_factory=threading.Event)
    _thread: threading.Thread | None = None
    _server: servers.Server | None = None

    @property
    def registered(self) -> bool:
        """Whether the host's registry holds it; false inside a verification or a test run and with ``CI`` set."""
        return self._row is not None

    def watch(self, tree: Tree) -> None:
        """Sample the memory ``tree`` uses, and what the named server grew by, every ``SAMPLE_SECONDS``, until ``unwatch``."""
        self._done.clear()
        self._thread = threading.Thread(target=self._sample, args=(tree,), name="atc-host-claim", daemon=True)
        self._thread.start()

    def unwatch(self) -> None:
        """Return once the last sample is taken and the thread has ended; the caller closes the tree after it."""
        self._done.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join()

    def _sample(self, tree: Tree) -> None:
        last = False
        while True:
            used = used_memory(tree)
            if self._server is not None:
                used = self._with_server(used, tree)
            if used is not None:
                self.peak = max(self.peak or 0, used)
            if self._row is not None and not (last and used is None):
                self._row.update(used=used)
            if last:
                return
            last = self._done.wait(SAMPLE_SECONDS)

    def _with_server(self, used: int | None, tree: Tree) -> int | None:
        """``used`` and what the server grew by; not measured when either is not. A tree that was measured and is not
        any more has ended, and the server still holds what it took: that alone counts."""
        grown = self._server.growth(tree)
        if used is None and self.peak is not None:
            used = 0
        return None if used is None or grown is None else used + grown

    def finish(self, code: int | None) -> None:
        """The work ended with ``code``."""
        self.code, self.seconds, self.ended = code, self._clock() - self._began, time.time()
        self.paced, self.slowed = pace.clock() - self._marks[0], pace.slowed() - self._marks[1]

    def summary(self) -> str:
        """How the work ended, after ``finish``: its code, its length and its memory against what was claimed, and
        by how much it missed its deadline."""
        peak = "memory not measured" if self.peak is None \
            else f"memory peak {gib(self.peak)} of {gib(self.need.memory)} GiB" + (
                "" if self.need.server is None else f", the server on port {self.need.server} included")
        slowed = f"; slowed for {workers._minutes(self.slowed)}" if self.slowed >= pace.NOTED else ""
        by = self.need.finish_by
        late = "" if by is None or self.ended is None or self.ended <= by \
            else f", {workers._minutes(self.ended - by)} past its --finish-by {clock_time(by)}"
        return (f"exit {self.code} after {workers._minutes(self.seconds or 0.0)} (expected {self.need.minutes}{slowed}), "
                f"{peak}{late}")


def check_deadline(need: Need, now: float) -> None:
    """Stop work that can no longer end by ``finish_by``."""
    if need.finish_by is not None and now + need.minutes * 60 > need.finish_by:
        raise locations.Refusal(TOO_LATE, f"it needs {need.minutes} minutes and must end by "
                                          f"{clock_time(need.finish_by)}; now it is {clock_time(now)}", STOP_EXIT)


@contextmanager
def claim(need: Need, environ: Mapping[str, str], *, say: Callable[[str], None], label: str = "",
          config: Path | None = None, clock: Callable[[], float] = time.monotonic,
          sleep: Callable[[float], None] = time.sleep) -> Iterator[Claim]:
    """Hold ``need``'s part of the host for the block, from when the start rules let it begin.

    Inside a verification or a test run, and with ``CI`` set, nothing is registered and nothing waits: the outer work
    was judged as a whole. Inside ``atc run`` it is refused with ``HOST_NESTED``, ``label`` naming the call. ``say``
    gets the ``WAIT`` and ``START`` lines. A named server that does not run is refused with ``HOST_SERVER_NOT_FOUND``,
    before the wait and at the start, when its baseline is read. Registered work adds its line to ``RECORD_FILE`` when it or its wait ends.
    The block runs inside ``pace.following``.
    """
    from . import stages
    began = clock()
    around = None
    if not environ.get("CI") and not environ.get(workers.HELD):
        around = enclosing(stages.pool_directory(environ))
        if inside_run(around):
            raise locations.Refusal(NESTED, _nested_text(label or f"atc run {need.task}", around), STOP_EXIT)
    check_deadline(need, time.time())
    server = None if need.server is None else servers.Server(need.server)
    if server is not None:
        server.begin()
    if environ.get("CI") or environ.get(workers.HELD) or around is not None:
        if need.kind == RUN:
            say("START host: waited 0s" + _unmeasured(server))
        with pace.following(environ, say, config):
            yield Claim(need, _clock=clock, _began=began, _server=server)
        return
    chosen = settings(environ, config)
    with pace.following(environ, say, config):
        yield from _registered(need, workers.Pool(stages.pool_directory(environ), chosen.pool), chosen, say, began,
                               clock, sleep, server)


def _registered(need: Need, pool: workers.Pool, chosen: Settings, say: Callable[[str], None], began: float,
                clock: Callable[[], float], sleep: Callable[[float], None],
                server: servers.Server | None) -> Iterator[Claim]:
    """The claim of registered work: its row, its wait and its record."""
    try:
        row = workers._OwnRow(pool.directory / workers.ROWS, f"{need.name()} {need.kind}")
    except OSError as error:
        raise workers.unavailable(pool.directory, error) from error
    wait, stopped = _Wait(need, row, pool, chosen, say, began, clock, server), None
    held, queued = None, False
    try:
        row.update(**entry(need), **({"card": card.UNREAD} if need.gpu_memory else {}), waiting_since=time.time())
        while not wait.started():
            queued = True
            sleep(workers.POLL_SECONDS)
        held = Claim(need, wait.waited, queued, _row=row, _clock=clock, _began=clock(), _server=server)
        yield held
    except BaseException as error:
        stopped = INTERRUPTED if isinstance(error, KeyboardInterrupt) else getattr(error, "token", type(error).__name__)
        raise
    finally:
        if held is not None:
            held.unwatch()
        pool.give(wait.taken)
        row.remove()
        elapsed.append(pool.directory / RECORD_FILE, wait.record(held, stopped))


def _by_hand() -> bool:
    """Whether the user took the whole host by hand: then nobody asks who else uses the graphics card."""
    pacer = pace.current()
    return pacer is not None and pacer.pace.pace == pace.FULL and pacer.pace.cause == pace.HAND


def _unmeasured(server: servers.Server | None) -> str:
    """What the ``START`` line says of a server whose memory cannot be read."""
    return "" if server is None or server.measured else f"; the server on port {server.port} cannot be measured"


class _Wait:
    """The wait of one piece of registered work, from its row's first write to its start."""

    def __init__(self, need: Need, row: workers._OwnRow, pool: workers.Pool, settings: Settings,
                 say: Callable[[str], None], began: float, clock: Callable[[], float],
                 server: servers.Server | None = None):
        self.server = server
        self.need, self.row, self.pool, self.settings, self.say = need, row, pool, settings, say
        self.card = card.Card() if need.gpu_memory else None
        self.clock, self.began, self.passed, self.waited = clock, began, began, 0.0
        self.limit = settings.verification_wait if need.kind == VERIFICATION else settings.run_wait
        self.taken: list[int] = []
        self.waited_for: dict[str, float] = {}
        self.lacks: frozenset[str] = frozenset()
        self.behind: list[str] | None = None
        self.reason, self.running = "the host's registry is busy", "not read"
        self.said: tuple[str, ...] | None = None
        self.reported = 0.0

    def started(self) -> bool:
        """One pass: whether the work starts now. It raises past the wait's limit and past the work's deadline."""
        now, tick = time.time(), self.clock()
        for lack in self.lacks:
            self.waited_for[lack] = self.waited_for.get(lack, 0.0) + tick - self.passed
        self.passed, self.waited = tick, tick - self.began
        check_deadline(self.need, now)
        if self.card is not None and not _by_hand():
            self.card.look(tick)
        line = None
        with deciding(self.pool) as decides:
            if decides:
                turnstile = self.pool.try_take(0)
                try:
                    line = self._judge(read(self.pool, turnstile=turnstile), now)
                finally:
                    if turnstile:
                        self.pool.give([0])
        if line is not None:
            self.say(line)
            return True
        if self.waited >= self.limit:
            token = TURN_TIMEOUT if self.need.kind == VERIFICATION else WAIT_TIMEOUT
            raise locations.Refusal(token, f"waited {workers._minutes(self.waited)} for its start: {self.reason}; "
                                           f"running: {self.running}", STOP_EXIT)
        return False

    def _judge(self, reading: Host, now: float) -> str | None:
        """The ``START`` line when the work starts, with its tokens taken and its row saying so."""
        reading = self._with_card(reading)
        verdicts = startable(reading, self.settings, now, pace.low())
        work = next(work for work in reading.waiting if work.id == self.row.id)
        verdict = verdicts[work.id]
        if verdict.start and self._take_tokens():
            if self.server is not None:
                self.server.begin()  # the free memory this start was judged by is free beside what it holds now
            self.row.update(granted_at=now, waiting_since=None, blocks=[], tokens=self.taken)
            return self._start_line(reading, verdict, now)
        if self.row.data["blocks"] != sorted(verdict.pauses):
            self.row.update(blocks=sorted(verdict.pauses))
        self.lacks = verdict.lacks
        if self.behind is None:
            self.behind = [*map(describe, reading.running), *(run.label for run in reading.tests)]
        found = reasons(work, reading, self.settings, verdicts, now)
        if not found:  # it may start, and a probe of the pool held one of its tokens
            return None
        self.reason, self.running = " and ".join(text for _, text in found), running_text(reading, now)
        keys = tuple(key for key, _ in found)
        if keys != self.said or self.passed - self.reported >= REPORT_SECONDS:
            order = [other.id for other in in_order(reading, self.settings, now)]
            self.say(f"WAIT host: {self.reason}; running: {self.running}; "
                     f"place {order.index(work.id) + 1} of {len(order)}")
            self.said, self.reported = keys, self.passed
        return None

    def _with_card(self, reading: Host) -> Host:
        """``reading`` with the card's state as this drawing sees it now, which its row then says to the others."""
        if self.card is None:
            return reading
        state = self.card.judge(any(work.need.gpu_memory for work in reading.running), _by_hand())
        if state != self.row.data["card"]:
            self.row.update(card=state)
        return replace(reading, waiting=tuple(replace(work, card=state) if work.id == self.row.id else work
                                              for work in reading.waiting))

    def _take_tokens(self) -> bool:
        """Take a token for each processor of heavy work outside the pool; none when fewer can be had."""
        if self.need.pooled or self.need.small or not self.settings.tokens:
            return True
        for index in range(1, self.pool.size + 1):
            if len(self.taken) == self.need.processors:
                break
            if self.pool.try_take(index):
                self.taken.append(index)
        if len(self.taken) == self.need.processors:
            return True
        self.pool.give(self.taken)
        self.taken.clear()
        return False

    def _start_line(self, reading: Host, verdict: Verdict, now: float) -> str:
        room = _Room(reading, self.settings, now)
        line = f"START host: waited {workers._minutes(self.waited)}"
        if self.waited_for:
            line += f" ({', '.join(self.waited_for)})"
        if verdict.tight:
            line += f"; memory tight: claims {gib(self.need.memory)} GiB, {gib(max(0, room.available))} free"
        if self.card is not None and not _by_hand():
            if self.card.free is not None and self.card.free < self.need.gpu_memory:
                line += f"; card memory tight: claims {gib(self.need.gpu_memory)} GiB, {gib(self.card.free)} free"
            elif self.card.unreadable:
                line += "; graphics card not read"
        if (not self.need.small or self.need.gpu_memory) and room.reaches_window(self.need):
            line += f"; runs into the quiet window at {clock_time(room.until)}"
        return line + _unmeasured(self.server)

    def record(self, held: Claim | None, stopped: str | None) -> dict:
        """The line of ``RECORD_FILE``; work that never started has no length, peak or exit code."""
        need = self.need
        if held is not None and held.seconds is None:
            held.finish(None)
        return {"time": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "project": need.project,
                "task": need.task, "kind": need.kind, "memory": need.memory, "processors": need.processors,
                "gpu_memory": need.gpu_memory, "server": need.server, "minutes": need.minutes, "waited_seconds": round(self.waited),
                "waited_for": {name: round(seconds) for name, seconds in self.waited_for.items()},
                "behind": self.behind or [], "seconds": None if held is None else round(held.seconds, 1),
                "slowed_seconds": None if held is None else round(held.slowed, 1),
                "peak": None if held is None else held.peak, "exit": None if held is None else held.code,
                "stopped": stopped}
