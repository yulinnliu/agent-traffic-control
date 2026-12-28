"""Who may start on this host, and when (docs/WORKFLOW.md § Sharing the host): the settings, the registry and the rules.

Registered work, a verification or ``atc run``, writes the same ledger row a test run writes (``workers``), with the
keys of ``entry`` more; a row without ``kind`` is a test run. ``startable`` decides from one reading alone. A reading
and what is decided by it happen under the decision byte (``deciding``), so two passes never use the same room.
"""
from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
import json
import os
from pathlib import Path
import re
import time

from . import children, locations, workers

RUN = "run"
VERIFICATION = "verification"
MEMORY = "memory"
PROCESSORS = "processors"
GRAPHICS = "graphics"
QUIET = "quiet"
ORDER = "order"
TOKENS = "tokens"

NESTED = "HOST_NESTED"
NESTED_EXIT = 9
FIRST_FILE = "host-first.json"
DECISION = 1 << 21
DECISION_TRIES = 25
DECISION_SECONDS = 0.02
SMALL = 2
DAY = 24 * 60
GAP_SLACK = 10  # minutes after a quiet window in which work that just fits the time to the next one can start

RESERVE_KEY = "host_memory_reserve_gib"
GRAPHICS_KEY = "host_graphics_memory_gib"
KEEP_KEY = "host_keep_place_minutes"
VERIFICATION_WAIT_KEY = "host_verification_max_wait_minutes"
RUN_WAIT_KEY = "host_run_max_wait_minutes"
QUIET_KEY = "host_quiet"
QUIET_WORKERS_KEY = "host_quiet_workers"
OUTSIDE_KEY = "host_outside_pool"
WINDOW = re.compile(r"([01]\d|2[0-3]):([0-5]\d)-([01]\d|2[0-3]):([0-5]\d)")


@dataclass(frozen=True)
class Window:
    """A quiet window in minutes of the local day; one whose end is before its start crosses midnight."""
    start: int
    end: int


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
    quiet_workers: int
    outside: Mapping[str, int]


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


@dataclass(frozen=True)
class TestRun:
    """One test run that holds tokens; ``inside`` is the running verification it descends from."""
    __test__ = False  # no test class, whatever its name

    pid: int
    label: str
    reserved: int
    granted_at: float
    inside: str | None = None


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
    tight: bool = False  # it starts alone with less memory free than it claims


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
                    _windows(table.get(QUIET_KEY, []), path),
                    whole(QUIET_WORKERS_KEY, min(2, cpus), 1, cpus), _outside(table.get(OUTSIDE_KEY, {}), pool, path))


def _invalid(path: Path, key: str, value: object, rule: str) -> locations.Refusal:
    from . import stages
    return locations.Refusal(stages.CONFIG_INVALID, f"{path}: {key} = {value!r} is not {rule}", stages.CONFIG_EXIT)


def _windows(value: object, path: Path) -> tuple[Window, ...]:
    rule = 'a list of local times such as ["03:00-03:30"]'
    if not isinstance(value, list):
        raise _invalid(path, QUIET_KEY, value, rule)
    windows = []
    for text in value:
        found = WINDOW.fullmatch(text) if isinstance(text, str) else None
        if found is None or found.group(1, 2) == found.group(3, 4):
            raise _invalid(path, QUIET_KEY, value, rule)
        first, second, third, fourth = map(int, found.groups())
        windows.append(Window(first * 60 + second, third * 60 + fourth))
    if windows and not longest_gap(windows):
        raise _invalid(path, QUIET_KEY, value, "a list of windows with time between them")
    return tuple(windows)


def _outside(value: object, pool: int, path: Path) -> dict[str, int]:
    if not isinstance(value, dict) or not all(
            isinstance(count, int) and not isinstance(count, bool) and 1 <= count <= pool for count in value.values()):
        raise _invalid(path, OUTSIDE_KEY, value, f"a table of projects with 1 to {pool} processors each")
    return dict(value)


# Quiet windows

def longest_gap(windows) -> int:
    """The longest time between two windows, in minutes; 0 when they leave none."""
    quiet = [False] * DAY
    for window in windows:
        for minute in range(window.start, window.end if window.end > window.start else window.end + DAY):
            quiet[minute % DAY] = True
    longest = current = 0
    for minute in range(2 * DAY):  # twice round, for the gap over midnight
        current = 0 if quiet[minute % DAY] else current + 1
        longest = max(longest, current)
    return min(longest, DAY)


def _spans(windows, now: float) -> list[tuple[float, float]]:
    """The windows of the local days around ``now`` as timestamps."""
    day, spans = time.localtime(now), []
    for window in windows:
        for offset in (-1, 0, 1):
            ends = offset + (window.end < window.start)
            spans.append(tuple(time.mktime((day.tm_year, day.tm_mon, day.tm_mday + days, 0, minute, 0, 0, 0, -1))
                               for days, minute in ((offset, window.start), (ends, window.end))))
    return sorted(spans)


def quiet_until(windows, now: float) -> float | None:
    """The end of the window ``now`` is in, that of one that follows without a gap included; ``None`` outside."""
    until = None
    for start, end in _spans(windows, now):
        if start <= (now if until is None else until) < end:
            until = end
    return until


def next_quiet(windows, now: float) -> float | None:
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
            "minutes": need.minutes, "finish_by": need.finish_by, "blocks": [], "reserved": 0}


def _work(path: Path, data: dict) -> Work:
    finish_by, used = data.get("finish_by"), data.get("used")
    need = Need(str(data["kind"]), str(data["project"]), str(data["task"]), int(data["memory"]),
                int(data["processors"]), bool(data["pooled"]), int(data["gpu_memory"]), int(data["minutes"]),
                None if finish_by is None else float(finish_by))
    since = data["waiting_since"] if data.get("granted_at") is None else data["granted_at"]
    return Work(path.stem, int(data["pid"]), need, float(since), None if used is None else int(used),
                frozenset(map(str, data.get("blocks") or ())))


def _rows(directory: Path, prune: bool) -> Iterator[tuple[Path, dict]]:
    """Every live row's data; only the row's lock says that its process lives."""
    for path in sorted((directory / workers.ROWS).glob("*.json")):
        if not workers._row_alive(path, prune=prune):
            continue
        try:
            data = workers._row_data(path)
        except (OSError, ValueError):  # gone, or read in the middle of a write
            continue
        if isinstance(data, dict):
            yield path, data


def _registry(directory: Path, prune: bool) -> tuple[list[Work], list[Work], list[TestRun]]:
    running, waiting, tests = [], [], []
    for path, data in _rows(directory, prune):
        try:
            if data.get("kind"):
                work = _work(path, data)
                (waiting if data.get("granted_at") is None else running).append(work)
            elif data["tokens"]:
                tests.append(TestRun(int(data["pid"]), str(data["label"]), int(data["reserved"]),
                                     float(data["granted_at"] or 0)))
        except (KeyError, TypeError, ValueError):  # no row of this registry, or one that has not said yet what it is
            continue
    return running, waiting, tests


def _lineage(pid: int) -> list[int]:
    """``pid`` and its live ancestors, nearest first; only itself when they cannot be read."""
    try:
        return [pid, *children.ancestors(pid)]
    except OSError:
        return [pid]


def _first(directory: Path, now: float) -> str | None:
    try:
        data = json.loads((directory / FIRST_FILE).read_text(encoding="utf-8"))
        return str(data["name"]) if float(data["until"]) > now else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def read(pool: workers.Pool, *, turnstile: bool, prune: bool = True) -> Host:
    """One reading of ``pool``'s host. ``turnstile`` says whether the caller holds the turnstile."""
    running, waiting, tests = _registry(pool.directory, prune)
    verifications = {work.pid: work.id for work in running if work.need.kind == VERIFICATION}
    if verifications:
        tests = [replace(run, inside=next((verifications[pid] for pid in _lineage(run.pid) if pid in verifications),
                                          None)) for run in tests]
    return Host(workers.available_memory(), pool.free(), turnstile, tuple(running), tuple(waiting), tuple(tests),
                _first(pool.directory, time.time()))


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
    if isinstance(around, Work) and around.need.kind == RUN:
        raise locations.Refusal(NESTED, f"{label} is inside atc run of {around.need.name()}, pid {around.pid}; "
                                        "run it on its own", NESTED_EXIT)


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


def _rank(work: Work, host: Host, settings: Settings, now: float) -> tuple:
    need, kept = work.need, now - work.since >= settings.keep_seconds
    return (host.first not in (need.project, need.task),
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
        self.tests = sum(run.reserved for run in host.tests if run.inside is None)
        self.quiet = quiet_until(settings.quiet, now) is not None
        self.until = next_quiet(settings.quiet, now)
        self.longest = longest_gap(settings.quiet) if settings.quiet else DAY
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
        if self.quiet:
            return True
        return (self.until is not None and need.minutes <= self.longest - GAP_SLACK
                and self.now + need.minutes * 60 > self.until)

    def lacks_processors(self, need: Need) -> tuple[bool, bool]:
        """Whether ``need`` lacks processors, and whether free tokens or the turnstile are all it lacks of them."""
        pool = self.settings.pool
        kept = -(-2 * pool // 3)  # the workers kept for a pooled verification
        if need.pooled:
            return self.pooled or self.heavy > pool - kept, False
        if need.small:
            return self.small + need.processors > max(SMALL, self.settings.cpus - pool), False
        if self.heavy + need.processors + (kept if self.pooled else 0) > pool:
            return True, False
        waits = self.settings.tokens and (not self.turnstile or self.tokens < need.processors)
        return waits, waits

    def lacks_graphics(self, need: Need) -> bool:
        if not need.gpu_memory:
            return False
        most = self.settings.graphics
        return bool(self.graphics) if most is None else sum(self.graphics) + need.gpu_memory > most


def _uses(need: Need) -> set[tuple[str, bool]]:
    """The resources ``need`` takes a part of, each with whether it is the part of small work: a kept place that lacks
    processors blocks its own kind of work only."""
    return {(MEMORY, False), (PROCESSORS, need.small), *([(GRAPHICS, False)] if need.gpu_memory else ())}


def startable(host: Host, settings: Settings, now: float) -> dict[str, Verdict]:
    """The verdict on every waiter, by its row's id (docs/WORKFLOW.md § Sharing the host).

    The walk takes the waiters in order, and what one that starts needs is gone for the next. One that does not fit is
    passed over; once its place is kept, nothing after it starts that needs what it lacks."""
    room, verdicts, blocked_uses = _Room(host, settings, now), {}, set()
    alone = not host.running and not host.tests
    for work in sorted(host.waiting, key=lambda work: _rank(work, host, settings, now)):
        need, lacks = work.need, set()
        if room.held_back(need):
            lacks.add(QUIET)
        without_processors, only_tokens = room.lacks_processors(need)
        if without_processors:
            lacks.add(PROCESSORS)
        if room.lacks_graphics(need):
            lacks.add(GRAPHICS)
        missing = room.missing(need)
        tight = room.available is not None and need.memory > room.available
        waived = alone and QUIET not in lacks  # waiting would free no memory the registry knows of
        if waived:
            alone = False
        elif missing:
            lacks.add(MEMORY)
        if _uses(need) & blocked_uses:
            lacks.add(ORDER)
        blocks, pauses = set(), set()
        kept = now - work.since >= settings.keep_seconds or host.first in (need.project, need.task)
        if not lacks:
            room.take(need)
        elif kept and QUIET not in lacks:
            blocks = lacks & {MEMORY, PROCESSORS, GRAPHICS}
            blocked_uses |= {use for use in _uses(need) if use[0] in blocks}
            if only_tokens:
                pauses.add(TOKENS)
            if MEMORY in lacks and (not room.registered or room.tests >= missing):
                pauses.add(MEMORY)
        verdicts[work.id] = Verdict(not lacks, frozenset(lacks), frozenset(blocks), frozenset(pauses),
                                    waived and not lacks and tight)
    return verdicts
