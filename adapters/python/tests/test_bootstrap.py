from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

import bootstrap
import json_fields
import release_pin
import sync_project
import validate_workspace as validator
from test_tooling import VERIFICATION_SECTION, make_workspace, release_workspace, run_git, user_home, write  # noqa: F401  (user_home: autouse)


def identified(repo: Path) -> Path:
    """``repo`` with a Git identity of its own, which a sync commit needs."""
    run_git(repo, "config", "user.name", "t")
    run_git(repo, "config", "user.email", "t@example.invalid")
    return repo


def new_project(project: Path, agents: str = "") -> Path:
    """A project repository on main as `atc add` needs it: AGENTS.md and its verifier committed."""
    project.mkdir(parents=True, exist_ok=True)
    run_git(project, "init", "-q", "-b", "main")
    write(project / "AGENTS.md", agents or "# AGENTS.md\n\nIntro.\n\n## What this is\n\nA project.\n\n" + VERIFICATION_SECTION)
    write(project / "scripts/integration-verify.json", '["python", "-c", "pass"]\n')
    return committed(identified(project), "start")


def committed(repo: Path, message: str) -> Path:
    run_git(repo, "add", "-A")
    run_git(repo, "commit", "-q", "-m", message)
    return repo


def git_out(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


@pytest.fixture
def released(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A workspace `atc init` wrote, released on main with its map and directories untracked, as a user's are."""
    root, _ = make_workspace(tmp_path, tmp_path_factory, create_project=False)
    run_git(root, "rm", "-q", "--cached", "--ignore-unmatch", "workspace.yaml")
    write(root / ".git/info/exclude", "/workspace.yaml\n/worktrees/\n/state/\n")
    (root / "workspace.yaml").unlink()
    assert bootstrap.init(root, "owner/repo", force=False) == 0
    release_workspace(root)
    return root


@pytest.fixture
def remote(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A project `atc add --url` clones: a local repository, and a home whose Git configuration has an identity."""
    home = tmp_path / "git-home"
    write(home / ".gitconfig", "[user]\n\tname = t\n\temail = t@example.invalid\n")
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.setattr(bootstrap, "URL", re.compile("."))
    return new_project(tmp_path / "remote")


def test_init_writes_map_and_directories(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = tmp_path / "root"
    root.mkdir()
    assert bootstrap.init(root, "owner/repo", force=False) == 0
    data = yaml.safe_load((root / "workspace.yaml").read_text(encoding="utf-8"))
    assert data == {"version": 1, "governance_source": "owner/repo", "workspace_root": root.as_posix(),
                    "agent_write_roots": ["%TEMP%", "~/.claude", "~/.atc"], "projects": {}}
    example = (Path(__file__).resolve().parents[3] / "workspace.yaml.example").read_text(encoding="utf-8")
    assert f"\n\n{bootstrap.WRITE_ROOTS}\n" in example, "the block init writes is the example's"
    for name in ("projects", "worktrees", "state"):
        assert (root / name).is_dir()
    assert capsys.readouterr().out.startswith("INITIALIZED workspace.yaml (governance_source owner/repo)")


@pytest.mark.integration
def test_init_without_atc_on_path_names_the_first_install(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    """The first install is the Owner's `uv tool install` of the latest release tag on main from this checkout
    (docs/WORKFLOW.md § Installing a release); TAG when main has no release yet."""
    monkeypatch.setattr(bootstrap.shutil, "which", lambda name: None)
    root = tmp_path / "root"
    root.mkdir()
    source = root.resolve().as_uri()
    assert bootstrap.init(root, "owner/repo", force=False) == 0
    assert capsys.readouterr().out.splitlines()[-1] == (
        f"  put atc on PATH, from the Owner's terminal: "
        f'uv tool install --force --python {release_pin.PYTHON} "git+{source}@TAG#subdirectory=adapters/python"')
    run_git(root, "init", "-q", "-b", "main")
    write(root / "README.md", "x\n")
    run_git(root, "add", "-A")
    run_git(root, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "x")
    run_git(root, "tag", "v0.9.0")
    run_git(root, "tag", "v0.10.0")
    assert bootstrap.init(root, "owner/repo", force=True) == 0
    assert capsys.readouterr().out.splitlines()[-1] == (
        f"  put atc on PATH, from the Owner's terminal: "
        f'uv tool install --force --python {release_pin.PYTHON} "git+{source}@v0.10.0#subdirectory=adapters/python"')


def test_init_refuses_to_overwrite_without_force(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    assert bootstrap.init(root, "owner/repo", force=False) == 0
    assert bootstrap.init(root, "owner/other", force=False) == 1
    assert bootstrap.init(root, "owner/other", force=True) == 0
    assert "owner/other" in (root / "workspace.yaml").read_text(encoding="utf-8")


@pytest.mark.unit
@pytest.mark.parametrize("projects", ["projects: {}\n", "projects:\n", ""], ids=["empty", "bare", "absent"])
def test_init_force_rewrites_a_map_without_a_project(tmp_path: Path, projects: str) -> None:
    write(tmp_path / "workspace.yaml", f"version: 1\n{projects}")
    assert bootstrap.init(tmp_path, "owner/other", force=True) == 0
    assert "governance_source: owner/other" in (tmp_path / "workspace.yaml").read_text(encoding="utf-8")


@pytest.mark.unit
@pytest.mark.parametrize(("content", "first", "code"), [
    (b"projects:\n  b: {}\n  a: {}\n", "STOP PROJECTS_REGISTERED: {path} registers a, b; --force would drop them", 1),
    (b"projects: [\n", "ERROR MAP_INVALID {path}: not valid YAML", 2),
    (b"projects: [a]\n", "ERROR MAP_INVALID {path}: 'projects' must be a mapping", 2),
    (b"- a\n", "ERROR MAP_INVALID {path}: top level must be a mapping", 2),
    (b"projects: {}\n# \xff\n", "ERROR MAP_INVALID {path}: not UTF-8", 2),
], ids=["registered", "not YAML", "projects a list", "a list", "not UTF-8"])
def test_init_force_keeps_a_map_that_registers_or_cannot_be_read(
        tmp_path: Path, capsys: pytest.CaptureFixture[str], content: bytes, first: str, code: int) -> None:
    path = tmp_path / "workspace.yaml"
    path.write_bytes(content)
    assert bootstrap.init(tmp_path, "owner/other", force=True) == code
    line, hint = capsys.readouterr().err.splitlines()
    assert line.startswith(first.format(path=path)) and "move" in hint and "atc init" in hint
    assert path.read_bytes() == content and [p.name for p in tmp_path.iterdir()] == ["workspace.yaml"]


@pytest.mark.unit
@pytest.mark.parametrize("text", ["projects:\n\nskill_harnesses:\n  other: all\n",
                                  "projects:\n  old:\n    repo: projects/old\n\nskill_harnesses:\n  other: all\n",
                                  "skill_harnesses:\n  other: all\nprojects: {}\n", "projects:\n"],
                         ids=["bare", "one", "empty", "bare and last"])
def test_a_registration_lands_in_the_projects_section(tmp_path: Path, text: str) -> None:
    write(tmp_path / "workspace.yaml", text)
    _, changed = bootstrap.registration(tmp_path, "demo")
    before, after = yaml.safe_load(text), yaml.safe_load(changed)
    assert list(after["projects"]) == [*(before["projects"] or {}), "demo"]
    assert after["projects"]["demo"]["repo"] == "projects/demo"
    assert after.get("skill_harnesses") == before.get("skill_harnesses")


def test_init_without_remote_needs_explicit_source(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    assert bootstrap.init(root, None, force=False) == 2
    assert not (root / "workspace.yaml").exists()


@pytest.mark.integration
def test_add_prints_its_result_or_its_problems_as_one_object(released: Path, capsys: pytest.CaptureFixture[str],
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    project = new_project(released / "projects" / "second")
    with monkeypatch.context() as patched:
        patched.setattr(validator, "project_problems", lambda *_args, **_kwargs: ["one", "two"])
        capsys.readouterr()
        assert bootstrap.main(["add", "second", "--json"], root=released) != 0
        captured = capsys.readouterr()
        result = json.loads(captured.out)
        json_fields.held("add, refused with PROJECT_PROBLEMS", result)
        assert result["refusal"]["reason"] == "PROJECT_PROBLEMS" and result["problems"] == ["one", "two"]
        assert "PROBLEM one\nPROBLEM two\n" in captured.err and "project" not in result
    assert bootstrap.main(["add", "second", "--json"], root=released) == 0
    captured = capsys.readouterr()
    json_fields.held("add", json.loads(captured.out))
    assert json.loads(captured.out) == {
        "verdict": "ADDED", "project": "second", "repo": str(project.resolve()),
        "worktrees": str((released / "worktrees" / "second").resolve()),
        "state": str((released / "state" / "second-data").resolve())}
    assert captured.err.endswith("ADDED second projects/second\n")


def test_add_registers_onboards_and_validates(released: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = released
    project = new_project(root / "projects" / "second")

    assert bootstrap.add(root, "second", None, []) == 0
    assert capsys.readouterr().out.endswith("ADDED second projects/second\n")

    data = yaml.safe_load((root / "workspace.yaml").read_text(encoding="utf-8"))
    assert data["projects"]["second"] == {"repo": "projects/second", "worktrees": "worktrees/second", "state": "state/second-data"}
    assert (root / "worktrees" / "second").is_dir()
    assert (root / "state" / "second-data").is_dir()
    assert (project / "CLAUDE.md").read_text(encoding="utf-8") == (root / "CLAUDE.md").read_text(encoding="utf-8")
    assert validator.POINTER_MARKER in (project / "AGENTS.md").read_text(encoding="utf-8")
    assert (project / ".atc/atc.lock").is_file() and (project / ".atc/README.md").is_file()
    assert (project / ".atc/governance/INDEX.md").is_file()
    for tool in (".claude", ".agents"):
        assert (project / tool / "skills" / "demo-skill" / "SKILL.md").is_file()
    assert git_out(project, "status", "--porcelain") == ""
    [line] = (project / ".git/atc/integrations.jsonl").read_text(encoding="utf-8").splitlines()
    record = json.loads(line)
    assert (record["kind"], record["candidate_sha"]) == ("sync", git_out(project, "rev-parse", "HEAD"))
    assert sync_project.main(["second"], root=root) == 0
    assert capsys.readouterr().out == "second current\n"


@pytest.mark.integration
def test_add_clones_nothing_under_a_map_it_cannot_read(released: Path, remote: Path,
                                                       capsys: pytest.CaptureFixture[str]) -> None:
    (released / "workspace.yaml").write_text("projects: [\n", encoding="utf-8")
    assert bootstrap.add(released, "cloned", remote.as_posix(), []) == 2
    assert capsys.readouterr().err.startswith("ERROR MAP_INVALID ")
    assert not (released / "projects" / "cloned").exists()


@pytest.mark.integration
def test_add_clones_a_url_and_commits_what_it_renders(released: Path, remote: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert bootstrap.add(released, "cloned", remote.as_posix(), []) == 0
    project = released / "projects" / "cloned"
    assert git_out(project, "status", "--porcelain") == ""
    assert git_out(project, "rev-list", "--count", "origin/main..main") == "1"
    capsys.readouterr()
    assert sync_project.main(["cloned"], root=released) == 0
    assert capsys.readouterr().out == "cloned current\n"


@pytest.mark.integration
@pytest.mark.parametrize("case", ["no section", "dirty", "synced and dirty", "not on main", "prefix twice"])
def test_a_stopped_add_registers_nothing_and_the_same_command_continues(
        released: Path, remote: Path, case: str, capsys: pytest.CaptureFixture[str]) -> None:
    """Every stop, one that validation finds included, leaves the map as it was (README.md § Installation)."""
    prefixed = "# AGENTS.md\n\n" + VERIFICATION_SECTION + "\n## Task records\n\n- Task prefix: KT\n"
    if case == "prefix twice":
        new_project(released / "projects" / "first", prefixed)
        assert bootstrap.add(released, "first", None, []) == 0
        write(remote / "AGENTS.md", prefixed)
        committed(remote, "prefix")
    elif case == "no section":
        write(remote / "AGENTS.md", "# AGENTS.md\n")
        committed(remote, "no section")
    project = released / "projects" / "cloned"
    if case == "synced and dirty":  # its ATC files are committed, so only the stopped sync keeps it out of the map
        unregistered = (released / "workspace.yaml").read_bytes()
        assert bootstrap.add(released, "cloned", remote.as_posix(), []) == 0
        (released / "workspace.yaml").write_bytes(unregistered)
        (released / "worktrees" / "cloned").rmdir()
        (released / "state" / "cloned-data").rmdir()
        write(project / "notes.txt", "mine\n")
    elif case in ("dirty", "not on main"):
        run_git(released, "clone", "-q", remote.as_posix(), str(project))
        if case == "dirty":
            write(project / "notes.txt", "mine\n")
        else:
            run_git(project, "checkout", "-q", "-b", "topic")
    before = (released / "workspace.yaml").read_bytes()
    capsys.readouterr()
    changed = {"no section": "clone", "prefix twice": "clone, cloned"}.get(case)  # what this run cloned and committed
    assert bootstrap.add(released, "cloned", remote.as_posix(), []) == (3 if changed else 1)
    out, err = capsys.readouterr()
    assert (f"; changed: {changed}\n" in err) if changed else "changed:" not in err
    token, named = {"no section": ("NOT_ADDED", "STOP VERIFICATION_SECTION_MISSING"),
                    "dirty": ("NOT_ADDED", "STOP CHECKOUT_DIRTY"),
                    "synced and dirty": ("NOT_ADDED", "STOP CHECKOUT_DIRTY"), "not on main": ("NOT_ADDED", "STOP CHECKOUT_NOT_ON_MAIN"),
                    "prefix twice": ("PROJECT_PROBLEMS", "PROBLEM task prefix KT is declared by")}[case]
    assert named in out and f"STOP {token}: " in err and "workspace.yaml is unchanged" in err
    assert "run the same atc add again" in err and "ADDED cloned" not in out
    assert (released / "workspace.yaml").read_bytes() == before
    assert not (released / "worktrees" / "cloned").exists() and not (released / "state" / "cloned-data").exists()
    if case == "not on main":
        run_git(project, "checkout", "-q", "main")
    elif case in ("dirty", "synced and dirty"):
        committed(project, "notes")
    elif case == "no section":
        write(project / "AGENTS.md", "# AGENTS.md\n\n" + VERIFICATION_SECTION)
        committed(project, "section")
    else:
        text = (project / "AGENTS.md").read_text(encoding="utf-8")
        write(project / "AGENTS.md", text.replace("prefix: KT", "prefix: TW"))
        committed(project, "own prefix")
    assert bootstrap.add(released, "cloned", remote.as_posix(), []) == 0
    assert "cloned" in yaml.safe_load((released / "workspace.yaml").read_text(encoding="utf-8"))["projects"]
    assert (released / "worktrees" / "cloned").is_dir() and (released / "state" / "cloned-data").is_dir()


@pytest.mark.integration
def test_an_add_that_git_stops_ends_with_the_code_of_its_error(released: Path, capsys: pytest.CaptureFixture[str],
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    new_project(released / "projects" / "second", "# AGENTS.md\n\n" + VERIFICATION_SECTION)

    def failed(path: Path) -> None:
        raise sync_project.SyncStop("GIT_FAILED", "git status: broken")
    monkeypatch.setattr(sync_project, "check_project_checkout", failed)
    assert bootstrap.add(released, "second", None, []) == 2
    out, err = capsys.readouterr()
    assert "  ERROR GIT_FAILED git status: broken\n" in out and err.startswith("ERROR NOT_ADDED second: sync stopped; ")


@pytest.mark.integration
def test_add_of_a_registered_project_uses_the_folder_of_the_map(
        released: Path, remote: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert bootstrap.add(released, "absent", None, []) == 1
    assert "STOP NOT_A_REPOSITORY: projects/absent is not a git repository\n" in capsys.readouterr().err
    path = released / "workspace.yaml"
    _, text = bootstrap.registration(released, "second")
    path.write_text(text.replace(" projects/second\n", " projects/elsewhere\n"), encoding="utf-8")
    assert bootstrap.add(released, "second", None, []) == 1
    assert capsys.readouterr().err.startswith("STOP NOT_INITIALIZED: second: ")
    assert bootstrap.add(released, "second", remote.as_posix(), []) == 0
    assert capsys.readouterr().out.endswith("ADDED second projects/elsewhere\n")
    assert (released / "projects/elsewhere/.atc/atc.lock").is_file() and not (released / "projects/second").exists()


@pytest.mark.integration
def test_add_sends_a_testkit_older_than_the_oldest_accepted_to_the_upgrade(
        released: Path, capsys: pytest.CaptureFixture[str]) -> None:
    project = released / "projects" / "outdated"
    new_project(project, "# AGENTS.md\n\n" + VERIFICATION_SECTION)
    write(project / "pyproject.toml", "[project]\nname = 'outdated'\n")
    write(project / "vendor/atc-testkit.json", '{"managed_by": "agent-traffic-control", "version": "0.21.9"}\n')
    committed(project, "testkit")
    assert bootstrap.add(released, "outdated", None, []) == 1
    out, err = capsys.readouterr()
    assert "STOP NOT_ADDED: " in err
    assert "hint: follow docs/TESTKIT.md § Upgrading a project's testkit, then run it again\n" in out


@pytest.mark.integration
def test_add_names_a_project_whose_text_it_cannot_read(released: Path, capsys: pytest.CaptureFixture[str]) -> None:
    project = new_project(released / "projects" / "latin")
    (project / "AGENTS.md").write_bytes(b"# AGENTS.md\n\ncaf\xe9\n\n" + VERIFICATION_SECTION.encode())
    committed(project, "latin-1")
    before = (released / "workspace.yaml").read_bytes()
    assert bootstrap.add(released, "latin", None, []) == 2
    err = capsys.readouterr().err
    assert err.startswith("ERROR RUNTIME latin: ") and "must be UTF-8 text" in err
    assert (released / "workspace.yaml").read_bytes() == before


@pytest.mark.integration
def test_a_fresh_clone_it_cannot_read_is_named_as_a_change(released: Path, remote: Path,
                                                           capsys: pytest.CaptureFixture[str]) -> None:
    (remote / "AGENTS.md").write_bytes(b"# AGENTS.md\n\ncaf\xe9\n\n" + VERIFICATION_SECTION.encode())
    committed(remote, "latin-1")
    before = (released / "workspace.yaml").read_bytes()
    capsys.readouterr()
    assert bootstrap.main(["add", "latin", "--url", remote.as_posix(), "--json"], root=released) == 3
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    assert (result["verdict"], result["refusal"]["reason"]) == ("PARTIAL", "RUNTIME")
    assert result["refusal"]["detail"].endswith("; changed: clone") and captured.err.startswith("STOP RUNTIME: latin: ")
    assert (released / "workspace.yaml").read_bytes() == before and (released / "projects" / "latin").is_dir()


@pytest.mark.integration
def test_a_hook_table_that_does_not_compose_after_a_clone_exits_3(
        released: Path, remote: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bootstrap, "hook_refusal", lambda root, text: bootstrap.Refusal("MAIN_UNREADABLE", "no table",
                                                                                                   "fix it"))
    assert bootstrap.add(released, "cloned", remote.as_posix(), []) == 3
    assert "STOP MAIN_UNREADABLE: no table; changed: clone\n" in capsys.readouterr().err
    assert bootstrap.add(released, "cloned", remote.as_posix(), []) == 1
    assert "STOP MAIN_UNREADABLE: no table\n" in capsys.readouterr().err


@pytest.mark.integration
def test_a_file_add_cannot_write_after_a_clone_exits_3(
        released: Path, remote: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    def locked(*args, **kwargs):
        raise PermissionError("AGENTS.md is locked")
    monkeypatch.setattr(sync_project, "apply_plan", locked)
    before = (released / "workspace.yaml").read_bytes()
    assert bootstrap.add(released, "cloned", remote.as_posix(), []) == 3
    assert "STOP RUNTIME: cloned: AGENTS.md is locked; changed: clone, cloned\n" in capsys.readouterr().err
    assert (released / "workspace.yaml").read_bytes() == before


@pytest.mark.integration
def test_a_file_add_cannot_read_before_any_change_exits_2(
        released: Path, remote: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    def locked(*args, **kwargs):
        raise PermissionError("the content repository is locked")
    monkeypatch.setattr(sync_project, "content_repository", locked)
    assert bootstrap.add(released, "cloned", remote.as_posix(), []) == 2
    assert "ERROR RUNTIME cloned: the content repository is locked\n" in capsys.readouterr().err


@pytest.mark.integration
def test_add_keeps_a_checkout_of_another_origin_out_of_the_url(released: Path, remote: Path, tmp_path: Path,
                                                               capsys: pytest.CaptureFixture[str]) -> None:
    other = new_project(tmp_path / "other")
    run_git(released, "clone", "-q", other.as_posix(), str(released / "projects" / "cloned"))
    assert bootstrap.add(released, "cloned", remote.as_posix(), []) == 1
    assert "STOP PROJECT_EXISTS: " in capsys.readouterr().err


@pytest.mark.integration
def test_an_uncommitted_project_is_reported_in_one_line_and_never_by_the_add_of_another(
        released: Path, capsys: pytest.CaptureFixture[str]) -> None:
    first = new_project(released / "projects" / "first")
    assert bootstrap.add(released, "first", None, []) == 0
    run_git(first, "rm", "-q", "-r", "--cached", ".atc", "CLAUDE.md")
    capsys.readouterr()
    sync_project.main(["first", "--check"], root=released)
    notes = [line for line in capsys.readouterr().out.splitlines() if "not committed yet" in line]
    assert len(notes) == 1 and notes[0].startswith("sync --check: projects.first: synced files not committed yet: ")
    new_project(released / "projects" / "second")
    assert bootstrap.add(released, "second", None, []) == 0
    assert "projects.first" not in capsys.readouterr().out


def test_add_rejects_non_repository_and_bad_names(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    root, _ = make_workspace(tmp_path, tmp_path_factory, create_project=False)
    shutil.copyfile(bootstrap.ROOT / "workspace.yaml.example", root / "workspace.yaml.example")
    (root / "workspace.yaml").unlink()
    assert bootstrap.init(root, "owner/repo", force=False) == 0
    (root / "projects" / "plain").mkdir(parents=True)
    assert bootstrap.add(root, "plain", None, []) == 1
    assert bootstrap.add(root, "Bad_Name", None, []) == 2
    assert bootstrap.add(root, "plain", str(root / "elsewhere"), []) == 2


@pytest.mark.integration
def test_add_refuses_the_reserved_root_name_before_writing(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    root, _ = make_workspace(tmp_path, tmp_path_factory, create_project=False)
    shutil.copyfile(bootstrap.ROOT / "workspace.yaml.example", root / "workspace.yaml.example")
    (root / "workspace.yaml").unlink()
    assert bootstrap.init(root, "owner/repo", force=False) == 0
    project = root / "projects" / "root"
    project.mkdir(parents=True)
    run_git(project, "init", "-q", "-b", "main")
    run_git(project, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "--allow-empty", "-m", "start")
    before = (root / "workspace.yaml").read_text(encoding="utf-8")
    assert bootstrap.add(root, "root", None, []) == 2
    assert (root / "workspace.yaml").read_text(encoding="utf-8") == before


@pytest.fixture
def opt_in(released: Path) -> Path:
    """The released workspace with an opt-in skill and its supporting file."""
    write(released / "shared/skills/optional-skill/SKILL.md", "---\nname: optional-skill\ndescription: test skill\n---\n\n# Optional\n")
    write(released / "shared/skills/optional-skill/references/guide.md", "# Guide\n")
    sync_project.apply_plan(sync_project.root_adapter_plan(released), "sync")
    release_workspace(released, "v0.0.2")
    return released


@pytest.mark.integration
def test_add_commits_a_requested_opt_in_skill_and_its_supporting_files(opt_in: Path, capsys: pytest.CaptureFixture[str]) -> None:
    project = new_project(opt_in / "projects" / "third")
    before = (opt_in / "workspace.yaml").read_bytes()
    assert bootstrap.add(opt_in, "third", None, ["no-such-skill"]) == 2
    assert capsys.readouterr().err.startswith("ERROR SKILL_UNKNOWN no-such-skill")
    assert (opt_in / "workspace.yaml").read_bytes() == before and not (project / ".atc").exists()
    assert bootstrap.add(opt_in, "third", None, ["optional-skill"]) == 0
    skill = ".claude/skills/optional-skill"
    assert (project / skill / "SKILL.md").read_text(encoding="utf-8") == (opt_in / skill / "SKILL.md").read_text(encoding="utf-8")
    assert (project / skill / "references/guide.md").read_text(encoding="utf-8") == "# Guide\n"
    assert git_out(project, "status", "--porcelain") == ""


@pytest.mark.integration
def test_an_unowned_opt_in_directory_stops_add_and_stays(opt_in: Path, capsys: pytest.CaptureFixture[str]) -> None:
    project = new_project(opt_in / "projects" / "third")
    write(project / ".agents/skills/optional-skill/notes/mine.md", "mine\n")
    committed(project, "mine")
    assert bootstrap.add(opt_in, "third", None, ["optional-skill"]) == 1
    out, err = capsys.readouterr()
    assert "! .agents/skills/optional-skill/SKILL.md" in out and "STOP NOT_ADDED: " in err
    assert git_out(project, "status", "--porcelain") == "" and not (project / ".atc").exists()


def _registered(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, skill_harness: bool = False) -> tuple[Path, Path]:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    if skill_harness:
        path = root / "workspace.yaml"
        path.write_text(path.read_text(encoding="utf-8") + "skill_harnesses:\n  demo: [claude]\n", encoding="utf-8")
    (root / "worktrees" / "demo").mkdir(parents=True)
    return root, project


@pytest.mark.unit
def test_remove_drops_the_entry_and_keeps_the_project_files(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    root, project = _registered(tmp_path, tmp_path_factory, skill_harness=True)
    assert bootstrap.remove(root, "demo", check=False, answer=lambda prompt: "y") == 0
    data = yaml.safe_load((root / "workspace.yaml").read_text(encoding="utf-8"))
    assert "demo" not in data["projects"] and "demo" not in (data.get("skill_harnesses") or {})
    assert not (root / "worktrees" / "demo").exists()
    assert (project / "AGENTS.md").is_file()


@pytest.mark.unit
def test_remove_refuses_while_a_worktree_is_present(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str]) -> None:
    root, _ = _registered(tmp_path, tmp_path_factory)
    (root / "worktrees" / "demo" / "claude+ATC-0001").mkdir()
    before = (root / "workspace.yaml").read_text(encoding="utf-8")
    assert bootstrap.remove(root, "demo", check=False, answer=lambda prompt: "y") == 1
    err = capsys.readouterr().err
    assert err.startswith("STOP WORKTREES_PRESENT: ") and "task close" in err
    assert (root / "workspace.yaml").read_text(encoding="utf-8") == before


@pytest.mark.unit
def test_remove_check_and_a_declined_answer_change_nothing(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str]) -> None:
    root, _ = _registered(tmp_path, tmp_path_factory)
    before = (root / "workspace.yaml").read_text(encoding="utf-8")
    assert bootstrap.remove(root, "demo", check=True) == 0
    assert capsys.readouterr().out.startswith("CHECK remove demo")
    assert bootstrap.remove(root, "demo", check=False, answer=lambda prompt: "n") == 1
    assert capsys.readouterr().err.startswith("STOP DECLINED: ")
    assert (root / "workspace.yaml").read_text(encoding="utf-8") == before


@pytest.mark.unit
def test_remove_with_yes_asks_nothing(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    root, project = _registered(tmp_path, tmp_path_factory)
    assert bootstrap.remove(root, "demo", check=False, answer=lambda _prompt: pytest.fail("it asked"), yes=True) == 0
    assert "demo:" not in (root / "workspace.yaml").read_text(encoding="utf-8") and project.is_dir()


@pytest.mark.unit
def test_remove_drops_an_entry_that_is_no_mapping(tmp_path: Path) -> None:
    write(tmp_path / "workspace.yaml", "version: 1\nprojects:\n  demo: 3\n  other:\n    repo: projects/other\n")
    assert bootstrap.remove(tmp_path, "demo", check=False, answer=lambda _prompt: "y") == 0
    assert yaml.safe_load((tmp_path / "workspace.yaml").read_text(encoding="utf-8"))["projects"] == {
        "other": {"repo": "projects/other"}}


@pytest.mark.unit
def test_remove_names_an_unregistered_project(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str]) -> None:
    root, _ = _registered(tmp_path, tmp_path_factory)
    assert bootstrap.remove(root, "absent", check=True) == 2
    assert capsys.readouterr().err.startswith("ERROR UNKNOWN_PROJECT ")


@pytest.mark.unit
@pytest.mark.parametrize("name", ["repo", "state", "worktrees"])
def test_without_entry_drops_only_a_direct_child_of_the_section(name: str) -> None:
    """A project named like a key every entry holds removes that project, never another project's key."""
    text = ("projects:\n"
            "  demo:\n    repo: projects/demo\n    worktrees: worktrees/demo\n    state: state/demo-data\n"
            f"  {name}:\n    repo: projects/{name}\n    worktrees: worktrees/{name}\n    state: state/{name}-data\n"
            "skill_harnesses:\n  demo: [claude]\n")
    assert bootstrap.without_entry(text, "projects", name) == (
        "projects:\n"
        "  demo:\n    repo: projects/demo\n    worktrees: worktrees/demo\n    state: state/demo-data\n"
        "skill_harnesses:\n  demo: [claude]\n")
    assert bootstrap.without_entry(text, "skill_harnesses", name) == text


@pytest.mark.integration
def test_add_refuses_a_project_whose_main_breaks_the_hook_table(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str]) -> None:
    """`atc add` composes the hook's table with the project before it writes the map (docs/ENFORCEMENT.md
    § PreToolUse hook): a policy on its main that does not load leaves workspace.yaml as it was."""
    root, _ = make_workspace(tmp_path, tmp_path_factory, create_project=False)
    shutil.copyfile(bootstrap.ROOT / "workspace.yaml.example", root / "workspace.yaml.example")
    (root / "workspace.yaml").unlink()
    assert bootstrap.init(root, "owner/repo", force=False) == 0
    project = root / "projects" / "broken"
    project.mkdir(parents=True)
    run_git(project, "init", "-q", "-b", "main")
    write(project / "policies/hard-deny.yaml", "version: [\n")
    run_git(project, "add", "-A")
    run_git(project, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "start")
    release_workspace(root)
    before = (root / "workspace.yaml").read_bytes()
    capsys.readouterr()
    assert bootstrap.add(root, "broken", None, []) == 1
    assert "STOP POLICY_INVALID" in capsys.readouterr().err
    assert (root / "workspace.yaml").read_bytes() == before
