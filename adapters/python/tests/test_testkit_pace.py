"""The host's pace (docs/WORKFLOW.md § Sharing the host): what sets it, the Jobs it moves and the paced clock."""
from __future__ import annotations

from dataclasses import replace
import itertools
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from atc_testkit import cores, host, locations, pace, stages, testrun, workers
from atc_testkit.pace import FULL, HAND, LOW, PROGRAM, WINDOW, Pace
from host_setup import WAITS, inside, need, pooled, window_now
import verifier_run

windows = pytest.mark.skipif(os.name != "nt", reason="programs are looked for and Jobs are moved on Windows only")
MASKS = cores.Masks(full=0b1111_1111, low=0b1110_0000)
SETTINGS = host.settings({"CI": "1"})
NAMED = replace(SETTINGS, programs=("first.exe", "Render.EXE"))
NOW = time.mktime((2030, 5, 1, 12, 0, 0, 0, 0, -1))


class World:
    """What a pacer sees and does, under the test's hand: the clock, the programs, the affinity calls, the lines."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, directory: Path):
        self.patch, self.directory = monkeypatch, directory
        directory.mkdir(exist_ok=True)
        self.now, self.programs = 1000.0, frozenset()
        self.confined: list[tuple[int, int]] = []
        self.accepted, self.said, self.listed = True, [], 0
        monkeypatch.setattr(pace, "time", SimpleNamespace(monotonic=lambda: self.now, time=lambda: NOW + self.now - 1000))
        monkeypatch.setattr(pace, "running", self._running)
        monkeypatch.setattr(cores, "confine", self._confine)
        self.machine(MASKS, MASKS.full)

    def machine(self, masks: cores.Masks | None, own: int) -> None:
        self.patch.setattr(cores, "masks", lambda: masks)
        self.patch.setattr(cores, "own_mask", lambda: own)

    def _running(self):
        self.listed += 1
        return self.programs

    def _confine(self, job: int, mask: int) -> bool:
        self.confined.append((job, mask))
        return self.accepted

    def pacer(self, settings: host.Settings = NAMED, nested: bool = False) -> pace.Pacer:
        return pace.Pacer(self.directory, settings, self.said.append, nested)

    def low(self, on: bool = True) -> None:
        self.programs = frozenset({"render.exe"} if on else ())


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> World:
    return World(monkeypatch, tmp_path / "run")


# What sets it

@pytest.mark.unit
def test_by_hand_before_window_before_program() -> None:
    hands = (None, Pace(FULL, HAND, NOW + 60), Pace(LOW, HAND, NOW + 60))
    for hand, window, entry in itertools.product(hands, (None, NOW + 30), (None, 2)):
        expected = (hand or (Pace(LOW, WINDOW, NOW + 30) if window else None)
                    or (Pace(LOW, PROGRAM, entry=2) if entry else None) or Pace(FULL))
        assert pace.decide(hand, window, entry) == expected


@pytest.mark.unit
def test_a_program_is_told_by_its_file_name() -> None:
    names = ("first.exe", "Render.EXE")
    assert pace.entry(names, {"render.exe"}) == 2
    assert pace.entry(names, {"render.exe", "first.exe"}) == 1
    assert pace.entry(names, {"render", "prerender.exe", "render.exe.exe"}) is None
    assert pace.entry((), {"render.exe"}) is None


@windows
@pytest.mark.integration
def test_a_running_program_is_found_and_gone_after_its_end(tmp_path: Path) -> None:
    named = replace(SETTINGS, programs=("Atc-Pace-Probe.exe",))
    copy = tmp_path / "atc-pace-probe.exe"
    shutil.copy(os.path.join(os.environ["SystemRoot"], "System32", "ping.exe"), copy)
    assert pace.look(tmp_path, named, NOW) == (Pace(FULL), True)
    process = subprocess.Popen([str(copy), "-n", "60", "127.0.0.1"], stdout=subprocess.DEVNULL,
                               creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        assert pace.look(tmp_path, named, NOW) == (Pace(LOW, PROGRAM, entry=1), True)
    finally:
        process.kill()
        process.wait()
    deadline = time.monotonic() + 20  # the list can name an ended process for a moment
    while pace.look(tmp_path, named, NOW) != (Pace(FULL), True) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert pace.look(tmp_path, named, NOW) == (Pace(FULL), True)


@pytest.mark.unit
def test_no_name_no_list(world: World) -> None:
    world.pacer(SETTINGS).look()
    assert world.listed == 0
    world.pacer(NAMED).look()
    assert world.listed == 1


@pytest.mark.unit
def test_other_systems_list_no_programs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(pace.os, "name", "posix")
        found = pace.running()
    assert found is None
    monkeypatch.setattr(pace, "running", lambda: None)
    assert pace.look(tmp_path, NAMED, NOW) == (Pace(FULL), False)


@pytest.mark.unit
def test_the_hand_file(tmp_path: Path) -> None:
    assert pace.read_hand(tmp_path, NOW) is None
    pace.put_hand(tmp_path, LOW, NOW + 60)
    assert pace.read_hand(tmp_path, NOW) == Pace(LOW, HAND, NOW + 60)
    assert pace.read_hand(tmp_path, NOW + 60) is None
    pace.put_hand(tmp_path, None, None)
    pace.put_hand(tmp_path, None, None)
    assert list(tmp_path.iterdir()) == []
    for text in ("{", "[]", '{"pace": "low"}', '{"pace": "half", "until": 9e12}', '{"pace": "low", "until": Infinity}',
                 '{"pace": "low", "until": 1' + "0" * 400 + "}",
                 '{"pace": ["low"], "until": 9e12}'):
        (tmp_path / pace.HAND_FILE).write_text(text, encoding="utf-8")
        assert pace.read_hand(tmp_path, NOW) is None, text
    for ahead, kept in ((pace.HAND_MOST, True), (pace.HAND_MOST + 1, False)):
        pace.put_hand(tmp_path, LOW, NOW + ahead)
        assert (pace.read_hand(tmp_path, NOW) is not None) == kept


# The looks

@pytest.mark.unit
def test_low_ends_at_the_first_look_without_the_program(world: World) -> None:
    pacer = world.pacer()
    pacer.look()
    held = pacer.add(7)
    assert world.confined == [] and world.said == []
    world.low()
    pacer.look()
    pacer.look()
    assert pacer.pace == Pace(LOW, PROGRAM, entry=2) and world.confined == [(7, MASKS.low)]
    world.low(False)
    pacer.look()
    pacer.look()
    assert world.confined == [(7, MASKS.low), (7, MASKS.full)]
    assert world.said == ["PACE low: a program of host_yield_programs runs (entry 2); time limits run at a quarter",
                          "PACE full"]
    pacer.remove(held)


@pytest.mark.unit
def test_a_failed_look_keeps_the_pace(world: World) -> None:
    pacer = world.pacer()
    world.programs = None
    pacer.look()
    assert pacer.pace == Pace(FULL)  # before a first answer no program counts as running
    world.low()
    pacer.look()
    world.programs = None
    pacer.look()
    assert pacer.pace.pace == LOW
    world.low(False)
    pacer.look()
    assert pacer.pace.pace == FULL
    world.low()
    pacer.look()

    def broken(*_args: object) -> None:
        raise RuntimeError("a look that fails")
    world.patch.setattr(pace, "program", broken)
    pacer.look()
    assert pacer.pace.pace == LOW


@pytest.mark.unit
def test_the_first_look_comes_before_the_first_job(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(host, "settings", lambda environ, config=None: NAMED)
    monkeypatch.setattr(stages, "pool_directory", lambda environ: world.directory)
    world.low()
    with pace.following({}, world.said.append) as pacer:
        assert pace.current() is pacer and pace.low() and pace.low_workers() == 3 and world.said == []
        with pace.following({}, print) as inner:
            assert inner is pacer
        assert pace.current() is pacer
        pacer.remove(pacer.add(7))
        assert world.confined == [(7, MASKS.low)]
    assert pace.current() is None and pace.low_workers() is None and pace.slowed() == 0.0
    assert not [thread for thread in __import__("threading").enumerate() if thread.name == "atc-testkit-pacer"]


@pytest.mark.unit
def test_the_thread_looks_again(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(host, "settings", lambda environ, config=None: NAMED)
    monkeypatch.setattr(stages, "pool_directory", lambda environ: world.directory)
    monkeypatch.setattr(pace, "LOOK", 0.02)
    with pace.following({}, world.said.append) as pacer:
        world.low()
        deadline = time.monotonic() + 20
        while pacer.pace.pace != LOW and time.monotonic() < deadline:
            time.sleep(0.02)
        assert pacer.pace.pace == LOW


@pytest.mark.unit
@pytest.mark.parametrize("name", ["CI", workers.HELD])
def test_no_pacer_on_ci_or_inside_a_test_run(world: World, name: str, tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text("host_quiet = 3\n", encoding="utf-8")
    with pace.following({name: "1"}, world.said.append, config) as pacer:
        assert pacer is None and pace.current() is None and pace.low_workers() is None
    assert world.said == []


@pytest.mark.unit
def test_a_bad_host_file_gives_no_pacer_and_no_refusal(world: World, tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text("host_quiet = 3\n", encoding="utf-8")
    with pace.following({}, world.said.append, config) as pacer:
        assert pacer is None and pace.clock() == world.now
    [line] = world.said
    assert line.startswith("WARNING host settings not used, this run does not give way: ") and "host_quiet = 3" in line


@pytest.mark.integration
def test_a_bad_host_file_still_refuses_a_test_run_in_the_pool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = tmp_path / "config.toml"
    config.write_text("host_quiet = 3\n", encoding="utf-8")
    monkeypatch.setattr(stages, "host_config", lambda: config)
    environ = {workers.POOL_DIRECTORY: str(tmp_path / "run")}
    with pytest.raises(locations.Refusal) as refused:
        stages.open_budget("atc test", environ, quiet=True)
    assert (refused.value.token, refused.value.code) == (stages.CONFIG_INVALID, 9)
    stages.open_budget("pre-push gate", environ)


# What it says

@pytest.mark.unit
def test_no_pace_line_without_running_work(world: World) -> None:
    pacer = world.pacer()
    world.low()
    pacer.look()
    assert world.said == []  # a wait
    first = pacer.add(7)
    assert [line[:8] for line in world.said] == ["PACE low"]
    pacer.remove(first)
    world.low(False)
    pacer.look()
    assert len(world.said) == 1  # between two stages
    second = pacer.add(8)
    assert world.said[1:] == ["PACE full"]
    pacer.remove(second)
    world.low()
    pacer.look()
    assert len(world.said) == 2  # after the last tree


@pytest.mark.unit
def test_the_lines_name_each_cause(world: World) -> None:
    until = NOW + 3600
    clock = host.clock_time(until)
    pace.put_hand(world.directory, FULL, until)
    pacer = world.pacer(replace(NAMED, quiet=(host.Window(11 * 60, 13 * 60),)))
    pacer.look()
    pacer.add(7)
    assert world.said == []  # nothing is slowed from the start
    pace.put_hand(world.directory, LOW, until)
    pacer.look()
    pace.put_hand(world.directory, FULL, until)
    pacer.look()
    pace.put_hand(world.directory, None, None)
    pacer.look()
    assert world.said == [f"PACE low: set by hand to {clock}; time limits run at a quarter",
                          f"PACE full: set by hand to {clock}",
                          "PACE low: quiet window to 13:00; time limits run at a quarter"]


@pytest.mark.unit
def test_a_line_that_cannot_be_written_stops_nothing(world: World) -> None:
    def closed(_line: str) -> None:
        raise OSError("closed")
    pacer = pace.Pacer(world.directory, NAMED, closed)
    world.low()
    pacer.look()
    pacer.add(7)
    assert world.confined == [(7, MASKS.low)]


# The clock

def passed(world: World, pacer: pace.Pacer, seconds: float = 100.0) -> tuple[float, float]:
    clock, slowed = pacer.clock(), pacer.slowed()
    world.now += seconds
    return pacer.clock() - clock, pacer.slowed() - slowed


@pytest.mark.unit
def test_the_clock_runs_at_a_quarter_only_where_work_moved(world: World) -> None:
    world.low()
    pacer = world.pacer()
    pacer.look()
    assert passed(world, pacer) == (100.0, 0.0)  # no tree is held
    first = pacer.add(7)
    assert passed(world, pacer) == (100.0 * pace.LOW_RATE, 100.0)
    bare = pacer.add(None)
    assert passed(world, pacer) == (100.0, 0.0)  # a tree without a Job runs on at full speed
    pacer.remove(bare)
    world.accepted = False
    refused = pacer.add(8)
    assert passed(world, pacer) == (100.0, 0.0)
    pacer.remove(refused)
    assert passed(world, pacer) == (25.0, 100.0)
    pacer.remove(first)
    assert passed(world, pacer) == (100.0, 0.0)
    world.accepted = True
    pacer.add(9)
    clock = pacer.clock()
    world.now += 40
    world.low(False)
    pacer.look()  # the 40 s before it ran at the old pace, though nothing read the clock since
    world.now += 40
    assert pacer.clock() - clock == 40 * pace.LOW_RATE + 40


@pytest.mark.unit
@pytest.mark.parametrize("machine", [(None, MASKS.full), (MASKS, MASKS.low), (MASKS, 0)],
                         ids=["no answer", "confined by the user", "not read"])
def test_where_work_cannot_be_moved_the_clock_stays_the_wall_clock(world: World, machine: tuple) -> None:
    world.machine(*machine)
    world.low()
    pacer = world.pacer()
    pacer.look()
    pacer.add(7)
    assert passed(world, pacer) == (100.0, 0.0) and world.confined == []
    assert world.said == ["PACE low: a program of host_yield_programs runs (entry 2); running work is not moved"]


@pytest.mark.unit
def test_a_nested_run_sets_no_affinity(world: World) -> None:
    world.low()
    pacer = world.pacer(nested=True)
    pacer.look()
    pacer.add(7)
    assert passed(world, pacer) == (100.0, 0.0)  # the outer process could not move the work
    world.machine(MASKS, 0b0110_0000)
    pacer.look()
    assert passed(world, pacer) == (25.0, 100.0)
    world.low(False)
    pacer.look()
    assert passed(world, pacer) == (25.0, 100.0)  # whatever its own look says
    world.machine(MASKS, 0b0111_0000)
    pacer.look()
    assert passed(world, pacer) == (100.0, 0.0)
    world.machine(MASKS, 0)  # its own processors cannot be read
    pacer.look()
    assert passed(world, pacer) == (100.0, 0.0)
    assert world.confined == [] and world.said == []


@pytest.mark.unit
def test_a_nested_pacer_that_starts_confined_is_slowed(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    around = host.Work("v", 4711, pooled(), 0.0)
    monkeypatch.setattr(host, "enclosing", lambda directory: around)
    monkeypatch.setattr(host, "settings", lambda environ, config=None: NAMED)
    monkeypatch.setattr(stages, "pool_directory", lambda environ: world.directory)
    world.machine(MASKS, MASKS.low)
    world.low()
    with pace.following({}, world.said.append) as pacer:
        assert pacer.nested and pace.low_workers() == 3
        assert passed(world, pacer) == (25.0, 100.0)
    monkeypatch.setattr(host, "enclosing", lambda directory: None)  # inside an atc that registers nothing
    world.machine(MASKS, MASKS.full)
    with pace.following({}, world.said.append) as pacer:
        assert not pacer.nested and pacer.movable


@pytest.mark.unit
def test_without_masks_the_workers_are_a_third_of_the_processors(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stages, "most_host_workers", lambda: 10)
    monkeypatch.setattr(host, "settings", lambda environ, config=None: NAMED)
    monkeypatch.setattr(stages, "pool_directory", lambda environ: world.directory)
    world.machine(None, 0)
    world.low()
    with pace.following({}, world.said.append):
        assert pace.low_workers() == 4


@pytest.mark.unit
def test_a_tree_without_a_job_is_told_to_the_pacer(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    pacer = world.pacer()
    monkeypatch.setattr(pace, "_CURRENT", pacer)

    def refused(_handle: int) -> int:
        raise OSError("no Job")
    monkeypatch.setattr(workers, "_kill_on_close_job", refused)
    monkeypatch.setattr(verifier_run, "_create_kill_on_close_job", lambda: None)
    job, tree = workers.StageJob(SimpleNamespace(_handle=1)), verifier_run._ProcessTree()
    tree.adopt(SimpleNamespace(_handle=1))
    assert [held.job for held in pacer._held] == [None, None]
    job.close()
    tree.close()
    assert pacer._held == []


@pytest.mark.unit
def test_slowed_time_is_told_from_a_minute_on() -> None:
    assert pace.slowed_text(pace.NOTED - 0.1, 600) == ""
    assert pace.slowed_text(pace.NOTED, 1200) == "slowed 1m of 20m"


@pytest.mark.unit
def test_a_claim_follows_the_pace_on_both_its_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = tmp_path / "config.toml"
    config.write_text(f"test_worker_pool = 3\n{WAITS}", encoding="utf-8")
    environ = {workers.POOL_DIRECTORY: str(tmp_path / "run")}
    with host.claim(need(), environ, say=lambda line: None, config=config):
        assert not pace.current().nested
    monkeypatch.setattr(host, "enclosing", lambda directory: host.Work("v", 4711, pooled(), 0.0))
    with host.claim(need(), environ, say=lambda line: None, config=config):
        assert pace.current().nested
    assert pace.current() is None


NESTED = """
import json, os, sys
from pathlib import Path
from atc_testkit import pace, workers
with pace.following({workers.POOL_DIRECTORY: sys.argv[1]}, print, Path(sys.argv[2])) as pacer:
    print(json.dumps([pacer.nested, pacer.movable, pacer.pace.pace]))
"""


@pytest.mark.integration
def test_a_process_inside_registered_work_is_nested(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text(f'host_quiet = ["{window_now()}"]\n', encoding="utf-8")
    code, out, err = inside(tmp_path / "run", pooled(), sys.executable, "-c", NESTED, str(tmp_path / "run"), str(config))
    assert (code, out.strip()) == (0, '[true, false, "low"]'), err


@pytest.mark.unit
def test_a_slowed_test_run_names_it_before_its_log(tmp_path: Path) -> None:
    log, slowed = tmp_path / "x.log", "slowed 12m of 20m"
    short = f"{slowed}, {pace.SHORT_LIMIT}"
    result = testrun.Result(0, ["3 passed in 1.0s"])
    assert testrun.summary(result, log, slowed) == (f"PASS 3 passed; {slowed}; log: {log}", 0)
    assert testrun.summary(result, log) == (f"PASS 3 passed; log: {log}", 0)
    failed = testrun.Result(1, ["FAILED a.py::b - x", "1 failed in 1.0s"])
    assert testrun.summary(failed, log, slowed)[0] == f"FAIL 1 failed; failed: a.py::b; {short}; log: {log}"
    assert testrun.summary(testrun.Result(None, []), log, slowed)[0] == f"TIMEOUT {short}; log: {log}"
    assert testrun.summary(None, log, slowed)[0] == f"INTERRUPTED {slowed}; log: {log}"
    stalled = testrun.Result(None, [], testrun.stall.Stalled("run", 2400.0, (), log))
    assert testrun.summary(stalled, log, slowed)[0] == f"STALL run: no output for 2400s; {short}; log: {log}"
