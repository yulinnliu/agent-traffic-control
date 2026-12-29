"""`atc host` (docs/WORKFLOW.md § Sharing the host): the reading, what goes first, and the end of that."""
from __future__ import annotations

import json
from pathlib import Path
import time

import pytest

from atc_testkit import cores, host, pace, stages, workers
import host_command
from host_setup import GIB, need, pooled, registered, window_now
from test_run_command import TASK, pool, root  # noqa: F401  (fixtures)

pytestmark = pytest.mark.integration


def printed(root: Path, capsys: pytest.CaptureFixture[str], *argv: str, code: int = 0) -> list[str]:  # noqa: F811
    assert host_command.main(list(argv), root=root) == code
    out, err = capsys.readouterr()
    return (err if code else out).splitlines()


PACE = "  pace   full"


def test_an_empty_host_makes_no_directory(root: Path, pool: Path, capsys: pytest.CaptureFixture[str]) -> None:  # noqa: F811
    assert printed(root, capsys) == ["OK host: 0 runs, 0 wait; first: none", PACE]
    assert json.loads("\n".join(printed(root, capsys, "--json"))) == {"verdict": "OK", "running": [], "waiting": [],
                                                                      "first": None, "pace": {
        "pace": "full", "cause": None, "entry": None, "until": None, "moves": cores.movable(), "read": True}}
    assert not pool.exists()


def test_what_runs_and_waits_is_listed_in_its_order(root: Path, pool: Path,  # noqa: F811
                                                    capsys: pytest.CaptureFixture[str]) -> None:
    now = time.time()
    runs = pooled(memory=5 * GIB, minutes=15, gpu_memory=GIB, processors=3, pooled=False, server=8500)
    waits = [(need(gpu_memory=2 * GIB, minutes=30), now - 22 * 60 - 5), (pooled(project="gamma", task="GAMMA-0007"), now - 185)]
    with registered(pool, runs, granted_at=now - 365, used=int(2.1 * GIB), tokens=[1, 2, 3]) as holder, \
            registered(pool, waits[1][0], granted_at=None, waiting_since=waits[1][1]) as second, \
            registered(pool, waits[0][0], granted_at=None, waiting_since=waits[0][1]):
        assert printed(root, capsys) == [
            "OK host: 1 runs, 2 wait; first: none", PACE,
            "  runs   beta BETA-0040 verification, 6m of about 15m, memory 2.1 of 5.0 GiB, 3 processors, "
            "graphics memory 1.0 GiB, server on port 8500",
            "  wait 1 alpha ALPHA-0012 run, 22m, for the graphics card; its place is kept",
            "  wait 2 gamma GAMMA-0007 verification, 3m, for processors"]
        assert workers.Pool(pool, 3).try_take(0), "a reading keeps the turnstile"
        workers.Pool(pool, 3).give([0])
        found = json.loads("\n".join(printed(root, capsys, "--json")))
        keys = {"project", "task_id", "kind", "pid", "memory", "used", "processors", "gpu_memory", "server",
                "minutes", "seconds"}
        assert set(found["running"][0]) == keys
        assert all(set(one) == keys | {"place", "lacks", "kept"} for one in found["waiting"])
        assert [(one["place"], one["lacks"], one["kept"]) for one in found["waiting"]] == [
            (1, ["graphics"], True), (2, ["processors"], False)]
        assert found["running"][0]["used"] == int(2.1 * GIB)
        assert [one["server"] for one in found["running"] + found["waiting"]] == [8500, None, None]
        assert holder.pid and second.pid


def test_running_work_is_listed_from_the_longest_and_no_time_is_negative(
        root: Path, pool: Path, capsys: pytest.CaptureFixture[str]) -> None:  # noqa: F811
    now = time.time()
    with registered(pool, need(task="LATE-0001"), granted_at=now + 900), \
            registered(pool, need(task="OLDE-0001"), granted_at=now - 600), \
            registered(pool, need(task="MIDD-0001"), granted_at=now - 300):
        found = json.loads("\n".join(printed(root, capsys, "--json")))["running"]
    assert [one["task_id"] for one in found] == ["OLDE-0001", "MIDD-0001", "LATE-0001"]
    assert found[-1]["seconds"] == 0


def test_a_wait_names_each_thing_it_lacks() -> None:
    work = {"place": 1, "project": "alpha", "task_id": "ALPHA-0012", "kind": "run", "seconds": 60, "kept": False,
            "lacks": [host.MEMORY, host.PROCESSORS, host.GRAPHICS, host.CARD, host.SERVER, host.QUIET, host.ORDER]}
    assert host_command.waiting_line(work) == (
        "  wait 1 alpha ALPHA-0012 run, 1m, for memory and processors and the graphics card and the graphics card, "
        "used by another program or not read yet and its server and the end of a quiet window and a place kept before it")


@pytest.mark.parametrize("text", ["{", "[]", '{"name": "demo"}', '{"name": "demo", "until": "x"}'])
def test_an_order_file_that_cannot_be_read_names_nothing(root: Path, pool: Path, text: str,  # noqa: F811
                                                         capsys: pytest.CaptureFixture[str]) -> None:
    workers.Pool(pool, 3)
    (pool / host.FIRST_FILE).write_text(text, encoding="utf-8")
    assert printed(root, capsys) == ["OK host: 0 runs, 0 wait; first: none", PACE]


def test_a_reading_removes_no_row(root: Path, pool: Path, capsys: pytest.CaptureFixture[str]) -> None:  # noqa: F811
    workers.Pool(pool, 3)
    stale = pool / workers.ROWS / "1-a.json"
    stale.write_text("{}", encoding="utf-8")
    assert printed(root, capsys) == ["OK host: 0 runs, 0 wait; first: none", PACE] and stale.exists()


def test_work_whose_memory_is_not_measured_says_so(root: Path, pool: Path,  # noqa: F811
                                                   capsys: pytest.CaptureFixture[str]) -> None:
    with registered(pool, pooled(memory=5 * GIB)):
        assert printed(root, capsys)[2].endswith("0s of about 10m, memory not measured, claims 5.0 GiB")


@pytest.mark.parametrize("name", [TASK, "demo", "root"])
def test_first_names_a_task_or_a_project_until_midnight(root: Path, pool: Path, name: str,  # noqa: F811
                                                        capsys: pytest.CaptureFixture[str]) -> None:
    assert printed(root, capsys, "--first", name) == [f"UPDATED host order: {name} first until midnight"]
    day = time.localtime()
    midnight = time.mktime((day.tm_year, day.tm_mon, day.tm_mday + 1, 0, 0, 0, 0, 0, -1))
    assert json.loads((pool / host.FIRST_FILE).read_text(encoding="utf-8")) == {"name": name, "until": midnight}
    assert printed(root, capsys) == [f"OK host: 0 runs, 0 wait; first: {name}", PACE]
    assert host.named_first(pool, midnight - 1) == (name, midnight) and host.named_first(pool, midnight) is None


def test_the_last_name_wins_and_clear_ends_it(root: Path, pool: Path,  # noqa: F811
                                              capsys: pytest.CaptureFixture[str]) -> None:
    assert printed(root, capsys, "--clear") == ["RESET host order"]
    printed(root, capsys, "--first", TASK)
    found = json.loads("\n".join(printed(root, capsys, "--first", "demo", "--json")))
    assert (found["verdict"], found["first"]["name"]) == ("UPDATED", "demo")
    found = json.loads("\n".join(printed(root, capsys, "--clear", "--json")))
    assert (found["verdict"], found["first"]) == ("RESET", None)
    assert not (pool / host.FIRST_FILE).exists()


@pytest.mark.parametrize(("name", "token"), [("absent", "UNKNOWN_PROJECT"), ("NOPE-0001", "UNKNOWN_TASK")])
def test_an_unknown_name_changes_nothing(root: Path, pool: Path, name: str, token: str,  # noqa: F811
                                         capsys: pytest.CaptureFixture[str]) -> None:
    assert printed(root, capsys, "--first", name, code=2)[0].startswith(f"ERROR {token} ")
    assert not pool.exists()


def test_an_order_that_cannot_be_written_is_an_error(root: Path, pool: Path,  # noqa: F811
                                                     capsys: pytest.CaptureFixture[str]) -> None:
    (pool / host.FIRST_FILE).mkdir(parents=True)
    assert printed(root, capsys, "--first", "demo", code=2)[0].startswith("ERROR WRITE_FAILED ")
    assert list(pool.glob("*.tmp")) == []


def test_a_reading_beside_a_pass_that_decides_blames_no_test_run(root: Path, pool: Path,  # noqa: F811
                                                                 monkeypatch: pytest.MonkeyPatch,
                                                                 capsys: pytest.CaptureFixture[str]) -> None:
    """The pass holds the turnstile only for its moment, so a reading that cannot try it takes it as free."""
    monkeypatch.setattr(host, "DECISION_SECONDS", 0.001)
    shared = workers.Pool(pool, 3)
    assert shared.try_take(host.DECISION) and shared.try_take(0)
    with registered(pool, need(processors=3), granted_at=None, waiting_since=time.time()):
        assert printed(root, capsys)[2].endswith(", about to start")
    shared.give([0, host.DECISION])


def test_first_and_clear_together_are_a_usage_error(root: Path, pool: Path,  # noqa: F811
                                                    capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        host_command.main(["--first", "demo", "--clear"], root=root)
    assert stopped.value.code == 2 and "not allowed with" in capsys.readouterr().err


def test_a_registry_that_is_no_directory_is_refused(root: Path, pool: Path,  # noqa: F811
                                                    capsys: pytest.CaptureFixture[str]) -> None:
    pool.write_text("x", encoding="utf-8")
    assert printed(root, capsys, code=9)[0].startswith("STOP WORKER_POOL_UNSUITABLE: ")


def test_a_bad_setting_is_refused(root: Path, pool: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
                                  capsys: pytest.CaptureFixture[str]) -> None:
    config = tmp_path / "config.toml"
    config.write_text("host_quiet = 3\n", encoding="utf-8")
    monkeypatch.setattr(stages, "host_config", lambda: config)
    assert printed(root, capsys, code=9)[0].startswith("STOP ATC_CONFIG_INVALID: ")


# The pace

def test_pace_by_hand_and_until(root: Path, pool: Path, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
                                capsys: pytest.CaptureFixture[str]) -> None:
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)
    late = host.clock_time(now + pace.HAND_SECONDS)
    for chosen in ("low", "full"):
        assert printed(root, capsys, "--pace", chosen) == [f"UPDATED host pace: {chosen} until {late}"]
        assert json.loads((pool / pace.HAND_FILE).read_text(encoding="utf-8")) == {
            "pace": chosen, "until": now + pace.HAND_SECONDS}
        assert printed(root, capsys)[1].startswith(f"  pace   {chosen}: set by hand to {late}")
    past = host.clock_time(now - 3600)
    found = json.loads("\n".join(printed(root, capsys, "--pace", "low", "--until", past, "--json")))
    assert found["verdict"] == "UPDATED" and found["running"] == []
    assert (found["pace"]["pace"], found["pace"]["cause"]) == ("low", "hand")
    assert 22 * 3600 < found["pace"]["until"] - now < 24 * 3600  # a time already past is tomorrow's
    assert printed(root, capsys, "--pace", "auto") == ["RESET host pace"] and not (pool / pace.HAND_FILE).exists()
    found = json.loads("\n".join(printed(root, capsys, "--pace", "auto", "--json")))
    assert (found["verdict"], found["pace"]["pace"], found["pace"]["cause"]) == ("RESET", "full", None)


@pytest.mark.parametrize("argv", [["--until", "23:00"], ["--pace", "auto", "--until", "23:00"], ["--pace", "half"],
                                  ["--pace", "low", "--first", "demo"], ["--pace", "low", "--clear"],
                                  ["--pace", "low", "--until", "25:00"], ["--clear", "--until", "23:00"]])
def test_the_usage_errors_of_the_pace(root: Path, pool: Path, argv: list[str],  # noqa: F811
                                      capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        host_command.main(argv, root=root)
    assert stopped.value.code == 2 and not pool.exists()


def test_a_pace_that_cannot_be_written_is_an_error(root: Path, pool: Path,  # noqa: F811
                                                   capsys: pytest.CaptureFixture[str]) -> None:
    (pool / pace.HAND_FILE).mkdir(parents=True)
    assert printed(root, capsys, "--pace", "low", code=2)[0].startswith("ERROR WRITE_FAILED ")
    assert list(pool.glob("*.tmp")) == []


def test_the_pace_line(root: Path, pool: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
                       capsys: pytest.CaptureFixture[str]) -> None:
    config, running, moves = tmp_path / "config.toml", [frozenset()], [True]
    monkeypatch.setattr(stages, "host_config", lambda: config)
    monkeypatch.setattr(pace, "running", lambda: running[0])
    monkeypatch.setattr(cores, "movable", lambda: moves[0])
    config.write_text('host_yield_programs = ["one.exe", "Named.exe"]\n', encoding="utf-8")

    def line() -> str:
        said = printed(root, capsys, "--json")
        assert "named.exe" not in "\n".join(said).lower()
        shown = printed(root, capsys)[1]
        assert "named.exe" not in shown.lower()
        return shown
    assert line() == PACE
    running[0] = None
    assert line() == "  pace   full; the running programs were not read"
    running[0] = frozenset({"named.exe"})
    assert line() == "  pace   low: a program of host_yield_programs runs (entry 2)"
    moves[0] = False
    assert line() == "  pace   low: a program of host_yield_programs runs (entry 2); running work is not moved"
    moves[0] = True
    window = window_now()
    config.write_text(f'host_quiet = ["{window}"]\n', encoding="utf-8")
    assert line() == f"  pace   low: quiet window to {window[6:]}"
    until = host.clock_time(time.time() + 7200)
    printed(root, capsys, "--pace", "full", "--until", until)
    assert line() == f"  pace   full: set by hand to {until}"


def test_at_low_the_reading_judges_by_that_pace(root: Path, pool: Path, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
                                                capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(workers, "available_memory", lambda: 2 * GIB)
    with registered(pool, need(memory=5 * GIB), granted_at=None, waiting_since=time.time()):
        assert printed(root, capsys)[2].endswith(", about to start")
        printed(root, capsys, "--pace", "low")
        assert printed(root, capsys)[2].endswith(", for memory")
