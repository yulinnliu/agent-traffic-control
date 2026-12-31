"""`atc task close`: an integrated task's worktree and branch, scratches and reports (docs/TASKS.md § Close-out)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import close_out
import git_preflight
import json_fields
import managed_worktree as hw
import task_command
from atc_testkit import scratch, testrun
from atc_testkit.locations import Refusal, UNSUITABLE_FIX
from test_task_records import PROJECT, Workspace, commit, record, run_git, ws  # noqa: F401 - the fixture

pytestmark = pytest.mark.integration
TASK = "DEMO-0001"


@pytest.fixture()
def done(ws: Workspace, atc_tmp: Path, tmp_path: Path) -> tuple[Workspace, Path, dict[str, str]]:
    """The task's topic integrated by fast-forward, a scratch of the task and of another, and three reports."""
    home = tmp_path / "home"
    topic = ws.worktree(ws.repo, "claude+widget", "claude+widget")
    tip = commit(topic, {f".atc/tasks/{TASK}.yaml": record(TASK, "claude+widget")})
    run_git(ws.repo, "merge", "-q", "--ff-only", "claude+widget")
    ws.integrate(ws.repo, task=TASK, candidate_sha=tip, records_only=False)
    reports = home / ".atc" / "reports"
    reports.mkdir(parents=True)
    for name in (f"{TASK}-abc.md", f"{TASK}-abc-review.md", "DEMO-0002-def.md"):
        (reports / name).write_text("r", encoding="utf-8")
    for name, task in (("mine", TASK), ("theirs", "DEMO-0002")):
        (atc_tmp / name / "tree").mkdir(parents=True)
        scratch.register(atc_tmp, atc_tmp / name, atc_tmp / name / "tree", task=task)
    environ = {"CLAUDECODE": "1", "ATC_TMP": str(atc_tmp), "USERPROFILE": str(home), "HOME": str(home)}
    return ws, topic, environ


def close(ws: Workspace, environ: dict[str, str], capsys: pytest.CaptureFixture[str], cwd: Path,
          *argv: str, task: str = TASK) -> tuple[int, dict, str]:
    """Run `atc task close --json`: the exit code, the parsed verdict object and stderr."""
    code = task_command.main(["close", task, "--json", *argv], root=ws.root, environ=environ, cwd=str(cwd))
    captured = capsys.readouterr()
    return code, (json.loads(captured.out) if captured.out.strip() else {}), captured.err


def outcomes(payload: dict) -> dict[str, tuple[str, str | None]]:
    """Each item's path mapped to (verdict, detail)."""
    return {item["path"]: (item["verdict"], item["detail"]) for item in payload["items"]}


def refused_item(payload: dict) -> str:
    """The verdict of a close that left a REFUSED item, which its `refusal` names (CLI.md § Output)."""
    assert payload["refusal"]["reason"] == "ITEM_REFUSED" and payload["refusal"]["verdict"] == payload["verdict"]
    assert payload["hint"] == payload["refusal"]["hint"] and payload["task_id"] and payload["items"]
    return payload["verdict"]


def test_an_integrated_task_loses_its_worktree_scratches_and_reports(done, atc_tmp: Path,
                                                                     capsys: pytest.CaptureFixture[str]) -> None:
    ws, topic, environ = done
    code, payload, err = close(ws, environ, capsys, ws.root)
    assert code == 0, (payload, err)
    reports = Path(environ["HOME"]) / ".atc" / "reports"
    json_fields.held("task close", payload)
    json_fields.held("task close, without --check", payload)
    assert (payload["verdict"], payload["task_id"], payload["counts"]["deleted"]) == ("CLOSED", TASK, 4)
    found = outcomes(payload)
    assert found[str(topic)][0] == "DELETED" and not topic.exists()
    assert found[str(atc_tmp / "mine")][0] == "DELETED" and (atc_tmp / "theirs").is_dir()
    assert sorted(path.name for path in reports.iterdir()) == ["DEMO-0002-def.md"]
    assert payload["left"] == {"worktree": None, "branch": None, "scratches": [], "runs": [], "reports": [],
                               "unregistered": []}


def test_check_lists_what_the_run_would_do_and_deletes_nothing(done, atc_tmp: Path,
                                                                capsys: pytest.CaptureFixture[str]) -> None:
    ws, topic, environ = done
    reports = Path(environ["HOME"]) / ".atc" / "reports"
    ledger = ws.repo / ".git" / "atc" / "integrations.jsonl"
    before = ledger.read_bytes()
    code, payload, err = close(ws, environ, capsys, ws.root, "--check")
    assert code == 0, (payload, err)
    json_fields.held("task close", payload)
    assert (payload["verdict"], payload["check"], payload["left"]) == ("CHECK", True, None)
    found = outcomes(payload)
    assert found[str(topic)][0] == "DELETE"
    assert found[str(atc_tmp / "mine")][0] == "DELETE"
    assert topic.is_dir() and (atc_tmp / "mine").is_dir() and len(list(reports.iterdir())) == 3
    assert ledger.read_bytes() == before
    code, payload, err = close(ws, environ, capsys, ws.root)
    assert code == 0 and not topic.exists()


@pytest.mark.parametrize("argv", [[], ["--check"], ["--abandon"]], ids=" ".join)
@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
def test_an_unsuitable_tmp_refuses_the_close_before_anything_is_removed(
        done, atc_tmp: Path, capsys: pytest.CaptureFixture[str], argv: list[str], as_json: bool) -> None:
    ws, topic, environ = done
    reports = Path(environ["HOME"]) / ".atc" / "reports"

    def state() -> tuple:
        return (topic.is_dir(), run_git(ws.repo, "for-each-ref"), sorted(path.name for path in reports.iterdir()),
                sorted(str(path) for path in atc_tmp.rglob("*")),
                (ws.repo / ".git" / "atc" / "integrations.jsonl").read_bytes())
    before = state()
    code = task_command.main(["close", TASK, *argv, *(["--json"] if as_json else [])], root=ws.root,
                             environ={**environ, "ATC_TMP": "relative"}, cwd=str(ws.root))
    captured = capsys.readouterr()
    detail = "ATC_TMP is not absolute: relative" + UNSUITABLE_FIX
    hint = "set ATC_TMP as the line above says"
    assert (code, captured.err) == (9, f"STOP ATC_TMP_UNSUITABLE: {detail}\nhint: {hint}\n")
    if as_json:
        refusal = {"verdict": "REFUSED", "reason": "ATC_TMP_UNSUITABLE", "detail": detail, "hint": hint}
        assert json.loads(captured.out) == {"verdict": "REFUSED", "hint": hint, "refusal": refusal}
    else:
        assert captured.out == ""
    assert state() == before and before[0]


def test_check_lists_a_test_run_scratch_of_the_task_whose_tree_is_outside_its_worktree(
        done, atc_tmp: Path, capsys: pytest.CaptureFixture[str]) -> None:
    ws, topic, environ = done
    # The run registers its scratch before the selection, whose unknown base then stops it.
    with pytest.raises(Refusal, match="SELECTION_BASE_UNKNOWN"):
        testrun.run(["--scratch", "base", "--tree", str(ws.repo), "--python", sys.executable, "--task", TASK,
                     "--related", "0" * 40], environ=dict(environ))
    assert not Path(os.path.realpath(ws.repo)).is_relative_to(os.path.realpath(topic))
    code, payload, err = close(ws, environ, capsys, ws.root, "--check")
    assert code == 0 and outcomes(payload)[str(atc_tmp / "base")][0] == "DELETE", (payload, err)


def test_check_exits_1_when_an_item_would_be_refused(done, capsys: pytest.CaptureFixture[str]) -> None:
    ws, topic, environ = done
    commit(topic, {"later.txt": "x\n"})
    code, payload, err = close(ws, environ, capsys, ws.root, "--check")
    assert code == 1 and (refused_item(payload), payload["check"]) == ("STOP", True)
    outcome, why = outcomes(payload)[str(topic)]
    assert outcome == "REFUSED" and why.startswith("NOT_MERGED: ")
    assert payload["counts"]["refused"] == 1 and topic.is_dir()


HELD = "PERMISSION_DENIED: held open: .; a session or process has its working directory or an open file there"


@pytest.mark.parametrize("flags", [[], ["--check"], ["--abandon"], ["--abandon", "--check"]], ids=" ".join)
def test_a_worktree_held_open_is_named_in_a_hint_that_repeats_the_call(
        done, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], flags: list[str]) -> None:
    ws, topic, environ = done
    monkeypatch.setattr(hw, "first_held_in_tree", lambda top: top)
    code, payload, err = close(ws, environ, capsys, ws.root, *flags)
    assert code == (1 if "--check" in flags else 3), (payload, err)
    assert outcomes(payload)[str(topic)] == ("REFUSED", HELD), (payload, err)
    assert payload["hint"] == (f"end or archive the session or process that holds the worktree open, then run "
                               f"{' '.join(['atc task close', TASK, *flags])} again")
    assert (payload["left"] is None) == ("--check" in flags) and topic.is_dir()


def test_a_run_on_a_held_worktree_leaves_it_and_says_so(done, atc_tmp: Path, monkeypatch: pytest.MonkeyPatch,
                                                         capsys: pytest.CaptureFixture[str]) -> None:
    ws, topic, environ = done
    monkeypatch.setattr(hw, "first_held_in_tree", lambda top: top)
    code, payload, err = close(ws, environ, capsys, ws.root)
    assert code == 3 and refused_item(payload) == "PARTIAL", (payload, err)
    found = outcomes(payload)
    assert found[str(topic)] == ("REFUSED", HELD)
    assert sorted(path for path, (outcome, _) in found.items() if outcome == "DELETED") == sorted(
        str(path) for path in (atc_tmp / "mine", Path(environ["HOME"]) / ".atc" / "reports" / f"{TASK}-abc.md",
                               Path(environ["HOME"]) / ".atc" / "reports" / f"{TASK}-abc-review.md"))
    assert payload["left"] == {"worktree": str(topic), "branch": "claude+widget", "scratches": [],
                               "runs": [], "reports": [], "unregistered": []}
    assert topic.is_dir()


def test_the_working_directorys_worktree_is_refused(done, capsys: pytest.CaptureFixture[str]) -> None:
    ws, topic, environ = done
    code, payload, err = close(ws, environ, capsys, topic)
    assert code == 3 and outcomes(payload)[str(topic)] == (
        "REFUSED", "the working directory is inside it; run it from elsewhere")
    assert topic.is_dir()


def test_keep_exceptions_in_the_record_are_kept(ws: Workspace, atc_tmp: Path, tmp_path: Path,
                                                capsys: pytest.CaptureFixture[str]) -> None:
    topic = ws.worktree(ws.repo, "claude+kept", "claude+kept")
    tip = commit(topic, {f".atc/tasks/{TASK}.yaml": record(TASK, "claude+kept", keep=["worktree", "reports"])})
    run_git(ws.repo, "merge", "-q", "--ff-only", "claude+kept")
    ws.integrate(ws.repo, task=TASK, candidate_sha=tip, records_only=False)
    reports = tmp_path / "home" / ".atc" / "reports"
    reports.mkdir(parents=True)
    other = reports / f"{TASK}-x.json"
    for path in (reports / f"{TASK}-x.md", other):
        path.write_text("r", encoding="utf-8")
    environ = {"CLAUDECODE": "1", "ATC_TMP": str(atc_tmp), "USERPROFILE": str(tmp_path / "home"),
               "HOME": str(tmp_path / "home")}
    code, payload, _err = close(ws, environ, capsys, ws.root)
    assert code == 0
    assert outcomes(payload) == {str(topic): ("KEPT", "record keep"), str(other): ("KEPT", "record keep"),
                                 str(reports / f"{TASK}-x.md"): ("KEPT", "record keep")}
    assert topic.is_dir() and (reports / f"{TASK}-x.md").is_file()
    assert payload["left"] == {"worktree": str(topic), "branch": "claude+kept", "scratches": [],
                               "runs": [], "reports": [str(reports / f"{TASK}-x.md")], "unregistered": [str(other)]}
    assert task_command.main(["close", TASK], root=ws.root, environ=environ, cwd=str(ws.root)) == 0
    relative = topic.relative_to(ws.root).as_posix()
    assert capsys.readouterr().out.splitlines() == [
        f"CLOSED {TASK}: 0 deleted; left: worktree {relative}, branch claude+kept, reports 1, unregistered 1"]


def test_a_task_main_does_not_hold_is_refused_before_anything(ws: Workspace, atc_tmp: Path,
                                                              capsys: pytest.CaptureFixture[str]) -> None:
    """Without an integration line on main nothing is deleted: the close stops before any item."""
    topic = ws.worktree(ws.repo, "claude+early", "claude+early")
    commit(topic, {f".atc/tasks/{TASK}.yaml": record(TASK, "claude+early")})
    run_git(ws.repo, "merge", "-q", "--ff-only", "claude+early")
    code, _payload, err = close(ws, {"CLAUDECODE": "1", "ATC_TMP": str(atc_tmp)}, capsys, ws.root)
    assert code == 1 and err.startswith("STOP NOT_INTEGRATED: ")
    assert topic.is_dir()


def test_the_close_removed_flags_are_usage_errors(ws: Workspace, atc_tmp: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stop:
        task_command.main(["close", TASK, "--skip", "branch"], root=ws.root, environ={"ATC_TMP": str(atc_tmp)},
                          cwd=str(ws.root))
    assert stop.value.code == 2


@pytest.mark.parametrize("moved, step", [
    ("renamed", 'git -C "{repo}" branch -m claude+renamed claude+widget'),
    ("switched", 'git -C "{topic}" switch claude+widget'),
    ("detached", 'git -C "{topic}" switch -c claude+widget'),
])
@pytest.mark.parametrize("abandon", [False, True], ids=["integrated", "abandoned"])
def test_a_worktree_locked_for_the_task_off_its_branch_refuses_the_close(
        done, atc_tmp: Path, capsys: pytest.CaptureFixture[str], moved: str, step: str, abandon: bool) -> None:
    """The record's branch has no worktree, but the task's locked one stands: nothing is deleted."""
    ws, topic, environ = done
    lock(ws, topic, f"claude session on {TASK}" if moved == "renamed" else f"claude:{TASK}")
    if moved == "renamed":
        run_git(ws.repo, "branch", "-m", "claude+widget", "claude+renamed")
    elif moved == "switched":
        run_git(topic, "switch", "-q", "-c", "claude+other")
    else:
        run_git(topic, "switch", "-q", "--detach")
        run_git(ws.repo, "branch", "-D", "claude+widget")
    refs = run_git(ws.repo, "for-each-ref")
    reports = Path(environ["HOME"]) / ".atc" / "reports"
    ledger = ws.repo / ".git" / "atc" / "integrations.jsonl"
    before = ledger.read_bytes()
    for check in ([], ["--check"]):
        code, payload, err = close(ws, environ, capsys, ws.root, *check, *(["--abandon"] if abandon else []))
        assert code == 1 and err.startswith(f"STOP IDENTITY_MISMATCH: {topic} is locked for {TASK} "), (payload, err)
        again = " ".join(["atc task close", TASK, *(["--abandon"] if abandon else []), *check])
        assert payload["hint"] == f"{step.format(repo=ws.repo, topic=topic)}, then run {again} again", payload
        assert topic.is_dir() and (atc_tmp / "mine").is_dir() and len(list(reports.iterdir())) == 3
        assert run_git(ws.repo, "for-each-ref") == refs and ledger.read_bytes() == before


def lock(ws: Workspace, topic: Path, reason: str) -> None:
    run_git(ws.repo, "worktree", "unlock", str(topic))
    run_git(ws.repo, "worktree", "lock", "--reason", reason, str(topic))


def test_the_close_goes_through_once_the_named_step_ran(done, capsys: pytest.CaptureFixture[str]) -> None:
    ws, topic, environ = done
    run_git(ws.repo, "branch", "-m", "claude+widget", "claude+renamed")
    lock(ws, topic, f"claude:{TASK}")
    code, _payload, err = close(ws, environ, capsys, ws.root)
    assert code == 1 and err.startswith("STOP IDENTITY_MISMATCH: ")
    run_git(ws.repo, "branch", "-m", "claude+renamed", "claude+widget")
    lock(ws, topic, "claude:widget")
    code, payload, err = close(ws, environ, capsys, ws.root)
    assert code == 0 and not topic.exists(), (payload, err)


def test_a_worktree_as_task_create_makes_it_closes(ws: Workspace, atc_tmp: Path, tmp_path: Path,
                                                   capsys: pytest.CaptureFixture[str]) -> None:
    """On its record's branch `<harness>+<ID>` and locked `<harness>:<ID>`."""
    topic = ws.worktree(ws.repo, f"claude+{TASK}", f"claude+{TASK}")
    assert f"locked claude:{TASK}" in run_git(ws.repo, "worktree", "list", "--porcelain")
    tip = commit(topic, {f".atc/tasks/{TASK}.yaml": record(TASK, f"claude+{TASK}")})
    run_git(ws.repo, "merge", "-q", "--ff-only", f"claude+{TASK}")
    ws.integrate(ws.repo, task=TASK, candidate_sha=tip, records_only=False)
    environ = {"CLAUDECODE": "1", "ATC_TMP": str(atc_tmp), "USERPROFILE": str(tmp_path / "home"),
               "HOME": str(tmp_path / "home")}
    code, payload, err = close(ws, environ, capsys, ws.root)
    assert code == 0 and outcomes(payload)[str(topic)][0] == "DELETED" and not topic.exists(), (payload, err)


def test_a_record_without_a_branch_closes_and_leaves_the_worktree(done, capsys: pytest.CaptureFixture[str]) -> None:
    """Its schema requires one; without it there is no branch to put a worktree back on."""
    ws, topic, environ = done
    lock(ws, topic, f"claude:{TASK}")
    path = f".atc/tasks/{TASK}.yaml"
    text = "".join(line for line in (ws.repo / path).read_text(encoding="utf-8").splitlines(keepends=True)
                   if not line.startswith("branch:"))
    commit(topic, {path: text})
    run_git(ws.repo, "merge", "-q", "--ff-only", "claude+widget")
    code, payload, err = close(ws, environ, capsys, ws.root)
    assert code == 0 and topic.is_dir(), (payload, err)


@pytest.mark.parametrize("reason", [f"claude:DEMO-0002 after {TASK}", f"claude:{TASK}1", f"claude:my{TASK}",
                                    "claude:widget"])
def test_a_worktree_locked_for_another_task_does_not_stop_the_close(done, capsys: pytest.CaptureFixture[str],
                                                                    reason: str) -> None:
    """A lock is for the first task ID in its reason; the task's own worktree is already gone."""
    ws, topic, environ = done
    run_git(ws.repo, "worktree", "unlock", str(topic))
    run_git(ws.repo, "worktree", "remove", str(topic))
    run_git(ws.repo, "branch", "-D", "claude+widget")
    other = ws.worktree(ws.repo, "claude+DEMO-0002", "claude+DEMO-0002")
    lock(ws, other, reason)
    code, payload, err = close(ws, environ, capsys, ws.root)
    assert code == 0 and payload["verdict"] == "CLOSED" and other.is_dir(), (payload, err)


def test_a_bad_keep_list_is_refused(ws: Workspace, atc_tmp: Path, capsys: pytest.CaptureFixture[str]) -> None:
    topic = ws.worktree(ws.repo, "claude+bad", "claude+bad")
    tip = commit(topic, {f".atc/tasks/{TASK}.yaml": record(TASK, "claude+bad", keep=["branch"])})
    run_git(ws.repo, "merge", "-q", "--ff-only", "claude+bad")
    ws.integrate(ws.repo, task=TASK, candidate_sha=tip, records_only=False)
    code, _payload, err = close(ws, {"CLAUDECODE": "1", "ATC_TMP": str(atc_tmp)}, capsys, ws.root)
    assert code == 2 and err.startswith("ERROR RECORD_INVALID ")


def test_a_worktree_cleanup_refuses_is_reported(done, capsys: pytest.CaptureFixture[str]) -> None:
    ws, topic, environ = done
    commit(topic, {"later.txt": "x\n"})
    code, payload, err = close(ws, environ, capsys, ws.root)
    assert outcomes(payload)[str(topic)][0] == "REFUSED" and topic.is_dir()
    assert refused_item(payload) in ("STOP", "PARTIAL")
    assert code == (3 if payload["counts"]["deleted"] else 1)


def test_the_task_prefix_names_its_repository_for_a_root_task(ws: Workspace, atc_tmp: Path, tmp_path: Path,
                                                              capsys: pytest.CaptureFixture[str]) -> None:
    rooted = "ATC-0001"
    topic = ws.worktree(ws.root, "claude+rooted", "claude+rooted")
    tip = commit(topic, {f".atc/tasks/{rooted}.yaml": record(rooted, "claude+rooted")})
    run_git(ws.root, "merge", "-q", "--ff-only", "claude+rooted")
    ws.integrate(ws.root, task=rooted, candidate_sha=tip, records_only=False)
    environ = {"CLAUDECODE": "1", "ATC_TMP": str(atc_tmp), "USERPROFILE": str(tmp_path / "home"),
               "HOME": str(tmp_path / "home")}
    code, payload, err = close(ws, environ, capsys, ws.root, task=rooted)
    assert code == 0, err
    assert outcomes(payload)[str(topic)][0] == "DELETED" and not topic.exists()
    code, _payload, err = close(ws, environ, capsys, ws.repo, task="ZZZ-0001")
    assert (code, err.split(" ", 2)[1].rstrip(":")) == (2, "UNKNOWN_TASK")


SQUASH_BRANCH = "claude+squashed"
OWNER_SQUASH = {"kind": "owner_words", "quote": "squash ATC topic onto main"}


def squashed(ws: Workspace, tmp_path: Path, atc_tmp: Path, *, on_main: bool = True, tree_of: str = "tip",
             parent: str = "main", moved_on: bool = False, second_parent: bool = False,
             **line: object) -> tuple[Path, str, dict[str, str]]:
    """A topic of two commits squashed onto ``main`` by `git commit-tree` and recorded as a squash: the squash
    commit's tree comes from ``tree_of`` (`tip` or `first`); with ``parent`` `moved` its parent is a commit
    `main` gained after the recorded target tip."""
    topic = ws.worktree(ws.repo, SQUASH_BRANCH, SQUASH_BRANCH)
    first = commit(topic, {f".atc/tasks/{TASK}.yaml": record(TASK, SQUASH_BRANCH), "a.txt": "a\n"})
    tip = commit(topic, {"b.txt": "b\n"})
    before = run_git(ws.repo, "rev-parse", "main")
    on = before if parent == "main" else commit(ws.repo, {"moved.txt": "m\n"})
    tree = run_git(ws.repo, "rev-parse", f"{tip if tree_of == 'tip' else first}^{{tree}}")
    extra = ["-p", run_git(ws.repo, "commit-tree", tree, "-p", on, "-m", "side")] if second_parent else []
    squash = run_git(ws.repo, "commit-tree", tree, "-p", on, *extra, "-m", f"squash {tip}")
    if on_main:
        run_git(ws.repo, "merge", "-q", "--ff-only", squash)
    if moved_on:
        commit(ws.repo, {"later.txt": "later\n"})
    entry = {"kind": "squash", "task": TASK, "records_only": False, "candidate_sha": squash, "main_before": before,
             "reviewed": tip, "authority": OWNER_SQUASH, **line}
    ws.integrate(ws.repo, **{key: value for key, value in entry.items() if value is not None})
    home = tmp_path / "home"
    return topic, tip, {"CLAUDECODE": "1", "ATC_TMP": str(atc_tmp), "USERPROFILE": str(home), "HOME": str(home)}


def test_a_recorded_owner_authorized_squash_closes_and_keeps_the_tip_as_archive(
        ws: Workspace, atc_tmp: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    topic, tip, environ = squashed(ws, tmp_path, atc_tmp)
    code, payload, err = close(ws, environ, capsys, ws.root, "--check")
    assert code == 0, (payload, err)
    assert outcomes(payload)[str(topic)][0] == "DELETE" and "squash-integrated as" in outcomes(payload)[str(topic)][1]
    code, payload, err = close(ws, environ, capsys, ws.root)
    assert code == 0, (payload, err)
    assert outcomes(payload)[str(topic)][0] == "DELETED" and not topic.exists()
    assert run_git(ws.repo, "branch", "--list", SQUASH_BRANCH) == ""
    assert run_git(ws.repo, "rev-parse", f"refs/tags/archive/{TASK}") == tip


@pytest.mark.parametrize("shape", [
    {"tree_of": "first"},
    {"parent": "moved"},
    {"authority": {"kind": "record", "task_id": TASK, "quote": "squash it"}},
    {"authority": {"kind": "owner_words", "quote": " "}},
    {"authority": None},
    {"kind": None},
    {"main_before": None},
    {"reviewed": None},
], ids=["wrong-tree", "wrong-first-parent", "not-owner-words", "empty-quote", "no-authority", "not-a-squash",
        "no-target-tip", "no-source-tip"])
def test_a_squash_that_fails_a_check_stays_unmerged(ws: Workspace, atc_tmp: Path, tmp_path: Path, shape: dict,
                                                    capsys: pytest.CaptureFixture[str]) -> None:
    topic, _tip, environ = squashed(ws, tmp_path, atc_tmp, **shape)
    code, payload, err = close(ws, environ, capsys, ws.root)
    outcome, why = outcomes(payload)[str(topic)]
    assert (outcome, why.split(":")[0]) == ("REFUSED", "NOT_MERGED"), (payload, err)
    assert topic.is_dir() and run_git(ws.repo, "tag", "--list", f"archive/{TASK}") == ""


@pytest.mark.parametrize("race", ["tag", "branch"])
def test_a_squash_close_whose_branch_or_archive_tag_moves_after_the_check_refuses_the_branch(
        ws: Workspace, atc_tmp: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, race: str,
        capsys: pytest.CaptureFixture[str]) -> None:
    topic, tip, environ = squashed(ws, tmp_path, atc_tmp)
    main = run_git(ws.repo, "rev-parse", "main")
    moved = f"refs/tags/archive/{TASK}" if race == "tag" else f"refs/heads/{SQUASH_BRANCH}"
    real_git = hw.git

    def racing(repo, *args, readonly=False, input=None):
        result = real_git(repo, *args, readonly=readonly, input=input)
        if args[:2] == ("worktree", "remove") and result.returncode == 0:
            run_git(ws.repo, "update-ref", moved, main)
        return result

    monkeypatch.setattr(hw, "git", racing)
    code, payload, err = close(ws, environ, capsys, ws.root)
    found = outcomes(payload)
    assert code == 3 and refused_item(payload) == "PARTIAL", (payload, err)
    assert found[str(topic)][0] == "DELETED" and not topic.exists()
    assert found[f"refs/heads/{SQUASH_BRANCH}"][0] == "REFUSED"
    assert run_git(ws.repo, "rev-parse", f"refs/heads/{SQUASH_BRANCH}") == (tip if race == "tag" else main)


def test_a_squash_closes_after_main_moves_on(ws: Workspace, atc_tmp: Path, tmp_path: Path,
                                             capsys: pytest.CaptureFixture[str]) -> None:
    topic, tip, environ = squashed(ws, tmp_path, atc_tmp, moved_on=True)
    code, payload, err = close(ws, environ, capsys, ws.root)
    assert code == 0, (payload, err)
    assert outcomes(payload)[str(topic)][0] == "DELETED" and not topic.exists()
    assert run_git(ws.repo, "rev-parse", f"refs/tags/archive/{TASK}") == tip


def test_a_squash_with_a_merge_commit_stays_unmerged(ws: Workspace, atc_tmp: Path, tmp_path: Path,
                                                     capsys: pytest.CaptureFixture[str]) -> None:
    topic, _tip, environ = squashed(ws, tmp_path, atc_tmp, second_parent=True)
    code, payload, err = close(ws, environ, capsys, ws.root)
    outcome, why = outcomes(payload)[str(topic)]
    assert (outcome, why.split(":")[0]) == ("REFUSED", "NOT_MERGED"), (payload, err)
    assert topic.is_dir() and run_git(ws.repo, "tag", "--list", f"archive/{TASK}") == ""


def test_a_squash_whose_branch_moved_past_the_source_tip_stays_unmerged(
        ws: Workspace, atc_tmp: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    topic, _tip, environ = squashed(ws, tmp_path, atc_tmp)
    commit(topic, {"c.txt": "c\n"})
    code, payload, err = close(ws, environ, capsys, ws.root)
    assert outcomes(payload)[str(topic)][1].startswith("NOT_MERGED"), (payload, err)
    assert topic.is_dir()


def test_a_squash_commit_off_main_is_not_integrated(ws: Workspace, atc_tmp: Path, tmp_path: Path,
                                                    capsys: pytest.CaptureFixture[str]) -> None:
    topic, _tip, environ = squashed(ws, tmp_path, atc_tmp, on_main=False)
    code, _payload, err = close(ws, environ, capsys, ws.root)
    assert (code, err.split(" ", 2)[1].rstrip(":")) == (1, "NOT_INTEGRATED") and topic.is_dir()


def leave_directory(ws: Workspace, topic: Path) -> None:
    """Git unregisters the worktree but its directory stays behind, empty."""
    run_git(ws.repo, "worktree", "remove", "--force", "--force", str(topic))
    topic.mkdir()


@pytest.mark.parametrize("branch", ["merged", "gone"])
def test_the_empty_directory_git_left_is_removed_with_its_merged_branch(done, branch: str,
                                                                         capsys: pytest.CaptureFixture[str]) -> None:
    ws, topic, environ = done
    leave_directory(ws, topic)
    if branch == "gone":
        run_git(ws.repo, "branch", "-D", "claude+widget")
    code, payload, err = close(ws, environ, capsys, ws.root, "--check")
    assert code == 0 and outcomes(payload)[str(topic)][0] == "DELETE" and topic.is_dir(), (payload, err)
    code, payload, err = close(ws, environ, capsys, ws.root)
    assert code == 0 and outcomes(payload)[str(topic)][0] == "DELETED", (payload, err)
    assert not topic.exists() and run_git(ws.repo, "branch", "--list", "claude+widget") == ""


@pytest.mark.parametrize("shape, code_and_detail", [
    ("not-empty", "PATH_UNSAFE: unregistered"),
    ("file", "PATH_UNSAFE: the leftover is not a plain directory"),
    ("unmerged", "NOT_MERGED: branch claude+widget is not merged into main"),
])
def test_a_leftover_that_fails_a_condition_is_refused_and_kept(done, shape: str, code_and_detail: str,
                                                               capsys: pytest.CaptureFixture[str]) -> None:
    ws, topic, environ = done
    if shape == "unmerged":
        commit(topic, {"later.txt": "x\n"})
    leave_directory(ws, topic) if shape != "file" else run_git(ws.repo, "worktree", "remove", "--force", "--force",
                                                               str(topic))
    if shape == "not-empty":
        (topic / "left.txt").write_text("x", encoding="utf-8")
    if shape == "file":
        topic.write_text("x", encoding="utf-8")
    code, payload, err = close(ws, environ, capsys, ws.root)
    assert outcomes(payload)[str(topic)] == ("REFUSED", code_and_detail), (payload, err)
    assert topic.exists() and run_git(ws.repo, "branch", "--list", "claude+widget") != ""


def test_a_leftover_behind_a_reparse_point_is_refused(done, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    ws, topic, environ = done
    run_git(ws.repo, "worktree", "remove", "--force", "--force", str(topic))
    outside = tmp_path / "outside"
    outside.mkdir()
    _link(topic, outside)
    code, payload, err = close(ws, environ, capsys, ws.root)
    outcome, why = outcomes(payload)[str(topic)]
    assert (outcome, why.split(":")[0]) == ("REFUSED", "PATH_UNSAFE"), (payload, err)
    assert outside.is_dir()


def test_a_busy_leftover_keeps_the_branch(done, monkeypatch: pytest.MonkeyPatch,
                                          capsys: pytest.CaptureFixture[str]) -> None:
    ws, topic, environ = done
    leave_directory(ws, topic)
    real_rmdir = os.rmdir

    def busy(path, *args, **kwargs) -> None:
        if os.path.normcase(str(path)) != os.path.normcase(str(topic)):
            return real_rmdir(path, *args, **kwargs)
        raise PermissionError(13, "Access is denied", str(path))

    monkeypatch.setattr(hw.os, "rmdir", busy)
    code, payload, err = close(ws, environ, capsys, ws.root)
    outcome, why = outcomes(payload)[str(topic)]
    assert (outcome, why.split(":")[0]) == ("REFUSED", "PERMISSION_DENIED"), (payload, err)
    assert run_git(ws.repo, "branch", "--list", "claude+widget") != ""


def test_a_leftovers_branch_that_moves_after_the_check_is_kept(done, monkeypatch: pytest.MonkeyPatch,
                                                               capsys: pytest.CaptureFixture[str]) -> None:
    ws, topic, environ = done
    leave_directory(ws, topic)
    earlier = run_git(ws.repo, "rev-parse", "main~1")
    real_rmdir = os.rmdir

    def racing(path, *args, **kwargs) -> None:
        real_rmdir(path, *args, **kwargs)
        if os.path.normcase(str(path)) == os.path.normcase(str(topic)):
            run_git(ws.repo, "update-ref", "refs/heads/claude+widget", earlier)

    monkeypatch.setattr(hw.os, "rmdir", racing)
    code, payload, err = close(ws, environ, capsys, ws.root)
    found = outcomes(payload)
    assert code == 3 and found[str(topic)][0] == "DELETED", (payload, err)
    assert found["refs/heads/claude+widget"][0] == "REFUSED"
    assert run_git(ws.repo, "rev-parse", "refs/heads/claude+widget") == earlier


def _link(link: Path, target: Path) -> None:
    """A directory junction on Windows, a symbolic link elsewhere."""
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


@pytest.mark.parametrize("through", ["direct", "link"])
def test_a_scratch_whose_tree_lies_in_the_worktree_is_removed(done, atc_tmp: Path, tmp_path: Path, through: str,
                                                              capsys: pytest.CaptureFixture[str]) -> None:
    ws, topic, environ = done
    (topic / "sub").mkdir()
    base = topic
    if through == "link":
        base = tmp_path / "linked"
        _link(base, topic)
    (atc_tmp / "writer").mkdir()
    scratch.register(atc_tmp, atc_tmp / "writer", Path(str(base).upper() if os.name == "nt" else base) / "sub")
    code, payload, err = close(ws, environ, capsys, ws.root)
    assert code == 0, (payload, err)
    assert outcomes(payload)[str(atc_tmp / "writer")][0] == "DELETED" and (atc_tmp / "theirs").is_dir()


def _make_link(kind: str, link: Path, target: Path) -> None:
    """A junction (Windows only) or a directory symbolic link; a host that cannot make the kind skips the test."""
    link.parent.mkdir(parents=True, exist_ok=True)
    if kind == "junction":
        if os.name != "nt":
            pytest.skip("junctions exist only on Windows")
        _link(link, target)
        return
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError as error:
        pytest.skip(f"no symbolic links on this host: {error}")


def _fixture_links(kind: str, scratch_dir: Path) -> Path:
    """Links a test fixture leaves in a scratch, each pointing inside it, one level below another; the data they
    point at."""
    data = scratch_dir / "tree" / "fixture" / "data"
    data.mkdir(parents=True)
    (data / "keep.txt").write_text("inner", encoding="utf-8")
    _make_link(kind, scratch_dir / "tree" / "alias", scratch_dir / "tree" / "fixture")
    _make_link(kind, scratch_dir / "tree" / "fixture" / "deep" / "back", data)
    return data


@pytest.mark.parametrize("kind", ["junction", "symlink"])
def test_a_scratch_whose_links_all_point_inside_it_is_deleted_and_targets_outside_survive(
        done, atc_tmp: Path, tmp_path: Path, kind: str, capsys: pytest.CaptureFixture[str]) -> None:
    ws, _topic, environ = done
    mine = atc_tmp / "mine"
    _fixture_links(kind, mine)
    outside = tmp_path / "venv-target"
    outside.mkdir()
    (outside / "keep.txt").write_text("outside", encoding="utf-8")
    _make_link(kind, mine / ".venv", outside)
    code, payload, err = close(ws, environ, capsys, ws.root)
    assert code == 0, (payload, err)
    assert outcomes(payload)[str(mine)][0] == "DELETED" and not mine.exists()
    assert (outside / "keep.txt").read_text(encoding="utf-8") == "outside"


@pytest.mark.parametrize("kind", ["junction", "symlink"])
def test_a_scratch_with_a_link_out_of_it_is_refused_naming_that_link_and_nothing_is_touched(
        done, atc_tmp: Path, kind: str, capsys: pytest.CaptureFixture[str]) -> None:
    ws, _topic, environ = done
    mine = atc_tmp / "mine"
    data = _fixture_links(kind, mine)
    neighbour = atc_tmp / "mine2"
    neighbour.mkdir()
    (neighbour / "keep.txt").write_text("neighbour", encoding="utf-8")
    out = mine / "tree" / "out"
    _make_link(kind, out, neighbour)
    code, payload, err = close(ws, environ, capsys, ws.root)
    found = outcomes(payload)
    assert code == 3 and found[str(mine)] == ("REFUSED", "1 unexpected links"), (payload, err)
    assert found[str(out)][0] == "ANOMALY"
    assert [path for path, (outcome, _why) in found.items() if outcome == "ANOMALY"] == [str(out)]
    assert (neighbour / "keep.txt").read_text(encoding="utf-8") == "neighbour"
    assert (out / "keep.txt").is_file() and (mine / "tree" / "alias" / "data" / "keep.txt").is_file()
    assert (mine / "tree" / "fixture" / "deep" / "back" / "keep.txt").is_file()
    assert (data / "keep.txt").read_text(encoding="utf-8") == "inner"


def test_check_with_inner_links_lists_the_scratch_and_deletes_nothing(
        done, atc_tmp: Path, capsys: pytest.CaptureFixture[str]) -> None:
    ws, _topic, environ = done
    mine = atc_tmp / "mine"
    data = _fixture_links("junction" if os.name == "nt" else "symlink", mine)
    code, payload, err = close(ws, environ, capsys, ws.root, "--check")
    assert code == 0 and outcomes(payload)[str(mine)][0] == "DELETE", (payload, err)
    assert (mine / "tree" / "alias" / "data" / "keep.txt").is_file() and (data / "keep.txt").is_file()
    assert (mine / "tree" / "fixture" / "deep" / "back").exists()


def test_check_refuses_a_scratch_with_a_link_out_of_it_as_the_run_does_and_touches_nothing(
        done, atc_tmp: Path, capsys: pytest.CaptureFixture[str]) -> None:
    ws, _topic, environ = done
    mine = atc_tmp / "mine"
    data = _fixture_links("junction" if os.name == "nt" else "symlink", mine)
    neighbour = atc_tmp / "mine2"
    neighbour.mkdir()
    (neighbour / "keep.txt").write_text("neighbour", encoding="utf-8")
    out = mine / "tree" / "out"
    _make_link("junction" if os.name == "nt" else "symlink", out, neighbour)
    code, payload, err = close(ws, environ, capsys, ws.root, "--check")
    found = outcomes(payload)
    assert code == 1 and refused_item(payload) == "STOP", (payload, err)
    assert found[str(mine)] == ("REFUSED", "1 unexpected links") and found[str(out)][0] == "ANOMALY"
    assert (out / "keep.txt").is_file() and (data / "keep.txt").is_file()
    assert (mine / "tree" / "alias").exists() and (neighbour / "keep.txt").is_file()
    code, payload, _err = close(ws, environ, capsys, ws.root)
    assert code == 3 and outcomes(payload)[str(mine)] == ("REFUSED", "1 unexpected links")


def test_a_task_with_real_virtual_environments_closes(done, atc_tmp: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The environments `uv sync` leaves in the worktree and `atc test --sha` in a scratch: elsewhere than on Windows
    their `python` is a link to the interpreter, which is still there afterwards."""
    ws, topic, environ = done
    (ws.repo / ".git/info").mkdir(exist_ok=True)
    (ws.repo / ".git/info/exclude").write_text(".venv/\n", encoding="utf-8")
    made = [topic / ".venv", atc_tmp / "mine/tree/.venv"]
    for place in made:
        subprocess.run(["uv", "venv", "-q", "--no-project", "--python", sys.executable, str(place)], check=True, timeout=60)
        assert (place / "pyvenv.cfg").is_file()
        assert os.name == "nt" or (place / "bin/python").is_symlink()
    code, payload, err = close(ws, environ, capsys, ws.root)
    assert code == 0, (payload, err)
    assert not topic.exists() and not (atc_tmp / "mine").exists() and Path(sys.executable).is_file()


@pytest.mark.parametrize("arguments", [(), ("--check",)], ids=["run", "check"])
def test_a_link_that_keeps_the_worktree_is_named_before_its_refusal(
        done, tmp_path: Path, capsys: pytest.CaptureFixture[str], arguments: tuple[str, ...]) -> None:
    ws, topic, environ = done
    outside = tmp_path / "outside"
    outside.mkdir()
    (ws.repo / ".git/info").mkdir(exist_ok=True)
    (ws.repo / ".git/info/exclude").write_text("sub/\n", encoding="utf-8")
    (topic / "sub").mkdir()
    _link(topic / "sub/out", outside)
    _code, payload, _err = close(ws, environ, capsys, ws.root, "--check")
    items = [(item["verdict"], item["path"]) for item in payload["items"]]
    at = items.index(("REFUSED", str(topic)))
    assert items[at - 1] == ("ANOMALY", str(topic / "sub/out"))
    task_command.main(["close", TASK, "-v", *arguments], root=ws.root, environ=environ, cwd=str(ws.root))
    shown = [line.strip() for line in capsys.readouterr().out.splitlines()]
    lines = [close_out._relative_line(line, ws.root) for line in (
        f"ANOMALY {topic / 'sub/out'}", f"REFUSED {topic} (PATH_UNSAFE: reparse)")]
    at = shown.index(lines[1])
    assert shown[at - 1] == lines[0] and outside.is_dir() and topic.is_dir()


def ledger_reports(ws: Workspace) -> list[dict]:
    path = ws.repo / ".git" / "atc" / "integrations.jsonl"
    return [entry for entry in map(json.loads, path.read_text(encoding="utf-8").splitlines())
            if entry.get("kind") == "report"]


def test_kept_reports_write_no_ledger_line(ws: Workspace, atc_tmp: Path, tmp_path: Path,
                                           capsys: pytest.CaptureFixture[str]) -> None:
    topic = ws.worktree(ws.repo, "claude+kept", "claude+kept")
    tip = commit(topic, {f".atc/tasks/{TASK}.yaml": record(TASK, "claude+kept", keep=["reports"])})
    run_git(ws.repo, "merge", "-q", "--ff-only", "claude+kept")
    ws.integrate(ws.repo, task=TASK, candidate_sha=tip, records_only=False)
    reports = tmp_path / "home" / ".atc" / "reports"
    reports.mkdir(parents=True)
    (reports / f"{TASK}-x.md").write_text("r", encoding="utf-8")
    environ = {"CLAUDECODE": "1", "ATC_TMP": str(atc_tmp), "USERPROFILE": str(tmp_path / "home"),
               "HOME": str(tmp_path / "home")}
    code, payload, _err = close(ws, environ, capsys, ws.root)
    assert code == 0 and outcomes(payload)[str(reports / f"{TASK}-x.md")] == ("KEPT", "record keep")
    assert (reports / f"{TASK}-x.md").is_file() and ledger_reports(ws) == []


def test_close_prints_one_verdict_line(done, capsys: pytest.CaptureFixture[str]) -> None:
    ws, _topic, environ = done
    assert task_command.main(["close", TASK], root=ws.root, environ=environ, cwd=str(ws.root)) == 0
    assert capsys.readouterr().out.splitlines() == [f"CLOSED {TASK}: 4 deleted; left: none"]


def test_each_deleted_report_but_a_writer_report_leaves_a_summary_line(
        done, capsys: pytest.CaptureFixture[str]) -> None:
    ws, _topic, environ = done
    reports = Path(environ["HOME"]) / ".atc" / "reports"
    writer = reports / f"{TASK}-1a2b3c4.md"
    writer.write_text("step report, tip 1a2b3c4\n", encoding="utf-8")
    (reports / f"{TASK}-1a2b3c4-review.md").write_text("\n# CONDITIONAL PASS at 1a2b3c4\n", encoding="utf-8")
    code, payload, err = close(ws, environ, capsys, ws.root, "--check")
    assert code == 0 and outcomes(payload)[str(writer)] == ("DELETE", "writer report, no ledger line"), (payload, err)
    code, payload, err = close(ws, environ, capsys, ws.root)
    assert code == 0, err
    assert outcomes(payload)[str(writer)][0] == "DELETED" and not writer.exists()
    rows = {entry["file"]: entry for entry in ledger_reports(ws)}
    assert set(rows) == {f"{TASK}-abc.md", f"{TASK}-abc-review.md", f"{TASK}-1a2b3c4-review.md"}
    assert (rows[f"{TASK}-1a2b3c4-review.md"]["role"], rows[f"{TASK}-1a2b3c4-review.md"]["sha"],
            rows[f"{TASK}-1a2b3c4-review.md"]["verdict"]) == ("reviewer", "1a2b3c4", "CONDITIONAL PASS")
    assert (rows[f"{TASK}-abc.md"]["role"], rows[f"{TASK}-abc.md"]["sha"]) == ("unknown", None)
    assert all(entry["task"] == TASK and "candidate_sha" not in entry for entry in rows.values())
    assert [entry["task"] for entry in git_preflight.read_integrations(ws.repo)] == [TASK]


def test_a_report_the_ledger_cannot_take_is_kept(done, capsys: pytest.CaptureFixture[str],
                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    ws, _topic, environ = done

    def refuse(*_args: object) -> None:
        raise OSError("read-only")
    monkeypatch.setattr(close_out, "record_report", refuse)
    code, payload, _err = close(ws, environ, capsys, ws.root)
    reports = Path(environ["HOME"]) / ".atc" / "reports"
    assert code == 3 and outcomes(payload)[str(reports / f"{TASK}-abc.md")] == ("REFUSED", "read-only")
    assert (reports / f"{TASK}-abc.md").exists()


@pytest.mark.parametrize(("line", "verdict"), [
    ("# ATC-0026 review: PASS at 1a2b3c4", "PASS"), ("CONDITIONAL PASS: rebase first", "CONDITIONAL PASS"),
    ("FAIL - two findings", "FAIL"), ("PASSED every test", None), ("NO PASS yet; FAIL", "FAIL"), ("NOT PASS", None),
    ("", None), ("## Verdict", None),
    ("CONDITIONAL-PASS", "CONDITIONAL PASS"), ("CONDITIONAL_PASS at abc1234", "CONDITIONAL PASS"),
    ("Conditional PASS", "CONDITIONAL PASS"), ("conditional pass: rebase first", "CONDITIONAL PASS"),
    ("pass", "PASS"), ("Fail - one finding", "FAIL"), ("**CONDITIONAL PASS**", "CONDITIONAL PASS"),
    ("PASS (conditional)", "CONDITIONAL PASS"), ("PASS, conditional on a rebase", "CONDITIONAL PASS"),
    ("PASS, not conditional", "PASS"), ("PASS; FAIL if conditional", "PASS"),
    ("NOT CONDITIONAL PASS; FAIL", "FAIL"), ("Not a PASS", None), ("not yet PASS; FAIL", "FAIL"),
    ("NO findings, PASS", "PASS"), ("pass-through review: FAIL", "FAIL")])
def test_the_verdict_is_a_whole_word_of_the_first_line(line: str, verdict: str | None) -> None:
    assert close_out.verdict_of(line) == verdict


def test_a_scratch_registered_to_one_task_refuses_another(atc_tmp: Path, tmp_path: Path) -> None:
    scratch.register(atc_tmp, atc_tmp / "s", tmp_path)
    scratch.register(atc_tmp, atc_tmp / "s", tmp_path, task=TASK)
    scratch.register(atc_tmp, atc_tmp / "s", tmp_path, task=TASK)
    with pytest.raises(Refusal) as refused:
        scratch.register(atc_tmp, atc_tmp / "s", tmp_path, task="DEMO-0009")
    assert refused.value.token == "SCRATCH_TASK_MISMATCH" and refused.value.code == 9
    [row] = scratch.registered(atc_tmp)
    assert row.task == TASK


def test_check_lists_unregistered_entries_named_for_the_task_for_consent_and_keeps_them(
        done, atc_tmp: Path, capsys: pytest.CaptureFixture[str]) -> None:
    ws, topic, environ = done
    for name in (f"{TASK.lower()}-review", TASK, f"{TASK}0", "DEMO-0002-review", "demo0001-probe", "DEMO_0001",
                 "DEMO_00010", f"{TASK}-1abc"):
        (atc_tmp / name / "bt").mkdir(parents=True)
    for name in (f"{TASK}-file (1).txt", f"{TASK}1.txt"):
        (atc_tmp / name).write_text("x", encoding="utf-8")
    code, payload, err = close(ws, environ, capsys, ws.root, "--check")
    consent = sorted(item["path"] for item in payload["items"] if item["verdict"] == "CONSENT")
    assert code == 0, (payload, err)
    assert consent == sorted(str(atc_tmp / name) for name in (
        TASK, f"{TASK.lower()}-review", "demo0001-probe", "DEMO_0001", f"{TASK}-1abc",
        f"{TASK}-file (1).txt"))
    assert outcomes(payload)[str(atc_tmp / "mine")][0] == "DELETE"
    assert payload["counts"]["consent"] == 6
    code, payload, err = close(ws, environ, capsys, ws.root)
    assert code == 0 and payload["counts"]["consent"] == 6, (payload, err)
    assert sorted(payload["left"]["unregistered"]) == consent and (atc_tmp / f"{TASK}-file (1).txt").is_file()
    assert (atc_tmp / f"{TASK.lower()}-review").is_dir() and (atc_tmp / TASK).is_dir()
    assert not (atc_tmp / "mine").exists()


def test_the_consent_list_leaves_out_the_scratches_close_out_takes(atc_tmp: Path) -> None:
    for name in (f"{TASK}-mine", f"{TASK}-other"):
        (atc_tmp / name).mkdir()
    assert close_out.unregistered_entries(atc_tmp, TASK, [str(atc_tmp / f"{TASK}-mine")]) == [
        atc_tmp / f"{TASK}-other"]


@pytest.mark.parametrize(("line", "parts"), [
    ("CONSENT C:/a b/DEMO-0208-log (1).txt (named for the task; why)", ("C:/a b/DEMO-0208-log (1).txt", "named for the task; why)")),
    ("REFUSED C:/a b/x (error: denied (5))", ("C:/a b/x", "error: denied (5))")),
    ("DELETED C:/a b/x", ("C:/a b/x", "")),
])
def test_an_item_line_splits_at_the_parenthesis_its_end_closes(line: str, parts: tuple[str, str]) -> None:
    assert close_out._parts(line) == (line.split(" ")[0], *parts)


def test_a_report_the_close_does_not_delete_needs_consent_and_stays(done, capsys: pytest.CaptureFixture[str]) -> None:
    ws, _topic, environ = done
    reports = Path(environ["HOME"]) / ".atc" / "reports"
    other = reports / f"{TASK}-real-run.json"
    for path in (other, reports / f"{TASK}1.json"):
        path.write_text("{}", encoding="utf-8")
    for argv in (["--check"], []):
        code, payload, err = close(ws, environ, capsys, ws.root, *argv)
        assert code == 0, (payload, err)
        assert [item["path"] for item in payload["items"] if item["verdict"] == "CONSENT"] == [str(other)]
    assert other.is_file() and not (reports / f"{TASK}-abc.md").exists()
    assert payload["left"]["unregistered"] == [str(other)] and payload["left"]["reports"] == []
