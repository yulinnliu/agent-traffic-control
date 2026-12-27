"""`atc task report`: the step report of a branch's tip (docs/TASKS.md § Step report)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import git_integrate
import json_fields
import task_command
from atc_testkit import elapsed, workers
from test_task_records import Workspace, commit, record, run_git, ws  # noqa: F401 - the fixture

pytestmark = pytest.mark.integration
TASK = "DEMO-0001"
BRANCH = "claude+DEMO-0001"


class Topic:
    def __init__(self, ws: Workspace, tmp_path: Path) -> None:
        self.ws, self.run = ws, tmp_path / "run"
        self.worktree = ws.worktree(ws.repo, BRANCH, BRANCH)
        self.tip = commit(self.worktree, {f".atc/tasks/{TASK}.yaml": record(
            TASK, BRANCH, title="the widget", decisions=["one", "two"]), "widget.txt": "w\n"})
        self.reports = tmp_path / "home" / ".atc" / "reports"
        self.environ = {"USERPROFILE": str(tmp_path / "home"), "HOME": str(tmp_path / "home"),
                        workers.POOL_DIRECTORY: str(self.run)}

    def ran(self, stage: str, result: str = "PASS", **extra: object) -> None:
        elapsed.append(self.run / elapsed.FILE, {"task": TASK, "sha": self.tip, "command": "test", "stage": stage,
                                                 "result": result, "passed": 5, "failed": 0, "skipped": 1, **extra})

    def write(self, *argv: str) -> int:
        return task_command.main(["report", TASK, *argv], root=self.ws.root, environ=self.environ, cwd=str(self.ws.repo))

    def text(self, suffix: str = "") -> str:
        return (self.reports / f"{TASK}-{self.tip}{suffix}.md").read_text(encoding="utf-8")


@pytest.fixture()
def topic(ws: Workspace, tmp_path: Path) -> Topic:
    return Topic(ws, tmp_path)


def test_a_report_carries_range_tests_and_check(topic: Topic, monkeypatch: pytest.MonkeyPatch,
                                                capsys: pytest.CaptureFixture[str]) -> None:
    asked = []

    def check(argv: list[str], root: Path) -> int:
        asked.append(argv)
        print("CHECK FF FAST_FORWARD: demo")
        return 0
    monkeypatch.setattr(git_integrate, "main", check)
    base = run_git(topic.ws.repo, "rev-parse", "main")
    topic.ran("related", "FAIL")
    topic.ran("related")
    topic.ran("lint", passed=None, failed=None, skipped=None)
    topic.ran("parallel", command="verify")
    topic.ran("related", sha=base)
    assert topic.write("--done", "the widget", "--deviation", "one", "--deviation", "two", "--guard", "g") == 0
    assert capsys.readouterr().out.splitlines() == [
        f"WROTE {topic.reports / f'{TASK}-{topic.tip}.md'}",
        "Tests: PASS test related, 5 passed, 0 failed, 1 skipped, after 1 failed run(s)", "Tests: PASS test lint",
        "CHECK FF FAST_FORWARD: demo"]
    assert asked == [[TASK, "--sha", topic.tip, "--check"]]
    assert topic.text().splitlines() == [
        f"Revision Delivery: {TASK}, the widget", f"Branch: {BRANCH}",
        f"Range: {base}..{topic.tip}, 1 commits, 2 files", "Scope completed: the widget",
        "Tests: PASS test related, 5 passed, 0 failed, 1 skipped, after 1 failed run(s)",
        "Tests: PASS test lint",
        "Check: CHECK FF FAST_FORWARD: demo", "Rulings: 2 decisions in the record",
        "Deviations:", "- one", "- two", "Open items: not stated", "Guards:", "- g",
        "Authority used: edit, commit", "Next action: not stated"]


def test_a_report_without_runs_or_a_verdict_says_missing(topic: Topic, monkeypatch: pytest.MonkeyPatch,
                                                         capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(git_integrate, "main", lambda argv, root: print(
        "ERROR GIT_FAILED no such ref\nhint: repair it", file=git_integrate.sys.stderr) or 2)
    assert topic.write("--json") == 0
    payload = json.loads(capsys.readouterr().out)
    json_fields.held("task report", payload)
    assert (payload["check_line"], payload["hint"]) == ("MISSING, GIT_FAILED no such ref", "repair it")
    assert (payload["check_verdict"], payload["check_reason"]) == ("ERROR", "GIT_FAILED")
    lines = topic.text().splitlines()
    assert f"Tests: MISSING, no run recorded at {topic.tip}" in lines and "Check: MISSING, GIT_FAILED no such ref" in lines
    assert "Scope completed: not stated" in lines and not any(line.startswith("Guards") for line in lines)


@pytest.mark.parametrize("code, verdict", [(0, "CHECK FF FAST_FORWARD: demo"), (1, "STOP OVERLAP: demo")])
def test_a_report_carries_the_warnings_of_the_check(topic: Topic, code: int, verdict: str,
                                                    monkeypatch: pytest.MonkeyPatch,
                                                    capsys: pytest.CaptureFixture[str]) -> None:
    def check(argv: list[str], root: Path) -> int:
        print("WARNING DIFF_CHECK a.txt:1: trailing whitespace.", file=git_integrate.sys.stderr)
        print(verdict, file=git_integrate.sys.stderr if code else git_integrate.sys.stdout)
        return code
    monkeypatch.setattr(git_integrate, "main", check)
    warning = "WARNING DIFF_CHECK a.txt:1: trailing whitespace."
    assert topic.write() == 0
    assert capsys.readouterr().out.splitlines()[2:] == [verdict, warning]
    lines = topic.text().splitlines()
    assert lines[lines.index(f"Check: {verdict}") + 1] == warning
    (topic.reports / f"{TASK}-{topic.tip}.md").unlink()
    assert topic.write("--json") == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["warnings"] == [warning.removeprefix("WARNING ")]
    assert (payload["check_verdict"], payload["check_reason"]) == (("STOP", "OVERLAP") if code else ("CHECK", None))
    assert topic.write("--open", "more", "--json") == 0
    added = json.loads(capsys.readouterr().out)
    assert [added[name] for name in ("check_verdict", "check_reason", "check_line", "hint")] == [None] * 4


def test_the_check_is_the_one_atc_integrate_makes(topic: Topic, capsys: pytest.CaptureFixture[str]) -> None:
    """Without a double: the project declares no verifier, so the check stops, and the report holds that verdict."""
    code = git_integrate.main([TASK, "--sha", topic.tip, "--check"], root=topic.ws.root)
    said = capsys.readouterr()
    expected = [line for line in (said.out + said.err).splitlines() if line.startswith(("CHECK ", "STOP "))][-1]
    assert topic.write() == 0 and code in (0, 1)
    assert expected in capsys.readouterr().out and f"Check: {expected}" in topic.text().splitlines()


def test_a_second_report_holds_only_the_addition(topic: Topic, capsys: pytest.CaptureFixture[str]) -> None:
    assert topic.write("--done", "x") == 0
    first = topic.text()
    assert topic.write("--open", "a later finding") == 0 and topic.write("--next", "a reviewer") == 0
    head = f"Revision Delivery: {TASK}, the widget\n"
    assert topic.text("-2") == head + "Open items:\n- a later finding\n"
    assert topic.text("-3") == head + "Next action: a reviewer\n"
    capsys.readouterr()
    assert topic.write() == 1
    err = capsys.readouterr().err
    assert err.startswith("STOP REPORT_EXISTS: ") and "\nhint: " in err and topic.text() == first


def test_a_run_after_the_report_is_added_once(topic: Topic, capsys: pytest.CaptureFixture[str]) -> None:
    head = f"Revision Delivery: {TASK}, the widget\n"
    assert topic.write("--done", "x") == 0 and topic.write("--open", "tests to come") == 0
    assert topic.text("-2") == head + "Open items:\n- tests to come\n", "no run is recorded yet"
    (topic.reports / f"{TASK}-{topic.tip}-review.md").write_text("Tests: PASS, says a review\n", encoding="utf-8")
    topic.ran("related")
    capsys.readouterr()
    assert topic.write("--json") == 0
    tests = "Tests: PASS test related, 5 passed, 0 failed, 1 skipped"
    assert json.loads(capsys.readouterr().out)["test_lines"] == [tests]
    assert topic.text("-3") == f"{head}{tests}\n"
    assert topic.write() == 1 and capsys.readouterr().err.startswith("STOP REPORT_EXISTS: ")
    assert topic.write("--next", "a reviewer") == 0
    assert topic.text("-4") == head + "Next action: a reviewer\n"
    assert capsys.readouterr().out == f"WROTE {topic.reports / f'{TASK}-{topic.tip}-4.md'}\n"


def test_a_pass_after_a_reported_failure_needs_no_option(topic: Topic, capsys: pytest.CaptureFixture[str]) -> None:
    topic.ran("lint")
    topic.ran("related", "FAIL", failed=1)
    assert topic.write("--done", "x") == 0
    assert topic.write() == 1 and capsys.readouterr().err.startswith("STOP REPORT_EXISTS: ")
    topic.ran("related")
    assert topic.write() == 0
    lines = ("Tests: PASS test lint, 5 passed, 0 failed, 1 skipped\n"
             "Tests: PASS test related, 5 passed, 0 failed, 1 skipped, after 1 failed run(s)\n")
    assert topic.text("-2") == f"Revision Delivery: {TASK}, the widget\n{lines}"
    assert topic.write() == 1 and capsys.readouterr().err.startswith("STOP REPORT_EXISTS: ")


@pytest.mark.parametrize("option", ["x" * 3000, "\n".join("x" * 41)], ids=["characters", "lines"])
def test_a_report_too_long_is_not_written(topic: Topic, option: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert topic.write("--done", option) == 1
    err = capsys.readouterr().err
    assert err.startswith("STOP REPORT_TOO_LONG: ") and "\nhint: shorten the options: " in err
    assert not topic.reports.exists()


def test_a_dirty_worktree_is_not_reported(topic: Topic, capsys: pytest.CaptureFixture[str]) -> None:
    (topic.worktree / "new.txt").write_text("x", encoding="utf-8")
    assert topic.write() == 1
    err = capsys.readouterr().err
    assert err.startswith("STOP WORKTREE_DIRTY: ") and "\nhint: commit or remove " in err
    assert not topic.reports.exists()
