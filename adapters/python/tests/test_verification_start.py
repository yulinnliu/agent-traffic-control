"""A verification waits for the host before it takes its repository's slot, and claims what its project's last runs used
(docs/WORKFLOW.md § Sharing the host, § 5. The Owner integrates)."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from functools import partial
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import threading
import time

import pytest

from atc_testkit import host, pace, stages, workers
import doctor
import git_integrate as gi
import integration_evidence
import integration_stop
import sync_project
import verification_start
import verifier_run
from host_setup import GIB, WAITS, Claimant, clock_the_waits_move, inside, need, pooled, registered
from integration_slot import IntegrationSlot
from test_git_integrate import (  # noqa: F401  (repo and unreviewed are fixtures)
    commit, declare_verifier, integrate_task, main_tip, publish, refusal, repo, run_git, task_id, topic, unreviewed,
)
from test_integrate_reuse import counting_verifier, run_count
from test_integrate_task import on_branch, record as task_record, tasks_repo  # noqa: F401  (tasks_repo is a fixture)
from test_sync_commit import committed_workspace

pytestmark = pytest.mark.integration
MEASURED = sys.platform in ("win32", "linux")
SCRIPTS = str(Path(gi.__file__).parent)


@pytest.fixture
def pool(tmp_path: Path, atc_tmp: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "run"
    monkeypatch.setenv(workers.POOL_DIRECTORY, str(directory))
    monkeypatch.setattr(stages, "most_host_workers", lambda: 4)
    monkeypatch.setattr(workers, "POLL_SECONDS", 0.05)
    return directory


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "waits.toml"
    path.write_text(f"test_worker_pool = 4\n{WAITS}", encoding="utf-8")
    monkeypatch.setattr(stages, "host_config", lambda: path)
    return path


@pytest.fixture
def ran(repo: Path, tmp_path: Path) -> Path:  # noqa: F811
    """The file the declared verifier writes, with the time it ran at."""
    path = tmp_path / "ran"
    declare(repo, f"import pathlib, time; pathlib.Path({str(path)!r}).write_text(str(time.time()))")
    return path


def declare(repo: Path, script: str, timeout: str | None = None) -> None:  # noqa: F811
    declare_verifier(repo, json.dumps([sys.executable, "-c", script]), timeout)


def at_line(monkeypatch: pytest.MonkeyPatch, word: str, action: Callable[[], object]) -> None:
    """Do ``action`` once, as soon as the run has printed its first line that starts with ``word``."""
    printed, left = verification_start.say, [action]

    def say(line: str) -> None:
        printed(line)
        if line.startswith(word) and left:
            left.pop()()
    monkeypatch.setattr(verification_start, "say", say)


def integrate(repo: Path, tip: str, *extra: str, branch: str = "topic") -> int:  # noqa: F811
    return gi.main([task_id(branch), "--sha", tip, *extra], root=repo.parent)


def candidate(repo: Path, tip: str, *extra: str, branch: str = "topic") -> int:  # noqa: F811
    return gi.run_candidate(task_id(branch), tip, root=repo.parent, as_json="--json" in extra)


COMMANDS = pytest.mark.parametrize("command", [integrate, candidate])


def records(pool: Path) -> list[dict]:
    path = pool / host.RECORD_FILE
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def own(pool: Path) -> list[dict]:
    """The lines of the verifications of the test's own repository."""
    return [line for line in records(pool) if line["project"] == "repo"]


def figures_file(pool: Path) -> Path:
    return pool / verification_start.FIGURES / "repo.json"


def kept(pool: Path) -> list[dict]:
    return json.loads(figures_file(pool).read_text(encoding="utf-8"))["runs"] if figures_file(pool).exists() else []


def holder(pool: Path, config: Path) -> Claimant:
    """Another project's verification, running."""
    first = Claimant(pool, config, pooled())
    first.until("HELD")
    return first


# The wait

@COMMANDS
def test_the_wait_comes_before_the_candidate_the_slot_and_the_verifiers_clock(
        repo: Path, ran: Path, pool: Path, config: Path, atc_tmp: Path, command, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
        capsys: pytest.CaptureFixture[str]) -> None:
    tip = topic(repo, {"a.txt": "a2\n"})
    first, seen = holder(pool, config), {}

    def look() -> None:
        slot = IntegrationSlot(repo)
        seen["free"] = slot.acquire(blocking=False)
        slot.release()
        seen["candidates"] = [path for path in (atc_tmp / "candidates").glob("*") if path.is_dir()]
        seen["ended"] = first.end()
    at_line(monkeypatch, "WAIT", look)
    assert command(repo, tip) == 0
    assert seen["free"] and seen["candidates"] == [] and float(ran.read_text()) >= seen["ended"]
    lines = capsys.readouterr().err.splitlines()
    order = [next(index for index, line in enumerate(lines) if line.startswith(word)) for word in (
        "WAIT host: processors, another verification runs; running: beta BETA-0040 verification, about ",
        "START host: waited ", "STEP candidate ", f"STEP verify repo 0.0s START {tip[:12]}", "END host: exit 0 after ")]
    assert order == sorted(order)
    [line] = own(pool)
    assert (line["task"], line["kind"], line["exit"], line["stopped"]) == (task_id("topic"), "verification", 0, None)
    assert line["behind"] == ["beta BETA-0040 verification"] and set(line["waited_for"]) == {"processors"}


@COMMANDS
def test_past_its_limit_the_wait_stops_with_exit_3_and_judges_nothing(
        repo: Path, ran: Path, pool: Path, config: Path, atc_tmp: Path, command, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
        capsys: pytest.CaptureFixture[str]) -> None:
    tip, before = topic(repo, {"a.txt": "a2\n"}), main_tip(repo)
    settings = host.settings
    monkeypatch.setattr(host, "settings", lambda *given: replace(settings(*given), verification_wait=0.2))
    first = holder(pool, config)
    monkeypatch.setattr(host, "claim", partial(host.claim, **clock_the_waits_move()))
    assert command(repo, tip, "--json") == 3
    first.end()
    captured = capsys.readouterr()
    found = json.loads(captured.out)
    line, hint = refusal(captured.err)
    assert line.startswith(f"STOP VERIFIER_TURN_TIMEOUT: the verification of {tip} waited 0s for its start: processors, "
                           "another verification runs; running: beta BETA-0040 verification, about ")
    assert line.endswith("; nothing was judged")
    assert hint == "hint: run it again later; what runs and waits: atc host"
    assert (found["verification"], found["reviewed_sha"], found["project"]) == ("NOT_RUN", tip, "repo")
    assert found["refusal"]["verdict"] == "PARTIAL" and "candidate_record" not in found
    assert found["command"] == ("integrate" if command is integrate else "test")
    assert not ran.exists() and main_tip(repo) == before
    assert not integration_evidence.candidate_record_path(repo, "FF", before, tip).exists()
    assert [line["stopped"] for line in own(pool)] == ["VERIFIER_TURN_TIMEOUT"] and kept(pool) == []


def test_a_wait_past_its_limit_is_no_verdict_on_the_candidate() -> None:
    assert host.TURN_TIMEOUT not in gi.VERIFIER_FAILURES
    assert integration_stop.STOP_AFTER_CANDIDATE == 3


def test_a_killed_holder_lets_the_waiting_verification_start(
        repo: Path, ran: Path, pool: Path, config: Path, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
        capsys: pytest.CaptureFixture[str]) -> None:
    tip = topic(repo, {"a.txt": "a2\n"})
    first = Claimant(pool, config, pooled())
    pid = int(first.until("HELD").split()[2])
    at_line(monkeypatch, "WAIT", lambda: os.kill(pid, signal.SIGTERM))
    assert integrate(repo, tip) == 0
    assert ran.exists() and list((pool / workers.ROWS).glob("*.json")) == []


def test_sync_works_while_an_integration_waits(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, pool: Path,
                                               config: Path, monkeypatch: pytest.MonkeyPatch,
                                               capsys: pytest.CaptureFixture[str]) -> None:
    root, project = committed_workspace(tmp_path, tmp_path_factory)
    with (project / "AGENTS.md").open("a", encoding="utf-8") as handle:
        handle.write("\n## Task records\n\n- Task prefix: DEMO\n")
    run_git(project, "commit", "-q", "-am", "declare the prefix")
    tip = on_branch(project, "work", {".atc/tasks/DEMO-0001.yaml": task_record("DEMO-0001", "work"), "a.txt": "a\n"})
    first, synced = holder(pool, config), []

    def sync() -> None:  # in a thread, so that it shares no Git answer with the run that waits
        other = threading.Thread(target=lambda: synced.append(sync_project.main(["demo"], root=root)))
        other.start()
        other.join()
        first.end()
    at_line(monkeypatch, "WAIT", sync)
    assert gi.main(["DEMO-0001", "--sha", tip], root=root) == 1
    assert synced == [0] and (project / ".atc" / "atc.lock").exists()
    assert refusal(capsys.readouterr().err)[0].startswith("STOP REBASE_REQUIRED: ")


# What the run reads after the wait

@COMMANDS
def test_main_that_moved_during_the_wait_gets_the_preflights_answer(
        repo: Path, ran: Path, pool: Path, config: Path, command, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
        capsys: pytest.CaptureFixture[str]) -> None:
    tip = topic(repo, {"a.txt": "a2\n"})
    first = holder(pool, config)
    at_line(monkeypatch, "WAIT", lambda: (commit(repo, "c.txt", "c\n"), first.end()))
    assert command(repo, tip) == 1
    assert refusal(capsys.readouterr().err)[0].startswith("STOP REBASE_REQUIRED: ")
    assert not ran.exists()


def into_the_topic(repo: Path, tip: str) -> None:  # noqa: F811
    """Fast-forward main to the commit before ``tip``: the topic can still be integrated, on that main alone."""
    run_git(repo, "merge", "-q", "--ff-only", f"{tip}^")


@COMMANDS
def test_main_that_moved_into_the_topic_during_the_wait_is_the_main_of_the_run(
        repo: Path, ran: Path, pool: Path, config: Path, command, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
        capsys: pytest.CaptureFixture[str]) -> None:
    tip = topic(repo, {"a.txt": "a2\n", "b.txt": "b2\n"})
    first = holder(pool, config)
    at_line(monkeypatch, "WAIT", lambda: (into_the_topic(repo, tip), first.end()))
    assert command(repo, tip) == 0, capsys.readouterr().err
    assert ran.exists() and main_tip(repo) == (tip if command is integrate else run_git(repo, "rev-parse", f"{tip}^"))


def test_a_published_topic_is_verified_on_the_main_of_its_start(
        repo: Path, ran: Path, pool: Path, config: Path, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
        capsys: pytest.CaptureFixture[str]) -> None:
    tip = topic(repo, {"a.txt": "a2\n"})
    publish(repo, "topic")
    first, moved = holder(pool, config), []
    at_line(monkeypatch, "WAIT", lambda: (moved.append(commit(repo, "c.txt", "c\n")), first.end()))
    assert integrate(repo, tip) == 0
    assert run_git(repo, "rev-parse", "main^1", "main^2").split() == [moved[0], tip]


def test_a_newer_pass_report_does_not_change_the_reviewed_sha(
        repo: Path, unreviewed: Path, ran: Path, pool: Path, config: Path, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
        capsys: pytest.CaptureFixture[str]) -> None:
    tip = topic(repo, {"a.txt": "a2\n", "b.txt": "b2\n"})
    earlier = run_git(repo, "rev-parse", f"{tip}^")

    def passed(sha: str, at: float) -> None:
        report = unreviewed / f"{task_id('topic')}-{sha}-review.md"
        report.write_text(f"PASS {task_id('topic')} {sha}\n", encoding="utf-8")
        os.utime(report, (at, at))
    passed(tip, time.time() - 60)
    first = holder(pool, config)
    at_line(monkeypatch, "WAIT", lambda: (passed(earlier, time.time() + 60), first.end()))
    assert integrate_task(repo) == 0
    assert main_tip(repo) == tip


# What claims nothing

def stops(repo: Path) -> str:  # noqa: F811
    tip = topic(repo, {"a.txt": "a2\n"})
    commit(repo, "c.txt", "c\n")
    return tip


def carries_another_change(repo: Path) -> str:  # noqa: F811
    tip = stops(repo)
    run_git(repo, "branch", "-q", "-D", "topic")
    topic(repo, {"a.txt": "a3\n"})
    return tip


@COMMANDS
@pytest.mark.parametrize(("prepare", "token"), [(stops, "REBASE_REQUIRED"),
                                                (carries_another_change, "CARRY_OVER_REFUSED")])
def test_a_run_that_stops_before_its_candidate_waits_for_nothing(
        repo: Path, ran: Path, pool: Path, config: Path, command, prepare, token: str,  # noqa: F811
        capsys: pytest.CaptureFixture[str]) -> None:
    tip = prepare(repo)
    with registered(pool, pooled()):
        assert command(repo, tip) == 1
    err = capsys.readouterr().err
    assert refusal(err)[0].startswith(f"STOP {token}: ") and "WAIT" not in err
    assert own(pool) == []


@COMMANDS
def test_a_records_only_range_waits_for_nothing(tasks_repo: Path, pool: Path, config: Path, command,  # noqa: F811
                                                capsys: pytest.CaptureFixture[str]) -> None:
    tip = on_branch(tasks_repo, "work", {".atc/tasks/DEMO-0001.yaml": task_record("DEMO-0001", "work")})
    with registered(pool, pooled()):
        if command is integrate:
            assert gi.main(["DEMO-0001", "--sha", tip], root=tasks_repo.parent) == 0
        else:
            assert gi.run_candidate("DEMO-0001", tip, root=tasks_repo.parent) == 0
    assert "host:" not in capsys.readouterr().err and own(pool) == []


@pytest.fixture
def counted(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:  # noqa: F811
    """The runs of a verifier whose passing record an integration can reuse."""
    monkeypatch.delenv("ATC_TEST_TIME_SLACK", raising=False)
    argv, runs, _failing = counting_verifier(tmp_path)
    declare_verifier(repo, argv)
    return runs


def test_a_reused_record_waits_for_nothing_but_a_candidate_run_does(
        repo: Path, counted: Path, pool: Path, config: Path, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
        capsys: pytest.CaptureFixture[str]) -> None:
    tip = topic(repo, {"a.txt": "a2\n"})
    assert candidate(repo, tip) == 0
    first = holder(pool, config)
    at_line(monkeypatch, "WAIT", first.end)
    assert candidate(repo, tip) == 0  # it verifies again, whatever record there is
    assert "WAIT host: " in capsys.readouterr().err and run_count(counted) == 2
    with registered(pool, pooled()):
        assert integrate(repo, tip) == 0
    assert "host:" not in capsys.readouterr().err
    assert run_count(counted) == 2 and len(own(pool)) == 2 and main_tip(repo) == tip


@pytest.mark.parametrize("main_moves", ["", "elsewhere", "into the topic"])
def test_a_record_gone_before_the_slot_makes_the_run_leave_it_and_claim(
        repo: Path, counted: Path, pool: Path, config: Path, main_moves: str, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
        capsys: pytest.CaptureFixture[str]) -> None:
    tip, before = topic(repo, {"a.txt": "a2\n", "b.txt": "b2\n"}), main_tip(repo)
    assert candidate(repo, tip) == 0
    capsys.readouterr()
    counts_on, answers, seen = gi.needs_verifier, [], {}

    def then_it_goes(*given) -> bool:
        answers.append(counts_on(*given))
        integration_evidence.candidate_record_path(repo, "FF", before, tip).unlink()
        return answers[-1]
    monkeypatch.setattr(gi, "needs_verifier", then_it_goes)

    def look() -> None:
        slot = IntegrationSlot(repo)
        seen["free"], seen["main"] = slot.acquire(blocking=False), main_tip(repo)
        slot.release()
        if main_moves == "elsewhere":
            commit(repo, "c.txt", "c\n")
        elif main_moves:
            into_the_topic(repo, tip)
    at_line(monkeypatch, "START", look)
    code = integrate(repo, tip)
    err = capsys.readouterr().err
    assert answers == [False] and seen == {"free": True, "main": before}
    if main_moves == "elsewhere":
        assert code == 1 and refusal(err)[0].startswith("STOP REBASE_REQUIRED: ") and run_count(counted) == 1
    else:
        assert code == 0 and main_tip(repo) == tip and run_count(counted) == 2, err
    assert len(own(pool)) == 2


# Inside other work

CALL = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from atc_testkit import stages
import git_integrate as gi
stages.host_config = lambda: Path(sys.argv[2])
task, sha, root = sys.argv[4], sys.argv[5], Path(sys.argv[6])
sys.exit(gi.main([task, "--sha", sha, "--json"], root=root) if sys.argv[3] == "integrate"
         else gi.run_candidate(task, sha, root, as_json=True))
"""


@pytest.mark.parametrize(("command", "label"), [("integrate", "atc integrate {}"), ("test", "atc test {} --candidate")])
def test_inside_atc_run_it_is_refused(repo: Path, ran: Path, pool: Path, config: Path, command: str,  # noqa: F811
                                      label: str) -> None:
    tip, task = topic(repo, {"a.txt": "a2\n"}), task_id("topic")
    code, out, err = inside(pool, need(), sys.executable, "-c", CALL, SCRIPTS, str(config), command, task, tip,
                            str(repo.parent))
    assert code == 1, err
    found = json.loads(out)
    assert refusal(err)[0].startswith(f"STOP HOST_NESTED: {label.format(task)} is inside atc run of alpha ALPHA-0012, pid ")
    assert (found["verification"], found["command"]) == ("NOT_RUN", command) and not ran.exists()


def test_inside_a_verification_it_runs_and_registers_nothing(repo: Path, ran: Path, pool: Path,  # noqa: F811
                                                             config: Path) -> None:
    tip = topic(repo, {"a.txt": "a2\n"})
    code, _out, err = inside(pool, pooled(), sys.executable, "-c", CALL, SCRIPTS, str(config), "integrate",
                             task_id("topic"), tip, str(repo.parent))
    assert code == 0, err
    assert ran.exists() and "host:" not in err and records(pool) == [] and kept(pool) == []


# What it claims and what it used

def test_the_first_verification_claims_5_gib_and_its_timeout(pool: Path, config: Path) -> None:
    assert verification_start.need(os.environ, "repo", "ATC-0001", 1801.0) == host.Need(
        host.VERIFICATION, "repo", "ATC-0001", 5 * GIB, 0, True, 0, 31)
    config.write_text(config.read_text(encoding="utf-8") + "host_outside_pool = { repo = 3 }\n", encoding="utf-8")
    found = verification_start.need(os.environ, "repo", "ATC-0001", 60)
    assert (found.processors, found.pooled) == (3, False)
    assert not pool.exists()


def write_figures(pool: Path, text: str) -> None:
    figures_file(pool).parent.mkdir(parents=True)
    figures_file(pool).write_text(text, encoding="utf-8")


def test_later_ones_claim_the_largest_peak_and_length_of_the_last_runs(pool: Path, config: Path) -> None:
    write_figures(pool, json.dumps({"runs": [{"peak": 4 * GIB, "seconds": 60.0}, {"peak": 2 * GIB, "seconds": 540.5}]}))
    found = verification_start.need(os.environ, "repo", "ATC-0001", 1800)
    assert (found.memory, found.minutes) == (5 * GIB, 10)
    assert verification_start.need(os.environ, "other", "ATC-0001", 60).memory == 5 * GIB
    figures_file(pool).write_text(json.dumps({"runs": [{"peak": 8 * GIB, "seconds": 0.0}]}), encoding="utf-8")
    found = verification_start.need(os.environ, "repo", "ATC-0001", 1800)
    assert (found.memory, found.minutes) == (10 * GIB, 1)


@pytest.mark.parametrize("text", ["", "[]", "{}", '{"runs": []}', '{"runs": 3}', '{"runs": [{"peak": null, "seconds": 1}]}',
                                  '{"runs": [{"peak": 1}]}'])
def test_figures_that_cannot_be_read_are_none(pool: Path, config: Path, text: str) -> None:
    write_figures(pool, text)
    found = verification_start.need(os.environ, "repo", "ATC-0001", 1800)
    assert (found.memory, found.minutes) == (5 * GIB, 30)


def claim_of(peak: int | None) -> host.Claim:
    claim = host.Claim(pooled(project="repo"), peak=peak, _row=object())
    claim._began, claim._marks = claim._clock() - 360, (pace.clock() - 90, 0.0)  # six minutes, slowed: a minute and a half by the paced clock
    return claim


def test_the_last_ten_runs_with_a_verdict_and_a_peak_are_kept(pool: Path, config: Path,
                                                              capsys: pytest.CaptureFixture[str]) -> None:
    for peak in range(1, 13):
        verification_start.ended(claim_of(peak), 0, True, os.environ)
    verification_start.ended(claim_of(99), 1, False, os.environ)
    verification_start.ended(claim_of(None), 0, True, os.environ)
    assert [run["peak"] for run in kept(pool)] == list(range(3, 13))
    assert all(90 <= run["seconds"] < 120 for run in kept(pool))
    assert [path.name for path in figures_file(pool).parent.iterdir()] == ["repo.json"]
    err = capsys.readouterr().err.splitlines()
    assert len(err) == 14 and all(line.startswith("END host: exit ") for line in err)


def test_figures_that_cannot_be_written_stop_nothing(pool: Path, config: Path) -> None:
    pool.mkdir()
    (pool / verification_start.FIGURES).write_text("in the way", encoding="utf-8")
    verification_start.ended(claim_of(5), 0, True, os.environ)
    assert (pool / verification_start.FIGURES).read_text(encoding="utf-8") == "in the way"


OUTCOMES = {
    "passes": ("pass", None, 0, 0, True),
    "fails": ("import sys; sys.exit(7)", None, 3, 7, True),
    "times out": ("import time; time.sleep(60)", "1", 3, 124, True),
    "waits for workers past its limit": (
        "import sys; sys.stderr.write('WORKER_WAIT_TIMEOUT\\nwaited 61s\\nbehind: x\\n'); sys.exit(9)", None, 3, 9, False),
    "passes and prints that token": ("import sys; sys.stderr.write('WORKER_WAIT_TIMEOUT\\n')", None, 0, 0, True),
}


@pytest.mark.parametrize("outcome", list(OUTCOMES))
def test_a_run_with_a_verdict_adds_its_figures(repo: Path, pool: Path, config: Path, outcome: str,  # noqa: F811
                                               monkeypatch: pytest.MonkeyPatch,
                                               capsys: pytest.CaptureFixture[str]) -> None:
    script, timeout, code, ended, counts = OUTCOMES[outcome]
    monkeypatch.setattr(host, "SAMPLE_SECONDS", 0.05)  # a verifier that ends between two readings has no peak
    declare(repo, f"import time; time.sleep(0.5); {script}", timeout)
    tip = topic(repo, {"a.txt": "a2\n"})
    assert candidate(repo, tip) == code
    [line] = own(pool)
    assert (line["exit"], line["memory"], line["minutes"]) == (ended, 5 * GIB, 1 if timeout else 5)
    assert re.search(rf"^END host: exit {ended} after \d+s \(expected {line['minutes']}\), memory ",
                     capsys.readouterr().err, re.MULTILINE)
    if MEASURED:
        assert line["peak"] > 1024 ** 2
        assert [run["peak"] for run in kept(pool)] == ([line["peak"]] if counts else [])
        if counts:
            assert abs(kept(pool)[0]["seconds"] - line["seconds"]) < 0.2


@pytest.mark.parametrize("job", [True, False])
def test_the_verifiers_tree_is_sampled_until_just_before_it_is_closed(tmp_path: Path, job: bool,
                                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    done: list[str] = []
    started: list[int] = []

    class Watching(host.Claim):
        def watch(self, tree: host.Tree) -> None:
            assert (tree.job is not None) == (job and sys.platform == "win32") and tree.pid == started[0]
            done.append("watch")

        def unwatch(self) -> None:
            done.append("unwatch")

    popen, close = subprocess.Popen, verifier_run._ProcessTree.close

    def start(*given, **options) -> subprocess.Popen:
        process = popen(*given, **options)
        started.append(process.pid)
        return process
    monkeypatch.setattr(verifier_run.subprocess, "Popen", start)
    monkeypatch.setattr(verifier_run._ProcessTree, "close", lambda tree: (done.append("close"), close(tree))[1])
    if not job:
        monkeypatch.setattr(verifier_run, "_create_kill_on_close_job", lambda: None)
    code, *_ = verifier_run.run_verifier([sys.executable, "-c", "pass"], tmp_path, dict(os.environ), 60, tmp_path,
                                         claim=Watching(pooled()))
    assert code == 0 and done == ["watch", "unwatch", "close"]


def test_a_verifier_that_never_started_adds_nothing(repo: Path, pool: Path, config: Path, tmp_path: Path,  # noqa: F811
                                                    monkeypatch: pytest.MonkeyPatch,
                                                    capsys: pytest.CaptureFixture[str]) -> None:
    tip = topic(repo, {"a.txt": "a2\n"})
    resolve = gi.resolve
    monkeypatch.setattr(gi, "resolve", lambda *given: replace(resolve(*given), program=str(tmp_path / "gone")))
    assert candidate(repo, tip) == 2
    err = capsys.readouterr().err
    assert refusal(err)[0].startswith("ERROR VERIFIER_NOT_STARTED ") and "END host" not in err
    assert kept(pool) == [] and [line["exit"] for line in own(pool)] == [None]


@COMMANDS
@pytest.mark.parametrize(("outside", "free"), [("", 4), ("host_outside_pool = { repo = 3 }\n", 1),
                                               ("host_outside_pool = { other = 3 }\n", 4)])
def test_a_verifier_outside_the_pool_holds_its_tokens_and_a_pooled_one_none(
        repo: Path, pool: Path, config: Path, tmp_path: Path, command, outside: str, free: int) -> None:  # noqa: F811
    config.write_text(config.read_text(encoding="utf-8") + outside, encoding="utf-8")
    seen = tmp_path / "free"
    declare(repo, "import pathlib; from atc_testkit import workers; "
                  f"pathlib.Path({str(seen)!r}).write_text(str(workers.Pool(pathlib.Path({str(pool)!r}), 4).free()))")
    tip = topic(repo, {"a.txt": "a2\n"})
    assert command(repo, tip) == 0
    assert int(seen.read_text()) == free and workers.Pool(pool, 4).free() == 4
    assert [line["processors"] for line in own(pool)] == [4 - free]


def test_with_ci_it_waits_for_nothing_and_leaves_no_trace(repo: Path, ran: Path, pool: Path, config: Path,  # noqa: F811
                                                          monkeypatch: pytest.MonkeyPatch,
                                                          capsys: pytest.CaptureFixture[str]) -> None:
    tip = topic(repo, {"a.txt": "a2\n"})
    with registered(pool, pooled()):
        monkeypatch.setenv("CI", "true")
        assert integrate(repo, tip) == 0
    assert ran.exists() and "host:" not in capsys.readouterr().err and records(pool) == [] and kept(pool) == []


# atc doctor

def test_doctor_shows_the_registered_work_and_removes_nothing(pool: Path, config: Path) -> None:
    environ = {workers.POOL_DIRECTORY: str(pool)}
    empty = doctor.host_work(environ)
    assert (empty["state"], empty["detail"], empty["running"], empty["lines"]) == (
        "read", "0 runs, 0 wait; first: none", [], [])
    assert not pool.exists()
    with registered(pool, pooled()), registered(pool, pooled(project="gamma", task="GAMMA-0007"), granted_at=None,
                                                waiting_since=time.time()):
        dead = pool / workers.ROWS / "1-dead.json"
        dead.write_text("{}", encoding="utf-8")
        found = doctor.host_work(environ)
        assert [(work["project"], work["task_id"]) for work in found["running"] + found["waiting"]] == [
            ("beta", "BETA-0040"), ("gamma", "GAMMA-0007")]
        checks = doctor.host_checks(found)
        assert dead.exists()
    assert [(check.name, check.status) for check in checks] == [("host", "READY"), ("host pace", "READY"),
                                                                ("host work", "READY"), ("host work", "READY")]
    assert checks[0].detail == "1 runs, 1 wait; first: none"
    assert checks[1].detail == "full"
    assert checks[2].detail.startswith("runs   beta BETA-0040 verification, ")
    assert checks[3].detail.startswith("wait 1 gamma GAMMA-0007 verification, ")


def test_doctor_warns_of_a_host_it_cannot_read_and_keeps_its_exit_code(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    not_a_directory = tmp_path / "run"
    not_a_directory.write_text("x", encoding="utf-8")
    found = doctor.host_work({workers.POOL_DIRECTORY: str(not_a_directory)})
    assert (found["state"], found["reason"]) == ("error", workers.POOL_UNSUITABLE)
    assert [check.status for check in doctor.host_checks(found)] == ["WARN"]
    monkeypatch.setattr(doctor, "diagnose", lambda _root, readings: readings.update(
        worker_pool={}, host=found, memory={}, leftovers={}) or doctor.host_checks(found))
    assert doctor.main(["--json"]) == 0
    assert json.loads(capsys.readouterr().out)["host"]["state"] == "error"


@pytest.mark.parametrize("module", ["missing", "broken"])
def test_doctor_goes_on_without_atc_host(tmp_path: Path, module: str, monkeypatch: pytest.MonkeyPatch) -> None:
    if module == "missing":
        monkeypatch.setitem(sys.modules, "host_command", None)
    else:
        (tmp_path / "host_command.py").write_text("def broken(:\n", encoding="utf-8")
        monkeypatch.delitem(sys.modules, "host_command", raising=False)
        monkeypatch.syspath_prepend(str(tmp_path))
    found = doctor.host_work({})
    assert found["state"] == "error" and found["detail"].startswith("not read: ")
