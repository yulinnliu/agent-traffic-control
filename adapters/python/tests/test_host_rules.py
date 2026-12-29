"""Who may start on the host (docs/WORKFLOW.md § Sharing the host): the start rules on readings, and the settings."""
from __future__ import annotations

from dataclasses import dataclass, replace
import os
from pathlib import Path
import random
import time

import pytest

from atc_testkit import host, locations, stages, workers
from atc_testkit.card import FREE as CARD_FREE, TAKEN, UNREAD
from atc_testkit.host import CARD, GRAPHICS, MEMORY, ORDER, PROCESSORS, QUIET, SERVER, TOKENS, Host, TestRun, Window, Work
from host_setup import GIB, need, pooled

pytestmark = pytest.mark.unit
NOW = time.mktime((2030, 5, 1, 12, 0, 0, 0, 0, -1))
SETTINGS = host.Settings(pool=18, tokens=True, cpus=24, reserve=3 * GIB, graphics=None, keep_seconds=1200.0,
                         verification_wait=7200.0, run_wait=28800.0, quiet=(), outside={})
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


def judge(*waiting: Work, settings: host.Settings = SETTINGS, now: float = NOW, low: bool = False,
          **reading) -> dict[str, host.Verdict]:
    return host.startable(replace(FREE, waiting=waiting, **reading), settings, now, low)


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


# At a low pace

@pytest.mark.parametrize("beside", [{}, {"running": (runs(need(memory=0)),)}, {"tests": (tokened(),)}],
                         ids=["alone", "beside registered work", "beside a test run"])
def test_at_low_memory_holds_a_verification_until_its_place_is_kept(beside: dict) -> None:
    big = pooled(memory=60 * GIB)
    reading = {"available": 3 * GIB, "low": True, **beside}
    assert judge(waits(big, minutes=19.9), **reading)["w"].lacks == {MEMORY}
    for verdict in (judge(waits(big, minutes=20), **reading)["w"], judge(waits(big), first="beta", **reading)["w"]):
        assert verdict.start and verdict.tight
    assert judge(waits(big), low=True)["w"].start  # with its memory free it waits for nothing
    # what else holds it back still does
    assert judge(waits(big, minutes=30, now=at(3, 10)), settings=replace(SETTINGS, quiet=NIGHT), now=at(3, 10),
                 **reading)["w"].lacks == {QUIET, MEMORY}
    reading["running"] = (runs(pooled(memory=0)),)
    assert judge(waits(big, minutes=30), **reading)["w"].lacks == {PROCESSORS}


def test_at_low_an_atc_run_waits_for_memory_even_alone() -> None:
    work = waits(need(memory=11 * GIB), minutes=300)
    assert judge(work, available=3 * GIB, low=True)["w"].lacks == {MEMORY}
    assert judge(work, available=3 * GIB, low=True, first="alpha")["w"].lacks == {MEMORY}
    assert judge(work, available=3 * GIB)["w"].start
    assert judge(work, available=14 * GIB, low=True)["w"].start


def test_at_low_work_that_lacks_memory_holds_nothing() -> None:
    big, later = waits(need(memory=30 * GIB, minutes=60), "big", 300), waits(pooled(memory=2 * GIB), "later")
    reading = {"available": 8 * GIB, "tests": (tokened(reserved=40 * GIB, ago=90),)}
    found = judge(big, later, low=True, **reading)
    assert found["big"].lacks == {MEMORY} and found["big"].blocks == found["big"].pauses == set()
    assert found["later"].start
    found = judge(big, later, **reading)
    assert found["big"].blocks == found["big"].pauses == {MEMORY} and found["later"].lacks == {ORDER}
    # what it lacks besides memory holds nothing either; without a lack of memory its place counts
    six = waits(heavy(13, memory=30 * GIB, minutes=60), "big", 300)
    beside = {"running": (runs(heavy(6, memory=0)),), "low": True}
    found = judge(six, waits(heavy(3), "later"), available=8 * GIB, **beside)
    assert found["big"].lacks == {MEMORY, PROCESSORS} and found["later"].start
    found = judge(six, waits(heavy(3), "later"), **beside)
    assert found["big"].blocks == {PROCESSORS} and found["later"].lacks == {ORDER}


# The graphics card others use

def drawing(state: str | None, name: str = "draw", minutes: float = 1, **values) -> Work:
    return replace(waits(need(**{"gpu_memory": GIB, "minutes": 5, **values}), name, minutes), card=state)


def test_a_taken_or_unread_card_holds_graphics_work() -> None:
    for state in (TAKEN, UNREAD):
        found = judge(drawing(state), waits(need(), "other"))
        assert found["draw"].lacks == {CARD} and not found["draw"].start and found["other"].start
    for state in (CARD_FREE, None):
        assert judge(drawing(state))["draw"].start
        assert judge(drawing(state), running=(runs(need(gpu_memory=GIB)),))["draw"].lacks == {GRAPHICS}
    assert judge(replace(waits(need()), card=TAKEN))["w"].start  # work that draws nothing


def test_a_drawing_held_by_a_taken_card_uses_up_no_waiver() -> None:
    found = judge(drawing(TAKEN, memory=9 * GIB), waits(need(memory=9 * GIB), "next"), available=3 * GIB)
    assert found["draw"].lacks == {CARD, MEMORY}
    assert found["next"].start and found["next"].tight


def test_a_drawing_held_by_a_taken_card_blocks_and_pauses_nothing() -> None:
    held = drawing(TAKEN, minutes=60, memory=10 * GIB, processors=16)
    found = judge(held, waits(heavy(1, gpu_memory=0), "later"), available=8 * GIB, running=(runs(heavy(6, memory=0)),),
                  tests=(tokened(reserved=10 * GIB, ago=90),))
    assert found["draw"].lacks == {CARD, MEMORY, PROCESSORS} and not found["draw"].takes
    assert found["draw"].blocks == found["draw"].pauses == set() and found["later"].start


def test_a_drawing_whose_card_is_unread_sets_its_room_aside() -> None:
    reading = {"available": 12 * GIB, "running": (runs(need(memory=0)),)}
    found = judge(drawing(UNREAD, memory=5 * GIB), waits(need(memory=5 * GIB), "next"), **reading)
    assert found["draw"].takes and not found["draw"].start and not found["draw"].tight
    assert found["next"].lacks == {MEMORY}
    found = judge(drawing(TAKEN, memory=5 * GIB), waits(need(memory=5 * GIB), "next"), **reading)
    assert found["next"].start
    # one that lacks more than the readings keeps its place as ever
    found = judge(drawing(UNREAD, minutes=30, memory=20 * GIB), waits(need(), "next"), **reading)
    assert found["draw"].lacks == {MEMORY} == found["draw"].blocks and found["next"].lacks == {ORDER}


@dataclass(frozen=True)
class Before:
    """A verdict of the rules before the pace and the card."""
    start: bool
    lacks: set[str]
    blocks: set[str]
    pauses: set[str]


def before(seen: Host, now: float) -> dict[str, Before]:
    """The walk over the waiters as it was before the pace and the card came into it."""
    room, verdicts, blocked_uses = host._Room(seen, SETTINGS, now), {}, set()
    alone = not seen.running and not seen.tests
    for work in host.in_order(seen, SETTINGS, now):
        claimed, missed = work.need, set()
        without_processors, only_tokens = room.lacks_processors(claimed)
        missed |= {PROCESSORS} if without_processors else set()
        missed |= {GRAPHICS} if room.lacks_graphics(claimed) else set()
        missing = room.missing(claimed)
        if alone:
            alone = False
        elif missing:
            missed.add(MEMORY)
        if host._uses(claimed) & blocked_uses:
            missed.add(ORDER)
        blocks, pauses = set(), set()
        if not missed:
            room.take(claimed)
        elif host.is_kept(work, seen, SETTINGS, now):
            blocks = missed & {MEMORY, PROCESSORS, GRAPHICS}
            blocked_uses |= {use for use in host._uses(claimed) if use[0] in blocks}
            pauses |= {TOKENS} if only_tokens else set()
            pauses |= {MEMORY} if MEMORY in missed and (not room.registered or room.tests >= missing) else set()
        verdicts[work.id] = Before(not missed, missed, blocks, pauses)
    return verdicts


def made_up(dice: random.Random) -> Host:
    kinds = (lambda: pooled(memory=dice.choice((2, 10)) * GIB), lambda: need(memory=dice.choice((1, 12)) * GIB),
             lambda: heavy(dice.choice((3, 12)), memory=dice.choice((1, 12)) * GIB),
             lambda: need(host.VERIFICATION, project="delta", processors=6, memory=6 * GIB),
             lambda: need(project="epsilon", gpu_memory=6 * GIB, memory=dice.choice((1, 12)) * GIB))
    waiting = []
    for index in range(dice.randint(1, 4)):
        claimed = replace(dice.choice(kinds)(), minutes=dice.choice((5, 30)))
        state = dice.choice((TAKEN, UNREAD, CARD_FREE, None)) if claimed.gpu_memory else None
        waiting.append(replace(waits(claimed, f"w{index}", dice.choice((1, 19, 20, 45))), card=state))
    running = tuple(runs(dice.choice(kinds)()) for _ in range(dice.randint(0, 1)))
    tests = tuple(tokened(dice.choice((0, 4)) * GIB, dice.choice((30, 90))) for _ in range(dice.randint(0, 1)))
    return replace(FREE, available=dice.choice((2, 8, 30)) * GIB, tokens_free=dice.choice((4, 18)),
                   waiting=tuple(waiting), running=running, tests=tests,
                   first=dice.choice((None, None, "beta", "epsilon")))


def test_the_start_rules_against_todays_in_every_mix() -> None:
    dice, mixes = random.Random(161), set()
    for _ in range(4000):
        seen = made_up(dice)
        full, low = (host.startable(seen, SETTINGS, NOW, pace) for pace in (False, True))
        held = {work.id for work in seen.waiting if work.card == TAKEN}
        unread = {work.id for work in seen.waiting if work.card == UNREAD}
        old = before(replace(seen, waiting=tuple(work for work in seen.waiting if work.id not in held)), NOW)
        for name, was in old.items():
            now = full[name]
            assert (now.takes, now.blocks, now.pauses) == (was.start, was.blocks, was.pauses), seen
            assert now.lacks == (was.lacks | {CARD} if name in unread and was.start else was.lacks), seen
        for name in held:
            for now in (full[name], low[name]):
                assert not now.start and not now.takes and now.blocks == now.pauses == set(), seen
        for work in seen.waiting:
            now, kept = low[work.id], host.is_kept(work, seen, SETTINGS, NOW)
            if MEMORY in now.lacks:
                assert now.blocks == now.pauses == set(), seen
            if kept and work.need.kind == host.VERIFICATION:
                assert MEMORY not in now.lacks, seen
            if now.tight:
                assert kept and work.need.kind == host.VERIFICATION, seen
        mixes |= {(bool(held), bool(unread), any(v.tight for v in low.values()), any(v.pauses for v in full.values()))}
    assert len(mixes) > 8  # the hosts are as different as the rules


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
    assert host.longest_gap(windows) == 1380 and host.longest_gap(()) == host.WEEK and host.longest_gap((Window(0, 720), Window(720, 0))) == 0


def on(day: int, hour: int, minute: int) -> float:
    """A moment of the week whose Monday is 2030-05-06; ``day`` counts from 0."""
    return time.mktime((2030, 5, 6 + day, hour, minute, 0, 0, 0, -1))


def test_windows_with_days_and_counts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "cpu_count", lambda: 24)

    def windows(text: str) -> tuple[Window, ...]:
        return configured(tmp_path, f"host_quiet_workers = 3\nhost_quiet = [{text}]").quiet

    mon, tue, wed, thu, fri, sat, sun = range(7)
    assert [windows(f'"{days} 10:00-12:00"')[0].days for days in (
        "Mon", "Mon,Wed-Fri", "Sat-Mon", "Sun-Mon", "Tue-Tue", "Mon-Sun", "Sat,Sun")] == [
        {mon}, {mon, wed, thu, fri}, {sat, sun, mon}, {sun, mon}, {tue}, set(range(7)), {sat, sun}]
    assert windows('"10:00-12:00", { time = "Mon 08:45-09:30", workers = 0 }, { time = "13:00-14:00" }') == (
        Window(600, 720, workers=3), Window(525, 570, frozenset({mon}), 0), Window(780, 840, workers=3))
    # a window belongs to the day it starts on
    late = windows('"Fri 23:00-01:00", "Sun 23:00-01:00"')
    for moment, inside in ((on(fri, 0, 30), False), (on(fri, 23, 30), True), (on(sat, 0, 59), True),
                           (on(sat, 1, 0), False), (on(sat, 23, 30), False), (on(mon, 0, 30), True),
                           (on(sun, 23, 30), True), (on(mon, 23, 30), False)):
        assert (host.quiet_until(late, moment) is not None) == inside, time.ctime(moment)
    assert host.next_quiet(late, on(sat, 2, 0)) == on(sun, 23, 0)
    assert host.next_quiet(windows('"Mon 10:00-12:00"'), on(mon, 12, 0)) == on(mon + 7, 10, 0)
    # the least count where they overlap; of two that touch each keeps its own
    both = windows('{ time = "10:00-12:00", workers = 5 }, { time = "11:00-13:00", workers = 2 }, '
                   '{ time = "13:00-14:00", workers = 0 }')
    assert [host.window_workers(both, on(tue, hour, minute)) for hour, minute in (
        (9, 59), (10, 0), (11, 0), (12, 0), (12, 59), (13, 0), (14, 0))] == [None, 5, 2, 2, 2, 0, None]
    # the longest gap is one of the week
    assert host.longest_gap(windows('"Mon 10:00-12:00"')) == host.WEEK - 120
    assert host.longest_gap(late) == 5 * host.DAY - 120  # Monday 01:00 to Friday 23:00
    assert host.longest_gap(both) == 20 * 60
    # a window that ends after the one that starts last
    assert host.longest_gap(windows('"22:00-06:00", "23:00-23:30"')) == 16 * 60
    assert host.longest_gap(windows('"08:00-07:00", "10:00-11:00"')) == 60
    assert host.longest_gap(windows('"Sun 22:00-06:00", "Sun 23:00-23:30"')) == 6 * host.DAY + 16 * 60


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
    assert configured(tmp_path, 'host_quiet = ["03:00-03:30"]').quiet == (Window(180, 210, workers=1),)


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
host_yield_programs = ["render.exe", "Two words.exe"]
"""
    assert configured(tmp_path, text) == host.Settings(
        12, True, 24, 0, 16 * GIB, 300.0, 1800.0, 86400.0,
        (Window(180, 210, workers=24), Window(1430, 10, workers=24)), {"beta": 12}, ("render.exe", "Two words.exe"))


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


TIMES = ('a list of local times such as ["03:00-03:30", "Mon-Fri 21:00-21:30"] or '
         '{ time = "Mon 08:45-09:30", workers = 0 }, workers from 0 to 24')


@pytest.mark.parametrize(("key", "value", "text"), [
    *(("host_quiet", value, f" is not {TIMES}") for value in (
        '"03:00-03:30"', '["Mo 03:00-03:30"]', '["mon 03:00-03:30"]', '["Mon- 03:00-03:30"]', '["Mon,,Tue 03:00-03:30"]',
        '["Mon  03:00-03:30"]', '["Mon03:00-03:30"]', '[{ workers = 0 }]', '[{ time = "03:00-03:30", days = "Mon" }]',
        '[{ time = "03:00-03:30", workers = 25 }]', '[{ time = "03:00-03:30", workers = -1 }]',
        '[{ time = "03:00-03:30", workers = true }]', '[{ time = 3 }]', '[{ time = "03:00-03:00" }]')),
    ("host_quiet", '["09:00-08:00", "07:30-09:30", "10:00-11:00"]', " is not a list of windows with time between them"),
    ("host_quiet", '["Mon-Fri 00:00-00:00"]', f" is not {TIMES}"),
    ("host_quiet", '["00:00-12:00", "Mon-Sat 12:00-00:00", "Sun 12:00-00:00"]', " is not a list of windows with time between them"),
    ("host_yield_programs", '"secret.exe"', ' is not a list of program file names such as ["render.exe"]'),
    *(("host_yield_programs", f'["render.exe", {bad}]',
       ', entry 2, is not a program file name without a folder such as "render.exe"')
      for bad in ('""', '" "', "3", '"C:/secret.exe"', "'C:\\secret.exe'")),
])
def test_a_bad_window_or_program_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str, value: str,
                                            text: str) -> None:
    monkeypatch.setattr(os, "cpu_count", lambda: 24)
    with pytest.raises(locations.Refusal) as refused:
        configured(tmp_path, f"{key} = {value}")
    assert (refused.value.token, refused.value.code) == (stages.CONFIG_INVALID, 9)
    assert refused.value.detail.endswith(text)
    if key == "host_yield_programs":
        assert refused.value.detail == f"{tmp_path / 'config.toml'}: {key}{text}"
        assert "secret" not in refused.value.detail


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
