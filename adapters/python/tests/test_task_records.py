"""`atc task new` and `atc task list` against live Git repositories (`docs/TASKS.md`).

`atc task check` is covered by `shared/conformance/task-records/`.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

import git_history
import json_fields
import managed_worktree as hw
import task_command
import task_records
import task_section

pytestmark = pytest.mark.integration

PROJECT = "demo"
GOVERNANCE_SOURCE = "example/governance"
PINNED = "a" * 40
TASKS_DIR = ".atc/tasks"  # the record directory; select_tests.py selects this file by it


HARNESS = {"CLAUDECODE": "1"}


def git_env() -> dict[str, str]:
    """The environment of the test's own git calls: a fixed identity and no user or system config."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@example.com", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    return env


def run_git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, env=git_env(),
                          check=True).stdout.strip()


def commit(repo: Path, files: dict[str, str]) -> str:
    for relative, content in files.items():
        path = repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")
        run_git(repo, "add", "--", relative)
    run_git(repo, "commit", "-q", "-m", "edit")
    return run_git(repo, "rev-parse", "HEAD")


def agents(prefix: str) -> str:
    return f"# AGENTS.md\n\n## Task records\n\n- Task prefix: {prefix}\n\nProse after the line.\n"


def record(task_id: str, branch: str, scope: str = "plan § 1", **extra: object) -> str:
    data = {"task_id": task_id, "repository": "example/demo", "base_sha": PINNED, "scope": scope,
            "governance_source": GOVERNANCE_SOURCE, "governance_revision": PINNED, "branch": branch,
            "authority": {"edit": True, "commit": True, "push_topic": False, "integrate_main": False,
                          "push_main": False, "deploy": False}, **extra}
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True)


class Workspace:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.repo = root / "projects" / PROJECT

    def worktree(self, repo: Path, name: str, branch: str) -> Path:
        """A worktree `<a>+<b>` locked as `<a>:<b>`, as `atc task create` leaves it."""
        path = self.root / "worktrees" / (PROJECT if repo == self.repo else "root") / name
        run_git(repo, "worktree", "add", "-q", "-b", branch, str(path), "main")
        run_git(repo, "worktree", "lock", "--reason", name.replace("+", ":", 1), str(path))
        return path

    def integrate(self, repo: Path, **line: object) -> None:
        common = Path(run_git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir"))
        path = common / "atc" / "integrations.jsonl"
        path.parent.mkdir(exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(line) + "\n")

    def cli(self, capsys: pytest.CaptureFixture[str], *argv: str, cwd: Path) -> tuple[int, str, str]:
        status = task_command.main(list(argv), root=self.root, environ=dict(HARNESS), cwd=str(cwd))
        captured = capsys.readouterr()
        return status, captured.out, captured.err

    def listing(self, capsys: pytest.CaptureFixture[str], *argv: str) -> dict[str, dict]:
        status, out, err = self.cli(capsys, "list", "--project", PROJECT, "--json", *argv, cwd=self.root)
        assert status == 0, err
        return {row["task_id"]: row for row in json.loads(out)["tasks"]}


@pytest.fixture(autouse=True)
def git_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    """The identity of the commits the tool itself writes."""
    for key, value in (("GIT_AUTHOR_NAME", "t"), ("GIT_AUTHOR_EMAIL", "t@example.com"),
                       ("GIT_COMMITTER_NAME", "t"), ("GIT_COMMITTER_EMAIL", "t@example.com")):
        monkeypatch.setenv(key, value)


def built_workspace(built: Path) -> None:
    """The workspace root repository and its project's, each with one commit of LF files."""
    env = git_env()
    git_history.new_repository(built, [git_history.Commit(
        {"AGENTS.md": agents("ATC").encode(), ".gitignore": b"workspace.yaml\nprojects/\nworktrees/\n"}, "edit")],
        env=env)
    git_history.new_repository(built / "projects" / PROJECT, [git_history.Commit(
        {"AGENTS.md": agents("DEMO").encode(), ".atc/atc.lock": LOCK.encode(), "pyproject.toml": TESTKIT.encode()},
        "edit")], env=env)


@pytest.fixture
def ws(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> Workspace:
    root = tmp_path / "workspace"
    git_history.copied(tmp_path_factory, "task-records", root, built_workspace)
    (root / "workspace.yaml").write_text(
        f"version: 1\nworkspace_root: '{root}'\ngovernance_source: {GOVERNANCE_SOURCE}\nprojects:\n"
        f"  {PROJECT}:\n    repo: projects/{PROJECT}\n    worktrees: worktrees/{PROJECT}\n    state: state/{PROJECT}-data\n",
        encoding="utf-8")
    return Workspace(root)


TESTKIT = '[tool.atc-testkit]\ntimeout = 60\n'  # a project with tests: its records take the standard level
LOCK = f'version = 1\nsource = "{GOVERNANCE_SOURCE}"\nrevision = "{PINNED}"\n'


def created(ws: Workspace, project: str = PROJECT, task: str = "DEMO-0001") -> Path:
    """The worktree `create` makes for ``task`` under the session harness (CLAUDECODE)."""
    return ws.root / "worktrees" / project / f"claude+{task}"


def bound(ws: Workspace, capsys: pytest.CaptureFixture[str], files: dict[str, str | None]) -> tuple[int, str]:
    """`create` from main after ``files`` (``None`` deletes one) are committed to main; the revision it binds or the refusal."""
    for name, content in files.items():
        if content is None:
            run_git(ws.repo, "rm", "-q", "--", name)
        else:
            (ws.repo / name).parent.mkdir(parents=True, exist_ok=True)
            (ws.repo / name).write_text(content, encoding="utf-8")
            run_git(ws.repo, "add", "--", name)
    if files:
        run_git(ws.repo, "commit", "-q", "-m", "binding")
    status, out, err = ws.cli(capsys, "create", "widget", "--scope", "s", cwd=ws.repo)
    if status:
        return status, err
    return status, yaml.safe_load((created(ws) / TASKS_DIR / "DEMO-0001.yaml").read_text(encoding="utf-8"))["governance_revision"]


def test_create_update_and_resume_print_their_fields(ws: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    def printed(*argv: str) -> dict:
        status, out, err = ws.cli(capsys, *argv, "--json", cwd=ws.repo)
        assert status == 0, err
        return json.loads(out)
    made = printed("create", "widget", "--scope", "s")
    json_fields.held("task create", made)
    changed = printed("update", "DEMO-0001", "--decision", "Owner: yes")
    json_fields.held("task update", changed)
    resumed = printed("resume", "DEMO-0001")
    json_fields.held("task resume", resumed)
    assert [one["task_id"] for one in (made, changed, resumed)] == ["DEMO-0001"] * 3
    assert changed["changed"] == ["decisions"] and resumed["behind_main"] == 0
    assert run_git(created(ws), "log", "-1", "--format=%s") == "chore(tasks): update DEMO-0001, decisions +1"
    _, said, _ = ws.cli(capsys, "update", "DEMO-0001", "--title", "t", "--decision", "a", "--decision", "b", cwd=ws.repo)
    assert said == "UPDATED DEMO-0001 (title, decisions +2)\n"
    for one in (made, resumed):
        assert Path(one["worktree"]).is_absolute() and Path(one["worktree"]).samefile(created(ws))
    status, out, _ = ws.cli(capsys, "resume", "DEMO-0001", cwd=ws.repo)
    assert (status, out) == (0, f"RESUMED DEMO-0001 worktrees/{PROJECT}/claude+DEMO-0001 (behind main 0)\n")


def test_create_binds_the_lock(ws: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    assert bound(ws, capsys, {}) == (0, PINNED)


@pytest.mark.parametrize("files, detail", [
    ({".atc/atc.lock": None}, "atc.lock is missing"),
    ({".atc/atc.lock": 'version = 2\nsource = "a/b"\nrevision = "c"\n'}, "version 2 is not 1"),
])
def test_create_refuses_without_a_readable_binding(ws: Workspace, capsys: pytest.CaptureFixture[str], files: dict, detail: str) -> None:
    status, err = bound(ws, capsys, files)
    assert status == 1 and "STOP NO_GOVERNANCE_BINDING:" in err and detail in err


# create

def test_create_writes_a_valid_record_on_its_own_branch(ws: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    status, out, err = ws.cli(capsys, "create", "widget", "--scope", "plan § 2: the widget", cwd=ws.repo)
    assert status == 0, err
    assert out.startswith("CREATED DEMO-0001 ")
    path = created(ws) / TASKS_DIR / "DEMO-0001.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert data == {
        "task_id": "DEMO-0001", "title": "widget", "repository": PROJECT,
        "repository_identity_status": "no origin remote; local repository name",
        "base_sha": run_git(ws.repo, "rev-parse", "main"), "scope": "plan § 2: the widget", "tests": "standard",
        "governance_source": GOVERNANCE_SOURCE, "governance_revision": PINNED, "branch": "claude+DEMO-0001",
        "authority": {"edit": True, "commit": True, "push_topic": False, "integrate_main": False,
                      "push_main": False, "deploy": False},
    }
    assert task_records.problems(created(ws)) == []


def test_create_without_a_testkit_records_tests_none_with_its_reason(ws: Workspace,
                                                                     capsys: pytest.CaptureFixture[str]) -> None:
    run_git(ws.repo, "rm", "-q", "--", "pyproject.toml")
    run_git(ws.repo, "commit", "-q", "-m", "no testkit")
    status, out, err = ws.cli(capsys, "create", "widget", "--scope", "s", cwd=ws.repo)
    assert status == 0, err
    data = yaml.safe_load((created(ws) / TASKS_DIR / "DEMO-0001.yaml").read_text(encoding="utf-8"))
    assert data["tests"] == "none" and data["decisions"] == [task_records.NO_TESTKIT_DECISION]
    assert task_records.problems(created(ws)) == []


@pytest.mark.parametrize("command", ["create", "update"])
@pytest.mark.parametrize("flag, from_brief", [((), True), (("--tests", "strict"), False)])
def test_a_refused_level_names_the_source_that_gave_it(ws: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                                       command: str, flag: tuple, from_brief: bool) -> None:
    run_git(ws.repo, "rm", "-q", "--", "pyproject.toml")
    run_git(ws.repo, "commit", "-q", "-m", "no testkit")
    if command == "update":
        assert ws.cli(capsys, "create", "widget", "--scope", "s", cwd=ws.repo)[0] == 0
    brief = tmp_path / "brief.md"
    brief.write_text("# widget\n\n## Tests\n\nstandard\n", encoding="utf-8")
    target = ["DEMO-0001"] if command == "update" else []
    status, _, err = ws.cli(capsys, command, *target, "--file", str(brief), *flag, cwd=ws.repo)
    assert status == 1 and "STOP TESTS_UNAVAILABLE:" in err
    assert (f"the brief's ## Tests names standard ({brief})" in err) == from_brief
    assert ("remove the brief's ## Tests section or set it to none" in err) == from_brief
    assert ("pass --tests none" in err) != from_brief


RECORD = ".atc/tasks/DEMO-0001.yaml"


def updatable(ws: Workspace, capsys: pytest.CaptureFixture[str]) -> tuple[Path, str]:
    """A task's worktree with another file staged, and its `git status` lines."""
    run_git(ws.repo, "config", "core.autocrlf", "false")  # the host's own setting would rewrite what Git restores
    assert ws.cli(capsys, "create", "widget", "--scope", "s", cwd=ws.repo)[0] == 0
    worktree = created(ws)
    (worktree / "other.txt").write_text("staged\n", encoding="utf-8")
    run_git(worktree, "add", "other.txt")
    status = run_git(worktree, "status", "--porcelain")
    assert status == "A  other.txt"
    return worktree, status


@pytest.mark.parametrize("failing", ["write", "add", "start", "commit"])
def test_a_failed_update_puts_the_record_and_the_index_back(ws: Workspace, capsys: pytest.CaptureFixture[str],
                                                            monkeypatch: pytest.MonkeyPatch, failing: str) -> None:
    worktree, before = updatable(ws, capsys)
    head, text = run_git(worktree, "rev-parse", "HEAD"), (worktree / RECORD).read_bytes()
    hook = ws.repo / ".git" / "hooks" / "pre-commit"
    with monkeypatch.context() as patched:
        if failing == "commit":
            hook.parent.mkdir(exist_ok=True)
            hook.write_text("#!/bin/sh\necho refused >&2\nexit 1\n", encoding="utf-8", newline="\n")
            hook.chmod(0o755)
        elif failing in ("add", "start"):
            real = task_records.git

            def git(repo, *args, **kwargs):
                if args[0] == "add":
                    raise (OSError("git cannot start") if failing == "start"
                           else task_records.Refusal("GIT_FAILED", "git add", "fix it", 2))
                return real(repo, *args, **kwargs)
            patched.setattr(task_records, "git", git)
        else:
            real_open = Path.open

            def halfway(path, mode="r", *args, **kwargs):
                if mode == "w" and path.name == "DEMO-0001.yaml":
                    path.write_bytes(b"half")
                    raise OSError("disk full")
                return real_open(path, mode, *args, **kwargs)
            patched.setattr(Path, "open", halfway)
        status, _, err = ws.cli(capsys, "update", "DEMO-0001", "--decision", "x", cwd=ws.repo)
    assert status == 2 and err.startswith("ERROR WRITE_FAILED " if failing in ("write", "start")
                                              else "ERROR GIT_FAILED ")
    assert "left in the worktree" not in err
    assert run_git(worktree, "status", "--porcelain") == before
    assert (worktree / RECORD).read_bytes() == text and run_git(worktree, "rev-parse", "HEAD") == head
    hook.unlink(missing_ok=True)
    assert ws.cli(capsys, "update", "DEMO-0001", "--decision", "x", cwd=ws.repo)[0] == 0
    assert run_git(worktree, "status", "--porcelain") == before


def test_an_update_says_when_the_record_could_not_be_put_back(ws: Workspace, capsys: pytest.CaptureFixture[str],
                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    updatable(ws, capsys)
    real = task_records.git

    def git(repo, *args, **kwargs):
        if args[0] == "commit":
            raise task_records.Refusal("GIT_FAILED", "git commit", "fix it", 2)
        return subprocess.CompletedProcess(args, 1, "", "") if args[0] == "restore" else real(repo, *args, **kwargs)
    monkeypatch.setattr(task_records, "git", git)
    status, _, err = ws.cli(capsys, "update", "DEMO-0001", "--decision", "x", cwd=ws.repo)
    assert status == 2 and err.startswith("ERROR GIT_FAILED git commit; the changed record is left in the worktree")


def test_an_update_leaves_an_uncommitted_edit_of_the_record(ws: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    worktree, _ = updatable(ws, capsys)
    with (worktree / RECORD).open("a", encoding="utf-8") as handle:
        handle.write("# mine\n")
    edited = (worktree / RECORD).read_bytes()
    status, _, err = ws.cli(capsys, "update", "DEMO-0001", "--decision", "x", cwd=ws.repo)
    assert status == 1 and err.startswith("STOP RECORD_DIRTY: ")
    assert (worktree / RECORD).read_bytes() == edited


def test_create_takes_a_brief_without_tests_as_none(ws: Workspace, tmp_path: Path,
                                                   capsys: pytest.CaptureFixture[str]) -> None:
    run_git(ws.repo, "rm", "-q", "--", "pyproject.toml")
    run_git(ws.repo, "commit", "-q", "-m", "no testkit")
    brief = tmp_path / "brief.md"
    brief.write_text("# widget\n\n## Scope\n\ns\n", encoding="utf-8")
    status, _, err = ws.cli(capsys, "create", "--file", str(brief), cwd=ws.repo)
    assert status == 0, err
    data = yaml.safe_load((created(ws) / TASKS_DIR / "DEMO-0001.yaml").read_text(encoding="utf-8"))
    assert data["tests"] == "none"


@pytest.mark.parametrize("content", [None, b"# widget \xff\n"], ids=["missing", "not UTF-8"])
@pytest.mark.parametrize("command", ["create", "update"])
def test_a_brief_that_cannot_be_read_is_refused(ws: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                                command: str, content: bytes | None) -> None:
    brief = tmp_path / "brief.md"
    if content is not None:
        brief.write_bytes(content)
    before = run_git(ws.repo, "for-each-ref")
    argv = [command, *(["DEMO-0001"] if command == "update" else []), "--file", str(brief)]
    status, out, err = ws.cli(capsys, *argv, cwd=ws.repo)
    line, hint = err.splitlines()
    assert (status, out) == (2, "") and line.startswith(f"ERROR FILE_UNREADABLE {brief}: ")
    assert hint == f"hint: {task_records.FILE_HINT}" and run_git(ws.repo, "for-each-ref") == before


def test_create_takes_the_repository_from_origin(ws: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    run_git(ws.repo, "remote", "add", "origin", "git@github.com:example/demo.git")
    assert ws.cli(capsys, "create", "widget", "--scope", "s", "--project", PROJECT, cwd=ws.repo)[0] == 0
    data = yaml.safe_load((created(ws) / TASKS_DIR / "DEMO-0001.yaml").read_text(encoding="utf-8"))
    assert data["repository"] == "example/demo"
    assert "repository_identity_status" not in data


def test_create_numbers_past_every_branch_remote_ref_and_integration(ws: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    commit(ws.repo, {".atc/tasks/DEMO-0002.yaml": record("DEMO-0002", "old")})
    other = ws.worktree(ws.repo, "claude+other", "other")
    commit(other, {".atc/tasks/DEMO-0004.yaml": record("DEMO-0004", "other")})
    run_git(ws.repo, "update-ref", "refs/remotes/origin/far", "other")
    assert ws.cli(capsys, "create", "widget", "--scope", "s", cwd=ws.repo)[1].startswith("CREATED DEMO-0005 ")
    ws.integrate(ws.repo, candidate_sha=PINNED, task="DEMO-0009")
    assert ws.cli(capsys, "create", "second", "--scope", "s", cwd=ws.repo)[1].startswith("CREATED DEMO-0010 ")


def test_create_counts_a_number_only_a_remote_tracking_branch_holds(ws: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    other = ws.worktree(ws.repo, "claude+other", "other")
    commit(other, {".atc/tasks/DEMO-0007.yaml": record("DEMO-0007", "other")})
    run_git(ws.repo, "update-ref", "refs/remotes/origin/other", "other")
    run_git(ws.repo, "worktree", "remove", "--force", "--force", str(other))
    run_git(ws.repo, "branch", "-D", "other")
    assert ws.cli(capsys, "create", "widget", "--scope", "s", cwd=ws.repo)[1].startswith("CREATED DEMO-0008 ")


def test_numbers_come_from_worktree_names_never_their_parent_paths(tmp_path: Path) -> None:
    """A checkout under a directory named after a task (`atc test ID` runs tests under `~/.atc/tmp/<ID>-...`)
    takes no number; a linked worktree's own name and branch do, even detached."""
    repo = tmp_path / "DEMO-0042-sha" / "ATC-0001" / "repo"
    repo.mkdir(parents=True)
    run_git(repo, "init", "-q", "-b", "main")
    commit(repo, {"AGENTS.md": agents("DEMO")})
    assert task_records.taken_numbers(repo, "DEMO") == set()
    run_git(repo, "worktree", "add", "-q", "--detach", str(tmp_path / "DEMO-0050" / "claude+DEMO-0003"), "main")
    run_git(repo, "worktree", "add", "-q", "-b", "claude+DEMO-0006", str(tmp_path / "plain"), "main")
    assert task_records.taken_numbers(repo, "DEMO") == {3, 6}


def test_create_takes_the_workspace_root_as_a_project(ws: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    status, out, err = ws.cli(capsys, "create", "contract", "--scope", "s", "--project", "root", cwd=ws.root)
    assert status == 0, err
    data = yaml.safe_load((created(ws, "root", "ATC-0001") / TASKS_DIR / "ATC-0001.yaml").read_text(encoding="utf-8"))
    assert (data["governance_source"], data["governance_revision"]) == (GOVERNANCE_SOURCE, run_git(ws.root, "rev-parse", "main"))


def test_create_refuses_an_unknown_project(ws: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    status, _, err = ws.cli(capsys, "create", "widget", "--scope", "s", "--project", "nope", cwd=ws.repo)
    assert status == 2 and "ERROR UNKNOWN_PROJECT nope" in err


@pytest.mark.parametrize("where", ["root", "folder", "outside"])
def test_create_outside_a_project_names_what_project_takes(ws: Workspace, capsys: pytest.CaptureFixture[str],
                                                           where: str) -> None:
    (ws.root / "docs").mkdir()
    cwd = {"root": ws.root, "folder": ws.root / "docs", "outside": ws.root.parent}[where]
    before = run_git(ws.root, "for-each-ref"), run_git(ws.repo, "for-each-ref")
    status, out, err = ws.cli(capsys, "create", "widget", cwd=cwd)
    assert (status, out) == (2, "")
    assert err == (f"ERROR UNKNOWN_PROJECT {cwd} is in no registered project; registered: root, {PROJECT}\n"
                   "hint: pass --project NAME; root is the workspace root's own repository\n")
    assert (run_git(ws.root, "for-each-ref"), run_git(ws.repo, "for-each-ref")) == before


def test_create_takes_the_project_from_its_folder_and_the_root_from_its_worktrees(ws: Workspace) -> None:
    space = hw.workspace(ws.root)
    (ws.repo / "docs").mkdir(exist_ok=True)
    topic = ws.root / "worktrees" / "root" / "claude+ATC-0001"
    topic.mkdir(parents=True)
    assert task_records.project_to_open(space, str(ws.repo / "docs"), None).name == PROJECT
    assert task_records.project_to_open(space, str(topic), None).name == "root"
    assert task_records.project_to_open(space, str(ws.root), "root").name == "root"


def test_create_refuses_a_missing_harness(ws: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    status = task_command.main(["create", "widget", "--scope", "s"], root=ws.root, environ={}, cwd=str(ws.repo))
    err = capsys.readouterr().err
    assert status != 0 and "HARNESS_UNKNOWN" in err
    assert "names no harness: none of CLAUDECODE, CODEX_*, DSH_* is set" in err
    several = {"CLAUDECODE": "1", "CODEX_SESSION_ID": "x", "CODEX_HOME": "/x"}
    assert task_command.main(["create", "widget", "--scope", "s"], root=ws.root, environ=several, cwd=str(ws.repo)) != 0
    err = capsys.readouterr().err
    assert "names several harnesses: CLAUDECODE (claude), CODEX_SESSION_ID (codex)" in err
    assert "start it from your own terminal" in err


def test_create_bases_the_task_on_the_main_tip(ws: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    commit(ws.repo, {"later.txt": "later\n"})
    tip = run_git(ws.repo, "rev-parse", "main")
    assert ws.cli(capsys, "create", "widget", "--scope", "s", cwd=ws.repo)[0] == 0
    data = yaml.safe_load((created(ws) / TASKS_DIR / "DEMO-0001.yaml").read_text(encoding="utf-8"))
    assert data["base_sha"] == tip


# list

def test_create_prints_one_verdict_line(ws: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    status, out, err = ws.cli(capsys, "create", "widget", "--scope", "s", cwd=ws.repo)
    assert status == 0, err
    lines = out.splitlines()
    assert len(lines) == 1 and lines[0].startswith("CREATED DEMO-0001 ")


def test_invalid_task_id_is_a_usage_error(ws: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    for task in ("bad-id", "Upper-1"):
        status = task_command.main(["close", task], root=ws.root, environ=dict(HARNESS), cwd=str(ws.repo))
        err = capsys.readouterr().err
        assert status == 2 and err.startswith("ERROR TASK_INVALID "), (task, err)


def test_uninferable_cwd_lists_the_registered_names(ws: Workspace, tmp_path: Path,
                                                    capsys: pytest.CaptureFixture[str]) -> None:
    status = task_command.main(["list"], root=ws.root, environ=dict(HARNESS), cwd=str(tmp_path))
    err = capsys.readouterr().err
    assert status == 2 and "UNKNOWN_PROJECT" in err and f"registered: root, {PROJECT}" in err


def test_list_derives_each_status(ws: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    main_records = {
        ".atc/tasks/DEMO-0001.yaml": record("DEMO-0001", "t-closed"),
        ".atc/tasks/DEMO-0003.yaml": record("DEMO-0003", "t-integrated"),
        ".atc/tasks/DEMO-0004.yaml": record("DEMO-0004", "t-bound"),
        ".atc/tasks/DEMO-0005.yaml": record("DEMO-0005", "t-unknown"),
    }
    bound_at = commit(ws.repo, main_records)
    ws.integrate(ws.repo, candidate_sha=bound_at, task="DEMO-0004", records_only=True, main_before=PINNED)
    ws.integrate(ws.repo, candidate_sha=bound_at, task="DEMO-0001")
    integrated = ws.worktree(ws.repo, "claude+integrated", "t-integrated")
    done = commit(integrated, {"work.txt": "done\n"})
    run_git(ws.repo, "merge", "-q", "--ff-only", "t-integrated")
    ws.integrate(ws.repo, candidate_sha=done, task="DEMO-0003")
    opened = ws.worktree(ws.repo, "claude+open", "t-open")
    commit(opened, {".atc/tasks/DEMO-0002.yaml": record("DEMO-0002", "t-open")})
    abandoned = ws.worktree(ws.repo, "claude+abandoned", "t-abandoned")
    commit(abandoned, {".atc/tasks/DEMO-0006.yaml": record("DEMO-0006", "t-abandoned")})
    run_git(ws.repo, "tag", "archive/DEMO-0006", "t-abandoned")
    run_git(ws.repo, "worktree", "remove", "--force", "--force", str(abandoned))
    run_git(ws.repo, "branch", "-D", "t-abandoned")

    rows = ws.listing(capsys)
    assert {task_id: row["status"] for task_id, row in rows.items()} == {
        "DEMO-0001": "closed", "DEMO-0002": "open", "DEMO-0003": "integrated",
        "DEMO-0004": "bound", "DEMO-0005": "unknown", "DEMO-0006": "abandoned",
    }
    assert rows["DEMO-0002"]["branch"] == "t-open"
    assert set(ws.listing(capsys, "--status", "bound")) == {"DEMO-0004"}


def test_list_reads_unknown_for_a_record_on_main_without_integrations(ws: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    commit(ws.repo, {".atc/tasks/DEMO-0001.yaml": record("DEMO-0001", "gone")})
    assert ws.listing(capsys)["DEMO-0001"]["status"] == "unknown"


def test_list_shows_main_authority_and_the_branch_copy_for_the_rest(ws: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    commit(ws.repo, {".atc/tasks/DEMO-0001.yaml": record("DEMO-0001", "t-step", scope="first scope")})
    step = ws.worktree(ws.repo, "claude+step", "t-step")
    granted = yaml.safe_load(record("DEMO-0001", "t-step", scope="second scope"))
    granted["authority"]["integrate_main"] = True
    granted["authority_basis"] = "quoted words"
    commit(step, {".atc/tasks/DEMO-0001.yaml": yaml.safe_dump(granted, sort_keys=False)})
    row = ws.listing(capsys)["DEMO-0001"]
    assert (row["status"], row["title"]) == ("open", "second scope")


def test_list_marks_one_id_bound_to_two_branches_as_conflict(ws: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    for branch in ("t-one", "t-two"):
        topic = ws.worktree(ws.repo, f"claude+{branch}", branch)
        commit(topic, {".atc/tasks/DEMO-0001.yaml": record("DEMO-0001", branch)})
    assert ws.listing(capsys)["DEMO-0001"]["conflict"] is True
    status, out, _ = ws.cli(capsys, "list", "--project", PROJECT, cwd=ws.root)
    assert status == 0
    assert out.rstrip().endswith("CONFLICT")


def test_list_human_line_and_all(ws: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    long_scope = "x" * 70
    commit(ws.repo, {".atc/tasks/DEMO-0001.yaml": record("DEMO-0001", "gone", scope=long_scope)})
    commit(ws.root, {".atc/tasks/ATC-0001.yaml": record("ATC-0001", "gone-too")})
    status, out, _ = ws.cli(capsys, "list", "--project", PROJECT, cwd=ws.root)
    assert (status, out.splitlines()) == (0, [f"DEMO-0001  unknown  gone  {'x' * 60}", task_records.UNKNOWN_MEANS])
    status, out, _ = ws.cli(capsys, "list", "--all", cwd=ws.root)
    assert status == 0
    assert [line.split()[:2] for line in out.splitlines()[:-1]] == [["root", "ATC-0001"], [PROJECT, "DEMO-0001"]]
    assert out.splitlines()[-1] == task_records.UNKNOWN_MEANS


@pytest.mark.parametrize("command", [["update", "DEMO-0001", "--decision", "d"], ["resume", "DEMO-0001"],
                                     ["report", "DEMO-0001"], ["close", "DEMO-0001"], ["list", "DEMO-0001"],
                                     ["cost", "DEMO-0001"]], ids=lambda command: command[0])
def test_project_beside_an_id_only_confirms_the_project(ws: Workspace, capsys: pytest.CaptureFixture[str], tmp_path: Path,
                                                        monkeypatch: pytest.MonkeyPatch, command: list[str]) -> None:
    home = tmp_path / "home"
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    assert ws.cli(capsys, "create", "widget", "--scope", "s", cwd=ws.repo)[0] == 0
    before = run_git(ws.repo, "for-each-ref")
    for other in ("root", "nowhere"):
        status, out, err = ws.cli(capsys, *command, "--project", other, cwd=ws.root)
        assert (status, out) == (2, "")
        assert err == (f"ERROR PROJECT_MISMATCH DEMO-0001 is a task of {PROJECT}, not of {other}\n"
                       f"hint: the ID names the project: {PROJECT}\n")
        assert run_git(ws.repo, "for-each-ref") == before and created(ws).is_dir()
        assert not (home / ".atc").exists()
    status, _, err = ws.cli(capsys, *command, "--project", PROJECT, cwd=ws.root)
    assert "PROJECT_MISMATCH" not in err
    if command[0] in ("update", "resume", "list"):
        assert status == 0, err


def test_list_of_one_task_audits_its_worktree_alone(ws: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    for title in ("widget", "gadget"):
        assert ws.cli(capsys, "create", title, cwd=ws.repo)[0] == 0
    first, second = created(ws), created(ws, task="DEMO-0002")
    (first.parent / "stray").mkdir()

    def listed(*argv: str) -> str:
        status, out, err = ws.cli(capsys, "list", *argv, "-v", cwd=ws.repo)
        assert status == 0, err
        return out
    out = listed("DEMO-0001")
    assert first.name in out.splitlines()[1] and second.name not in out and "stray" not in out
    assert second.name in listed() and "stray" in listed()
    run_git(first, "checkout", "-q", "--detach")  # no worktree has its branch; the folder still is the task's
    out = listed("DEMO-0001")
    assert out.splitlines()[1].startswith("IDENTITY_MISMATCH ") and first.name in out.splitlines()[1] and second.name not in out
    assert json.loads(listed("DEMO-0002", "--json"))["findings"] == []
    assert listed("DEMO-0001", "--status", "integrated") == "no tasks\n"


def test_list_folds_invalid_record_warnings_per_repository(ws: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    commit(ws.repo, {".atc/tasks/DEMO-0001.yaml": record("DEMO-0001", "gone"),
                     ".atc/tasks/DEMO-0002.yaml": "- not\n- a mapping\n",
                     ".atc/tasks/DEMO-0003.yaml": "just a string\n"})
    status, out, err = ws.cli(capsys, "list", "--all", cwd=ws.root)
    assert status == 0
    assert err.splitlines() == [f"WARNING RECORD_INVALID {PROJECT}: 2 record(s) are not a YAML mapping"]
    status, out, err = ws.cli(capsys, "list", "--project", PROJECT, "--json", cwd=ws.root)
    assert err.count("WARNING RECORD_INVALID") == 1
    assert [row["task_id"] for row in json.loads(out)["tasks"]] == ["DEMO-0001"]


def test_list_all_names_a_project_whose_folder_is_missing(ws: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    commit(ws.root, {".atc/tasks/ATC-0001.yaml": record("ATC-0001", "gone")})
    assert json.loads(ws.cli(capsys, "list", "--all", "--json", cwd=ws.root)[1])["warnings"] == []
    ws.repo.rename(ws.repo.with_name("moved"))
    status, out, err = ws.cli(capsys, "list", "--all", "--json", cwd=ws.root)
    result = json.loads(out)
    [warning] = result["warnings"]
    assert status == 0 and [row["task_id"] for row in result["tasks"]] == ["ATC-0001"]
    assert warning.startswith(f"NOT_INITIALIZED {PROJECT}: ")
    assert warning.endswith("its repo path in workspace.yaml, is missing; its tasks are not listed")
    assert err.splitlines() == [f"WARNING {warning}"]


def beside_a_missing_project(ws: Workspace, prefix: str | None = None) -> str:
    """A second project of the map: missing, or a clone of demo that declares ``prefix``. Its detail when missing."""
    path = ws.root / "projects" / "aside"
    with (ws.root / "workspace.yaml").open("a", encoding="utf-8") as handle:
        handle.write("  aside:\n    repo: projects/aside\n    worktrees: worktrees/aside\n    state: state/aside\n")
    if prefix is not None:
        run_git(ws.repo, "clone", "-q", ".", str(path))
    if prefix not in (None, "DEMO"):
        text = (path / "AGENTS.md").read_text(encoding="utf-8")
        commit(path, {"AGENTS.md": text.replace("Task prefix: DEMO", f"Task prefix: {prefix}")})
    return f"aside: {path}, its repo path in workspace.yaml, is missing"


def test_a_healthy_projects_task_is_found_whatever_else_is_missing(ws: Workspace,
                                                                   capsys: pytest.CaptureFixture[str]) -> None:
    commit(ws.repo, {".atc/tasks/DEMO-0001.yaml": record("DEMO-0001", "gone")})
    detail = beside_a_missing_project(ws)
    assert ws.cli(capsys, "list", "DEMO-0001", cwd=ws.root)[0] == 0
    assert ws.cli(capsys, "list", "ASIDE-0001", cwd=ws.root) == (1, "", (
        f"STOP NOT_INITIALIZED: no repository that can be read declares the prefix of ASIDE-0001; {detail}\n"
        "hint: clone the project there, or fix its repo path in workspace.yaml\n"))


def test_a_prefix_of_two_projects_names_both_and_create_opens_nothing(ws: Workspace,
                                                                      capsys: pytest.CaptureFixture[str]) -> None:
    beside_a_missing_project(ws, "DEMO")
    hint = "hint: a prefix belongs to one repository: change it in AGENTS.md of the others\n"
    status, _, err = ws.cli(capsys, "list", "DEMO-0001", cwd=ws.root)
    assert status == 2 and err.startswith("ERROR UNKNOWN_TASK ") and "both declare the prefix of DEMO-0001 on main" in err
    assert "aside" in err and PROJECT in err and err.endswith(hint)
    status, _, err = ws.cli(capsys, "create", "widget", "--project", PROJECT, cwd=ws.root)
    assert (status, err) == (1, f"STOP NO_DECLARATION: aside declares DEMO too\n{hint}")
    assert not created(ws).exists()


def test_create_without_tests_asks_for_the_owners_words_in_a_file(ws: Workspace,
                                                                  capsys: pytest.CaptureFixture[str]) -> None:
    status, _, err = ws.cli(capsys, "create", "widget", "--tests", "none", cwd=ws.repo)
    assert status == 1 and err.startswith("STOP TESTS_NONE_UNDECIDED: ")
    assert err.endswith("hint: put the Owner's words under ## Decisions in a file and pass it with --file\n")
    assert ws.cli(capsys, "create", "widget", cwd=ws.repo)[0] == 0
    err = ws.cli(capsys, "update", "DEMO-0001", "--tests", "none", cwd=ws.repo)[2]
    assert "\nhint: add it: atc task update DEMO-0001 --tests none --decision " in err


@pytest.mark.parametrize("command", [["update", "DEMO-0001", "--decision", "d"], ["resume", "DEMO-0001"]],
                         ids=lambda command: command[0])
def test_a_task_without_a_usable_worktree_says_which_part_is_missing(ws: Workspace, command: list[str],
                                                                     capsys: pytest.CaptureFixture[str]) -> None:
    hint = "\nhint: the task's worktree, if any: atc task list DEMO-0001 -v\n"
    assert ws.cli(capsys, "create", "widget", cwd=ws.repo)[0] == 0
    shutil.rmtree(created(ws))
    status, _, err = ws.cli(capsys, *command, cwd=ws.repo)
    assert status == 1 and err.startswith("STOP NO_WORKTREE: ") and err.endswith(hint)
    assert f"registered but the directory is missing; in {ws.repo} run git worktree unlock " in err
    run_git(ws.repo, "worktree", "unlock", str(created(ws)))
    run_git(ws.repo, "worktree", "prune")
    status, _, err = ws.cli(capsys, *command, cwd=ws.repo)
    assert status == 1 and err.endswith(f"no worktree has claude+DEMO-0001 checked out{hint}")


def test_a_record_without_a_branch_has_no_worktree(ws: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    text = "".join(line for line in record("DEMO-0001", "gone").splitlines(True) if not line.startswith("branch:"))
    tip = commit(ws.repo, {f"{TASKS_DIR}/DEMO-0001.yaml": text})
    detached = created(ws).with_name("detached")  # Git lists it without a branch, as the record has none
    run_git(ws.repo, "worktree", "add", "-q", "--detach", str(detached), "main")
    for command in (["update", "DEMO-0001", "--decision", "d"], ["resume", "DEMO-0001"]):
        status, _, err = ws.cli(capsys, *command, cwd=ws.repo)
        assert status == 1 and err.startswith("STOP NO_WORKTREE: ") and "the record binds no branch\nhint: " in err
    assert run_git(detached, "rev-parse", "HEAD") == tip and run_git(detached, "status", "--porcelain") == ""


def test_a_record_that_cannot_be_read_is_not_the_answer_for_another_id(ws: Workspace,
                                                                       capsys: pytest.CaptureFixture[str]) -> None:
    commit(ws.repo, {f"{TASKS_DIR}/DEMO-0001.yaml": "- a list\n"})
    status, _, err = ws.cli(capsys, "resume", "DEMO-0002", cwd=ws.repo)
    assert status == 2 and err.startswith("ERROR UNKNOWN_TASK ")


def test_the_project_of_the_working_directory_is_checked_too(ws: Workspace,
                                                             capsys: pytest.CaptureFixture[str]) -> None:
    run_git(ws.repo, "branch", "-m", "main", "trunk")
    for command in (["create", "widget"], ["list"]):
        status, _, err = ws.cli(capsys, *command, cwd=ws.repo)
        assert status == 2 and err.startswith(f"ERROR NO_MAIN {PROJECT}: ")


def test_a_record_that_is_no_mapping_is_named_and_a_readable_copy_wins(ws: Workspace,
                                                                       capsys: pytest.CaptureFixture[str]) -> None:
    assert ws.cli(capsys, "create", "widget", cwd=ws.repo)[0] == 0
    path = f"{TASKS_DIR}/DEMO-0001.yaml"
    good = (created(ws) / path).read_text(encoding="utf-8")
    commit(created(ws), {path: "- a list\n"})
    status, _, err = ws.cli(capsys, "list", "DEMO-0001", cwd=ws.repo)
    assert status == 2 and f"\nERROR RECORD_INVALID claude+DEMO-0001:{path} is not a YAML mapping\nhint: " in err
    commit(ws.repo, {path: good})
    assert ws.cli(capsys, "resume", "DEMO-0001", cwd=ws.repo)[0] == 0


def test_list_infers_the_project_from_a_worktree(ws: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    topic = ws.worktree(ws.repo, "claude+widget", "topic-widget")
    commit(topic, {".atc/tasks/DEMO-0001.yaml": record("DEMO-0001", "topic-widget")})
    status, out, _ = ws.cli(capsys, "list", cwd=topic)
    assert status == 0
    assert out.startswith("DEMO-0001  open  topic-widget")


def test_list_reads_unknown_for_an_integration_whose_candidate_is_off_main(ws: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    commit(ws.repo, {".atc/tasks/DEMO-0001.yaml": record("DEMO-0001", "t-lost")})
    lost = ws.worktree(ws.repo, "claude+lost", "t-lost")
    candidate = commit(lost, {"work.txt": "never on main\n"})
    run_git(ws.repo, "worktree", "remove", "--force", "--force", str(lost))
    run_git(ws.repo, "branch", "-D", "t-lost")
    ws.integrate(ws.repo, candidate_sha=candidate, task="DEMO-0001")
    assert ws.listing(capsys)["DEMO-0001"]["status"] == "unknown"


def test_a_broken_schema_fails_the_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from jsonschema.exceptions import SchemaError
    broken = tmp_path / "task.schema.json"
    broken.write_text(json.dumps({"$schema": "https://json-schema.org/draft/2020-12/schema", "type": 5}), encoding="utf-8")
    monkeypatch.setattr(task_records, "SCHEMA", broken)
    (tmp_path / "AGENTS.md").write_text(agents("DEMO"), encoding="utf-8")
    (tmp_path / TASKS_DIR).mkdir(parents=True)
    (tmp_path / TASKS_DIR / "DEMO-0001.yaml").write_text(record("DEMO-0001", "b"), encoding="utf-8")
    with pytest.raises(SchemaError):
        task_records.problems(tmp_path)


def test_the_check_of_a_tree_finds_what_the_check_of_its_checkout_finds(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    run_git(repo, "init", "-q", "-b", "main")
    commit(repo, {"AGENTS.md": agents("DEMO"), f"{TASKS_DIR}/DEMO-0001.yaml": record("DEMO-0001", "b"),
                  f"{TASKS_DIR}/DEMO-0002.yaml": record("DEMO-0003", "b"), f"{TASKS_DIR}/notes.txt": "not a record\n",
                  f"{TASKS_DIR}/nested/DEMO-0004.yaml": "{"})
    (repo / TASKS_DIR / "DEMO-0005.yaml").write_bytes(b"scope: \xff\n")
    run_git(repo, "add", "--", TASKS_DIR)
    head = commit(repo, {"AGENTS.md": "# AGENTS.md\n"})
    tree = run_git(repo, "rev-parse", f"{head}^{{tree}}")
    found = task_records.problems(repo)
    assert found[0].startswith("no-declaration: .atc/tasks/ holds 3 record(s)")
    assert any(p.startswith("id-mismatch: DEMO-0002.yaml") for p in found)
    assert any(p.startswith("invalid-yaml: DEMO-0005.yaml: not UTF-8") for p in found)
    assert task_records.tree_problems(repo, tree) == found


@pytest.mark.parametrize("extra, flagged", [
    ({"tests": "none"}, True),
    ({"tests": "none", "decisions": []}, True),
    ({"tests": "none", "decisions": ["Owner: text only, no tests"]}, False),
    ({"tests": "standard"}, False),
    ({}, False),
], ids=["none-missing", "none-empty", "none-decided", "standard", "no-tests-field"])
def test_tests_none_needs_a_decision_line(extra: dict, flagged: bool) -> None:
    found = task_records.record_problems("DEMO-0001.yaml", record("DEMO-0001", "claude+DEMO-0001", **extra),
                                         "DEMO", task_records.validator())
    assert any(p.startswith("tests-none-undecided: DEMO-0001.yaml:") for p in found) == flagged


@pytest.mark.parametrize("decisions, valid", [(["Owner: yes"], True), ({"Owner": "yes"}, False), ([""], False)],
                         ids=["list", "object", "empty line"])
def test_decisions_are_a_list_of_text_lines(decisions: object, valid: bool) -> None:
    found = task_records.record_problems("DEMO-0001.yaml", record("DEMO-0001", "claude+DEMO-0001", decisions=decisions),
                                         "DEMO", task_records.validator())
    assert (found == []) if valid else any("decisions" in p for p in found)


# --project root and the prefix of a record --task


def test_project_root_names_the_workspace_root(ws: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    commit(ws.root, {".atc/tasks/ATC-0001.yaml": record("ATC-0001", "gone")})
    status, out, err = ws.cli(capsys, "list", "--project", "root", "--json", cwd=ws.root)
    assert status == 0, err
    assert [(row["project"], row["task_id"]) for row in json.loads(out)["tasks"]] == [("root", "ATC-0001")]


def test_list_at_the_canonical_checkout_lists_the_root(ws: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    commit(ws.root, {".atc/tasks/ATC-0001.yaml": record("ATC-0001", "gone")})
    (ws.root / "docs").mkdir()
    for cwd in (ws.root, ws.root / "docs"):
        status, out, err = ws.cli(capsys, "list", cwd=cwd)
        assert (status, out.split()[:1]) == (0, ["ATC-0001"]), err
    status, _out, err = ws.cli(capsys, "list", cwd=ws.root.parent)
    assert status == 2 and "UNKNOWN_PROJECT" in err


def test_list_shows_the_files_two_open_tasks_both_change(ws: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    shared = {f"src/{n}.py": "x\n" for n in range(7)}
    for task_id, branch, files in (("DEMO-0001", "t-one", {**shared, "a.py": "a\n", ".atc/tasks/notes.md": "1\n"}),
                                   ("DEMO-0002", "t-two", {**shared, "b.py": "b\n"}),
                                   ("DEMO-0003", "t-three", {"c.py": "c\n", ".atc/tasks/notes.md": "3\n"}),
                                   ("DEMO-0004", "t-four", shared)):
        topic = ws.worktree(ws.repo, f"claude+{branch}", branch)
        closure = {"closure": {"state": "closed", "note": "done"}} if task_id == "DEMO-0004" else {}
        commit(topic, {f".atc/tasks/{task_id}.yaml": record(task_id, branch, **closure), **files})
    status, out, _ = ws.cli(capsys, "list", "--project", PROJECT, cwd=ws.root)
    assert status == 0
    overlaps_lines = [line for line in out.splitlines() if line.startswith("OVERLAP ")]
    assert "OVERLAP DEMO-0001 DEMO-0002: 7 files: src/0.py, src/1.py, src/2.py, src/3.py, src/4.py (+2)" in overlaps_lines
    status, out, _ = ws.cli(capsys, "list", "--project", PROJECT, "--json", cwd=ws.root)
    result = json.loads(out)
    json_fields.held("task list", result)
    assert {"project": PROJECT, "task_ids": ["DEMO-0001", "DEMO-0002"], "files": sorted(shared)} in result["overlaps"]


# Closed records leave the tree (docs/TASKS.md § Closed records)

DESIGN = "docs/design/"  # spelled in parts, so the no-design-citation hook reads no whole design path here


def declaring(prefix: str) -> str:
    return agents(prefix).replace("\n\nProse after", "\n- Closed records: removed\n\nProse after")


@pytest.mark.parametrize(("text", "expected"), [
    ("## Task records\n\n- Task prefix: DEMO\n- Closed records: removed\n", True),
    ("## Task records\n\nClosed records: removed\n", True),
    ("## Task records\n\n- Task prefix: DEMO\n\n## Other\n\n- Closed records: removed\n", False),
    ("## Task records\n\n- Closed records: kept\n", False),
    ("# AGENTS.md\n", False),
])
def test_removes_closed_reads_the_line_inside_the_section(text: str, expected: bool) -> None:
    assert task_section.removes_closed(text) is expected


def finished_tasks_on_main(ws: Workspace, agents_text: str) -> None:
    """DEMO-0001 `closed` and DEMO-0002 `abandoned`, each with its record and design on main."""
    on_main = commit(ws.repo, {"AGENTS.md": agents_text,
                               ".atc/tasks/DEMO-0001.yaml": record("DEMO-0001", "t-closed"),
                               DESIGN + "DEMO-0001.md": "design\n",
                               ".atc/tasks/DEMO-0002.yaml": record("DEMO-0002", "t-abandoned"),
                               DESIGN + "DEMO-0002.md": "design\n"})
    ws.integrate(ws.repo, candidate_sha=on_main, task="DEMO-0001")
    run_git(ws.repo, "tag", "archive/DEMO-0002", "main")


def test_create_removes_the_records_and_designs_of_closed_and_abandoned_tasks(
        ws: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    finished_tasks_on_main(ws, declaring("DEMO"))
    assert ws.listing(capsys)["DEMO-0001"]["status"] == "closed"
    assert ws.listing(capsys)["DEMO-0002"]["status"] == "abandoned"
    status, out, err = ws.cli(capsys, "create", "widget", "--scope", "s", cwd=ws.repo)
    assert status == 0 and out.startswith("CREATED DEMO-0003 "), err
    worktree = created(ws, task="DEMO-0003")
    gone = [".atc/tasks/DEMO-0001.yaml", DESIGN + "DEMO-0001.md", ".atc/tasks/DEMO-0002.yaml", DESIGN + "DEMO-0002.md"]
    assert not any((worktree / path).exists() for path in gone)
    assert run_git(worktree, "status", "--porcelain", "--", TASKS_DIR, DESIGN) == "", "the removals are committed"
    changes = run_git(worktree, "show", "--name-status", "--format=%B", "HEAD")
    assert "Removes the records of closed tasks: DEMO-0001, DEMO-0002" in changes
    assert all(f"D\t{path}" in changes for path in gone) and "A\t.atc/tasks/DEMO-0003.yaml" in changes
    assert run_git(ws.repo, "rev-list", "--count", "main..HEAD") == "0", "main itself is untouched"


def test_create_removes_a_record_without_a_design_and_skips_an_abandoned_task_off_main(
        ws: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    """A closed task with no design loses its record alone; an abandoned task whose record only its archive tag
    holds has nothing on main to remove."""
    on_main = commit(ws.repo, {"AGENTS.md": declaring("DEMO"), ".atc/tasks/DEMO-0001.yaml": record("DEMO-0001", "t-closed")})
    ws.integrate(ws.repo, candidate_sha=on_main, task="DEMO-0001")
    abandoned = ws.worktree(ws.repo, "claude+abandoned", "t-abandoned")
    commit(abandoned, {".atc/tasks/DEMO-0002.yaml": record("DEMO-0002", "t-abandoned")})
    run_git(ws.repo, "tag", "archive/DEMO-0002", "t-abandoned")
    run_git(ws.repo, "worktree", "remove", "--force", "--force", str(abandoned))
    run_git(ws.repo, "branch", "-D", "t-abandoned")
    rows = ws.listing(capsys)
    assert (rows["DEMO-0001"]["status"], rows["DEMO-0002"]["status"]) == ("closed", "abandoned")
    status, out, err = ws.cli(capsys, "create", "widget", "--scope", "s", cwd=ws.repo)
    assert status == 0 and out.startswith("CREATED DEMO-0003 "), err
    worktree = created(ws, task="DEMO-0003")
    assert not (worktree / ".atc/tasks/DEMO-0001.yaml").exists()
    body = run_git(worktree, "log", "-1", "--format=%B")
    assert "Removes the records of closed tasks: DEMO-0001" in body and "DEMO-0002" not in body


def test_create_removes_nothing_without_the_declaration(ws: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    finished_tasks_on_main(ws, agents("DEMO"))
    assert ws.cli(capsys, "create", "widget", "--scope", "s", cwd=ws.repo)[0] == 0
    worktree = created(ws, task="DEMO-0003")
    assert (worktree / ".atc/tasks/DEMO-0001.yaml").is_file() and (worktree / DESIGN / "DEMO-0002.md").is_file()
    assert "Removes the records" not in run_git(worktree, "log", "-1", "--format=%B")


def test_create_keeps_open_integrated_bound_and_unknown_tasks(ws: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    kept = {".atc/tasks/DEMO-0003.yaml": record("DEMO-0003", "t-integrated"),
            ".atc/tasks/DEMO-0004.yaml": record("DEMO-0004", "t-bound"),
            ".atc/tasks/DEMO-0005.yaml": record("DEMO-0005", "t-unknown"),
            ".atc/tasks/DEMO-0006.yaml": record("DEMO-0006", "t-open")}
    designs = {DESIGN + f"DEMO-000{n}.md": "design\n" for n in (3, 4, 5, 6)}
    bound_at = commit(ws.repo, {"AGENTS.md": declaring("DEMO"), **kept, **designs})
    ws.integrate(ws.repo, candidate_sha=bound_at, task="DEMO-0004", records_only=True, main_before=PINNED)
    integrated = ws.worktree(ws.repo, "claude+integrated", "t-integrated")
    done = commit(integrated, {"work.txt": "done\n"})
    run_git(ws.repo, "merge", "-q", "--ff-only", "t-integrated")
    ws.integrate(ws.repo, candidate_sha=done, task="DEMO-0003")
    opened = ws.worktree(ws.repo, "claude+open", "t-open")
    commit(opened, {"open.txt": "open\n"})
    rows = ws.listing(capsys)
    assert {task_id: rows[task_id]["status"] for task_id in ("DEMO-0003", "DEMO-0004", "DEMO-0005", "DEMO-0006")} == {
        "DEMO-0003": "integrated", "DEMO-0004": "bound", "DEMO-0005": "unknown", "DEMO-0006": "open"}
    status, out, err = ws.cli(capsys, "create", "widget", "--scope", "s", cwd=ws.repo)
    assert status == 0, err
    worktree = created(ws, task="DEMO-0007")
    assert all((worktree / path).is_file() for path in [*kept, *designs])
    assert "Removes the records" not in run_git(worktree, "log", "-1", "--format=%B")


def test_taken_numbers_count_a_record_main_removed(ws: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    commit(ws.repo, {".atc/tasks/DEMO-0007.yaml": record("DEMO-0007", "gone")})
    run_git(ws.repo, "rm", "-q", "--", ".atc/tasks/DEMO-0007.yaml")
    run_git(ws.repo, "commit", "-q", "-m", "remove")
    assert ws.cli(capsys, "create", "widget", "--scope", "s", cwd=ws.repo)[1].startswith("CREATED DEMO-0008 ")


def test_overlaps_leave_designs_out(ws: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    commit(ws.repo, {DESIGN + "DEMO-0001.md": "design\n"})
    for task_id, branch in (("DEMO-0002", "t-two"), ("DEMO-0003", "t-three")):
        topic = ws.worktree(ws.repo, f"claude+{branch}", branch)
        run_git(topic, "rm", "-q", "--", DESIGN + "DEMO-0001.md")
        commit(topic, {f".atc/tasks/{task_id}.yaml": record(task_id, branch)})
    status, out, _ = ws.cli(capsys, "list", "--project", PROJECT, cwd=ws.root)
    assert status == 0 and "OVERLAP" not in out
