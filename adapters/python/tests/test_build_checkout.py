"""`atc checkout` (src/atc_cli/scripts/build_checkout.py, docs/WORKFLOW.md § Build trees) and `atc hook`."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

import atc_cli
import build_checkout
import close_out
import git_history
import json_fields
import pretooluse_hook
from atc_testkit import locations, scratch

pytestmark = pytest.mark.integration


def git(repo: Path, *args: str) -> str:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@example.com", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, env=env,
                          check=True).stdout.strip()


def commit(repo: Path, name: str, text: str) -> str:
    (repo / name).write_text(text, encoding="utf-8", newline="\n")
    git(repo, "add", "--", name)
    git(repo, "commit", "-q", "-m", name)
    return git(repo, "rev-parse", "HEAD")


class Ws:
    def __init__(self, root: Path, project: Path, on_main: str, off_main: str) -> None:
        self.root, self.project, self.on_main, self.off_main = root, project, on_main, off_main

    def run(self, *args: str) -> int:
        environ = {key: value for key, value in os.environ.items() if key != "ATC_ROOT"}
        return build_checkout.main(list(args), root=self.root, environ=environ)

    def tmp(self) -> Path:
        return locations.locate(dict(os.environ)).tmp


def built_project(built: Path) -> tuple[str, str]:
    """Project demo's repository: two commits on main and one on a side branch; returns the commit on main and the
    commit off it."""
    project = built / "projects" / "demo"
    project.mkdir(parents=True)
    git(project, "init", "-q", "-b", "main")
    commit(project, "AGENTS.md", "# demo\n\n## Task records\n\n- Task prefix: DEMO\n")
    commit(project, "a.txt", "one\n")
    on_main = commit(project, "a.txt", "two\n")
    git(project, "switch", "-q", "-c", "side")
    off_main = commit(project, "b.txt", "side\n")
    git(project, "switch", "-q", "main")
    return on_main, off_main


@pytest.fixture()
def ws(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch,
       atc_tmp: Path) -> Ws:
    """A workspace with project demo: two commits on main and one on a side branch. Its ``<tmp>`` is the test's own,
    so a scratch it names is no other test's, also where the session's ``<tmp>`` is the platform's, shared by all
    workers."""
    monkeypatch.delenv("ATC_ROOT", raising=False)
    root = tmp_path / "workspace"
    on_main, off_main = git_history.copied(tmp_path_factory, "build-checkout-project", root, built_project)
    (root / "workspace.yaml").write_text(
        f"version: 1\nworkspace_root: '{root}'\ngovernance_source: example/governance\nprojects:\n"
        "  demo:\n    repo: projects/demo\n    worktrees: worktrees/demo\n    state: state/demo-data\n",
        encoding="utf-8")
    return Ws(root, root / "projects" / "demo", on_main, off_main)


def registered(ws: Ws, path: Path) -> bool:
    return any(locations.same_path(row.scratch, path) for row in scratch.registered(ws.tmp()))


def test_a_build_worktree_is_detached_locked_registered_then_removed(ws: Ws,
                                                                     capsys: pytest.CaptureFixture[str]) -> None:
    assert ws.run("demo", ws.on_main[:7]) == 0
    path = ws.root / "worktrees" / "demo" / f"build+{ws.on_main[:7]}"
    assert capsys.readouterr().out.strip().split(maxsplit=2) == ["CHECKOUT", ws.on_main, str(path)]
    assert git(path, "rev-parse", "HEAD") == ws.on_main
    assert git(path, "branch", "--show-current") == ""
    assert "locked" in git(ws.project, "worktree", "list", "--porcelain")
    assert registered(ws, path)

    assert ws.run("demo", ws.on_main, "--json") == 0
    assert json.loads(capsys.readouterr().out)["verdict"] == "CURRENT"

    assert ws.run("demo", ws.on_main, "--remove") == 0
    assert capsys.readouterr().out.startswith("REMOVED ")
    assert not path.exists() and not registered(ws, path)
    assert ws.run("demo", ws.on_main, "--remove") == 0
    assert capsys.readouterr().out.startswith("ABSENT ")


def test_an_exported_build_tree_holds_the_files_and_is_removed(ws: Ws, capsys: pytest.CaptureFixture[str]) -> None:
    assert ws.run("demo", ws.on_main, "--no-git") == 0
    verdict, _, tree = capsys.readouterr().out.strip().split(maxsplit=2)
    assert verdict == "CHECKOUT"
    assert (Path(tree) / "a.txt").read_text(encoding="utf-8") == "two\n"
    assert not (Path(tree) / ".git").exists()
    assert registered(ws, Path(tree).parent)
    assert ws.run("demo", ws.on_main, "--no-git") == 0
    assert capsys.readouterr().out.startswith("CURRENT ")
    assert ws.run("demo", ws.on_main, "--no-git", "--remove") == 0
    assert not Path(tree).parent.exists() and not registered(ws, Path(tree).parent)


def test_a_commit_off_main_and_an_occupied_path_stop(ws: Ws, capsys: pytest.CaptureFixture[str]) -> None:
    assert ws.run("demo", ws.off_main) == 1
    assert capsys.readouterr().err.startswith("STOP NOT_ON_MAIN")
    assert ws.run("demo", "xyz") == 2
    assert capsys.readouterr().err.startswith("ERROR SHA_INVALID")
    occupied = ws.root / "worktrees" / "demo" / f"build+{ws.on_main[:7]}"
    occupied.mkdir(parents=True)
    (occupied / "keep.txt").write_text("mine\n", encoding="utf-8")
    assert ws.run("demo", ws.on_main) == 1
    assert capsys.readouterr().err.startswith("STOP PATH_OCCUPIED")
    assert ws.run("demo", ws.on_main, "--remove") == 1
    assert (occupied / "keep.txt").is_file()


TASK = "DEMO-0001"


@pytest.fixture()
def tip(ws: Ws) -> str:
    """The tip of branch `side` after a commit of the record of DEMO-0001, which binds `side`."""
    git(ws.project, "switch", "-q", "side")
    (ws.project / ".atc" / "tasks").mkdir(parents=True)
    found = commit(ws.project, f".atc/tasks/{TASK}.yaml", f"task_id: {TASK}\ntitle: demo\nbranch: side\n")
    git(ws.project, "switch", "-q", "main")
    return found


def task_row(ws: Ws, place: Path) -> scratch.Row | None:
    return next((row for row in scratch.registered(ws.tmp()) if locations.same_path(row.scratch, place)), None)


@pytest.mark.parametrize("form", [[], ["--no-git"]], ids=["worktree", "export"])
def test_a_hex_named_branch_does_not_stand_in_for_a_sha(ws: Ws, form: list[str],
                                                         capsys: pytest.CaptureFixture[str]) -> None:
    git(ws.project, "branch", "deadbee", ws.on_main)
    assert ws.run("demo", "deadbee", *form) == 1
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err.startswith("STOP SHA_NOT_FOUND: SHA deadbee names no commit of ")
    assert not (ws.root / "worktrees").exists() and scratch.registered(ws.tmp()) == []
    assert len(git(ws.project, "worktree", "list").splitlines()) == 1


def test_a_task_export_is_registered_to_the_task_and_removed(
        ws: Ws, tip: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert ws.run("demo", tip, "--no-git", "--task", TASK) == 0
    verdict, commit_out, tree = capsys.readouterr().out.strip().split(maxsplit=2)
    place = Path(tree).parent
    assert (verdict, commit_out, Path(tree).name, place.name) == ("CHECKOUT", tip, "tree", f"{TASK}-{tip[:7]}")
    assert (Path(tree) / "b.txt").read_text(encoding="utf-8") == "side\n"
    assert not (Path(tree) / ".git").exists()
    row = task_row(ws, place)
    assert row is not None and (row.task, row.commit, row.project) == (TASK, tip, "demo")
    assert close_out.task_scratches(ws.tmp(), TASK, None) == [row.scratch]

    assert ws.run("demo", tip, "--no-git", "--task", TASK) == 0
    assert capsys.readouterr().out.startswith("CURRENT ")
    assert ws.run("demo", tip, "--no-git", "--task", TASK, "--remove") == 0
    assert capsys.readouterr().out.startswith("REMOVED ")
    assert not place.exists() and task_row(ws, place) is None
    assert ws.run("demo", tip, "--no-git", "--task", TASK, "--remove") == 0
    assert capsys.readouterr().out.startswith("ABSENT ")


def test_a_current_task_export_registers_its_missing_line(
        ws: Ws, tip: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert ws.run("demo", tip, "--no-git", "--task", TASK) == 0
    place = Path(capsys.readouterr().out.strip().split(maxsplit=2)[2]).parent
    scratch.unregister(ws.tmp(), str(place))
    assert ws.run("demo", tip, "--no-git", "--task", TASK) == 0
    assert capsys.readouterr().out.startswith("CURRENT ")
    row = task_row(ws, place)
    assert row is not None and row.task == TASK


def test_a_task_export_in_a_scratch_of_another_task_is_refused(
        ws: Ws, tip: str, capsys: pytest.CaptureFixture[str]) -> None:
    place = ws.tmp() / f"{TASK}-{tip[:7]}"
    (place / "tree").mkdir(parents=True)
    scratch.register(ws.tmp(), place, place / "tree", task="DEMO-0009")
    assert ws.run("demo", tip, "--no-git", "--task", TASK) == 9
    assert capsys.readouterr().err.startswith("STOP SCRATCH_TASK_MISMATCH: ")
    row = task_row(ws, place)
    assert row is not None and row.task == "DEMO-0009"


@pytest.mark.parametrize("form", [[], ["--no-git"], ["--remove"]], ids=["worktree", "export", "remove"])
def test_an_unsuitable_tmp_refuses_the_checkout_with_exit_9(
        ws: Ws, form: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("ATC_TMP", "relative")
    detail = "ATC_TMP is not absolute: relative" + locations.UNSUITABLE_FIX
    assert ws.run("demo", ws.on_main, *form) == 9
    hint = "set ATC_TMP as the line above says"
    err = f"STOP ATC_TMP_UNSUITABLE: {detail}\nhint: {hint}\n"
    assert capsys.readouterr() == ("", err)
    assert ws.run("demo", ws.on_main, *form, "--json") == 9
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {
        "verdict": "REFUSED", "hint": hint,
        "refusal": {"verdict": "REFUSED", "reason": "ATC_TMP_UNSUITABLE", "detail": detail, "hint": hint}}
    assert captured.err == err
    assert not (ws.root / "worktrees").exists() and len(git(ws.project, "worktree", "list").splitlines()) == 1


def test_a_task_export_takes_a_commit_on_main(
        ws: Ws, tip: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert ws.run("demo", ws.on_main, "--no-git", "--task", TASK) == 0
    verdict, _, tree = capsys.readouterr().out.strip().split(maxsplit=2)
    row = task_row(ws, Path(tree).parent)
    assert verdict == "CHECKOUT" and row is not None and row.task == TASK


def test_a_task_export_refuses_a_commit_off_the_task(
        ws: Ws, tip: str, capsys: pytest.CaptureFixture[str]) -> None:
    git(ws.project, "switch", "-q", "-c", "other")
    other = commit(ws.project, "c.txt", "other\n")
    git(ws.project, "switch", "-q", "main")
    assert ws.run("demo", other, "--no-git", "--task", TASK) == 1
    assert capsys.readouterr().err.startswith("STOP NOT_ON_TASK")
    assert not (ws.tmp() / f"{TASK}-{other[:7]}").exists()


def test_a_task_export_refuses_an_unknown_or_malformed_task(
        ws: Ws, tip: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert ws.run("demo", ws.on_main, "--no-git", "--task", "DEMO-0002") == 2
    assert capsys.readouterr().err.startswith("ERROR UNKNOWN_TASK")
    assert ws.run("demo", ws.on_main, "--no-git", "--task", "demo-1") == 2
    assert capsys.readouterr().err.startswith("ERROR TASK_INVALID")


def test_task_requires_no_git(ws: Ws, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        ws.run("demo", ws.on_main, "--task", TASK)
    assert stopped.value.code == 2
    assert "--task requires --no-git" in capsys.readouterr().err


def test_the_json_names_the_task(
        ws: Ws, tip: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert ws.run("demo", tip, "--no-git", "--task", TASK, "--json") == 0
    result = json.loads(capsys.readouterr().out)
    json_fields.held("checkout", result)
    assert result["task_id"] == TASK
    assert ws.run("demo", ws.on_main, "--no-git", "--json") == 0
    assert json.loads(capsys.readouterr().out)["task_id"] is None
    assert ws.run("demo", ws.on_main, "--no-git", "--remove") == 0


@pytest.mark.parametrize("form", [[], ["--no-git"]], ids=["worktree", "export"])
def test_the_json_names_the_tree_made_and_removed(ws: Ws, form: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    def printed(*argv: str) -> dict:
        assert ws.run("demo", ws.on_main, *form, *argv, "--json") == 0
        result = json.loads(capsys.readouterr().out)
        json_fields.held("checkout", result)
        return result
    made = printed()
    assert (Path(made["tree"]) / "a.txt").is_file()
    removed = printed("--remove")
    assert (removed["verdict"], removed["tree"]) == ("REMOVED", made["tree"]) and not Path(made["tree"]).exists()
    assert printed("--remove") == {**removed, "verdict": "ABSENT"}


def test_an_unknown_project_stops(ws: Ws, capsys: pytest.CaptureFixture[str]) -> None:
    assert ws.run("nope", ws.on_main) == 2
    assert capsys.readouterr().err.startswith("ERROR UNKNOWN_PROJECT nope")


def test_atc_hook_runs_the_engine_outside_any_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ATC_ROOT", raising=False)
    monkeypatch.chdir(tmp_path)
    seen: list[list[str]] = []
    monkeypatch.setattr(pretooluse_hook, "main", lambda argv: seen.append(argv) or 0)
    assert atc_cli.main(["hook", "--harness", "codex"]) == 0
    assert seen == [["--harness", "codex"]]
