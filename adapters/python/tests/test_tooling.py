from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from functools import partial
from pathlib import Path

import pytest
import yaml

import cli_conventions
import doctor
import git_history
import leftovers
import release_pin
import sync_project
import validate_workspace as validator
import workspace_files

IDENTITY = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")


# The AGENTS.md section GIT_WORKFLOW.md § Integration verifier source requires of every registered project.
VERIFICATION_SECTION = (
    "## Integration verification\n\n- Verifier argv file: `scripts/integration-verify.json`\n\n"
    "Runs the demo check on the candidate.\n"
)


POINTER = "<!-- atc:governance -->Read `.atc/README.md` first."
BOOTLOADER = "Governance: `.atc/governance/INDEX.md` at the exact governance revision in `.atc/atc.lock`.\n"
MODULES = ("CORE.md", "GIT_WORKFLOW.md", "VERIFICATION.md", "DELIVERY.md", "FAILURE_ESCALATION.md",
           "GOVERNANCE_CHANGES.md", "PROJECT_RUNTIME.md")
# The fixture's atc-manifest.yaml: the repository's own project items, no workspace items.
MANIFEST = f"""manifest: 1
min_atc: 0.0.1
project:
  - {{id: bootloader, source: shared/templates/ATC_README.md, target: .atc/README.md, mode: owned}}
  - id: governance
    source: shared/governance/
    files: [INDEX.md, {", ".join(MODULES)}]
    target: .atc/governance/
    mode: owned
  - {{id: pointer, source: shared/templates/PROJECT_AGENTS.md, target: AGENTS.md, mode: pointer-line}}
  - {{id: entrypoint, source: CLAUDE.md, target: CLAUDE.md, mode: create-only}}
  - {{id: skills, source: shared/skills/, target: "{{harness}}/skills/", mode: skill-render}}
"""


def write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def run_git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)


def managed_adapter(name: str, description: str = "test skill") -> str:
    """A managed adapter whose body is not the canonical render (an older release's output)."""
    return f"""---
name: {name}
description: {description}
managed-by: agent-traffic-control
canonical: {name}
---

# {name} - hand-written stand-in
"""


@pytest.fixture(autouse=True)
def user_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The home `atc sync --check` reads user-level skill copies from: an empty directory of the test's own.
    A module that imports it uses it for every test."""
    home = tmp_path / "user-home"
    monkeypatch.setattr(validator, "user_home", lambda: home)
    return home


def built_workspace(built: Path, *, create_project: bool, committed: bool) -> None:
    """The workspace files, without workspace.yaml (it names the workspace's own path, so `make_workspace` writes it
    after the copy); with ``committed`` the ATC checkout and the project are committed as `commit_workspace` does."""
    project = built / "projects" / "demo"
    # A real workspace root is a Git repository, and doctor probes it for lock-reason
    # support; without this the probe cannot succeed.
    run_git(built, "init", "-q", "-b", "main")
    if create_project:
        project.mkdir(parents=True)
        run_git(project, "init", "-q", "-b", "main")
        run_git(project, "config", "user.name", "t")
        run_git(project, "config", "user.email", "t@example.invalid")
        write(project / "AGENTS.md", "# AGENTS.md\n\nProject intro.\n\n## What this is\n\nDemo.\n\n" + VERIFICATION_SECTION)
        write(project / "scripts/integration-verify.json", '["python", "-c", "pass"]\n')
        commit_project(project)
    write(built / "CLAUDE.md", "Read AGENTS.md.\n")
    for name in MODULES:
        write(built / "shared/governance" / name, f"# {name}\n")
    write(built / "shared/governance/INDEX.md", "# INDEX.md\n" + "\n".join(MODULES) + "\n")
    write(built / "atc-manifest.yaml", MANIFEST)
    write(built / "shared/conventions/ALERT_MESSAGES.md", "# Alerts\n")
    write(built / "shared/templates/PROJECT_AGENTS.md", POINTER + "\n")
    write(built / "shared/templates/ATC_README.md", BOOTLOADER)
    write(
        built / "shared/skills/demo-skill/SKILL.md",
        "---\nname: demo-skill\ndescription: test skill\nadoption: baseline\n---\n\n# Demo\n",
    )
    sync_project.apply_plan(sync_project.root_adapter_plan(built), "sync")
    if committed:
        commit_workspace(built, project)


def make_workspace(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, *, create_project: bool = True,
                   committed: bool = False) -> tuple[Path, Path]:
    """The workspace root and project demo, a repository of its own with one commit, as a copy of the session's build;
    with ``committed`` the ATC checkout is tagged RELEASE (`commit_workspace`)."""
    root = tmp_path / "workspace"
    project = root / "projects" / "demo"
    build = partial(built_workspace, create_project=create_project, committed=committed)
    git_history.copied(tmp_path_factory, f"tooling-workspace-{create_project}-{committed}", root, build)
    write(
        root / "workspace.yaml",
        f"version: 1\nworkspace_root: {root.as_posix()}\ngovernance_checkout: .\nprojects:\n  demo:\n    repo: projects/demo\n    worktrees: worktrees/demo\n    state: state/demo-data\n",
    )
    if committed:
        # workspace.yaml belongs in the release commit: amend it in and move RELEASE onto the amended commit.
        run_git(root, "add", "workspace.yaml")
        run_git(root, *IDENTITY, "commit", "-q", "--amend", "--no-edit")
        run_git(root, *IDENTITY, "tag", "-f", "-a", "-m", f"atc {RELEASE}", RELEASE)
    return root, project


RELEASE = "v0.0.1"


def release_workspace(root: Path, tag: str = RELEASE) -> str:
    """Commit the ATC checkout on main and tag the commit, annotated as release tags are, as the release sync
    renders by default; its SHA."""
    write(root / ".gitignore", "projects/\n")
    commit = ("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m")
    run_git(root, "add", "-A")
    run_git(root, *commit, "release")
    run_git(root, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "tag", "-a", "-m", f"atc {tag}", tag)
    return subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()


def rev(repo: Path, name: str) -> str:
    return subprocess.check_output(["git", "-C", str(repo), "rev-parse", name], text=True).strip()


def commit_workspace(root: Path, project: Path) -> None:
    """Commit and tag the ATC checkout on main and commit the project's files on its main, as sync commits need."""
    release_workspace(root)
    commit_project(project)


def commit_project(project: Path) -> None:
    run_git(project, "add", "-A")
    run_git(project, *IDENTITY, "commit", "-q", "--allow-empty", "-m", "init")


def changed(plan: list[sync_project.PlanItem]) -> list[sync_project.PlanItem]:
    return [item for item in plan if item.action in ("create", "update", "collision")]


def test_onboarding_is_idempotent(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    first = sync_project.build_plan(project, root)
    sync_project.apply_plan(first, "sync")
    assert not changed(sync_project.build_plan(project, root))


def test_missing_canonical_template_fails_without_project_reference(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    (root / "shared/templates/PROJECT_AGENTS.md").unlink()
    with pytest.raises(ValueError, match="MANIFEST_SOURCE_MISSING .*project.pointer"):
        sync_project.build_plan(project, root)


@pytest.mark.unit
@pytest.mark.parametrize(("content", "cause"), [
    (None, ": missing"), (b"projects: [not, a, mapping\n", "not valid YAML"), (b"\xff\xfe", "not UTF-8"),
    (b"- a\n", "top level must be a mapping"), (b"[]\n", "top level must be a mapping"),
    (b"projects: [a]\n", "'projects' must be a mapping"), (b"projects: ''\n", "'projects' must be a mapping"),
], ids=["missing", "yaml", "encoding", "list", "empty list", "projects list", "projects text"])
def test_a_map_that_cannot_be_used_is_map_invalid(tmp_path: Path, content: bytes | None, cause: str) -> None:
    import cli_conventions
    import workspace_files
    path = tmp_path / "workspace.yaml"
    if content is not None:
        path.write_bytes(content)
    with pytest.raises(cli_conventions.Refusal) as stopped:
        workspace_files.read_map(path)
    refused = stopped.value
    assert (refused.token, refused.code, refused.hint) == ("MAP_INVALID", 2, workspace_files.MAP_HINT)
    assert refused.detail.startswith(str(path)) and cause in refused.detail and "\n" not in refused.detail
    workspace_files.FAILURES.clear()
    assert workspace_files.load_and_check_workspace_yaml(path) == (None, {})
    assert workspace_files.FAILURES == [refused.detail]
    workspace_files.FAILURES.clear()


@pytest.mark.unit
@pytest.mark.parametrize(("text", "projects"), [("", None), ("projects:\n", {}), ("projects: {}\n", {}),
                                                ("projects:\n  a: 3\n", {"a": 3})],
                         ids=["empty", "bare", "none", "a broken entry"])
def test_a_map_reads_with_a_bare_projects_line_and_with_a_broken_entry(tmp_path: Path, text: str,
                                                                       projects: dict | None) -> None:
    import workspace_files
    (tmp_path / "workspace.yaml").write_text(text, encoding="utf-8")
    assert workspace_files.read_map(tmp_path / "workspace.yaml").get("projects") == projects


@pytest.mark.unit
@pytest.mark.parametrize("name, worktrees", [
    ("root", "worktrees/root-repo"), ("other", "worktrees/root"), ("other", "worktrees\\root\\"),
    ("other", "worktrees"), ("other", "worktrees/root/sub"), ("other", "."), ("other", "{root}/worktrees/root"),
])
def test_project_claiming_the_root_worktrees_is_rejected(tmp_path: Path, name: str, worktrees: str) -> None:
    worktrees = worktrees.replace("{root}", tmp_path.as_posix())
    write(tmp_path / "workspace.yaml",
          f"version: 1\nworkspace_root: {tmp_path.as_posix()}\nprojects:\n"
          f"  {name}:\n    repo: projects/x\n    worktrees: '{worktrees}'\n    state: state/x-data\n")
    validator.FAILURES.clear()
    _, projects = validator.load_and_check_workspace_yaml(tmp_path / "workspace.yaml")
    failures, validator.FAILURES[:] = list(validator.FAILURES), []
    assert projects == {}
    assert any("reserved for the workspace root's worktrees" in f for f in failures)


@pytest.mark.unit
@pytest.mark.parametrize("worktrees", ["worktrees/rooted", "worktrees/other", "../elsewhere/worktrees/root"])
def test_worktrees_beside_the_root_worktrees_are_accepted(worktrees: str) -> None:
    assert workspace_files.reserved_root_problem("other", worktrees, "C:/ws") is None


def test_workspace_root_mismatch_is_contract_failure(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    root, _ = make_workspace(tmp_path, tmp_path_factory)
    text = (root / "workspace.yaml").read_text(encoding="utf-8")
    write(root / "workspace.yaml", text.replace(root.as_posix(), (tmp_path / "wrong").as_posix()))
    monkeypatch.setattr(validator, "ROOT", root)
    validator.FAILURES.clear()
    validator.check_projects({})
    assert any("does not match this repo's actual location" in failure for failure in validator.FAILURES)


def test_unmanaged_collision_is_never_modified(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    target = project / ".agents/skills/demo-skill/SKILL.md"
    original = "---\nname: demo-skill\ndescription: local\n---\n\n# Local\n"
    write(target, original)
    plan = sync_project.build_plan(project, root)
    assert any(item.action == "collision" and item.path == target for item in plan)
    sync_project.apply_plan(plan, "sync")
    assert target.read_text(encoding="utf-8") == original


def test_managed_adapter_sync_and_second_sync_zero_diff(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    sync_project.apply_plan(sync_project.build_plan(project, root), "sync")
    target = project / ".agents/skills/demo-skill/SKILL.md"
    write(target, managed_adapter("demo-skill") + "\ndrift\n")
    plan = sync_project.build_plan(project, root)
    assert any(item.action == "update" and item.path == target for item in plan)
    sync_project.apply_plan(plan, "sync")
    assert target.read_text(encoding="utf-8") == (root / ".agents/skills/demo-skill/SKILL.md").read_text(encoding="utf-8")
    assert not changed(sync_project.build_plan(project, root))


def claude_item(plan: list[sync_project.PlanItem], project: Path) -> sync_project.PlanItem:
    return next(item for item in plan if item.path == project / "CLAUDE.md")


def test_missing_claude_entrypoint_is_created_from_workspace_root(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    plan = sync_project.build_plan(project, root)
    assert claude_item(plan, project).action == "create"
    sync_project.apply_plan(plan, "sync")
    assert (project / "CLAUDE.md").read_text(encoding="utf-8") == (root / "CLAUDE.md").read_text(encoding="utf-8")


def test_current_claude_entrypoint_is_reported_current(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    (project / "CLAUDE.md").write_bytes(b"Read AGENTS.md.\r\n")
    item = claude_item(sync_project.build_plan(project, root), project)
    assert (item.action, item.detail) == ("skip", "create-only CLAUDE.md is current")


@pytest.mark.parametrize("content", ["Read AGENTS.md first.\n", "# Project-owned\n\n@AGENTS.md\n"])
def test_differing_claude_entrypoint_is_reported_and_never_modified(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, content: str) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    write(project / "CLAUDE.md", content)
    plan = sync_project.build_plan(project, root)
    item = claude_item(plan, project)
    assert item.action == "skip"
    assert item.detail.startswith("differs from CLAUDE.md; create-only")
    assert sync_project.run("sync", [("demo", project)], root) == 0
    assert (project / "CLAUDE.md").read_text(encoding="utf-8") == content


def test_tool_overlay_is_appended_only_to_its_tool(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    write(root / "shared/skills/demo-skill/adapters/codex.md", "## Codex constants\n\n- owner: codex\n")
    assert sync_project.run("sync", [("demo", project)], root) == 0
    codex = (project / ".agents/skills/demo-skill/SKILL.md").read_text(encoding="utf-8")
    claude = (project / ".claude/skills/demo-skill/SKILL.md").read_text(encoding="utf-8")
    assert codex.endswith("# Demo\n\n## Codex constants\n\n- owner: codex\n")
    assert "Codex constants" not in claude
    write(root / "shared/skills/demo-skill/adapters/gemini.md", "nope\n")
    with pytest.raises(ValueError, match="overlay name must be one of"):
        sync_project.canonical_skills(root)


def test_missing_registered_project_is_readiness_not_contract_failure(
    tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _ = make_workspace(tmp_path, tmp_path_factory, create_project=False)
    monkeypatch.setattr(validator, "ROOT", root)
    validator.FAILURES.clear()
    validator.check_projects({})
    assert validator.FAILURES == []


def test_explicit_candidate_checkout_is_validated(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    sync_project.apply_plan(sync_project.build_plan(project, root), "sync")
    candidate = tmp_path / "candidate-demo"
    shutil.copytree(project, candidate)
    monkeypatch.setattr(validator, "ROOT", root)
    validator.FAILURES.clear()
    validator.check_projects(validator.load_canonical_skills(), {"demo": candidate})
    assert validator.FAILURES == []


@pytest.mark.integration
def test_projects_check_task_records_and_one_prefix_per_repository(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    sync_project.apply_plan(sync_project.build_plan(project, root), "sync")
    agents = project / "AGENTS.md"
    write(agents, agents.read_text(encoding="utf-8") + "\n## Task records\n\n- Task prefix: ATC\n")
    write(project / ".atc" / "tasks" / "ATC-0002.yaml", "task_id: ATC-0001\n")
    monkeypatch.setattr(validator, "ROOT", root)
    validator.FAILURES.clear()
    validator.check_projects(validator.load_canonical_skills(), root_prefix="ATC")
    assert any(f.startswith("projects.demo: task records: id-mismatch: ATC-0002.yaml") for f in validator.FAILURES)
    assert any(f.startswith("projects.demo: task records: schema-violation: ATC-0002.yaml") for f in validator.FAILURES)
    assert "task prefix ATC is declared by workspace root, projects.demo; a prefix names one repository" in validator.FAILURES


@pytest.mark.integration
def test_validate_reports_a_bad_record_of_the_root(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch,
                                                   capsys: pytest.CaptureFixture[str]) -> None:
    root, _ = make_workspace(tmp_path, tmp_path_factory)
    write(root / "AGENTS.md", "# AGENTS.md\n\n## Task records\n\n- Task prefix: ATC\n")
    write(root / ".atc" / "tasks" / "ATC-0002.yaml", "task_id: ATC-0001\n")
    monkeypatch.setattr(validator, "ROOT", root)
    validator.FAILURES.clear()
    assert validator.main(["--root", str(root)]) == 1
    validator.FAILURES.clear()
    out = capsys.readouterr().out
    assert "workspace root: task records: id-mismatch: ATC-0002.yaml" in out
    assert "workspace root: task records: schema-violation: ATC-0002.yaml" in out
    assert "workspace root: AGENTS.md has no '## Integration verification' section" in out

@pytest.mark.unit
def test_pointer_line_must_be_current_and_before_the_first_section(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    monkeypatch.setattr(validator, "ROOT", root)
    cases = {
        "# AGENTS.md\n\nIntro.\n\n## What\n": "has no <!-- atc:governance --> pointer line",
        "# AGENTS.md\n\n<!-- atc:governance -->Read something else.\n\n## What\n": "pointer line differs",
        f"# AGENTS.md\n\n## What\n\n{POINTER}\n": "pointer line comes after its first section",
    }
    for text, problem in cases.items():
        write(project / "AGENTS.md", text)
        validator.FAILURES.clear()
        validator.check_project_pointer(project, "projects.demo")
        assert any(problem in failure for failure in validator.FAILURES), text
    write(project / "AGENTS.md", f"# AGENTS.md\n\n{POINTER}\n\n## What\n")
    validator.FAILURES.clear()
    validator.check_project_pointer(project, "projects.demo")
    assert validator.FAILURES == []


@pytest.mark.integration
def test_atc_dir_is_installed_locked_and_checked(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    assert sync_project.run("sync", [("demo", project)], root) == 0
    for module in validator.vendored_governance_modules():
        assert (project / ".atc/governance" / module).read_text(encoding="utf-8") == (root / "shared/governance" / module).read_text(encoding="utf-8")
    assert (project / ".atc/README.md").read_text(encoding="utf-8") == BOOTLOADER
    lock = (project / ".atc/atc.lock").read_bytes()
    assert lock == workspace_files.render_lock(sync_project.governance_source(root),
                                               sync_project.governance_revision(root)).encode("utf-8")
    assert lock.startswith(b'version = 1\nsource = "') and b"\r" not in lock and lock.endswith(b'"\n') and lock.count(b"\n") == 3
    assert check_registered_projects(root, monkeypatch) == []
    write(project / ".atc/governance/CORE.md", "# edited locally\n")
    write(project / ".atc/README.md", "# edited locally\n")
    failures = check_registered_projects(root, monkeypatch)
    assert any(".atc/governance/CORE.md differs" in f for f in failures)
    assert any(".atc/README.md differs" in f for f in failures)
    assert sync_project.run("sync", [("demo", project)], root) == 0
    assert check_registered_projects(root, monkeypatch) == []


@pytest.mark.integration
@pytest.mark.parametrize("lock, problem", [
    ('version = 2\nsource = "a/b"\nrevision = "c"\n', "version 2 is not 1"),
    ('version = true\nsource = "a/b"\nrevision = "c"\n', "version True is not 1"),
    ('version = 1\nsource = "a/b"\n', "missing 'revision'"),
    ("version = 1\nsource = a/b\n", "not valid TOML"),
])
def test_invalid_lock_fails_validate_and_is_a_sync_collision(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch, lock: str, problem: str) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    assert sync_project.run("sync", [("demo", project)], root) == 0
    write(project / ".atc/atc.lock", lock)
    assert any(f"projects.demo: .atc/atc.lock: {problem}" in f for f in check_registered_projects(root, monkeypatch))
    write(project / ".atc/governance/CORE.md", "# edited locally\n")
    assert sync_project.run("sync", [("demo", project)], root) == 1
    assert (project / ".atc/atc.lock").read_text(encoding="utf-8") == lock
    assert (project / ".atc/governance/CORE.md").read_text(encoding="utf-8") == "# edited locally\n"


@pytest.mark.integration
def test_lock_with_crlf_line_ends_reads_as_current(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    assert sync_project.run("sync", [("demo", project)], root) == 0
    lock = project / ".atc/atc.lock"
    lock.write_bytes(lock.read_bytes().replace(b"\n", b"\r\n"))
    assert validator.read_lock(project)["revision"] == sync_project.governance_revision(root)
    assert not changed(sync_project.build_plan(project, root))


@pytest.mark.integration
def test_stray_file_under_atc_is_reported_and_blocks_the_atc_part(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    assert sync_project.run("sync", [("demo", project)], root) == 0
    write(project / ".atc/notes.md", "mine\n")
    write(project / ".atc/governance/EXTRA.md", "mine\n")
    failures = check_registered_projects(root, monkeypatch)
    assert any(".atc/notes.md is not a file sync writes" in f for f in failures)
    assert any(".atc/governance/EXTRA.md is not a file sync writes" in f for f in failures)
    write(project / ".atc/governance/CORE.md", "# edited locally\n")
    plan = sync_project.build_plan(project, root)
    assert {i.path for i in plan if i.action == "collision"} == {project / ".atc/notes.md", project / ".atc/governance/EXTRA.md"}
    assert not any(i.path.is_relative_to(project / ".atc") and i.action != "collision" for i in plan)
    assert sync_project.run("sync", [("demo", project)], root) == 1
    assert (project / ".atc/governance/CORE.md").read_text(encoding="utf-8") == "# edited locally\n"


@pytest.mark.integration
def test_task_records_under_atc_are_the_projects_and_never_touched(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    record = project / validator.TASKS_DIR / "DEMO-0001.yaml"
    write(record, "task_id: DEMO-0001\n")
    write(project / validator.TASKS_DIR / "notes/scratch.txt", "x\n")
    plan = sync_project.build_plan(project, root)
    assert not any(i.path.is_relative_to(project / validator.TASKS_DIR) for i in plan)
    assert sync_project.run("sync", [("demo", project)], root) == 0
    assert record.read_text(encoding="utf-8") == "task_id: DEMO-0001\n"
    assert not any(validator.TASKS_DIR.as_posix() in f and "not a file sync writes" in f for f in check_registered_projects(root, monkeypatch))


@pytest.mark.integration
def test_sync_writes_the_lock_last(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    write(project / "AGENTS.md", "# AGENTS.md\n\nIntro.\n\n## What this is\n\nDemo.\n\n" + VERIFICATION_SECTION)
    write(project / ".atc/governance/CORE.md", "# older\n")
    write(project / validator.TASKS_DIR / "DEMO-0001.yaml", "task_id: DEMO-0001\n")
    plan = sync_project.build_plan(project, root)
    writes = [i.path.relative_to(project).as_posix() for i in plan if i.action in ("create", "update")]
    assert writes[0] == ".atc/README.md"
    assert writes.index(".atc/governance/CORE.md") < writes.index("AGENTS.md") < writes.index("CLAUDE.md")
    assert writes[-1] == ".atc/atc.lock"
    assert sync_project.run("sync", [("demo", project)], root) == 0
    assert sorted(p.name for p in (project / ".atc").iterdir()) == ["README.md", "atc.lock", "governance", "tasks"]
    assert (project / validator.TASKS_DIR / "DEMO-0001.yaml").read_text(encoding="utf-8") == "task_id: DEMO-0001\n"
    assert (project / "AGENTS.md").read_text(encoding="utf-8").startswith(f"# AGENTS.md\n\nIntro.\n\n{POINTER}\n\n## What this is\n")
    assert (project / "CLAUDE.md").read_text(encoding="utf-8") == (root / "CLAUDE.md").read_text(encoding="utf-8")
    assert not [f for f in check_registered_projects(root, monkeypatch) if "task records" not in f]


@pytest.mark.integration
def test_lock_advances_on_a_skill_only_change(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    commit = ("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m")
    run_git(root, "add", "-A")
    run_git(root, *commit, "release")
    assert sync_project.run("sync", [("demo", project)], root) == 0
    first = validator.read_lock(project)["revision"]
    write(root / "shared/skills/demo-skill/SKILL.md", "---\nname: demo-skill\ndescription: test skill\nadoption: baseline\n---\n\n# Demo, revised\n")
    sync_project.apply_plan(sync_project.root_adapter_plan(root), "sync")
    run_git(root, "add", "-A")
    run_git(root, *commit, "skill only")
    item = next(i for i in sync_project.build_plan(project, root) if i.path == project / ".atc/atc.lock")
    assert (item.action, item.detail) == ("update", "ATC lock moves to the synced revision")
    assert sync_project.run("sync", [("demo", project)], root) == 0
    assert validator.read_lock(project)["revision"] != first
    item = next(i for i in sync_project.build_plan(project, root) if i.path == project / ".atc/atc.lock")
    assert item.action == "skip"


@pytest.mark.integration
def test_lock_outside_main_history_is_stale_and_resynced(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    commit = ("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m")

    def head() -> str:
        return subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()

    def lock_item() -> sync_project.PlanItem:
        return sync_project.lock_plan(project, root, changed=False, revision=head())

    run_git(root, "add", "-A")
    run_git(root, *commit, "release")
    old = head()
    assert sync_project.run("sync", [("demo", project)], root) == 0
    assert check_registered_projects(root, monkeypatch) == []
    # Squash: the old commit survives on a backup branch but leaves main's history.
    run_git(root, "branch", "backup", old)
    run_git(root, "checkout", "-q", "--orphan", "squashed")
    run_git(root, *commit, "init commit")
    run_git(root, "branch", "-M", "squashed", "main")
    assert check_registered_projects(root, monkeypatch) == [
        f"projects.demo: .atc/atc.lock revision {old} is not in the history of main — run sync"
    ]
    # The lock is checked against main's Git objects, whatever branch the checkout's working tree is on.
    run_git(root, "checkout", "-q", "-b", "topic")
    assert check_registered_projects(root, monkeypatch) == [
        f"projects.demo: .atc/atc.lock revision {old} is not in the history of main — run sync"
    ]
    run_git(root, "checkout", "-q", "main")
    assert (lock_item().action, lock_item().detail) == ("update", "ATC lock revision is not in the history of main")
    assert sync_project.run("sync", [("demo", project)], root) == 0
    assert validator.read_lock(project)["revision"] == head()
    assert check_registered_projects(root, monkeypatch) == []


@pytest.mark.integration
def test_verification_gate_stops_the_project_before_writing(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str]) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    write(root / "shared/governance/GIT_WORKFLOW.md", "# GIT_WORKFLOW.md\n\n## Integration verifier source\n")
    agents = (project / "AGENTS.md").read_text(encoding="utf-8")
    for text, problem, hint in (
        (agents.replace("## Integration verification", "## Notes"), "has no '## Integration verification' section",
         sync_project.STOP_HINTS["VERIFICATION_SECTION_MISSING"]),
        (agents.replace("- Verifier argv file:", "- Verifier:"), "has no 'Verifier argv file:' line",
         "add the line Verifier argv file: <path> to that section on main"),
        (agents.replace("scripts/integration-verify.json", "scripts/missing.json"),
         "verifier argv file scripts/missing.json named by AGENTS.md does not exist",
         "commit scripts/missing.json on main, or correct the path in AGENTS.md"),
    ):
        write(project / "AGENTS.md", text)
        capsys.readouterr()
        assert sync_project.run("sync", [("demo", project)], root) == 1
        out = capsys.readouterr().out
        assert "STOP VERIFICATION_SECTION_MISSING: AGENTS.md" in out or "STOP VERIFICATION_SECTION_MISSING: verifier" in out
        assert problem in out and f"  hint: {hint}\n" in out
        assert not (project / ".atc").exists() and (project / "AGENTS.md").read_text(encoding="utf-8") == text
    write(project / "AGENTS.md", agents)
    assert sync_project.run("sync", [("demo", project)], root) == 0
    assert (project / ".atc/atc.lock").is_file()


@pytest.mark.unit
def test_root_atc_holds_only_task_records(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    root, _ = make_workspace(tmp_path, tmp_path_factory)
    monkeypatch.setattr(validator, "ROOT", root)
    write(root / validator.TASKS_DIR / "ATC-0001.yaml", "task_id: ATC-0001\n")
    validator.FAILURES.clear()
    validator.check_root_atc()
    assert validator.FAILURES == []
    write(root / ".atc/atc.lock", "version = 1\n")
    validator.check_root_atc()
    assert validator.FAILURES == ["workspace root: .atc/atc.lock: the root's .atc/ holds only tasks/"]
    validator.FAILURES.clear()


def test_project_enforcement_must_match_its_policy(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    assert sync_project.run("sync", [("demo", project)], root) == 0
    assert check_registered_projects(root, monkeypatch) == []
    write(project / "policies/hard-deny.yaml", "version: 1\ncapabilities:\n  deny: []\nfilesystem:\n  deny:\n    - \"**/.env\"\n")
    assert any(f.startswith("projects.demo.enforcement: generated/enforcement/claude-code/settings.json, ")
               and "to render it, in a task for demo: atc policy render <ID>" in f
               for f in check_registered_projects(root, monkeypatch))
    import policy_render
    assert policy_render.render(project, check=False)
    assert check_registered_projects(root, monkeypatch) == []
    write(project / "policies/hard-deny.yaml", "version: 1\ncapabilities:\n  deny: []\nfilesystem:\n  deny:\n    - \"${DATA}/**\"\n")
    assert any("unresolved-token" in f for f in check_registered_projects(root, monkeypatch))


@pytest.mark.integration
def test_a_project_without_a_hard_deny_policy_keeps_its_other_policies_valid(
        tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    assert sync_project.run("sync", [("demo", project)], root) == 0
    policy = "version: 1\nkinds:\n  - name: documents\n    paths: [\"docs/**\"]\n"
    write(project / "policies/standing-integration.yaml", policy)
    assert check_registered_projects(root, monkeypatch) == []
    write(project / "policies/standing-integration.yaml", policy + "later: true\n")
    [problem] = check_registered_projects(root, monkeypatch)
    assert problem.startswith("projects.demo.enforcement: schema-violation: standing-integration.yaml: ")


def test_registered_project_must_name_an_existing_integration_verifier(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    assert sync_project.run("sync", [("demo", project)], root) == 0
    assert check_registered_projects(root, monkeypatch) == []

    argv_file = project / "scripts/integration-verify.json"
    argv_file.unlink()
    assert any(
        "projects.demo: verifier argv file scripts/integration-verify.json named by AGENTS.md does not exist" in f
        for f in check_registered_projects(root, monkeypatch)
    )
    write(argv_file, "[]\n")
    assert any("must be a non-empty JSON array of strings" in f for f in check_registered_projects(root, monkeypatch))
    write(argv_file, "﻿[\"python\", \"-c\", \"pass\"]\n")
    assert check_registered_projects(root, monkeypatch) == []

    agents = (project / "AGENTS.md").read_text(encoding="utf-8")
    write(project / "AGENTS.md", agents.replace("- Verifier argv file:", "- Verifier:"))
    assert any("has no 'Verifier argv file: <repo-relative path>' line" in f for f in check_registered_projects(root, monkeypatch))
    write(project / "AGENTS.md", agents.replace("## Integration verification", "## Verification notes"))
    assert any("has no '## Integration verification' section" in f for f in check_registered_projects(root, monkeypatch))
    write(project / "AGENTS.md", agents.replace("`scripts/integration-verify.json`", "`../outside.json`"))
    assert any("must be a path inside the repository" in f for f in check_registered_projects(root, monkeypatch))
    absolute = "C:/elsewhere/verify.json" if sys.platform == "win32" else "/elsewhere/verify.json"
    write(project / "AGENTS.md", agents.replace("`scripts/integration-verify.json`", f"`{absolute}`"))
    assert any(f"verifier argv file {absolute} must be a path inside the repository" in f for f in check_registered_projects(root, monkeypatch))
    write(project / "AGENTS.md", agents.replace("\nRuns the demo", "\n- Verifier timeout: 0\n\nRuns the demo"))
    assert any("AGENTS.md verifier timeout must be greater than zero" in f for f in check_registered_projects(root, monkeypatch))
    write(project / "AGENTS.md", agents.replace("\nRuns the demo", "\n- Verifier timeout: 600\n\nRuns the demo"))
    assert check_registered_projects(root, monkeypatch) == []


@pytest.mark.integration
def test_a_project_agents_md_naming_a_governance_repository_is_rejected(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    write(project / "AGENTS.md", f"# AGENTS.md\n\n{POINTER}\n\nacme/agent-traffic-control\n")
    monkeypatch.setattr(validator, "ROOT", root)
    validator.FAILURES.clear()
    validator.check_project_pointer(project, "projects.demo")
    assert sum("hard-codes a governance source" in failure for failure in validator.FAILURES) == 1
    validator.FAILURES.clear()


@pytest.mark.unit
@pytest.mark.parametrize("pointer, readme, problem", [
    ("Read the governance.\nold\n", BOOTLOADER, "must be one line starting <!-- atc:governance -->"),
    ("<!-- atc:governance -->Read the docs.\n", BOOTLOADER, "naming .atc/README.md"),
    (POINTER + "\n", "Read `.atc/governance/INDEX.md`.\n", "missing the exact governance revision lock (.atc/atc.lock)"),
    (POINTER + "\n", "governance revision in `.atc/atc.lock`.\n", "missing the vendored governance index reference"),
])
def test_templates_must_carry_pointer_and_bootloader_rules(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch, pointer: str, readme: str, problem: str) -> None:
    root, _ = make_workspace(tmp_path, tmp_path_factory)
    write(root / "shared/templates/PROJECT_AGENTS.md", pointer)
    write(root / "shared/templates/ATC_README.md", readme)
    monkeypatch.setattr(validator, "ROOT", root)
    validator.FAILURES.clear()
    validator.check_templates()
    assert any(problem in failure for failure in validator.FAILURES)
    validator.FAILURES.clear()


@pytest.mark.integration
def test_a_governance_reference_without_the_pointer_line_is_rejected(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    write(project / "AGENTS.md", "# AGENTS.md\n\nshared/governance/INDEX.md\n")
    monkeypatch.setattr(validator, "ROOT", root)
    validator.FAILURES.clear()
    validator.check_project_pointer(project, "projects.demo")
    assert any("has no <!-- atc:governance --> pointer line" in failure for failure in validator.FAILURES)
    validator.FAILURES.clear()
    item = next(i for i in sync_project.build_plan(project, root) if i.path == project / "AGENTS.md")
    assert item.action == "collision"


def test_canonical_governance_validation_does_not_require_legacy_redirects(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    root, _ = make_workspace(tmp_path, tmp_path_factory)
    monkeypatch.setattr(validator, "ROOT", root)
    validator.FAILURES.clear()
    validator.check_rules_referenced_in_agents_md()
    assert validator.FAILURES == []


def test_unlisted_governance_module_is_rejected(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    root, _ = make_workspace(tmp_path, tmp_path_factory)
    write(root / "shared/governance/UNLISTED.md", "# UNLISTED.md\n")
    monkeypatch.setattr(validator, "ROOT", root)
    validator.FAILURES.clear()
    validator.check_rules_referenced_in_agents_md()
    assert any("UNLISTED.md: not listed in the governance files of atc-manifest.yaml" in failure for failure in validator.FAILURES)
    validator.FAILURES.clear()

def test_explicit_candidate_checkout_must_exist(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    root, _ = make_workspace(tmp_path, tmp_path_factory)
    monkeypatch.setattr(validator, "ROOT", root)
    validator.FAILURES.clear()
    validator.check_projects(validator.load_canonical_skills(), {"demo": tmp_path / "missing"})
    assert any("explicit candidate checkout" in failure for failure in validator.FAILURES)
    validator.FAILURES.clear()


def test_unregistered_candidate_checkout_is_rejected(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    monkeypatch.setattr(validator, "ROOT", root)
    validator.FAILURES.clear()
    validator.check_projects(validator.load_canonical_skills(), {"other": project})
    assert any("unregistered project" in failure for failure in validator.FAILURES)
    validator.FAILURES.clear()


@pytest.mark.unit
def test_no_hint_repeats_the_fix_doctor_puts_before_it() -> None:
    for token in sync_project.STOP_HINTS:
        detail = doctor._stopped("sync target", sync_project.SyncStop(token, "found")).detail
        assert "; fix: " in detail and "fix: fix" not in detail


def test_doctor_distinguishes_not_initialized_from_error(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    root, _project = make_workspace(tmp_path, tmp_path_factory, committed=True)
    assert sync_project.main(["demo"], root=root) == 0
    checks = doctor.diagnose(root, {})
    by_name = {check.name: check.status for check in checks}
    assert by_name["projects.demo.repo"] == "READY"
    assert by_name["projects.demo.worktrees"] == "NOT_INITIALIZED"
    assert by_name["projects.demo.state"] == "NOT_INITIALIZED"
    assert by_name["host"] == "READY"  # docs/WORKFLOW.md § Sharing the host: `atc doctor -v` shows the work


@pytest.mark.integration
def test_doctor_lists_each_projects_checks_in_order(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory, committed=True)
    assert sync_project.main(["demo"], root=root) == 0
    write(project / "vendor" / "atc-testkit.json", "{}\n")  # testkit_contract.RECORD: the testkit line appears
    write(root / "workspace.yaml", (root / "workspace.yaml").read_text(encoding="utf-8")
          + "  absent:\n    repo: projects/absent\n    worktrees: worktrees/absent\n    state: state/absent-data\n")
    names = [check.name for check in doctor.diagnose(root, {})]
    assert names[names.index("sync target"):names.index("pretooluse entries") + 1] == [
        "sync target", "workspace-managed adapters", "atc-worktree",
        "projects.demo.pin", "projects.demo.repo", "projects.demo.worktrees", "projects.demo.state",
        "projects.demo.testkit", "projects.demo.integration",
        "projects.absent.repo", "projects.absent.worktrees", "projects.absent.state",
        "pretooluse entries",
    ]
    status = {check.name: check.status for check in doctor.diagnose(root, {})}
    assert (status["projects.demo.testkit"], status["projects.demo.integration"]) == ("ERROR", "READY")


RECORD = """task_id: DEMO-0001
title: a title
repository: example/demo
base_sha: {sha}
scope: a scope
governance_source: example/governance
governance_revision: {sha}
branch: claude+DEMO-0001
authority: {{edit: true, commit: true, push_topic: false, integrate_main: false, push_main: false, deploy: false}}
decisions:
- {decision}
"""


@pytest.mark.integration
def test_doctor_warns_of_a_task_record_that_breaks_the_schema(
        tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory, committed=True)
    assert sync_project.main(["demo"], root=root) == 0
    agents = project / "AGENTS.md"
    write(agents, agents.read_text(encoding="utf-8") + "\n## Task records\n\n- Task prefix: DEMO\n")
    record = project / ".atc/tasks/DEMO-0001.yaml"

    def line() -> doctor.Check:
        [check] = [check for check in doctor.diagnose(root, {}) if check.name == "projects.demo.records"]
        with monkeypatch.context() as patched:
            patched.setattr(doctor, "diagnose", lambda _root, readings=None: [check])
            capsys.readouterr()
            assert doctor.main([], root) == 0
        assert capsys.readouterr().out.startswith(f"READY doctor: 0 error(s), {int(check.status == 'WARN')} warning(s)")
        return check
    write(record, RECORD.format(sha="a" * 40, decision='"storage: keep dates as integers"'))
    assert line().status == "READY"
    write(record, RECORD.format(sha="a" * 40, decision="storage: keep dates as integers"))
    found = line()
    assert found.status == "WARN"
    assert found.detail.startswith("schema-violation: DEMO-0001.yaml: decisions/0: ")
    agents.write_bytes(b"\xff\n")  # a file doctor cannot decode is a line of its own, never a traceback
    assert line().detail.startswith("not read: ")


def project_verdict(root: Path, monkeypatch: pytest.MonkeyPatch, commit: str) -> tuple[dict, int]:
    """Doctor's lines on ``root`` with ``commit`` installed, but for what the test host decides (atc on PATH, hook
    entries), and the exit code they give."""
    record = {"url": "file:///C:/hosts/governance", "subdirectory": "adapters/python",
              "vcs_info": {"vcs": "git", "commit_id": commit, "requested_revision": RELEASE}}
    monkeypatch.setattr(release_pin, "direct_url", lambda: record)
    kept = [check for check in doctor.diagnose(root, {}) if check.name in ("installed atc", "sync target",
            "workspace-managed adapters") or check.name.startswith("projects.")]
    with monkeypatch.context() as patched:
        patched.setattr(doctor, "diagnose", lambda _root, readings=None: kept)
        return {check.name: check for check in kept}, doctor.main([], root)


def commit_skill(root: Path, text: str) -> None:
    """Change the canonical skill and the workspace's own copies on the ATC checkout's main, past RELEASE."""
    skill = root / "shared/skills/demo-skill/SKILL.md"
    write(skill, skill.read_text(encoding="utf-8").replace("# Demo", text))
    sync_project.apply_plan(sync_project.root_adapter_plan(root), "sync")
    write(root / "adapters/python/x.py", f"# {text}\n")
    run_git(root, "add", "-A")
    run_git(root, *IDENTITY, "commit", "-q", "-m", text)


@pytest.mark.integration
def test_doctor_is_ready_for_a_project_synced_to_the_release_while_main_is_ahead(
        tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory, committed=True)
    release = rev(root, f"{RELEASE}^{{commit}}")
    assert sync_project.main(["demo"], root=root) == 0
    commit_skill(root, "# Demo 2")
    checks, code = project_verdict(root, monkeypatch, release)
    assert checks["installed atc"].status == "WARN" and checks["installed atc"].detail.startswith("ATC_BEHIND_MAIN")
    assert checks["sync target"] == doctor.Check("sync target", "READY", f"{RELEASE} ({release[:7]})")
    assert checks["projects.demo.integration"].status == "READY"
    assert checks["projects.demo.integration"].detail.endswith(f"managed adapters current with {RELEASE} ({release[:7]})")
    assert code == 0

    adapter = project / ".claude/skills/demo-skill/SKILL.md"
    write(adapter, adapter.read_text(encoding="utf-8") + "\nedited\n")
    checks, code = project_verdict(root, monkeypatch, release)
    assert checks["projects.demo.integration"] == doctor.Check(
        "projects.demo.integration", "ERROR", f"2 items differ from {RELEASE} ({release[:7]}); fix: atc sync demo")
    assert code == 1


@pytest.mark.integration
def test_doctor_counts_a_managed_adapter_to_prune_as_drift(
        tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory, committed=True)
    assert sync_project.main(["demo"], root=root) == 0
    write(project / ".claude/skills/gone/SKILL.md", managed_adapter("gone"))
    checks, code = project_verdict(root, monkeypatch, rev(root, f"{RELEASE}^{{commit}}"))
    assert (checks["projects.demo.integration"].status, code) == ("ERROR", 1)


@pytest.mark.integration
def test_doctor_is_ready_for_a_project_locked_ahead_of_the_installed_release(
        tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    root, _project = make_workspace(tmp_path, tmp_path_factory, committed=True)
    release = rev(root, f"{RELEASE}^{{commit}}")
    commit_skill(root, "# Demo 2")
    ahead = rev(root, "HEAD")
    assert sync_project.main(["demo", "--revision", ahead], root=root) == 0
    checks, _code = project_verdict(root, monkeypatch, release)
    assert checks["projects.demo.integration"] == doctor.Check(
        "projects.demo.integration", "READY",
        f"locked at {ahead[:7]}, ahead of {RELEASE}; sync never moves it back")


@pytest.mark.integration
def test_doctor_compares_with_the_content_repository_beside_the_workspace(
        tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """A workspace directory that holds no governance: its own tree has no manifest, its content repository has."""
    checkout, project = make_workspace(tmp_path, tmp_path_factory, committed=True)
    host = tmp_path / "host"
    shutil.copytree(project, host / "projects" / "demo")
    write(host / "workspace.yaml", f"version: 1\nworkspace_root: {host.as_posix()}\n"
          "governance_checkout: ../workspace\nprojects:\n  demo:\n    repo: projects/demo\n"
          "    worktrees: worktrees/demo\n    state: state/demo-data\n")
    assert sync_project.main(["demo"], root=host) == 0
    checks, code = project_verdict(host, monkeypatch, rev(checkout, f"{RELEASE}^{{commit}}"))
    assert {checks[name].status for name in ("sync target", "workspace-managed adapters",
                                             "projects.demo.integration")} == {"READY"}
    assert code == 0 and not any("NO_MANIFEST" in check.detail for check in checks.values())


@pytest.mark.integration
def test_doctor_without_a_sync_target_reports_it_once(
        tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    root, _project = make_workspace(tmp_path, tmp_path_factory, committed=True)
    run_git(root, "checkout", "-q", "-b", "side")
    commit_skill(root, "# Side")
    side = rev(root, "HEAD")
    run_git(root, "checkout", "-q", "main")
    checks, code = project_verdict(root, monkeypatch, side)
    assert checks["installed atc"].status == "ERROR" and code == 1
    assert checks["sync target"].status == "NOTE" and "RELEASE_NOT_ON_MAIN" in checks["sync target"].detail
    assert "projects.demo.integration" not in checks
    assert checks["workspace-managed adapters"].status == "READY", "rendered from the tip of main, not the target"
    monkeypatch.setattr(release_pin, "direct_url", lambda: None)
    run_git(root, "tag", "-d", RELEASE)
    checks = {check.name: check for check in doctor.diagnose(root, {})}
    assert checks["sync target"].status == "ERROR" and checks["sync target"].detail.startswith("NO_RELEASE_TAG: ")
    assert checks["sync target"].detail.endswith(f"; fix: {sync_project.STOP_HINTS['NO_RELEASE_TAG']}")
    assert "projects.demo.integration" not in checks


@pytest.mark.integration
def test_the_guard_hints_at_an_install_only_when_the_installed_atc_is_behind_a_release(
        tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    import guard
    root, _project = make_workspace(tmp_path, tmp_path_factory, committed=True)
    release = rev(root, f"{RELEASE}^{{commit}}")
    monkeypatch.setattr(release_pin, "direct_url", lambda: {"url": "file:///C:/hosts/governance", "vcs_info": {
        "vcs": "git", "commit_id": release, "requested_revision": RELEASE}})
    commit_skill(root, "# Demo 2")
    assert guard.skew_hint(root) is None
    run_git(root, *IDENTITY, "tag", "-a", "-m", "next", "v0.0.2")
    assert guard.skew_hint(root).startswith("this may follow from ATC_BEHIND_RELEASE: ")


def make_env_workspace(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    root, _ = make_workspace(tmp_path, tmp_path_factory, create_project=False)
    write(root / validator.GOVERNANCE_INDEX_RELATIVE, "# INDEX.md\n")
    return root


def test_atc_root_override_is_optional_and_checked_when_set(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    root = make_env_workspace(tmp_path, tmp_path_factory)
    assert validator.workspace_env_problems(root, {}) == {}
    assert validator.workspace_env_problems(root, {"ATC_ROOT": str(root)}) == {"ATC_ROOT": None}
    by_name = {check.name: check for check in doctor.diagnose(root, {})}
    assert by_name["ATC_ROOT"].status == "READY" and "unset" in by_name["ATC_ROOT"].detail
    by_name = {check.name: check for check in doctor.diagnose(root, {"ATC_ROOT": str(root)})}
    assert by_name["ATC_ROOT"].status == "READY" and "same checkout" in by_name["ATC_ROOT"].detail


@pytest.mark.unit
def test_doctor_says_how_to_get_a_missing_workspace_map(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory,
                                                        capsys: pytest.CaptureFixture[str]) -> None:
    root, _ = make_workspace(tmp_path, tmp_path_factory)
    (root / "workspace.yaml").unlink()
    assert doctor.main([], root=root) == 1
    assert (f"workspace.yaml: missing; fix: {cli_conventions.NO_WORKSPACE_HINT}"
            in capsys.readouterr().out.replace("ERROR ", ""))


@pytest.mark.unit
@pytest.mark.parametrize("damage", ["missing", "typo", "another root"])
def test_doctor_names_a_bad_map_alone(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, damage: str) -> None:
    root, _ = make_workspace(tmp_path, tmp_path_factory)
    path = root / "workspace.yaml"
    if damage == "missing":
        path.unlink()
    elif damage == "typo":
        path.write_text("projects: [\n", encoding="utf-8")
    else:
        path.write_text(path.read_text(encoding="utf-8").replace(root.as_posix(), tmp_path.as_posix()), encoding="utf-8")
    readings: dict = {}
    checks = doctor.diagnose(root, {}, readings=readings)
    assert [check.name for check in checks if check.status == "ERROR" and check.name != "atc command"] == ["workspace.yaml"]
    assert checks[-1].name == "PyYAML" and readings["leftovers"] is None
    [bad] = [check for check in checks if check.name == "workspace.yaml"]
    assert bad.detail.endswith(cli_conventions.NO_WORKSPACE_HINT) == (damage == "missing")


@pytest.mark.unit
def test_atc_root_must_be_the_workspace_directory(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    root = make_env_workspace(tmp_path, tmp_path_factory)
    problems = validator.workspace_env_problems(root, {"ATC_ROOT": str(root / "workspace.yaml")})
    assert "must be the workspace directory" in problems["ATC_ROOT"]
    other = make_env_workspace(tmp_path / "other", tmp_path_factory)
    assert validator.workspace_env_problems(root, {"ATC_ROOT": str(other)})["ATC_ROOT"].startswith("resolves to")


@pytest.mark.unit
def test_atc_root_must_hold_workspace_yaml_not_governance(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    root, _ = make_workspace(tmp_path, tmp_path_factory, create_project=False)
    (root / validator.GOVERNANCE_INDEX_RELATIVE).unlink()
    assert validator.workspace_env_problems(root, {"ATC_ROOT": str(root)}) == {"ATC_ROOT": None}
    (root / "workspace.yaml").unlink()
    problems = validator.workspace_env_problems(root, {"ATC_ROOT": str(root)})
    assert "workspace.yaml missing" in problems["ATC_ROOT"]


def test_doctor_requires_the_atc_command(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    root = make_env_workspace(tmp_path, tmp_path_factory)
    by_name = {check.name: check for check in doctor.diagnose(root, {"PATH": str(tmp_path / "empty")})}
    detail = by_name["atc command"].detail
    assert by_name["atc command"].status == "ERROR"
    assert detail.endswith(f'uv tool install --force --python {release_pin.PYTHON} "git+<source>@<tag>#subdirectory=adapters/python"')


def test_validator_fails_on_mismatched_atc_root(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    root = make_env_workspace(tmp_path, tmp_path_factory)
    other = make_env_workspace(tmp_path / "other", tmp_path_factory)
    monkeypatch.setattr(validator, "ROOT", root)
    monkeypatch.setenv("ATC_ROOT", str(other))
    validator.FAILURES.clear()
    validator.check_workspace_env()
    assert len(validator.FAILURES) == 1 and validator.FAILURES[0].startswith("ATC_ROOT: resolves to")
    validator.FAILURES.clear()


def check_registered_projects(root: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    monkeypatch.setattr(validator, "ROOT", root)
    validator.FAILURES.clear()
    validator.check_projects(validator.load_canonical_skills())
    failures = list(validator.FAILURES)
    validator.FAILURES.clear()
    return failures


def test_canonical_skill_requires_a_description(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    root, _ = make_workspace(tmp_path, tmp_path_factory)
    write(root / "shared/skills/demo-skill/SKILL.md", "---\nname: demo-skill\nadoption: baseline\n---\n\n# Demo\n")
    monkeypatch.setattr(validator, "ROOT", root)
    validator.FAILURES.clear()
    validator.load_canonical_skills()
    assert any("missing description" in failure for failure in validator.FAILURES)
    validator.FAILURES.clear()


def test_removed_canonical_skill_leaves_an_orphaned_workspace_adapter(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    root, _ = make_workspace(tmp_path, tmp_path_factory)
    (root / "shared/skills/demo-skill/SKILL.md").unlink()
    (root / "shared/skills/demo-skill").rmdir()
    monkeypatch.setattr(validator, "ROOT", root)
    validator.FAILURES.clear()
    validator.check_adapter_tree(root, validator.load_canonical_skills(), label="workspace root", required=set())
    assert any("orphaned adapter" in failure for failure in validator.FAILURES)
    validator.FAILURES.clear()


def test_adapter_from_an_older_release_is_stale_but_still_owned(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    sync_project.apply_plan(sync_project.build_plan(project, root), "sync")
    target = project / ".claude/skills/demo-skill/SKILL.md"
    write(target, managed_adapter("demo-skill"))
    failures = check_registered_projects(root, monkeypatch)
    assert any("content drifted from canonical" in failure for failure in failures)
    assert sync_project.run("sync", [("demo", project)], root) == 0
    assert target.read_text(encoding="utf-8") == validator.render_adapter(root, "demo-skill", ".claude")
    assert check_registered_projects(root, monkeypatch) == []


def test_supporting_files_are_copied_checked_and_pruned_with_the_adapter(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    write(root / "shared/skills/demo-skill/references/guide.md", "# Guide\n")
    write(root / "shared/skills/demo-skill/adapters/claude.md", "Claude only.\n")
    sync_project.apply_plan(sync_project.root_adapter_plan(root), "sync")
    assert sync_project.run("sync", [("demo", project)], root) == 0
    for base in (root, project):
        for tool in (".claude", ".agents"):
            adapter = base / tool / "skills/demo-skill"
            assert (adapter / "references/guide.md").read_text(encoding="utf-8") == "# Guide\n"
            assert not (adapter / "adapters").exists()
    assert check_registered_projects(root, monkeypatch) == []
    assert not changed(sync_project.build_plan(project, root))

    copy = project / ".agents/skills/demo-skill/references/guide.md"
    write(copy, "# Edited\n")
    write(project / ".agents/skills/demo-skill/references/stale.md", "old\n")
    (project / ".claude/skills/demo-skill/references/guide.md").unlink()
    failures = check_registered_projects(root, monkeypatch)
    assert any("guide.md: drifted from" in failure for failure in failures)
    assert any("stale.md: not in shared/skills/demo-skill/" in failure for failure in failures)
    assert any("guide.md: missing supporting file" in failure for failure in failures)
    assert sync_project.run("sync", [("demo", project)], root) == 0
    assert copy.read_text(encoding="utf-8") == "# Guide\n"
    assert not (project / ".agents/skills/demo-skill/references/stale.md").exists()
    assert check_registered_projects(root, monkeypatch) == []


@pytest.mark.parametrize("where", ["project", "root"])
def test_adapter_directory_without_a_managed_skill_md_keeps_its_files(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch, where: str) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    write(root / "shared/skills/demo-skill/references/guide.md", "# Guide\n")
    base = project if where == "project" else root
    plan_for = (lambda: sync_project.build_plan(project, root)) if where == "project" else (lambda: sync_project.root_adapter_plan(root))
    no_skill_md = base / ".claude/skills/demo-skill"
    shutil.rmtree(no_skill_md, ignore_errors=True)
    write(no_skill_md / "notes/mine.md", "mine\n")
    unmanaged = base / ".agents/skills/demo-skill"
    shutil.rmtree(unmanaged, ignore_errors=True)
    write(unmanaged / "SKILL.md", "---\nname: demo-skill\ndescription: local\n---\n\n# Local\n")
    write(unmanaged / "own.md", "own\n")
    plan = plan_for()
    assert any(item.action == "collision" and item.path == no_skill_md / "SKILL.md" for item in plan)
    assert any(item.action == "collision" and item.path == unmanaged / "SKILL.md" for item in plan)
    assert not [item for item in plan if item.path.is_relative_to(no_skill_md) or item.path.is_relative_to(unmanaged) if item.action != "collision"]
    sync_project.apply_plan(plan, "sync")
    assert (no_skill_md / "notes/mine.md").is_file() and not (no_skill_md / "SKILL.md").exists()
    assert (unmanaged / "own.md").is_file() and not (unmanaged / "references").exists()
    monkeypatch.setattr(validator, "ROOT", root)
    validator.FAILURES.clear()
    validator.check_adapter_tree(base, validator.load_canonical_skills(), label="tree", required=set())
    assert not [failure for failure in validator.FAILURES if "own.md" in failure or "supporting file" in failure]
    validator.FAILURES.clear()


def test_dangling_skill_md_link_is_a_collision_and_never_written_through(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    adapter = project / ".claude/skills/demo-skill"
    adapter.mkdir(parents=True)
    moved = tmp_path / "moved/SKILL.md"
    try:
        (adapter / "SKILL.md").symlink_to(moved)
    except OSError:
        pytest.skip("this host cannot create symlinks")
    write(adapter / "mine.md", "mine\n")
    plan = sync_project.build_plan(project, root)
    assert any(item.action == "collision" and item.path == adapter / "SKILL.md" for item in plan)
    sync_project.apply_plan(plan, "sync")
    assert (adapter / "mine.md").is_file() and (adapter / "SKILL.md").is_symlink() and not moved.parent.exists()


def test_supporting_file_must_be_plain_named_utf8_text_and_caches_are_ignored(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    cache = root / "shared/skills/demo-skill/__pycache__/helper.cpython-313.pyc"
    cache.parent.mkdir(parents=True)
    cache.write_bytes(b"\xff\xfe")
    assert validator.supporting_files(root, "demo-skill") == {}
    sync_project.apply_plan(sync_project.root_adapter_plan(root), "sync")
    assert not (root / ".claude/skills/demo-skill/__pycache__").exists()

    for name, content, message in (("logo.bin", b"\xff\xfe", "must be UTF-8 text"), ("a b.md", b"x\n", "path must use only")):
        bad = root / "shared/skills/demo-skill" / name
        bad.write_bytes(content)
        monkeypatch.setattr(validator, "ROOT", root)
        validator.FAILURES.clear()
        validator.check_adapter_tree(root, validator.load_canonical_skills(), label="workspace root", required=set())
        assert len([failure for failure in validator.FAILURES if message in failure]) == 1
        validator.FAILURES.clear()
        before = sorted(p for p in root.rglob("*") if ".git" not in p.parts)
        assert sync_project.root_main(["--root"], root) != 0
        assert message in capsys.readouterr().err
        assert sorted(p for p in root.rglob("*") if ".git" not in p.parts) == before
        bad.unlink()


def test_registered_project_must_carry_every_baseline_adapter(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    sync_project.apply_plan(sync_project.build_plan(project, root), "sync")
    assert check_registered_projects(root, monkeypatch) == []
    (project / ".claude/skills/demo-skill/SKILL.md").unlink()
    (project / ".claude/skills/demo-skill").rmdir()
    failures = check_registered_projects(root, monkeypatch)
    assert failures == ["projects.demo: .claude/skills/demo-skill/ missing"]


def test_registered_project_may_omit_an_optional_skill(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    sync_project.apply_plan(sync_project.build_plan(project, root), "sync")
    write(root / "shared/skills/optional-skill/SKILL.md", "---\nname: optional-skill\ndescription: optional\n---\n\n# Optional\n")
    for tool in (".agents", ".claude"):
        write(root / tool / "skills/optional-skill/SKILL.md", managed_adapter("optional-skill", "optional"))
    assert check_registered_projects(root, monkeypatch) == []


def test_registered_project_adapter_must_match_canonical_description(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    sync_project.apply_plan(sync_project.build_plan(project, root), "sync")
    write(project / ".agents/skills/demo-skill/SKILL.md", managed_adapter("demo-skill", "drifted"))
    failures = check_registered_projects(root, monkeypatch)
    assert any("description drifted from canonical" in failure for failure in failures)


def test_user_level_duplicate_of_a_canonical_skill_is_rejected(tmp_path: Path) -> None:
    home = tmp_path / "home"
    write(home / ".claude/skills/demo-skill/SKILL.md", "duplicate\n")
    write(home / ".claude/skills/unrelated/SKILL.md", "user skill\n")
    validator.FAILURES.clear()
    validator.check_user_level_duplicates({"demo-skill": {}}, home)
    assert len(validator.FAILURES) == 1
    assert "user-level duplicate of canonical shared skill 'demo-skill'" in validator.FAILURES[0]
    validator.FAILURES.clear()


def contract_adapter(root: Path, tool: str = ".dsh", requires: int | None = 1) -> str:
    """The rendered bound-skill adapter, optionally with a wrong or missing requires-contract line."""
    adapter = validator.render_adapter(root, "bound-skill", tool)
    if requires == 1:
        return adapter
    return adapter.replace("requires-contract: 1\n", "" if requires is None else f"requires-contract: {requires}\n")


def add_contract_skill(root: Path, tools: tuple[str, ...] = (".claude", ".agents", ".dsh"), requires: int | None = 1) -> None:
    write(root / "shared/skills/bound-skill/SKILL.md", "---\nname: bound-skill\ndescription: contract skill\ncontract: 1\n---\n\n# Bound\n")
    for tool in tools:
        write(root / tool / "skills/bound-skill/SKILL.md", contract_adapter(root, tool, requires))


def workspace_root_failures(root: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    monkeypatch.setattr(validator, "ROOT", root)
    validator.FAILURES.clear()
    canonical = validator.load_canonical_skills()
    validator.check_adapter_tree(root, canonical, label="workspace root", required=set(canonical))
    failures = list(validator.FAILURES)
    validator.FAILURES.clear()
    return failures


def test_contract_skill_needs_a_dsh_adapter_too(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    root, _ = make_workspace(tmp_path, tmp_path_factory)
    add_contract_skill(root)
    assert workspace_root_failures(root, monkeypatch) == []
    (root / ".dsh/skills/bound-skill/SKILL.md").unlink()
    (root / ".dsh/skills/bound-skill").rmdir()
    assert workspace_root_failures(root, monkeypatch) == ["workspace root: .dsh/skills/bound-skill/ missing"]


@pytest.mark.unit
def test_a_skill_without_a_contract_needs_a_dsh_adapter_at_the_root_too(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    root, _ = make_workspace(tmp_path, tmp_path_factory)
    assert workspace_root_failures(root, monkeypatch) == []
    shutil.rmtree(root / ".dsh/skills/demo-skill")
    assert workspace_root_failures(root, monkeypatch) == ["workspace root: .dsh/skills/demo-skill/ missing"]


@pytest.mark.parametrize("requires", [2, None])
def test_adapter_requires_contract_must_match_canonical(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch, requires: int | None) -> None:
    root, _ = make_workspace(tmp_path, tmp_path_factory)
    add_contract_skill(root, requires=requires)
    failures = workspace_root_failures(root, monkeypatch)
    assert len(failures) == 3
    assert all("content drifted from canonical" in failure for failure in failures)


def test_bare_contract_key_is_rejected(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    root, _ = make_workspace(tmp_path, tmp_path_factory)
    add_contract_skill(root)
    canonical_file = root / "shared/skills/bound-skill/SKILL.md"
    canonical_file.write_text(
        canonical_file.read_text(encoding="utf-8").replace("contract: 1\n", "contract:\n"), encoding="utf-8"
    )
    monkeypatch.setattr(validator, "ROOT", root)
    validator.FAILURES.clear()
    validator.load_canonical_skills()
    failures = list(validator.FAILURES)
    validator.FAILURES.clear()
    assert failures == [f"{canonical_file}: contract must be a positive integer, got None"]
    # Anything the contract check rejects is equally not a declaration.
    for rejected in (None, True, False, 0, -1, "1", 1.0):
        assert not validator.declares_contract({"contract": rejected}), rejected


def test_orphaned_dsh_adapter_is_flagged(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    root, _ = make_workspace(tmp_path, tmp_path_factory)
    write(root / ".dsh/skills/gone/SKILL.md", managed_adapter("gone"))
    assert any(".dsh/skills/gone/ is a managed adapter" in failure for failure in workspace_root_failures(root, monkeypatch))


def test_canonical_description_over_the_catalog_limit_is_rejected(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    root, _ = make_workspace(tmp_path, tmp_path_factory)
    long = "x" * (validator.MAX_DESCRIPTION + 1)
    write(root / "shared/skills/demo-skill/SKILL.md", f"---\nname: demo-skill\ndescription: {long}\nadoption: baseline\n---\n\n# Demo\n")
    monkeypatch.setattr(validator, "ROOT", root)
    validator.FAILURES.clear()
    validator.load_canonical_skills()
    assert any("description is 501 characters, limit 500" in failure for failure in validator.FAILURES)
    validator.FAILURES.clear()


@pytest.mark.unit
@pytest.mark.parametrize("tool_dirs", [validator.TOOL_DIRS, (".claude",), (".agents", ".dsh")], ids=" ".join)
def test_sync_plans_every_baseline_skill_in_every_selected_tool_dir(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, tool_dirs: tuple[str, ...]) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    add_contract_skill(root)
    text = (root / "shared/skills/bound-skill/SKILL.md").read_text(encoding="utf-8")
    write(root / "shared/skills/bound-skill/SKILL.md", text.replace("contract: 1\n", "contract: 1\nadoption: baseline\n"))
    targets = {item.path for item in sync_project.build_plan(project, root, tool_dirs=tool_dirs) if item.action == "create"}
    for skill in ("bound-skill", "demo-skill"):
        for tool_dir in validator.TOOL_DIRS:
            assert (project / tool_dir / "skills" / skill / "SKILL.md" in targets) == (tool_dir in tool_dirs)


def canonical_cli(root: Path) -> Path:
    return root / "adapters/python/src/atc_cli/scripts/managed_worktree.py"


def write_cli_stub(root: Path) -> None:
    canonical_cli(root).parent.mkdir(parents=True, exist_ok=True)
    canonical_cli(root).write_text("import sys\n\nsys.exit(0 if '--help' in sys.argv else 1)\n", encoding="utf-8")


def test_doctor_reports_managed_worktree_readiness(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    root, _ = make_workspace(tmp_path, tmp_path_factory)
    write_cli_stub(root)
    environ = {"CODEX_HOME": str(tmp_path / "codex")}
    by_name = {check.name: check for check in doctor.diagnose(root, environ)}
    assert by_name["atc-worktree"].status == "READY"
    assert "contract 2" in by_name["atc-worktree"].detail
    write(tmp_path / "codex/config.toml", f"[desktop]\ngit-worktree-root = '{(root / 'worktrees').as_posix()}'\n")
    check = {c.name: c for c in doctor.diagnose(root, environ)}["atc-worktree"]
    assert check.status == "ERROR"
    assert "codex-app" in check.detail and "CONFIG-ONLY" in check.detail
    canonical_cli(root).unlink()
    assert {c.name: c for c in doctor.diagnose(root, environ)}["atc-worktree"].status == "ERROR"
    canonical_cli(root).write_text("this is not python\n", encoding="utf-8")
    assert {c.name: c for c in doctor.diagnose(root, environ)}["atc-worktree"].status == "ERROR"


def found_leftovers(**lists: list) -> dict[str, list]:
    return {"home": [], "tmp": [], "scratches": [], "worktrees": [], "errors": [], **lists}


@pytest.mark.unit
def test_leftovers_are_one_warning_per_list_with_three_names() -> None:
    assert doctor.leftover_checks(found_leftovers()) == [doctor.Check("leftovers", "READY", "none")]
    home = [{"path": os.path.join("h", name), "detail": "outside the layout"} for name in "abcd"]
    stray = [{"path": os.path.join("w", "squash116"), "detail": "a worktree of demo outside the managed places"}]
    checks = doctor.leftover_checks(found_leftovers(home=home, worktrees=stray, errors=["tmp: denied"]))
    assert [(check.name, check.status) for check in checks] == [
        ("leftovers in ~/.atc", "WARN"), ("leftover worktrees", "WARN"), ("leftovers", "WARN")]
    assert checks[0].detail.startswith("4 outside the layout (a, b, c, ...); the Owner decides")
    assert checks[1].detail.startswith(f"1 outside the managed places ({os.path.join('w', 'squash116')}); the Owner removes")
    assert checks[2].detail == "not read: tmp: denied"


@pytest.mark.integration
def test_doctor_reports_leftovers_and_they_leave_its_exit_code_alone(
        tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    root, _project = make_workspace(tmp_path, tmp_path_factory)
    found = found_leftovers(tmp=[{"path": os.path.join("t", "0cb"), "detail": "not registered, older than seven days"}])
    monkeypatch.setattr(leftovers, "collect", lambda _root, _environ: found)
    line = {check.name: check for check in doctor.diagnose(root, {})}["leftovers in <tmp>"]
    assert line.status == "WARN" and "(0cb)" in line.detail
    monkeypatch.setattr(doctor, "diagnose", lambda _root, readings: readings.update(
        worker_pool={}, host={}, memory=None, leftovers=found) or doctor.leftover_checks(found))
    assert doctor.main(["--json"], root) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["verdict"] == "READY" and payload["leftovers"] == found


@pytest.mark.integration
def test_doctor_json_reads_each_host_source_once_and_its_fields_are_what_its_lines_show(
        tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    """docs/TESTKIT.md § Host worker budget: one reading per source feeds both the field and its lines."""
    root, _project = make_workspace(tmp_path, tmp_path_factory)
    calls = {"worker_pool": 0, "host": 0, "memory": 0, "leftovers": 0}

    def reading(field: str, value):
        def read(*_args):
            calls[field] += 1
            return value(calls[field])
        return read

    monkeypatch.setattr(doctor, "worker_pool", reading("worker_pool", lambda n: {"state": "off", "detail": f"off {n}"}))
    monkeypatch.setattr(doctor, "host_work", reading("host", lambda n: {"state": "read", "detail": f"work {n}"}))
    monkeypatch.setattr(doctor, "memory", reading("memory", lambda n: {"detail": f"memory {n}", "warnings": []}))
    monkeypatch.setattr(doctor, "leftover_lists", reading("leftovers", lambda n: found_leftovers(errors=[f"read {n}"])))
    doctor.main(["--json"], root)
    payload = json.loads(capsys.readouterr().out)
    assert calls == {"worker_pool": 1, "host": 1, "memory": 1, "leftovers": 1}
    assert (payload["worker_pool"]["detail"], payload["host"]["detail"], payload["memory"]["detail"],
            payload["leftovers"]["errors"]) == ("off 1", "work 1", "memory 1", ["read 1"])
    lines = {check["name"]: check["detail"] for check in payload["checks"]}
    assert (lines["worker pool"], lines["host"], lines["memory"], lines["leftovers"]) == (
        "off 1", "work 1", "memory 1", "not read: read 1")


def run_doctor(scripts: Path, workspace_root: Path, *args: str) -> subprocess.CompletedProcess:
    home = workspace_root / "home"  # the child inventories a home of its own, not the host's
    home.mkdir(exist_ok=True)
    environ = {**os.environ, "PYTHONPATH": str(scripts), "PYTHONIOENCODING": "utf-8", "HOME": str(home),
               "USERPROFILE": str(home)}
    return subprocess.run(
        [sys.executable, str(scripts / "doctor.py"), *args],
        cwd=scripts.parent,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=environ,
    )


def managed_worktree_line(stdout: str) -> str:
    return next(line for line in stdout.splitlines() if "atc-worktree" in line)


def write_minimal_workspace(root: Path) -> None:
    """Just enough workspace that doctor has no unrelated error to report."""
    run_git(root, "init", "-q", "-b", "main")
    write(root / "workspace.yaml", f"version: 1\nworkspace_root: {root.as_posix()}\nprojects: {{}}\n")
    write(root / validator.GOVERNANCE_INDEX_RELATIVE, "# Policy\n")


def test_doctor_exposes_the_managed_worktree_capability_when_it_loads() -> None:
    """The guard must leave a working module usable, not shadow it."""
    assert doctor.managed_worktree is not None
    assert doctor.WORKTREE_IMPORT_ERROR == ""


def test_doctor_starts_and_reports_a_missing_managed_worktree_module(tmp_path: Path) -> None:
    """Only a real startup exercises the import guard; diagnose() on the live module cannot."""
    scripts = tmp_path / "adapters" / "python" / "src" / "atc_cli" / "scripts"  # doctor's ROOT is parents[5] of its own file
    shutil.copytree(Path(doctor.__file__).resolve().parent, scripts)
    real_module = scripts / "managed_worktree.py"
    write_minimal_workspace(tmp_path)
    real_module.unlink()

    missing = run_doctor(scripts, tmp_path)
    assert "Traceback" not in missing.stderr and "Traceback" not in missing.stdout
    line = managed_worktree_line(missing.stdout)
    assert "ERROR" in line
    assert "could not be loaded" in line

    # A module that cannot be compiled must be reported the same way.
    real_module.write_text("def broken(:\n", encoding="utf-8")
    broken = run_doctor(scripts, tmp_path)
    assert "Traceback" not in broken.stderr and "Traceback" not in broken.stdout
    assert "could not be loaded" in managed_worktree_line(broken.stdout)

    # With the real module present, doctor must load it rather than die or disable it.
    shutil.copy(Path(doctor.managed_worktree.__file__), real_module)
    present = run_doctor(scripts, tmp_path, "-v")  # READY checks print only with -v
    assert "Traceback" not in present.stderr and "Traceback" not in present.stdout
    assert "could not be loaded" not in present.stdout
    assert "contract 2" in managed_worktree_line(present.stdout)



@pytest.mark.parametrize("tool", [".agents", ".claude", ".dsh"])
def test_adopted_opt_in_drift_check_sync_and_idempotence(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, tool: str, capsys: pytest.CaptureFixture[str]) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    add_contract_skill(root)
    sync_project.run("sync", [("demo", project)], root)
    target = project / tool / "skills/bound-skill/SKILL.md"
    expected = (root / tool / "skills/bound-skill/SKILL.md").read_text(encoding="utf-8")
    original = expected + "\ncontent drift\n"
    write(target, original)
    commit_project(project)
    assert sync_project.run("check", [("demo", project)], root) == 1
    assert "STOP DRIFT" in capsys.readouterr().err
    assert target.read_text(encoding="utf-8") == original
    assert sync_project.run("sync", [("demo", project)], root) == 0
    assert target.read_text(encoding="utf-8") == expected
    for other in set(validator.TOOL_DIRS) - {tool}:  # adopted in one directory, so complete in every selected one
        assert (project / other / "skills/bound-skill/SKILL.md").read_text(encoding="utf-8") == \
            (root / other / "skills/bound-skill/SKILL.md").read_text(encoding="utf-8")
    before = target.read_bytes()
    assert sync_project.run("sync", [("demo", project)], root) == 0
    assert target.read_bytes() == before
    assert not changed(sync_project.build_plan(project, root))


def test_unadopted_opt_in_contract_skill_is_not_installed(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    add_contract_skill(root)
    assert sync_project.run("sync", [("demo", project)], root) == 0
    for tool in validator.TOOL_DIRS:
        assert not (project / tool / "skills/bound-skill").exists()


@pytest.mark.parametrize("baseline", [False, True])
@pytest.mark.parametrize("field,value", [
    ("managed-by", None), ("managed-by", "project"),
    ("canonical", None), ("canonical", "other-skill"),
    ("name", "other-skill"),
])
def test_adapter_identity_collision_blocks_sync(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, baseline: bool, field: str, value: str | None) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    add_contract_skill(root)
    canonical = root / "shared/skills/bound-skill/SKILL.md"
    if baseline:
        write(canonical, canonical.read_text(encoding="utf-8").replace("contract: 1\n", "contract: 1\nadoption: baseline\n"))
    target = project / ".dsh/skills/bound-skill/SKILL.md"
    text = contract_adapter(root)
    old_value = {"managed-by": "agent-traffic-control", "canonical": "bound-skill", "name": "bound-skill"}[field]
    original = text.replace(f"{field}: {old_value}\n", "" if value is None else f"{field}: {value}\n")
    write(target, original)
    commit_project(project)
    assert sync_project.run("check", [("demo", project)], root) == 1
    assert sync_project.run("sync", [("demo", project)], root) == 1
    assert target.read_text(encoding="utf-8") == original
    assert not (project / "CLAUDE.md").exists()


@pytest.mark.parametrize("baseline", [False, True])
def test_adapter_line_endings_only_skip_but_content_drift_updates(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, baseline: bool) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    add_contract_skill(root)
    canonical = root / "shared/skills/bound-skill/SKILL.md"
    if baseline:
        write(canonical, canonical.read_text(encoding="utf-8").replace("contract: 1\n", "contract: 1\nadoption: baseline\n"))
    target = project / ".dsh/skills/bound-skill/SKILL.md"
    source = root / ".dsh/skills/bound-skill/SKILL.md"
    expected = source.read_text(encoding="utf-8")
    target.parent.mkdir(parents=True)
    target.write_bytes(expected.replace("\n", "\r\n").encode("utf-8"))
    before = target.read_bytes()
    plan = sync_project.build_plan(project, root)
    assert next(item.action for item in plan if item.path == target) == "skip"
    sync_project.apply_plan(plan, "sync")
    assert target.read_bytes() == before
    target.write_bytes((expected + "\nreal drift\n").replace("\n", "\r\n").encode("utf-8"))
    plan = sync_project.build_plan(project, root)
    assert next(item.action for item in plan if item.path == target) == "update"


@pytest.mark.integration
def test_opt_in_dsh_sync_carries_the_contract_and_the_dsh_overlay(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    add_contract_skill(root, tools=())
    write(root / "shared/skills/bound-skill/adapters/dsh.md", "dsh constant.\n")
    write(root / "shared/skills/bound-skill/adapters/claude.md", "Claude constant.\n")
    sync_project.apply_plan(sync_project.root_adapter_plan(root), "sync")
    target = project / ".dsh/skills/bound-skill/SKILL.md"
    write(target, validator.render_adapter(root, "bound-skill", ".dsh") + "\nstale drift\n")
    assert sync_project.run("sync", [("demo", project)], root) == 0
    actual = target.read_text(encoding="utf-8")
    assert actual == (root / ".dsh/skills/bound-skill/SKILL.md").read_text(encoding="utf-8")
    assert "requires-contract: 1" in actual and actual.endswith("# Bound\n\ndsh constant.\n")
    assert "Claude constant." not in actual
    for tool in (".agents", ".claude"):
        assert (project / tool / "skills/bound-skill/SKILL.md").is_file()


@pytest.mark.parametrize("original", ["# Local skill\n", "---\n[invalid\n---\n", "---\n- local\n---\n"])
def test_uncertain_opt_in_metadata_is_collision(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, original: str) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    add_contract_skill(root)
    target = project / ".dsh/skills/bound-skill/SKILL.md"
    write(target, original)
    assert sync_project.run("sync", [("demo", project)], root) == 1
    assert target.read_text(encoding="utf-8") == original


def test_root_adapter_with_foreign_identity_is_a_collision(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    add_contract_skill(root)
    source = root / ".dsh/skills/bound-skill/SKILL.md"
    foreign = contract_adapter(root).replace("canonical: bound-skill", "canonical: other-skill")
    write(source, foreign)
    assert sync_project.run("sync", [("demo", project)], root) == 1
    assert source.read_text(encoding="utf-8") == foreign


def test_root_adapter_sync_renders_invocation_flag_for_claude_only(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    root, _ = make_workspace(tmp_path, tmp_path_factory)
    write(
        root / "shared/skills/demo-skill/SKILL.md",
        "---\nname: demo-skill\ndescription: sharper trigger\nadoption: baseline\ninvocation: user\n---\n\n# Demo\n",
    )
    claude_adapter = root / ".claude/skills/demo-skill/SKILL.md"
    plan = sync_project.root_adapter_plan(root)
    updates = [item for item in plan if item.action == "update"]
    assert {item.path for item in updates} == {
        claude_adapter,
        root / ".agents/skills/demo-skill/SKILL.md",
        root / ".dsh/skills/demo-skill/SKILL.md",
    }
    sync_project.apply_plan(plan, "sync")
    synced = claude_adapter.read_text(encoding="utf-8")
    assert "description: sharper trigger" in synced
    assert "disable-model-invocation: true" in synced
    assert "\nadoption:" not in synced and "\ninvocation:" not in synced
    assert "disable-model-invocation" not in (root / ".agents/skills/demo-skill/SKILL.md").read_text(encoding="utf-8")
    assert not [item for item in sync_project.root_adapter_plan(root) if item.action != "skip"]


def test_run_syncs_root_adapters_before_projects(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str]) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    sync_project.apply_plan(sync_project.build_plan(project, root), "sync")
    write(
        root / "shared/skills/demo-skill/SKILL.md",
        "---\nname: demo-skill\ndescription: sharper trigger\nadoption: baseline\n---\n\n# Demo\n",
    )
    assert sync_project.run("sync", [("demo", project)], root) == 0
    captured = capsys.readouterr()
    assert captured.out.splitlines()[0].startswith("root ~")
    assert not captured.err
    for tool in (".agents", ".claude"):
        text = (project / tool / "skills/demo-skill/SKILL.md").read_text(encoding="utf-8")
        assert "description: sharper trigger" in text


def test_check_mode_reports_root_drift_without_writing(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str]) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    write(
        root / "shared/skills/demo-skill/SKILL.md",
        "---\nname: demo-skill\ndescription: sharper trigger\nadoption: baseline\n---\n\n# Demo\n",
    )
    assert sync_project.run("check", [("demo", project)], root) == 1
    assert "STOP DRIFT" in capsys.readouterr().err
    assert "description: test skill" in (root / ".claude/skills/demo-skill/SKILL.md").read_text(encoding="utf-8")


@pytest.mark.integration
def test_sync_check_reads_user_level_copies_from_the_user_home(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, user_home: Path) -> None:
    root, _ = make_workspace(tmp_path, tmp_path_factory)
    assert not any("user-level" in p for p in validator.project_problems(root))
    write(user_home / ".claude/skills/demo-skill/SKILL.md", "# a user-level copy\n")
    found = [p for p in validator.project_problems(root) if "user-level duplicate" in p]
    assert len(found) == 1 and str(user_home) in found[0]


@pytest.mark.unit
def test_the_design_citation_hook() -> None:
    """The root's no-design-citation hook (docs/TASKS.md § Closed records): a design path outside the designs and
    the records fails the lint stage."""
    design = "docs/design/"  # spelled in parts, so the hook reads no whole design path here
    config = yaml.safe_load((Path(__file__).resolve().parents[3] / ".pre-commit-config.yaml").read_text(encoding="utf-8"))
    hook = next(hook for repo in config["repos"] for hook in repo["hooks"] if hook["id"] == "no-design-citation")
    entry, exclude = re.compile(hook["entry"]), re.compile(hook["exclude"])
    assert hook["language"] == "pygrep"
    assert entry.search(design + "ATC-0060.md") and not entry.search(design + "<task ID>.md")
    assert exclude.match(design + "ATC-0001.md") and exclude.match(".atc/tasks/ATC-0001.yaml")
    assert not exclude.match("docs/TASKS.md")
