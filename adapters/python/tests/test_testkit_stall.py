"""docs/TESTKIT.md § Running and logging: the stall watchdog, its setting, and what each entry point reports."""
from __future__ import annotations

import os
from pathlib import Path
import signal
import subprocess
import sys
import textwrap
import threading
import time
from types import SimpleNamespace
import uuid

import pytest

from atc_testkit import children, locations, python_toolchain, stages, stall, testrun, verifier, workers
from atc_testkit.locations import Refusal
import pace_setup

SCRIPTS = Path(__file__).resolve().parents[1] / "src" / "atc_cli" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import verifier_run  # noqa: E402


CHILD_LIMIT = 10  # a stall limit that a child's first output must beat: its interpreter's start on a loaded host counts


def env_with(limit: str) -> dict[str, str]:
    return {**os.environ, stall.VARIABLE: limit}


def marked(marker: str) -> list[children.HostProcess]:
    """The live processes whose command line carries ``marker``."""
    return [process for process in children.list_processes() if marker in process.command]


def none_left(marker: str, seconds: float = 10.0) -> bool:
    deadline = time.monotonic() + seconds
    while marked(marker):
        if time.monotonic() > deadline:
            return False
        time.sleep(0.2)
    return True


# the setting

@pytest.mark.unit
def test_the_variable_wins_over_the_host_key_and_the_key_over_the_default(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text("test_stall_seconds = 120\n", encoding="utf-8")
    assert stages.resolve_stall({stall.VARIABLE: "900"}, config) == 900
    assert stages.resolve_stall({stall.VARIABLE: "0"}, config) == 0
    assert stages.resolve_stall({}, config) == 120
    assert stages.resolve_stall({"CI": "1"}, config) == stall.DEFAULT_SECONDS == 600
    assert stages.resolve_stall({}, tmp_path / "absent.toml") == 600


@pytest.mark.unit
@pytest.mark.parametrize("value", ["59", "86401", "-1", "1.5", "ten", "", "１２０"])
def test_a_bad_variable_is_refused_with_its_own_token(value: str, tmp_path: Path) -> None:
    with pytest.raises(Refusal) as refused:
        stages.resolve_stall({stall.VARIABLE: value}, tmp_path / "absent.toml")
    assert (refused.value.token, refused.value.code) == ("STALL_SECONDS_INVALID", 9)
    assert stall.VARIABLE in refused.value.detail


@pytest.mark.unit
@pytest.mark.parametrize("text", ["test_stall_seconds = 30", "test_stall_seconds = true", 'test_stall_seconds = "600"'])
def test_a_bad_host_key_is_refused_as_the_other_host_keys(text: str, tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text(text + "\n", encoding="utf-8")
    with pytest.raises(locations.Refusal) as refused:
        stages.resolve_stall({}, config)
    assert (refused.value.token, refused.value.code) == (stages.CONFIG_INVALID, 9)


@pytest.mark.unit
def test_the_entry_point_exports_what_it_resolved(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text("test_stall_seconds = 120\n", encoding="utf-8")
    environ: dict[str, str] = {}
    assert stages.export_stall(environ, config) == 120 and environ == {stall.VARIABLE: "120"}
    assert stages.resolve_stall(environ, tmp_path / "absent.toml") == 120  # a nested run reads the export


@pytest.mark.unit
def test_a_runner_reads_the_export_and_defaults_when_it_is_missing() -> None:
    assert stall.seconds({stall.VARIABLE: "2.5"}) == 2.5 and stall.seconds({stall.VARIABLE: "0"}) == 0
    assert stall.seconds({}) == stall.seconds({stall.VARIABLE: "x"}) == 600


@pytest.mark.unit
def test_pytest_dumps_a_stuck_test_at_half_the_limit() -> None:
    assert python_toolchain.stall_options(600) == ["-o", "faulthandler_timeout=300"]
    assert python_toolchain.stall_options(0) == []
    assert python_toolchain.TOOLCHAIN.stall_options(3) == ["-o", "faulthandler_timeout=1"]


# the watchdog

@pytest.mark.integration
def test_a_silent_stage_is_reported_from_a_line_start_and_ended(tmp_path: Path,
                                                                capfd: pytest.CaptureFixture[str]) -> None:
    marker = f"stall-{uuid.uuid4().hex}"
    log = tmp_path / "pytest-parallel.log"
    script = "import sys, time\nprint('first line', flush=True)\nsys.stdout.write('...'); sys.stdout.flush()\n" \
             f"time.sleep(120)  # {marker}\n"
    started = time.monotonic()
    with pytest.raises(stall.Stalled) as stalled:
        stages.run_logged([sys.executable, "-c", script, marker], cwd=tmp_path,
                          env={**env_with(str(CHILD_LIMIT)), stall.STAGE_NAME: "parallel"}, log=log)
    assert time.monotonic() - started < 30
    out = capfd.readouterr().out
    assert "...\nSTALL parallel: no output for " in out
    line = next(line for line in out.splitlines() if line.startswith("STALL "))
    assert f"; log {log}" in line and f"pids {stalled.value.pids[0]}" in line
    assert out.rstrip().endswith("...")  # the log's last lines follow the STALL line
    assert stalled.value.name == "parallel" and stalled.value.log == log
    assert stalled.value.detail().startswith("parallel stage stalled: no output for ")
    assert none_left(marker)
    assert stall.STAGE_NAME not in log.read_text(encoding="utf-8")


@pytest.mark.integration
def test_progress_without_a_newline_keeps_a_stage_alive(tmp_path: Path, capfd: pytest.CaptureFixture[str]) -> None:
    count, pause = 30, 0.5
    assert count * pause == 1.5 * CHILD_LIMIT  # the run outlasts the limit, so only its output keeps it alive
    script = f"import sys, time\nfor _ in range({count}):\n    sys.stdout.write('.'); sys.stdout.flush(); time.sleep({pause})\n"
    assert stages.run_logged([sys.executable, "-c", script], cwd=tmp_path, env=env_with(str(CHILD_LIMIT)),
                             log=tmp_path / "x.log") == 0
    assert "STALL" not in capfd.readouterr().out
    assert (tmp_path / "x.log").read_text(encoding="utf-8").endswith("." * count)


@pytest.mark.integration
def test_a_limit_of_zero_never_stalls(tmp_path: Path) -> None:
    assert stages.run_logged([sys.executable, "-c", "import time; time.sleep(3)"], cwd=tmp_path, env=env_with("0"),
                             log=tmp_path / "x.log") == 0


RESPAWNING = textwrap.dedent("""\
    import subprocess, sys, time
    marker = sys.argv[1]
    sleeper = [sys.executable, '-c', 'import subprocess, sys, time; '
               'subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)", sys.argv[1]]); time.sleep(120)',
               marker]
    child = subprocess.Popen(sleeper)
    print('started', flush=True)
    while True:
        if child.poll() is not None:
            child = subprocess.Popen(sleeper)
        time.sleep(0.05)
    """)


@pytest.mark.integration
def test_a_tree_whose_parent_respawns_its_child_ends_whole(tmp_path: Path) -> None:
    marker = f"stall-{uuid.uuid4().hex}"
    with pytest.raises(stall.Stalled) as stalled:
        stages.run_logged([sys.executable, "-c", RESPAWNING, marker], cwd=tmp_path, env=env_with(str(CHILD_LIMIT)),
                          log=tmp_path / "x.log")
    assert len(stalled.value.pids) >= 3  # the parent, its child and its grandchild
    assert none_left(marker)


@pytest.mark.integration
@pytest.mark.skipif(os.name == "nt", reason="a process group signal is POSIX only")
def test_a_verifier_killed_through_its_group_leaves_no_stage(tmp_path: Path) -> None:
    marker = f"stall-{uuid.uuid4().hex}"
    outer = ("import os, sys\nfrom pathlib import Path\nfrom atc_testkit import stages\n"
             "stages.run_logged([sys.executable, '-c', 'import time; time.sleep(120)', sys.argv[1]], cwd='.', "
             "env=dict(os.environ), log=Path(sys.argv[2]))\n")
    verifier_process = subprocess.Popen([sys.executable, "-c", outer, marker, str(tmp_path / "x.log")],
                                        cwd=tmp_path, start_new_session=True, stdout=subprocess.DEVNULL)
    deadline = time.monotonic() + 30
    while not marked(marker) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert marked(marker)
    os.killpg(verifier_process.pid, signal.SIGKILL)
    verifier_process.wait()
    assert none_left(marker)


@pytest.mark.integration
def test_lines_are_decoded_across_chunks(tmp_path: Path) -> None:
    script = ("import sys, time\nout = sys.stdout.buffer\nout.write(b'\\xc3'); out.flush(); time.sleep(0.5)\n"
              "out.write(b'\\xa9\\r\\nnext\\nlast'); out.flush()\n")
    process = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               stdin=subprocess.DEVNULL)
    watch = stall.Watch(process, log=tmp_path / "x.log", name="tests", limit=0, echo=False, own_session=False,
                        keep_lines=True)
    assert watch.run() == 0
    assert watch.lines == ["é", "next", "last"]


@pytest.mark.integration
def test_atc_test_run_stalls_in_its_own_session(tmp_path: Path) -> None:
    marker = f"stall-{uuid.uuid4().hex}"
    with pytest.raises(stall.Stalled) as stalled:
        testrun._logged([sys.executable, "-c", "import time; time.sleep(120)", marker], tmp_path, env_with("1"),
                        False, None, tmp_path / "run.log", False, "related")
    assert stalled.value.name == "related"
    assert none_left(marker)


@pytest.mark.integration
def test_a_stuck_test_dumps_its_stacks_into_the_stage_log(tmp_path: Path) -> None:
    (tmp_path / "test_stuck.py").write_text("import time\n\ndef test_stuck():\n    time.sleep(4)\n", encoding="utf-8")
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-n", "2",
               *python_toolchain.stall_options(4), "test_stuck.py"]
    log = tmp_path / "pytest-parallel.log"
    assert stages.run_logged(command, cwd=tmp_path, env=env_with("0"), log=log) == 0
    text = log.read_text(encoding="utf-8", errors="replace")
    assert "Timeout (0:00:02)!" in text and "test_stuck" in text


# a parent ID that outlived its process (Windows)

def process(pid: int, parent: int) -> children.HostProcess:
    return children.HostProcess(pid, parent, f"p{pid}")


ROOT, WORKER, STALE_CHILD, OWN = 100, 200, 300, 400
CREATED = {ROOT: 10, WORKER: 20, STALE_CHILD: 5, OWN: 30, 500: 25}
LISTING = [process(ROOT, OWN), process(WORKER, ROOT), process(STALE_CHILD, WORKER), process(OWN, WORKER)]


@pytest.mark.unit
def test_a_process_whose_parent_id_names_a_later_member_is_not_taken_in() -> None:
    members = stall.snapshot(ROOT, LISTING, CREATED.get, {OWN})
    assert members == {ROOT: (OWN, 10), WORKER: (ROOT, 20)}
    same_time = stall.snapshot(ROOT, LISTING, lambda _pid: 0, set())  # without the creation rule all four join
    assert same_time == {ROOT: (OWN, 0), WORKER: (ROOT, 0), STALE_CHILD: (WORKER, 0), OWN: (WORKER, 0)}


@pytest.mark.unit
def test_ending_a_tree_signals_no_process_outside_it(monkeypatch: pytest.MonkeyPatch) -> None:
    signalled: list[int] = []
    monkeypatch.setattr(stall, "_signal", lambda pid, _number: signalled.append(pid))
    monkeypatch.setattr(stall.desktop, "kill_tree", lambda _pid: None)
    members = stall.snapshot(ROOT, LISTING, CREATED.get, {OWN})
    later = 600  # a process the member WORKER started after the snapshot, and one whose parent ID was reused
    after = [*LISTING, process(later, WORKER), process(500, ROOT)]
    times = {**CREATED, later: 40, ROOT: 99}  # ROOT's pid now names a later process
    stall.end_tree(ROOT, members, own_session=False, listed=lambda: after, created=times.get, own={OWN})
    left = signalled[2 * len(members):] if os.name != "nt" else signalled
    assert STALE_CHILD not in signalled and OWN not in signalled and 500 not in signalled
    assert left == [WORKER, later]


# what each entry point reports

@pytest.mark.unit
def test_a_stalled_stage_ends_the_run_with_its_outcome(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    calls = []

    def fake(command, *, cwd, env, log, private=False):
        calls.append((command, env))
        raise stall.Stalled(env[stall.STAGE_NAME], 601.0, (11, 12), log)

    outcome = stages.run_stages(["runner"], ["tests"], cwd=tmp_path, stage_list=stages.stages(),
                                env_for=lambda stage: {stall.VARIABLE: "600"}, options_for=lambda stage: [],
                                log_for=lambda stage: tmp_path / f"{stage.name}.log",
                                workers=stages.Workers(2, "flag"), run=fake)
    assert (outcome.token, outcome.stage.name, outcome.code) == ("STALL", "parallel", 124)
    assert outcome.stalled.silent == 601.0 and outcome.log == tmp_path / "parallel.log" and len(calls) == 1
    assert calls[0][0][-3:] == ["-o", "faulthandler_timeout=300", "tests"]
    assert capsys.readouterr().out.startswith(f"parallel: log {tmp_path / 'parallel.log'}\n")


@pytest.mark.unit
def test_the_verifier_refuses_a_stall_naming_the_stage_and_log(tmp_path: Path) -> None:
    log = tmp_path / "pytest-serial.log"
    log.write_text("\n".join(f"line {i}" for i in range(30)), encoding="utf-8")
    refusal = verifier._stall_refusal(stall.Stalled("serial", 612.4, (5,), log))
    assert refusal.token == "STALL"
    assert refusal.lines[0] == f"serial stage stalled: no output for 612s; log {log}"
    assert refusal.lines[1] == "line 10" and refusal.lines[-2] == "line 29"
    assert refusal.lines[-1] == f"hint: read the end of {log}; a test that hangs is a test failure"


@pytest.mark.unit
def test_a_static_check_that_stalls_refuses_the_same_way(tmp_path: Path) -> None:
    def fake(command, *, cwd, env, log, private=False):
        raise stall.Stalled(env[stall.STAGE_NAME], 600.0, (5,), log)

    checks = verifier._Checks(SimpleNamespace(root=tmp_path), tmp_path,
                              SimpleNamespace(environment=lambda stage: {}), fake)
    with pytest.raises(verifier.VerifyError) as refused:
        checks.row(verifier._Row("LINT_FAILED", ("lint",)), "lint")
    assert refused.value.token == "STALL"
    assert refused.value.lines[0] == f"lint stage stalled: no output for 600s; log {tmp_path / 'lint.log'}"


@pytest.mark.unit
def test_integrate_quotes_the_stall_and_its_log() -> None:
    stderr = "STALL\nparallel stage stalled: no output for 600s; log /w/pytest-parallel.log\nx\nhint: read it\n"
    assert verifier_run.failure_reason("", stderr) == \
        "STALL parallel stage stalled: no output for 600s; log /w/pytest-parallel.log"
    assert verifier_run.failure_reason("", "TESTS_FAILED\nlast line\n") == "TESTS_FAILED: last line"
    assert verifier_run.failure_reason("out\n", "") == "out" and verifier_run.failure_reason("", "") == "no output"


KEPT = "working directory kept: /w/verify-1"


@pytest.mark.unit
@pytest.mark.parametrize(("stderr", "reason"), [
    (f"TESTS_FAILED\nERROR tests/test_a.py - boom\n{KEPT}\n", "TESTS_FAILED: ERROR tests/test_a.py - boom"),
    (f"LINT_FAILED\n{KEPT}\n", "LINT_FAILED"), (f"Traceback\nValueError: x\n{KEPT}\n", "ValueError: x"),
    (f"{KEPT}\n", "out")])
def test_integrate_quotes_the_failed_check_and_never_the_kept_folder(stderr: str, reason: str) -> None:
    assert verifier_run.failure_reason("out\n", stderr) == reason


@pytest.mark.unit
def test_the_lines_after_a_failed_verification_say_each_thing_once(tmp_path: Path) -> None:
    log = tmp_path / "verify.log"
    log.write_text("FAILED tests/test_a.py::x\nERROR tests/test_b.py\nFAILED tests/test_a.py::x\n", encoding="utf-8")
    after = f"{KEPT}; a later test run removes it after seven days"
    assert verifier_run.failure_extra(log, "", f"TESTS_FAILED\nx\n{KEPT}\n") == [
        f"log {log}", "verifier: TESTS_FAILED", "  FAILED tests/test_a.py::x", "  ERROR tests/test_b.py", after]
    log.write_text(f"one\n{KEPT}\n", encoding="utf-8")  # no failure line: the log's last lines
    assert verifier_run.failure_extra(log, "", f"TESTS_FAILED\n{KEPT}\n") == [
        f"log {log}", "verifier: TESTS_FAILED", "  one", after]


@pytest.mark.unit
def test_atc_test_summarises_a_stall_as_exit_124(tmp_path: Path) -> None:
    log = tmp_path / "run.log"
    result = testrun.Result(None, [], stall.Stalled("related", 605.9, (1,), log))
    assert testrun.summary(result, log) == (f"STALL related: no output for 605s; log: {log}", 124)


@pytest.mark.unit
def test_a_grant_below_its_request_names_the_runs_holding_the_rest() -> None:
    holders = ("verifier shop pid 41 16 tokens for 12m",)
    cut = workers.Grant(2, (1, 2), 0, 2, 18, 1, True, "", holders)
    assert cut.shared_line("parallel", 18) == ("SHARED host workers: parallel got 2 of 18 (host budget: 2 of 18 free, "
                                               "1 run active); held by verifier shop pid 41 16 tokens for 12m")
    assert workers.Grant(18, tuple(range(18)), 0, 18, 18, 1, True, "", holders).shared_line("parallel", 18) == ""
    assert workers.Grant(2, (1, 2), 0, 2, 18, 0, True).shared_line("parallel", 18) == ""
    assert workers.Grant(2).shared_line("parallel", 18) == ""


@pytest.mark.integration
def test_acquire_records_who_holds_the_other_tokens(tmp_path: Path) -> None:
    pool = workers.Pool(tmp_path, 4)
    holder = subprocess.Popen(
        [sys.executable, "-c", "import sys, time\nfrom pathlib import Path\nfrom atc_testkit import workers\n"
         "grant = workers.Budget(workers.Pool(Path(sys.argv[1]), 4), label='holder').acquire('parallel', 3, 3)\n"
         "print('HELD', flush=True)\ntime.sleep(60)\n", str(tmp_path)], stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "HELD"
        budget = workers.Budget(pool, label="own")
        grant = budget.acquire("parallel", 4, 1)
        try:
            assert grant.count == 1 and len(grant.holders) == 1
            assert grant.holders[0].startswith("holder pid ") and " 3 tokens for " in grant.holders[0]
            assert grant.shared_line("parallel", 4).startswith("SHARED host workers: parallel got 1 of 4 (")
        finally:
            budget.release(grant)
    finally:
        holder.kill()
        holder.wait()


# at a low pace

@pytest.mark.integration
def test_a_slowed_stage_stalls_later(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                     capfd: pytest.CaptureFixture[str]) -> None:
    pace_setup.following(monkeypatch, tmp_path)
    started = time.monotonic()
    with pytest.raises(stall.Stalled) as stalled:
        stages.run_logged([sys.executable, "-c", "import time; time.sleep(120)"], cwd=tmp_path, env=env_with("1"),
                          log=tmp_path / "x.log")
    assert time.monotonic() - started >= 4 and stalled.value.silent >= 3.9  # wall seconds
    assert f"no output for {int(stalled.value.silent)}s" in capfd.readouterr().out


HALF = """
import sys, time
from pathlib import Path
sys.stdout.write("FAILED a.py::test_x"); sys.stdout.flush()
while not Path(sys.argv[1]).exists():
    time.sleep(0.02)
sys.stdout.write(sys.argv[2]); sys.stdout.flush()
"""


@pytest.mark.integration
@pytest.mark.parametrize(("rest", "shown"), [
    (" - boom\nnext\n", "FAILED a.py::test_x - boom\nPACE low\nnext\n"),
    (" - boom", "FAILED a.py::test_x - boom\nPACE low\n")], ids=["the line ends", "the output ends"])
def test_a_pace_line_never_splits_an_echoed_line(tmp_path: Path, capfd: pytest.CaptureFixture[str], rest: str,
                                                 shown: str) -> None:
    go, log = tmp_path / "go", tmp_path / "x.log"
    log.write_text("", encoding="utf-8")
    process = children.start([sys.executable, "-c", HALF, str(go), rest], stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    watch = stall.Watch(process, log=log, name="tests", limit=0, echo=True, own_session=False)

    def between() -> None:
        deadline = time.monotonic() + 60
        while watch.tail == b"\n" and time.monotonic() < deadline:
            time.sleep(0.02)
        stall.say("PACE low", sys.stdout)
        go.write_text("x", encoding="utf-8")
    speaker = threading.Thread(target=between)
    speaker.start()
    assert watch.run() == 0
    speaker.join()
    stall.say("PACE full", sys.stdout)  # with no echo under way it is said at once
    assert capfd.readouterr().out.replace("\r\n", "\n") == shown + "PACE full\n"
    assert stages.failure_lines(log) == ["FAILED a.py::test_x - boom"]
