"""`atc host` (docs/WORKFLOW.md § Sharing the host): the reading, what goes first, and the end of that."""
from __future__ import annotations

import json
from pathlib import Path
import time

import pytest

from atc_testkit import host, stages, workers
import host_command
from host_setup import GIB, need, pooled, registered
from test_run_command import TASK, pool, root  # noqa: F401  (fixtures)

pytestmark = pytest.mark.integration


def printed(root: Path, capsys: pytest.CaptureFixture[str], *argv: str, code: int = 0) -> list[str]:  # noqa: F811
    assert host_command.main(list(argv), root=root) == code
    out, err = capsys.readouterr()
    return (err if code else out).splitlines()


def test_an_empty_host_makes_no_directory(root: Path, pool: Path, capsys: pytest.CaptureFixture[str]) -> None:  # noqa: F811
    assert printed(root, capsys) == ["OK host: 0 runs, 0 wait; first: none"]
    assert json.loads("\n".join(printed(root, capsys, "--json"))) == {"verdict": "OK", "running": [], "waiting": [],
                                                                      "first": None}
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
            "OK host: 1 runs, 2 wait; first: none",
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
            "lacks": [host.MEMORY, host.PROCESSORS, host.GRAPHICS, host.SERVER, host.QUIET, host.ORDER]}
    assert host_command.waiting_line(work) == (
        "  wait 1 alpha ALPHA-0012 run, 1m, for memory and processors and the graphics card and its server and the "
        "end of a quiet window and a place kept before it")


@pytest.mark.parametrize("text", ["{", "[]", '{"name": "demo"}', '{"name": "demo", "until": "x"}'])
def test_an_order_file_that_cannot_be_read_names_nothing(root: Path, pool: Path, text: str,  # noqa: F811
                                                         capsys: pytest.CaptureFixture[str]) -> None:
    workers.Pool(pool, 3)
    (pool / host.FIRST_FILE).write_text(text, encoding="utf-8")
    assert printed(root, capsys) == ["OK host: 0 runs, 0 wait; first: none"]


def test_a_reading_removes_no_row(root: Path, pool: Path, capsys: pytest.CaptureFixture[str]) -> None:  # noqa: F811
    workers.Pool(pool, 3)
    stale = pool / workers.ROWS / "1-a.json"
    stale.write_text("{}", encoding="utf-8")
    assert printed(root, capsys) == ["OK host: 0 runs, 0 wait; first: none"] and stale.exists()


def test_work_whose_memory_is_not_measured_says_so(root: Path, pool: Path,  # noqa: F811
                                                   capsys: pytest.CaptureFixture[str]) -> None:
    with registered(pool, pooled(memory=5 * GIB)):
        assert printed(root, capsys)[1].endswith("0s of about 10m, memory not measured, claims 5.0 GiB")


@pytest.mark.parametrize("name", [TASK, "demo", "root"])
def test_first_names_a_task_or_a_project_until_midnight(root: Path, pool: Path, name: str,  # noqa: F811
                                                        capsys: pytest.CaptureFixture[str]) -> None:
    assert printed(root, capsys, "--first", name) == [f"UPDATED host order: {name} first until midnight"]
    day = time.localtime()
    midnight = time.mktime((day.tm_year, day.tm_mon, day.tm_mday + 1, 0, 0, 0, 0, 0, -1))
    assert json.loads((pool / host.FIRST_FILE).read_text(encoding="utf-8")) == {"name": name, "until": midnight}
    assert printed(root, capsys) == [f"OK host: 0 runs, 0 wait; first: {name}"]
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
        assert printed(root, capsys)[1].endswith(", about to start")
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
