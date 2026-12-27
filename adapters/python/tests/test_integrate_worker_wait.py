"""`atc integrate` leaves a verifier's queue for host test workers out of its budget, and `atc doctor` shows the pool
(docs/TESTKIT.md § Host worker budget)."""
from __future__ import annotations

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
import verifier_run

pytestmark = pytest.mark.integration


def verifier(tmp_path: Path, body: str) -> list[str]:
    script = tmp_path / "verifier.py"
    script.write_text("import os, sys, time\nfrom pathlib import Path\n" + body, encoding="utf-8")
    return [sys.executable, str(script)]


def test_the_queue_a_verifier_reports_extends_its_clock(tmp_path: Path) -> None:
    """The queue is reported and the verifier released from this process, so how long the child takes to start under
    load decides nothing: it exits once released, well inside the extended clock."""
    argv = verifier(tmp_path, "while not Path(os.environ['GO']).exists():\n    time.sleep(0.05)\n")
    environ = dict(__import__("os").environ)
    clock = 3.0
    wait_file, go = tmp_path / "wait.txt", tmp_path / "go"
    begun = time.monotonic()

    def report_then_release() -> None:
        time.sleep(0.5)
        wait_file.write_text(str(clock))
        time.sleep(max(0.0, begun + clock + 0.5 - time.monotonic()))
        go.write_text("x")

    reporter = threading.Thread(target=report_then_release)
    reporter.start()
    try:
        code, *_ = verifier_run.run_verifier(argv, tmp_path, {**environ, "GO": str(go)}, clock, tmp_path, wait_file)
    finally:
        reporter.join()
    assert code == 0
    assert time.monotonic() - begun > clock
    code, *_ = verifier_run.run_verifier(argv, tmp_path, {**environ, "GO": str(tmp_path / "never")}, 1.0, tmp_path,
                                         None)
    assert code is None


def test_a_verifier_that_waited_past_its_limit_is_not_a_failed_candidate(tmp_path: Path) -> None:
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    argv = verifier(tmp_path, "assert os.environ['ATC_WORKER_MAX_WAIT'] == '60'\n"
                              "assert os.environ['ATC_WORKER_WAIT_FILE']\n"
                              "sys.stderr.write('WORKER_WAIT_TIMEOUT\\nwaited 61s for 2 host workers (parallel)\\n"
                              "behind: atc test run x pid 1 4 tokens for 3m\\nhint: atc doctor\\n')\nsys.exit(1)\n")
    built = integration_candidate.Built()
    with pytest.raises(gi.Refused) as refused, integration_candidate._verdict_of(built):
        integration_candidate._verify_candidate(argv, candidate, "a" * 40, "b" * 40, "c" * 40, 60, tmp_path,
                                                tmp_path / "report.json", built)
    assert built.verification == "NOT_RUN" and Path(built.log).is_file()
    assert refused.value.token == workers.WAIT_TIMEOUT
    assert refused.value.token not in gi.VERIFIER_FAILURES
    assert "behind: atc test run x pid 1" in refused.value.detail
    assert not list(tmp_path.glob("verify-wait-*"))


@pytest.mark.parametrize(("tasks", "seen"), [(["ATC-0007"], "ATC-0007"), (["ATC-0007", "ATC-0008"], "ATC-0007,ATC-0008"),
                                            ([], "<none>")])
def test_the_verifier_learns_its_inputs_only_from_its_caller(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                             tasks: list[str], seen: str) -> None:
    """docs/TESTKIT.md § Stage times: ``ATC_TASK`` names the candidate's tasks, ``ATC_PROJECT`` and ``ATC_VERSION``
    its project and this atc, never values the caller inherited."""
    for name in ("ATC_TASK", "ATC_PROJECT", "ATC_VERSION"):
        monkeypatch.setenv(name, "inherited")
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    argv = verifier(tmp_path, "print('INPUTS', *(os.environ.get(n, '<none>') for n in "
                              "('ATC_PROJECT', 'ATC_VERSION', 'ATC_TASK')))\nsys.exit(1)\n")
    inputs = gi.cli_conventions.testkit_inputs("demo" if tasks else "", tasks)
    with pytest.raises(gi.Refused) as refused:
        integration_candidate._verify_candidate(argv, candidate, "a" * 40, "b" * 40, "c" * 40, 60, tmp_path,
                                                tmp_path / "report.json", integration_candidate.Built(), inputs)
    project = "demo" if tasks else "<none>"
    assert refused.value.token == "VERIFICATION_FAILED"
    assert refused.value.detail.endswith(f"INPUTS {project} {inputs['ATC_VERSION']} {seen}")


def test_the_verifiers_lines_reach_the_echo_as_they_land_and_its_log_ends_with_its_exit(tmp_path: Path) -> None:
    """docs/WORKFLOW.md § 5. The Owner integrates: the log exists from the start and each stdout line is echoed
    while the verifier still runs."""
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    environ = {key: value for key, value in __import__("os").environ.items() if not key.startswith("GIT_")}
    for args in (["init", "-q"], ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q",
                                  "--allow-empty", "-m", "candidate"]):
        subprocess.run(["git", *args], cwd=candidate, env=environ, check=True, capture_output=True)
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=candidate, env=environ, check=True, capture_output=True,
                         text=True).stdout.strip()
    flag = tmp_path / "go"
    argv = verifier(tmp_path, f"print('ELAPSED checks 1.0s workers 1 PASS', flush=True)\n"
                              f"while not Path({str(flag)!r}).exists():\n    time.sleep(0.1)\n"
                              "sys.stdout.write('partial')\n")
    log = verifier_run.verifier_log(candidate)
    seen: list[tuple[str, bool]] = []

    def echo(line: str) -> None:
        seen.append((line, log.read_text(encoding="utf-8").startswith("time: ")))
        flag.write_text("x")

    built = integration_candidate.Built()
    integration_candidate._verify_candidate(argv, candidate, sha, "b" * 40, "c" * 40, 60, tmp_path,
                                            tmp_path / "report.json", built, None, echo)
    assert seen == [("ELAPSED checks 1.0s workers 1 PASS", True), ("partial", True)]
    text = Path(built.log).read_text(encoding="utf-8")
    assert "--- stdout ---\nELAPSED checks 1.0s workers 1 PASS\npartial\n--- stderr ---\n" in text
    assert text.endswith("\nexit: 0\n") and text.count("exit: ") == 1


def test_doctor_lists_the_runs_holding_and_leaves_no_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pool = tmp_path / "run"
    environ = {workers.POOL_DIRECTORY: str(pool)}
    monkeypatch.setattr(doctor.stages, "host_config", lambda: tmp_path / "absent.toml")
    assert "no run has used it yet" in doctor.worker_pool_checks(environ)[0].detail
    script = tmp_path / "holder.py"
    script.write_text("import sys, time\nfrom pathlib import Path\nfrom atc_testkit import workers\n"
                      f"budget = workers.Budget(workers.Pool(Path(sys.argv[1]), {workers.default_pool_size(__import__('os').cpu_count() or 1)}), label='atc verify demo')\n"
                      "grant = budget.acquire('parallel', 1, 1)\nprint('HELD', flush=True)\ntime.sleep(60)\n",
                      encoding="utf-8")
    holder = subprocess.Popen([sys.executable, str(script), str(pool)], stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().startswith("HELD")
        checks = doctor.worker_pool_checks(environ)
        assert checks[0].name == "worker pool" and "1 run active, 0 waiting" in checks[0].detail
        assert checks[1].name == "worker pool run" and checks[1].detail.startswith("atc verify demo pid")
        field = doctor.worker_pool(environ)
        assert field["state"] == "on" and field["waiters"] == []
        assert [(run["label"], run["stage"], run["tokens"]) for run in field["runs"]] == [("atc verify demo", "parallel", 1)]
        size = workers.default_pool_size(__import__("os").cpu_count() or 1)
        assert workers.Pool(pool, size).free() == size - 1
    finally:
        holder.kill()
        holder.wait()
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline and "0 runs active" not in doctor.worker_pool_checks(environ)[0].detail:
        time.sleep(0.2)
    assert "0 runs active" in doctor.worker_pool_checks(environ)[0].detail


windows = pytest.mark.skipif(sys.platform != "win32", reason="only Windows holds a process to the efficiency cores")
GRANDCHILD_STATE = """
import ctypes, json, subprocess
from ctypes import wintypes
if len(sys.argv) == 1:
    sys.exit(subprocess.call([sys.executable, __file__, "grandchild"], creationflags=0x08000000))
kernel = ctypes.WinDLL("kernel32")
kernel.GetCurrentProcess.restype = wintypes.HANDLE
kernel.GetProcessInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
throttling = (wintypes.ULONG * 3)(1, 0, 0)
deadline = time.monotonic() + 20
while time.monotonic() < deadline:
    assert kernel.GetProcessInformation(kernel.GetCurrentProcess(), 4, throttling, ctypes.sizeof(throttling))
    if [throttling[1], throttling[2]] == [1, 0]:
        break
    time.sleep(0.05)
Path(os.environ["REPORT"]).write_text(json.dumps([throttling[1], throttling[2]]))
"""


@windows
def test_a_verifiers_grandchild_runs_opted_out(tmp_path: Path) -> None:
    """docs/TESTKIT.md § Processor use: the verifier's Job is swept, so a process it starts runs opted out."""
    import json
    report = tmp_path / "state.json"
    environ = {**__import__("os").environ, "REPORT": str(report)}
    code, *_ = verifier_run.run_verifier(verifier(tmp_path, GRANDCHILD_STATE), tmp_path, environ, 120.0, tmp_path,
                                         None)
    assert code == 0
    assert json.loads(report.read_text()) == [1, 0]


class _Recorder:
    def __init__(self, calls: list, handle) -> None:
        calls.append(("sweeper", handle))
        self.calls = calls

    def start(self) -> None:
        self.calls.append("start")

    def stop(self) -> None:
        self.calls.append("stop")


class _Kernel:
    def __init__(self, calls: list, assigned: bool) -> None:
        self.calls, self.assigned = calls, assigned

    def AssignProcessToJobObject(self, job, _handle):
        return self.assigned

    def CloseHandle(self, job):
        self.calls.append(("close", job))


@pytest.mark.parametrize("assigned", [True, False])
def test_the_verifiers_job_is_swept_once_adopted_and_closed_after_the_sweep_stops(
        monkeypatch: pytest.MonkeyPatch, assigned: bool) -> None:
    calls: list = []
    monkeypatch.setattr(verifier_run, "_kernel32", lambda: _Kernel(calls, assigned))
    monkeypatch.setattr(verifier_run.cores, "Sweeper", lambda handle: _Recorder(calls, handle))
    tree = verifier_run._ProcessTree.__new__(verifier_run._ProcessTree)
    tree.job, tree.sweeper, tree.warning = 77, None, None
    tree.adopt(type("Process", (), {"_handle": 5})())
    tree.close()
    if assigned:
        assert calls == [("sweeper", 77), "start", "stop", ("close", 77)] and tree.warning is None
    else:
        assert calls == [("close", 77)] and tree.sweeper is None and "job assignment" in tree.warning
