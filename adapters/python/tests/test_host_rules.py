"""Who may start on the host (docs/WORKFLOW.md § Sharing the host): the start rules on readings, and the settings."""
from __future__ import annotations

from dataclasses import replace
import os
from pathlib import Path
import time

import pytest

from atc_testkit import host, locations, stages, workers
from atc_testkit.host import GRAPHICS, MEMORY, ORDER, PROCESSORS, QUIET, SERVER, TOKENS, Host, TestRun, Window, Work
from host_setup import GIB, need, pooled

pytestmark = pytest.mark.unit
NOW = time.mktime((2030, 5, 1, 12, 0, 0, 0, 0, -1))
SETTINGS = host.Settings(pool=18, tokens=True, cpus=24, reserve=3 * GIB, graphics=None, keep_seconds=1200.0,
                         verification_wait=7200.0, run_wait=28800.0, quiet=(), quiet_workers=2, outside={})
FREE = Host(available=100 * GIB, tokens_free=18, turnstile_free=True)
NIGHT = (Window(180, 210),)  # 03:00-03:30


def at(hour: int, minute: int, second: int = 0) -> float:
    return time.mktime((2030, 5, 1, hour, minute, second, 0, 0, -1))


def heavy(processors: int, **values) -> host.Need:
    return need(processors=processors, **{"project": "gamma", "task": "GAMMA-0007", **values})


def runs(claimed: host.Need, name: str = "running", used: int | None = 0) -> Work:
    return Work(name, 10, claimed, NOW - 60, used)


def waits(claimed: host.Need, name: str = "w", minutes: float = 1, now: float = NOW) -> Work:
    return Work(name, 11, claimed, now - minutes * 60)


def tokened(reserved: int = 0, ago: float = 30, inside: str | None = None) -> TestRun:
    return TestRun(12, "atc test", reserved, NOW - ago, inside)


def judge(*waiting: Work, settings: host.Settings = SETTINGS, now: float = NOW, **reading) -> dict[str, host.Verdict]:
    return host.startable(replace(FREE, waiting=waiting, **reading), settings, now)


def lacks(claimed: host.Need, **options) -> set[str]:
    verdict = judge(waits(claimed, now=options.get("now", NOW)), **options)["w"]
    assert verdict.start == (not verdict.lacks)
    return set(verdict.lacks)


# Processors and graphics

@pytest.mark.parametrize(("claimed", "beside", "expected"), [
    (need(processors=2), [pooled()], set()),
    (pooled(), [need(processors=2)], set()),
    (heavy(6), [pooled()], set()),
    (pooled(), [heavy(6)], set()),
    (heavy(7), [pooled()], {PROCESSORS}),
    (pooled(), [heavy(7)], {PROCESSORS}),
    (pooled(), [pooled()], {PROCESSORS}),
    (need(host.VERIFICATION, processors=16), [pooled()], {PROCESSORS}),
    (pooled(), [need(host.VERIFICATION, processors=16)], {PROCESSORS}),
    (need(host.VERIFICATION, processors=2), [heavy(17)], {PROCESSORS}),  # a verification is heavy whatever it takes
    (heavy(12), [heavy(6)], set()),
    (heavy(13), [heavy(6)], {PROCESSORS}),
    (need(processors=2), [need(processors=2), need(processors=2)], set()),
    (need(processors=2), [need(processors=2), need(processors=2), need()], {PROCESSORS}),
    (need(processors=2), [heavy(18)], set()),
])
def test_processors(claimed: host.Need, beside: list[host.Need], expected: set[str]) -> None:
    running = tuple(runs(other, f"r{index}") for index, other in enumerate(beside))
    assert lacks(claimed, running=running) == expected


def test_the_part_kept_for_a_pooled_verification_is_rounded_up() -> None:
    sixteen = replace(SETTINGS, pool=16)  # 11 are kept
    assert lacks(pooled(), settings=sixteen, running=(runs(heavy(5)),)) == set()
    assert lacks(pooled(), settings=sixteen, running=(runs(heavy(6)),)) == {PROCESSORS}


def test_small_work_has_two_processors_where_the_pool_is_every_cpu() -> None:
    whole = replace(SETTINGS, pool=24)
    assert lacks(need(processors=2), settings=whole) == set()
    assert lacks(need(), settings=whole, running=(runs(need(processors=2)),)) == {PROCESSORS}


@pytest.mark.parametrize(("claimed", "reading", "expected"), [
    (heavy(6), {"tokens_free": 5}, {PROCESSORS}),
    (heavy(6), {"tokens_free": 6}, set()),
    (heavy(6), {"turnstile_free": False}, {PROCESSORS}),  # a test run waits for its tokens before it
    (need(processors=2), {"tokens_free": 0, "turnstile_free": False}, set()),
    (pooled(), {"tokens_free": 0, "turnstile_free": False}, set()),
])
def test_only_heavy_work_outside_the_pool_needs_tokens(claimed: host.Need, reading: dict, expected: set[str]) -> None:
    assert lacks(claimed, tests=(tokened(),), **reading) == expected


def test_with_the_pool_turned_off_no_token_counts_and_the_sums_hold() -> None:
    off = replace(SETTINGS, tokens=False)
    assert lacks(heavy(6), settings=off, tokens_free=0, turnstile_free=False) == set()
    assert lacks(heavy(13), settings=off, running=(runs(heavy(6)),)) == {PROCESSORS}


def test_graphics() -> None:
    card, ten = need(gpu_memory=6 * GIB), (runs(need(gpu_memory=10 * GIB)),)
    assert lacks(card) == set() and lacks(need(), running=ten) == set()
    assert lacks(card, running=ten) == {GRAPHICS}
    assert lacks(card, running=ten, settings=replace(SETTINGS, graphics=16 * GIB)) == set()
    assert lacks(card, running=ten, settings=replace(SETTINGS, graphics=15 * GIB)) == {GRAPHICS}


# Memory

@pytest.mark.parametrize(("used", "available", "expected"), [
    (5 * GIB, 7, set()), (5 * GIB, 6, {MEMORY}),  # all of the claim is taken: 4 and the 3 kept back
    (2 * GIB, 10, set()), (2 * GIB, 9, {MEMORY}),
    (None, 12, set()), (None, 11, {MEMORY}),  # not measured: none of it is taken
    (9 * GIB, 6, {MEMORY}),  # more than claimed gives nothing back
])
def test_a_running_claim_keeps_what_it_has_not_taken(used: int | None, available: int, expected: set[str]) -> None:
    assert lacks(need(memory=4 * GIB), available=available * GIB,
                 running=(runs(need(memory=5 * GIB), used=used),)) == expected


@pytest.mark.parametrize(("run", "expected"), [
    (tokened(reserved=2 * GIB, ago=59), {MEMORY}),
    (tokened(reserved=2 * GIB, ago=61), set()),
    (tokened(reserved=2 * GIB, ago=59, inside="running"), set()),
])
def test_a_test_run_reserves_in_its_first_minute_unless_a_verification_claims_for_it(run: TestRun,
                                                                                    expected: set[str]) -> None:
    reading = {"available": 8 * GIB, "running": (runs(pooled(memory=GIB), used=GIB),), "tests": (run,)}
    assert lacks(need(memory=4 * GIB), **reading) == expected


def test_a_run_inside_a_verification_counts_its_siblings_and_not_that_claim() -> None:
    reading = replace(FREE, running=(runs(pooled(memory=5 * GIB), "v"), runs(need(memory=GIB), "r")),
                      tests=(tokened(reserved=2 * GIB, inside="v"), tokened(reserved=4 * GIB)))
    assert host.untaken(reading, NOW) == 10 * GIB
    assert host.untaken(reading, NOW, "v") == 7 * GIB


@pytest.mark.parametrize("claimed", [pooled(memory=5 * GIB), pooled(memory=60 * GIB), need(memory=11 * GIB)])
def test_alone_work_starts_whatever_it_claims_and_says_that_memory_is_tight(claimed: host.Need) -> None:
    verdict = judge(waits(claimed), available=3 * GIB)["w"]
    assert verdict.start and verdict.tight
    assert not judge(waits(claimed), available=70 * GIB)["w"].tight
    for reading in ({"tests": (tokened(),)}, {"running": (runs(need(memory=0)),)}):
        assert lacks(claimed, available=3 * GIB, **reading) == {MEMORY}


@pytest.mark.parametrize(("available", "tight"), [
    (11 * GIB - 1, True), (11 * GIB, False), (12 * GIB, False), (14 * GIB, False), (None, False)])
def test_memory_is_tight_below_the_claim_and_not_below_the_reserve_beside_it(available: int | None,
                                                                             tight: bool) -> None:
    verdict = judge(waits(need(memory=11 * GIB)), available=available)["w"]
    assert verdict.start and verdict.tight == tight


def test_work_that_does_not_start_is_not_told_that_memory_is_tight() -> None:
    verdict = judge(waits(heavy(6, memory=11 * GIB)), available=3 * GIB, tokens_free=5)["w"]
    assert verdict.lacks == {PROCESSORS} and not verdict.tight


def test_of_two_that_are_alone_the_first_in_the_order_starts() -> None:
    found = judge(waits(need(memory=9 * GIB, minutes=20), "long"), waits(need(memory=9 * GIB), "short"),
                  available=3 * GIB)
    assert found["short"].start and found["short"].tight
    assert found["long"].lacks == {MEMORY}


def test_a_waiter_a_quiet_window_holds_back_leaves_the_start_alone_to_the_next() -> None:
    now = at(3, 10)
    found = judge(waits(pooled(minutes=1, memory=0), "held", now=now), waits(need(memory=9 * GIB), "next", now=now),
                  settings=replace(SETTINGS, quiet=NIGHT), now=now, available=3 * GIB)
    assert found["held"].lacks == {QUIET}
    assert found["next"].start and found["next"].tight


def test_where_memory_is_unknown_it_holds_nothing_back() -> None:
    assert lacks(need(memory=500 * GIB), available=None, running=(runs(need(memory=GIB)),)) == set()


# Quiet windows

@pytest.mark.parametrize(("windows", "minutes", "now", "expected"), [
    (NIGHT, 30, at(2, 30), set()),
    (NIGHT, 30, at(2, 30, 1), {QUIET}),
    (NIGHT, 30, at(3, 0), {QUIET}),
    (NIGHT, 30, at(3, 29, 59), {QUIET}),
    (NIGHT, 30, at(3, 30), set()),
    ((Window(1430, 20),), 30, at(23, 55), {QUIET}),
    ((Window(1430, 20),), 30, at(0, 10), {QUIET}),
    ((Window(1430, 20),), 30, at(0, 20), set()),
    ((Window(1430, 20),), 30, at(23, 30), {QUIET}),
    # the longest time between two windows is 23h30m: 1410 minutes, 1400 less the ten
    (NIGHT, 1400, at(3, 30, 1), set()),
    (NIGHT, 1400, at(3, 41), {QUIET}),
    (NIGHT, 1401, at(3, 30, 1), set()),
    (NIGHT, 1401, at(12, 0), set()),
    (NIGHT, 1401, at(3, 10), {QUIET}),
    ((Window(180, 210), Window(210, 240)), 5, at(3, 20), {QUIET}),
])
def test_quiet_windows(windows: tuple[Window, ...], minutes: int, now: float, expected: set[str]) -> None:
    settings = replace(SETTINGS, quiet=windows)
    assert lacks(pooled(minutes=minutes), settings=settings, now=now) == expected
    assert lacks(heavy(3, minutes=minutes), settings=settings, now=now) == expected
    assert lacks(need(gpu_memory=GIB, minutes=minutes), settings=settings, now=now) == expected
    assert lacks(need(processors=2, minutes=minutes), settings=settings, now=now) == set()


def test_the_end_of_a_window_includes_one_that_follows_at_once() -> None:
    windows = (Window(180, 210), Window(210, 240))
    assert host.clock_time(host.quiet_until(windows, at(3, 10))) == "04:00"
    assert host.quiet_until(windows, at(4, 0)) is None
    assert host.clock_time(host.next_quiet(windows, at(4, 0))) == "03:00"
    assert host.longest_gap(windows) == 1380 and host.longest_gap((Window(0, 720), Window(720, 0))) == 0


# Order

def test_each_rank_goes_before_the_next() -> None:
    """Each waiter needs the graphics card, so of all of them only the first in the order starts."""
    card = {"gpu_memory": GIB}
    ranked = [
        waits(need(project="first", minutes=90, **card), "named"),
        waits(need(minutes=80, finish_by=NOW + 90 * 60, **card), "early"),  # its latest start is in 10 minutes
        waits(need(minutes=10, finish_by=NOW + 60 * 60, **card), "deadline"),
        waits(need(minutes=70, **card), "longest", minutes=40),
        waits(need(minutes=60, **card), "kept", minutes=20),
        waits(need(minutes=5, **card), "shorter", minutes=2),
        waits(need(minutes=6, **card), "sooner", minutes=19),
        waits(need(minutes=6, **card), "later", minutes=3),
    ]
    while ranked:
        found = judge(*reversed(ranked), first="first")
        assert [name for name, verdict in found.items() if verdict.start] == [ranked[0].id]
        ranked.pop(0)


def test_first_names_a_task_or_a_project() -> None:
    for name in ("alpha", "ALPHA-0012"):
        found = judge(waits(need(gpu_memory=GIB, minutes=50), "named"),
                      waits(heavy(1, gpu_memory=GIB), "short"), first=name)
        assert found["named"].start and not found["short"].start


def test_what_one_takes_is_gone_for_the_next() -> None:
    found = judge(waits(need(memory=5 * GIB, minutes=5), "a"), waits(need(memory=5 * GIB), "b"), available=12 * GIB)
    assert found["a"].start and found["b"].lacks == {MEMORY}
    found = judge(waits(heavy(10, minutes=5), "a"), waits(heavy(6), "b"), waits(heavy(8, minutes=20), "c"))
    assert found["a"].start and found["b"].start and found["c"].lacks == {PROCESSORS}
    found = judge(waits(heavy(4, minutes=5), "a"), waits(heavy(4), "b"), tokens_free=7, tests=(tokened(),))
    assert found["a"].start and found["b"].lacks == {PROCESSORS}
    found = judge(waits(need(processors=2, minutes=5), "a"), waits(heavy(6), "b"), tokens_free=6, tests=(tokened(),))
    assert found["a"].start and found["b"].start  # small work takes no token


# The kept place

DRAWING = need(memory=10 * GIB, minutes=60)
BESIDE = {"available": 8 * GIB, "running": (runs(need(memory=0)),)}


@pytest.mark.parametrize(("minutes", "first", "kept"), [(19.9, None, False), (20, None, True), (1, "alpha", True)])
def test_a_place_is_kept_after_its_time_or_by_first(minutes: float, first: str | None, kept: bool) -> None:
    found = judge(waits(DRAWING, "big", minutes), waits(heavy(1), "small"), first=first, **BESIDE)
    assert found["big"].lacks == {MEMORY}
    assert found["big"].blocks == ({MEMORY} if kept else set())
    assert found["small"].lacks == ({ORDER} if kept else set())


def test_a_kept_place_blocks_only_what_it_lacks() -> None:
    card = {"running": (runs(need(gpu_memory=GIB)),)}
    found = judge(waits(need(gpu_memory=GIB), "kept", 30), waits(heavy(1), "plain"),
                  waits(heavy(1, gpu_memory=GIB), "card"), **card)
    assert found["kept"].blocks == {GRAPHICS} and found["kept"].pauses == set()
    assert found["plain"].start and found["card"].lacks == {GRAPHICS, ORDER}
    # processors: heavy work blocks heavy work and small work small work
    found = judge(waits(heavy(13), "kept", 30), waits(heavy(3), "heavy"), waits(need(), "small"),
                  running=(runs(heavy(6)),))
    assert found["heavy"].lacks == {ORDER} and found["small"].start
    found = judge(waits(need(processors=2), "kept", 30), waits(heavy(3), "heavy"), waits(need(), "small"),
                  running=(runs(need(processors=2), "r1"), runs(need(processors=2), "r2"), runs(need(), "r3")))
    assert found["small"].lacks == {ORDER} and found["heavy"].start


def test_a_waiter_a_quiet_window_holds_back_blocks_nothing() -> None:
    now = at(3, 10)
    found = judge(waits(need(memory=10 * GIB, gpu_memory=GIB), "kept", 60, now), waits(heavy(1), "small", now=now),
                  settings=replace(SETTINGS, quiet=NIGHT), now=now, **BESIDE)
    assert found["kept"].lacks == {QUIET, MEMORY}
    assert found["kept"].blocks == found["kept"].pauses == set()
    assert found["small"].start


@pytest.mark.parametrize(("claimed", "reading", "expected"), [
    (pooled(), {"running": (runs(pooled()),)}, set()),
    (heavy(16), {"running": (runs(pooled()),), "tokens_free": 2}, set()),
    (heavy(16), {"tokens_free": 2, "tests": (tokened(),)}, {TOKENS}),
    (heavy(6), {"turnstile_free": False, "tests": (tokened(),)}, {TOKENS}),
    # memory: nothing registered runs, or what the test runs reserve would be enough
    (need(memory=10 * GIB), {"available": 9 * GIB, "tests": (tokened(),)}, {MEMORY}),
    (need(memory=10 * GIB), {"available": 9 * GIB, "running": (runs(need(memory=0)),),
                             "tests": (tokened(reserved=4 * GIB, ago=90),)}, {MEMORY}),
    (need(memory=10 * GIB), {"available": 9 * GIB, "running": (runs(need(memory=0)),),
                             "tests": (tokened(reserved=4 * GIB - 1, ago=90),)}, set()),
    (need(memory=10 * GIB), {"available": 9 * GIB, "running": (runs(pooled(memory=0)),),
                             "tests": (tokened(reserved=9 * GIB, ago=90, inside="running"),)}, set()),
])
def test_a_kept_place_pauses_test_runs_only_where_that_brings_its_start_nearer(
        claimed: host.Need, reading: dict, expected: set[str]) -> None:
    assert judge(waits(claimed, minutes=30), **reading)["w"].pauses == expected
    assert judge(waits(claimed, minutes=10), **reading)["w"].pauses == set()


def test_one_server_serves_one_work_at_a_time() -> None:
    one, other = need(server=8500), need(server=8501)
    assert lacks(one, running=(runs(one),)) == {SERVER}
    assert lacks(other, running=(runs(one),)) == set() == lacks(need(), running=(runs(one),))
    assert lacks(one, running=(runs(need()),)) == set() == lacks(need(), running=(runs(need()),))
    verdicts = judge(waits(one, "first", 2), waits(one, "second", 1))
    assert verdicts["first"].start and verdicts["second"].lacks == {SERVER}


def test_a_kept_place_for_a_server_blocks_that_server_alone() -> None:
    one = need(server=8500)
    verdicts = judge(waits(one, "kept", 25), waits(one, "same"), waits(need(server=8501), "other"), waits(need(), "none"),
                     running=(runs(one),))
    assert verdicts["kept"].blocks == {SERVER} and verdicts["kept"].pauses == set()
    assert verdicts["same"].lacks == {SERVER, ORDER}
    assert verdicts["other"].start and verdicts["none"].start


def test_first_and_a_deadline_pass_a_kept_place() -> None:
    kept = waits(DRAWING, "kept", 60)
    urgent = waits(heavy(1, finish_by=NOW + 3600), "deadline")
    named = waits(heavy(1, project="delta"), "named")
    found = judge(kept, urgent, named, first="delta", **BESIDE)
    assert found["kept"].blocks == {MEMORY} and found["deadline"].start and found["named"].start


def test_a_test_run_pauses_for_the_longest_wait_that_blocks_it() -> None:
    late, early = (replace(waits(need(), name, minutes), blocks=frozenset({MEMORY}))
                   for name, minutes in (("late", 30), ("early", 40)))
    assert host.blocked(replace(FREE, waiting=(waits(need(), "plain", 90), late, early))) == early
    assert host.blocked(replace(FREE, waiting=(waits(need(), "plain", 90),))) is None


# Settings

def configured(tmp_path: Path, text: str) -> host.Settings:
    config = tmp_path / "config.toml"
    config.write_text(text, encoding="utf-8")
    return host.settings({}, config)


def test_the_defaults(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "cpu_count", lambda: 24)
    assert configured(tmp_path, "") == SETTINGS
    assert configured(tmp_path, "test_worker_pool = 0") == replace(SETTINGS, tokens=False)
    monkeypatch.setattr(os, "cpu_count", lambda: 1)
    assert configured(tmp_path, "").quiet_workers == 1


def test_every_setting_is_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "cpu_count", lambda: 24)
    text = """test_worker_pool = 12
host_memory_reserve_gib = 0
host_graphics_memory_gib = 16
host_keep_place_minutes = 5
host_verification_max_wait_minutes = 30
host_run_max_wait_minutes = 1440
host_quiet = ["03:00-03:30", "23:50-00:10"]
host_quiet_workers = 24
host_outside_pool = { beta = 12 }
"""
    assert configured(tmp_path, text) == host.Settings(
        12, True, 24, 0, 16 * GIB, 300.0, 1800.0, 86400.0, (Window(180, 210), Window(1430, 10)), 24, {"beta": 12})


@pytest.mark.parametrize("text", [
    "host_memory_reserve_gib = -1", "host_memory_reserve_gib = 1025", "host_memory_reserve_gib = true",
    "host_graphics_memory_gib = 0", "host_graphics_memory_gib = 1025",
    "host_keep_place_minutes = 0", "host_keep_place_minutes = 1441",
    "host_verification_max_wait_minutes = 0", "host_verification_max_wait_minutes = 1441",
    "host_run_max_wait_minutes = 0", "host_run_max_wait_minutes = 1441",
    "host_quiet = 3", "host_quiet = '03:00-03:30'", "host_quiet = ['03:00-03:30x']", "host_quiet = ['24:00-03:00']",
    "host_quiet = ['03:00-03:60']", "host_quiet = ['3:00-03:30']", "host_quiet = ['03:00-24:00']",
    "host_quiet = ['03:60-04:00']", "host_quiet = ['03:00-03:00']", "host_quiet = [3]",
    "host_quiet = ['00:00-12:00', '12:00-00:00']",
    "host_quiet_workers = 0", "host_quiet_workers = 25",
    "host_outside_pool = 16", "host_outside_pool = { beta = 0 }", "host_outside_pool = { beta = 19 }",
    "host_outside_pool = { beta = true }",
])
def test_a_bad_setting_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    monkeypatch.setattr(os, "cpu_count", lambda: 24)
    with pytest.raises(locations.Refusal) as refused:
        configured(tmp_path, text)
    assert refused.value.token == stages.CONFIG_INVALID and refused.value.code == 9
    assert text.split(" = ")[0] in refused.value.detail


@pytest.mark.parametrize(("windows", "rule"), [
    ("['03:00-03:00']", "a list of local times such as"),
    ("['00:00-12:00', '12:00-00:00']", "a list of windows with time between them")])
def test_a_refused_window_is_told_which_rule_it_breaks(tmp_path: Path, windows: str, rule: str) -> None:
    with pytest.raises(locations.Refusal) as refused:
        configured(tmp_path, f"host_quiet = {windows}")
    assert f"is not {rule}" in refused.value.detail


def test_first_ends_with_its_time(tmp_path: Path) -> None:
    pool = workers.Pool(tmp_path / "run", 4)
    file = pool.directory / host.FIRST_FILE
    assert host.read(pool, turnstile=False).first is None
    for until, first in ((time.time() + 60, "alpha"), (time.time() - 1, None)):
        file.write_text(f'{{"name": "alpha", "until": {until}}}', encoding="utf-8")
        assert host.read(pool, turnstile=False).first == first
    file.write_text("{", encoding="utf-8")
    assert host.read(pool, turnstile=False).first is None
