"""One integration verifier at a time on the host (docs/WORKFLOW.md § 5, docs/TESTKIT.md § Host worker budget)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from atc_testkit import workers

import doctor
import git_integrate as gi
import integration_candidate
import integration_stop
import verifier_turn

pytestmark = pytest.mark.integration

SCRIPTS = str(Path(verifier_turn.__file__).parent)
HOLDER = """
import os, sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import verifier_turn
with verifier_turn.turn({"ATC_WORKER_POOL_DIR": sys.argv[2]}, project="demo", task=sys.argv[4],
                        candidate="d" * 40, log=Path("verify.log"), timeout=float(sys.argv[5]),
                        say=lambda line: print(line, flush=True)) as waited:
    print("HELD", round(waited, 1), os.getpid(), flush=True)
    go = Path(sys.argv[3])
    while not go.exists():
        time.sleep(0.05)
"""


@pytest.fixture
def pool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "run"
    monkeypatch.setenv(workers.POOL_DIRECTORY, str(directory))
    return directory


def start(tmp_path: Path, pool: Path, task: str = "DEMO-0001", timeout: float = 60) -> tuple[subprocess.Popen, Path]:
    script, go = tmp_path / f"holder-{task}.py", tmp_path / f"go-{task}"
    script.write_text(HOLDER, encoding="utf-8")
    process = subprocess.Popen([sys.executable, str(script), SCRIPTS, str(pool), str(go), task, str(timeout)],
                               stdout=subprocess.PIPE, text=True, stdin=subprocess.DEVNULL)
    return process, go


def held(process: subprocess.Popen) -> tuple[list[str], int]:
    """The lines before ``HELD``, its seconds waited, and the process ID its row names: a virtual environment's
    launcher runs the interpreter as its child."""
    lines = []
    while True:
        line = process.stdout.readline()
        assert line, f"the holder ended: {lines}"
        if line.startswith("HELD"):
            _, waited, pid = line.split()
            return [*lines, f"HELD {waited}"], int(pid)
        lines.append(line.strip())


def verifier(tmp_path: Path, body: str) -> list[str]:
    script = tmp_path / "verifier.py"
    script.write_text("import os, sys, time\nfrom pathlib import Path\n" + body, encoding="utf-8")
    return [sys.executable, str(script)]


def test_a_second_verifier_waits_outside_its_clock_until_the_first_has_ended(
        tmp_path: Path, pool: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(integration_candidate, "rev", lambda _directory, _ref: "a" * 40)
    monkeypatch.setattr(integration_candidate, "git", lambda *_args, **_options: subprocess.CompletedProcess([], 0, ""))
    holder, go = start(tmp_path, pool)
    lines: list[str] = []
    try:
        _, pid = held(holder)
        ran = tmp_path / "ran"
        argv = verifier(tmp_path, f"Path({str(ran)!r}).write_text(str(time.time()))\ntime.sleep(2)\n")
        threading.Timer(2.0, lambda: go.write_text("x")).start()
        candidate = tmp_path / "candidate"
        candidate.mkdir()
        inputs = {"ATC_PROJECT": "root", "ATC_TASK": "ATC-0001"}
        integration_candidate._verify_candidate(argv, candidate, "a" * 40, "b" * 40, "c" * 40, 3.0, tmp_path,
                                                tmp_path / "report.json", integration_candidate.Built(), inputs, lines.append)
        assert holder.wait(timeout=30) == 0
        assert float(ran.read_text()) >= go.stat().st_mtime
    finally:
        go.write_text("x")
        holder.kill()
        holder.wait()
    assert lines[0].startswith(f"WAIT verifier turn: held by demo DEMO-0001 pid {pid} for ")
    assert lines[0].endswith("; 1 waiting")
    assert verifier_turn.rows(pool, prune=False) == []


def test_past_its_verifier_timeout_the_wait_stops_with_exit_3_and_judges_nothing(tmp_path: Path, pool: Path) -> None:
    holder, go = start(tmp_path, pool)
    try:
        _, pid = held(holder)
        ran = tmp_path / "ran"
        argv = verifier(tmp_path, f"Path({str(ran)!r}).write_text('x')\n")
        candidate = tmp_path / "candidate"
        candidate.mkdir()
        with pytest.raises(gi.Refused) as refused:
            integration_candidate._verify_candidate(argv, candidate, "a" * 40, "b" * 40, "c" * 40, 1.5, tmp_path,
                                                    tmp_path / "report.json", integration_candidate.Built(), {}, lambda _line: None)
    finally:
        go.write_text("x")
        holder.wait(timeout=30)
    stop = refused.value
    assert (stop.token, stop.code) == (verifier_turn.TIMEOUT, integration_stop.STOP_AFTER_CANDIDATE)
    assert stop.token not in integration_candidate.VERIFIER_FAILURES
    assert stop.lines()[1] == f"hint: {integration_stop.NEXT[verifier_turn.TIMEOUT]}"
    assert f"for the host's verifier turn, held by demo DEMO-0001 pid {pid}" in stop.detail
    assert "the candidate was not judged" in stop.detail
    assert not ran.exists() and not (tmp_path / "report.json").exists()
    assert not list(tmp_path.glob("verify-wait-*"))


def test_a_run_whose_own_process_or_ancestor_holds_the_turn_takes_none(tmp_path: Path, pool: Path) -> None:
    say: list[str] = []
    environ = {workers.POOL_DIRECTORY: str(pool)}
    with verifier_turn.turn(environ, project="root", task="ATC-0001", candidate="a" * 40, log=tmp_path / "v.log",
                            timeout=60, say=say.append):
        with verifier_turn.turn(environ, project="root", task="ATC-0002", candidate="b" * 40,
                                log=tmp_path / "w.log", timeout=0.5, say=say.append) as waited:
            assert waited == 0.0
            assert len(list((pool / verifier_turn.ROWS).glob("*.json"))) == 1  # the nested run wrote no row
        assert len(verifier_turn.rows(pool, prune=False)) == 1
        child, go = start(tmp_path, pool, timeout=0.5)
        try:
            assert held(child)[0] == ["HELD 0.0"]
        finally:
            go.write_text("x")
            assert child.wait(timeout=30) == 0
    assert say == []
    assert verifier_turn.rows(pool, prune=False) == []


def test_a_run_reads_its_own_row_without_opening_the_file(tmp_path: Path, pool: Path,
                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    """On POSIX closing any descriptor of the row drops the lock that shows other runs it is alive."""
    environ = {workers.POOL_DIRECTORY: str(pool)}
    opened: list[Path] = []
    for owner, name in ((Path, "open"), (os, "open")):
        real = getattr(owner, name)
        monkeypatch.setattr(owner, name, lambda path, *args, real=real, **options: (
            opened.append(Path(path)), real(path, *args, **options))[1])
    with verifier_turn.turn(environ, project="root", task="ATC-0001", candidate="a" * 40, log=tmp_path / "v.log",
                            timeout=60, say=print):
        (own,) = files(pool)
        assert opened.count(own) == 1  # the descriptor that holds the lock
        assert [(row.pid, row.task) for row in verifier_turn.rows(pool, prune=False)] == [(os.getpid(), "ATC-0001")]
        assert opened.count(own) == 1


def test_a_killed_holder_frees_the_turn_and_its_row_is_pruned(tmp_path: Path, pool: Path) -> None:
    holder, _go = start(tmp_path, pool)
    _, pid = held(holder)
    assert [row.pid for row in verifier_turn.rows(pool, prune=False)] == [pid]
    threading.Timer(1.5, holder.kill).start()
    say: list[str] = []
    try:
        with verifier_turn.turn({workers.POOL_DIRECTORY: str(pool)}, project="root", task="ATC-0001",
                                candidate="a" * 40, log=tmp_path / "v.log", timeout=60, say=say.append) as waited:
            assert waited > 0
            assert [row.pid for row in verifier_turn.rows(pool, prune=False)] == [os.getpid()]
    finally:
        holder.kill()
        holder.wait()
    assert say and say[0].startswith("WAIT verifier turn: held by demo DEMO-0001")


def test_doctor_shows_the_holder_and_each_waiter_and_removes_nothing(tmp_path: Path, pool: Path) -> None:
    environ = {workers.POOL_DIRECTORY: str(pool)}
    assert verifier_turn.status(environ) == {"state": "free", "directory": str(pool), "holder": None, "waiters": [],
                                             "detail": f"free ({pool})"}
    holder, go = start(tmp_path, pool)
    _, pid = held(holder)
    waiter, go_waiter = start(tmp_path, pool, task="DEMO-0002")
    try:
        assert waiter.stdout.readline().startswith("WAIT verifier turn: held by demo DEMO-0001")
        field = verifier_turn.status(environ)
        assert field["state"] == "held"
        assert {key: field["holder"][key] for key in ("project", "task_id", "candidate_sha", "pid")} == {
            "project": "demo", "task_id": "DEMO-0001", "candidate_sha": "d" * 40, "pid": pid}
        assert [(found["task_id"], found["pid"]) for found in field["waiters"]] == [("DEMO-0002", field["waiters"][0]["pid"])]
        assert field["waiters"][0]["pid"] not in (pid, os.getpid())
        assert set(field["waiters"][0]) == {"project", "task_id", "candidate_sha", "pid", "waiting_seconds", "line"}
        assert set(field["holder"]) == {"project", "task_id", "candidate_sha", "pid", "held_seconds", "line"}
        waiting = [row for row in verifier_turn.rows(pool, prune=False) if row.task == "DEMO-0002"]
        assert waiting[0].waiting_since is not None and waiting[0].held_since is None
        checks = doctor.verifier_turn_checks(environ)
        assert [(check.name, check.status) for check in checks] == [("verifier turn", "READY"),
                                                                     ("verifier turn waiter", "READY")]
        assert checks[0].detail.startswith(f"held by demo DEMO-0001 pid {pid} for ")
        assert checks[0].detail.endswith(f", 1 waiting ({pool})")
        assert checks[1].detail.startswith(f"demo DEMO-0002 pid {field['waiters'][0]['pid']} waiting ")
        assert len(list((pool / verifier_turn.ROWS).glob("*.json"))) == 2
    finally:
        go.write_text("x")
        go_waiter.write_text("x")
        assert holder.wait(timeout=30) == 0
        assert waiter.wait(timeout=30) == 0


def test_doctor_warns_of_a_turn_it_cannot_read_and_keeps_its_exit_code(tmp_path: Path) -> None:
    not_a_directory = tmp_path / "run"
    not_a_directory.write_text("x")
    environ = {workers.POOL_DIRECTORY: str(not_a_directory)}
    field = verifier_turn.status(environ)
    assert (field["state"], field["reason"]) == ("error", workers.POOL_UNSUITABLE)
    assert [check.status for check in doctor.verifier_turn_checks(environ)] == ["WARN"]
    with pytest.raises(workers.locations.Refusal):
        with verifier_turn.turn(environ, project="", task="", candidate="a" * 40, log=tmp_path / "v.log",
                                timeout=1, say=print):
            pass


def test_doctor_json_carries_the_turn(monkeypatch: pytest.MonkeyPatch, pool: Path,
                                      capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(doctor, "diagnose", lambda _root, readings: readings.update(
        worker_pool={}, verifier_turn=verifier_turn.status(dict(os.environ)), memory={}, leftovers={}) or [])
    doctor.main(["--json"])
    assert json.loads(capsys.readouterr().out)["verifier_turn"]["state"] == "free"


def files(pool: Path) -> list[Path]:
    return sorted((pool / verifier_turn.ROWS).glob("*.json"))


@pytest.mark.parametrize("raising", [False, True])
def test_the_turn_is_given_back_when_its_block_ends_and_the_process_lives_on(tmp_path: Path, pool: Path,
                                                                             raising: bool) -> None:
    environ = {workers.POOL_DIRECTORY: str(pool)}
    with pytest.raises(RuntimeError) if raising else __import__("contextlib").nullcontext():
        with verifier_turn.turn(environ, project="root", task="ATC-0001", candidate="a" * 40,
                                log=tmp_path / "v.log", timeout=60, say=print):
            if raising:
                raise RuntimeError("the verifier failed")
    assert files(pool) == []
    child, go = start(tmp_path, pool, timeout=1)
    go.write_text("x")
    assert held(child)[0] == ["HELD 0.0"]
    assert child.wait(timeout=30) == 0


def killed(tmp_path: Path, pool: Path, task: str) -> Path:
    """The row a run killed while it held or waited for the turn leaves behind."""
    before = set(files(pool))
    process, _go = start(tmp_path, pool, task=task)
    line = process.stdout.readline()
    assert line.startswith(("HELD", "WAIT")), line
    process.kill()
    process.wait()
    (left,) = set(files(pool)) - before
    deadline = time.monotonic() + 30  # the interpreter a virtual environment's launcher started ends just after it
    while workers._row_alive(left, prune=False) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert left.exists() and not workers._row_alive(left, prune=False)
    return left


def test_a_run_that_takes_the_turn_at_once_prunes_a_dead_runs_row_and_doctor_does_not(tmp_path: Path,
                                                                                      pool: Path) -> None:
    stale = killed(tmp_path, pool, "DEMO-0001")
    environ = {workers.POOL_DIRECTORY: str(pool)}
    assert verifier_turn.status(environ)["state"] == "free"
    assert files(pool) == [stale]
    with verifier_turn.turn(environ, project="root", task="ATC-0001", candidate="a" * 40, log=tmp_path / "v.log",
                            timeout=60, say=print) as waited:
        assert waited < 1
        assert stale not in files(pool) and len(files(pool)) == 1


def test_a_waiting_run_prunes_a_dead_runs_row(tmp_path: Path, pool: Path) -> None:
    holder, go = start(tmp_path, pool)
    try:
        _, pid = held(holder)
        stale = killed(tmp_path, pool, "DEMO-0002")
        with pytest.raises(gi.Refused):
            with verifier_turn.turn({workers.POOL_DIRECTORY: str(pool)}, project="root", task="ATC-0001",
                                    candidate="a" * 40, log=tmp_path / "v.log", timeout=1, say=print):
                pass
        assert stale not in files(pool)
        assert [row.pid for row in verifier_turn.rows(pool, prune=False)] == [pid]
    finally:
        go.write_text("x")
        assert holder.wait(timeout=30) == 0


def test_the_wait_line_comes_at_the_start_and_every_30_seconds(tmp_path: Path, pool: Path) -> None:
    holder, go = start(tmp_path, pool)
    now, lines = [0.0], []
    try:
        held(holder)
        with pytest.raises(gi.Refused):
            with verifier_turn.turn({workers.POOL_DIRECTORY: str(pool)}, project="root", task="ATC-0001",
                                    candidate="a" * 40, log=tmp_path / "v.log", timeout=65, say=lines.append,
                                    clock=lambda: now[0], sleep=lambda seconds: now.__setitem__(0, now[0] + seconds)):
                pass
    finally:
        go.write_text("x")
        assert holder.wait(timeout=30) == 0
    assert len(lines) == 3 and all(line.startswith("WAIT verifier turn: held by demo DEMO-0001") for line in lines)


def test_a_second_take_in_the_process_that_holds_the_lock_fails(pool: Path) -> None:
    """A POSIX lock never conflicts with its own process: the process tracks its own hold."""
    pool.mkdir(parents=True)
    shared = workers._shared(pool / verifier_turn.LOCK_FILE)
    assert verifier_turn._take(shared)
    try:
        assert not verifier_turn._take(shared)
    finally:
        verifier_turn._give(shared)
    assert verifier_turn._take(shared)
    verifier_turn._give(shared)
