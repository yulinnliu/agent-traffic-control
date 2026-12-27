"""The manifest, the content repository and the refusal of a revision without one (docs/LAYOUT.md § The manifest)."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

import content
import manifest as mf
import sync_project
import validate_workspace as validator
import workspace_files
from test_tooling import MANIFEST, RELEASE, make_workspace, run_git, user_home, write  # noqa: F401

COMMIT = ("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m")


def git_out(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


@pytest.mark.unit
def test_the_repository_manifest_names_what_sync_delivers() -> None:
    found = mf.load(sync_project.ROOT)
    assert found.governance_modules()[0] == "INDEX.md"
    assert found.skills_source() == "shared/skills"
    # Adopting the lint stage is a project's own commit: sync never delivers .pre-commit-config.yaml.
    assert found.files(mf.CREATE_ONLY) == [("CLAUDE.md", "CLAUDE.md")]
    assert ".pre-commit-config.yaml" not in {target for mode in (mf.CREATE_ONLY, mf.OWNED)
                                             for _source, target in found.files(mode)}
    assert {target for _source, target in found.files(mf.OWNED)} >= {
        ".atc/lint/ruff.toml", ".atc/lint/markdownlint.jsonc", ".atc/lint/vale.ini",
        ".atc/lint/vale/ATC/RoleTerms.yml", ".atc/lint/vale/ATC/OwnerCase.yml", ".atc/lint/vale/ATC/FinalState.yml"}
    assert [entry.id for entry in found.entries("workspace")] == ["workspace-policy", "workspace-skills"]


@pytest.mark.unit
def test_a_workspace_owned_item_may_lie_outside_atc() -> None:
    """The `.atc/` rule tells a project's testkit what sync owns; a workspace directory runs no testkit."""
    found = mf.parse(MANIFEST + "workspace:\n  - {id: w, source: a.md, target: policies/a.md, mode: owned}\n")
    assert found.files(mf.OWNED, "workspace") == [("a.md", "policies/a.md")]


@pytest.mark.unit
@pytest.mark.parametrize("text, detail", [
    ("manifest: 2\nmin_atc: 0.7.0\nproject: []\n", "manifest must be 1"),
    ("manifest: 1\nmin_atc: seven\nproject: []\n", "min_atc must be MAJOR.MINOR.PATCH"),
    ("manifest: 1\nmin_atc: 0.7.0\nproject: []\nextra: 1\n", "unknown keys extra"),
    (MANIFEST.replace("mode: owned}", "mode: rewrite}", 1), "mode must be one of"),
    (MANIFEST.replace("source: CLAUDE.md", "source: ../CLAUDE.md"), "without '..'"),
    (MANIFEST.replace("target: .atc/governance/", "target: .atc/governance"), "must end with '/'"),
    (MANIFEST.replace("  - {id: pointer, source: shared/templates/PROJECT_AGENTS.md, target: AGENTS.md, "
                      "mode: pointer-line}\n", ""), "exactly one pointer-line item"),
    (MANIFEST.replace('"{harness}/skills/"', "skills/"), "target must be '{harness}/skills/'"),
    (MANIFEST + "workspace:\n  - {id: p, source: a.md, target: AGENTS.md, mode: pointer-line}\n",
     "workspace holds no pointer-line item"),
    (MANIFEST.replace("target: .atc/README.md", "target: README.md"), "lies under .atc/, outside .atc/tasks/"),
    (MANIFEST.replace("target: .atc/README.md", "target: .atc/tasks/README.md"), "lies under .atc/, outside .atc/tasks/"),
])
def test_a_manifest_that_breaks_the_format_is_invalid(text: str, detail: str) -> None:
    with pytest.raises(mf.ManifestError) as refused:
        mf.parse(text)
    assert refused.value.token == "MANIFEST_INVALID" and detail in refused.value.detail


@pytest.mark.unit
def test_load_refuses_a_tree_without_a_manifest_or_with_a_missing_source(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    with pytest.raises(mf.ManifestError) as refused:
        mf.load(tmp_path)
    assert refused.value.token == "NO_MANIFEST"
    root, _ = make_workspace(tmp_path, tmp_path_factory)
    (root / "shared/governance/CORE.md").unlink()
    with pytest.raises(mf.ManifestError) as refused:
        mf.load(root)
    assert refused.value.token == "MANIFEST_SOURCE_MISSING" and "shared/governance/CORE.md" in refused.value.detail


@pytest.mark.unit
def test_min_atc_refuses_an_older_atc() -> None:
    needed = mf.parse(MANIFEST.replace("min_atc: 0.0.1", "min_atc: 0.7.0")).min_atc
    mf.check_version(needed, "0.7.0")
    mf.check_version(needed, "unknown")
    with pytest.raises(mf.ManifestError) as refused:
        mf.check_version(needed, "0.6.9")
    assert refused.value.token == "MANIFEST_TOO_NEW"


@pytest.mark.unit
@pytest.mark.parametrize("change", [("manifest: 1", "manifest: 2"), ("manifest: 1", "manifest: 1\nlater: x"),
                                    ("mode: owned", "mode: later")], ids=["format", "key", "mode"])
def test_min_atc_is_compared_before_what_a_later_atc_may_have_added(change: tuple[str, str]) -> None:
    text = MANIFEST.replace(*change)
    assert text != MANIFEST
    for needed, token in (("0.7.0", "MANIFEST_TOO_NEW"), ("0.0.1", "MANIFEST_INVALID")):
        with pytest.raises(mf.ManifestError) as refused:
            mf.parse(text.replace("min_atc: 0.0.1", f"min_atc: {needed}"), "0.6.9")
        assert refused.value.token == token


@pytest.mark.unit
def test_a_manifest_moves_what_sync_delivers(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    """The sources and targets are the manifest's, not the tool's."""
    root, project = make_workspace(tmp_path, tmp_path_factory)
    write(root / "docs/BOOT.md", "moved bootloader\n")
    write(root / "atc-manifest.yaml", MANIFEST.replace("source: shared/templates/ATC_README.md", "source: docs/BOOT.md")
          .replace("source: CLAUDE.md, target: CLAUDE.md", "source: CLAUDE.md, target: GUIDE.md"))
    sync_project.apply_plan(sync_project.build_plan(project, root), "sync")
    assert (project / ".atc/README.md").read_text(encoding="utf-8") == "moved bootloader\n"
    assert (project / "GUIDE.md").is_file() and not (project / "CLAUDE.md").exists()


@pytest.mark.unit
def test_governance_checkout_resolves_against_the_workspace_directory(tmp_path: Path) -> None:
    write(tmp_path / "workspace.yaml", "version: 1\ngovernance_checkout: projects/atc\n")
    assert content.governance_checkout(tmp_path) == (tmp_path / "projects/atc").resolve()
    assert not content.is_workspace_checkout(tmp_path)
    write(tmp_path / "workspace.yaml", "version: 1\ngovernance_checkout: .\n")
    assert content.is_workspace_checkout(tmp_path)
    write(tmp_path / "workspace.yaml", "version: 1\n")
    assert content.governance_checkout(tmp_path) is None


@pytest.mark.unit
@pytest.mark.parametrize("value", ["/abs/atc", "''", "[a]"])
def test_workspace_yaml_rejects_a_governance_checkout_that_is_not_a_relative_path(tmp_path: Path, value: str) -> None:
    write(tmp_path / "workspace.yaml", f"version: 1\nworkspace_root: {tmp_path.as_posix()}\n"
                                       f"governance_checkout: {value}\nprojects: {{}}\n")
    validator.FAILURES.clear()
    validator.load_and_check_workspace_yaml(tmp_path / "workspace.yaml")
    assert any("'governance_checkout' must be a path relative" in failure for failure in validator.FAILURES)
    validator.FAILURES.clear()


@pytest.mark.integration
def test_the_content_repository_is_the_checkout_or_the_cache(tmp_path: Path) -> None:
    write(tmp_path / "w/workspace.yaml", "version: 1\n")
    with pytest.raises(content.ContentError) as refused:
        content.repository(tmp_path / "w")
    assert refused.value.token == "CONTENT_SOURCE_UNKNOWN"
    write(tmp_path / "w/workspace.yaml", "version: 1\ngovernance_checkout: ../nowhere\n")
    with pytest.raises(content.ContentError) as refused:
        content.repository(tmp_path / "w")
    assert refused.value.token == "GOVERNANCE_CHECKOUT_INVALID"
    write(tmp_path / "w/workspace.yaml", "version: 1\ngovernance_source: owner/repo\n")
    with pytest.raises(content.ContentError) as refused:
        content.repository(tmp_path / "w")
    assert refused.value.token == "CONTENT_FETCH_FAILED"


def remote_workspace(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, Path]:
    """A released ATC repository as the remote of ``governance_source``, and a workspace directory that is not a
    checkout of it: ``(workspace, project, remote)``."""
    remote, project = make_workspace(tmp_path, tmp_path_factory, committed=True)
    workspace = tmp_path / "plain"
    shutil_project = workspace / "projects" / "demo"
    shutil_project.parent.mkdir(parents=True)
    project.rename(shutil_project)
    write(workspace / "workspace.yaml", f"version: 1\ngovernance_source: owner/atc\nworkspace_root: "
                                        f"{workspace.as_posix()}\nprojects:\n  demo:\n    repo: projects/demo\n"
                                        "    worktrees: worktrees/demo\n    state: state/demo-data\n")
    monkeypatch.setattr(content, "remote_url", lambda name: str(remote))
    return workspace, shutil_project, remote


@pytest.mark.integration
def test_a_workspace_without_a_checkout_syncs_from_the_cache_and_gets_its_workspace_items(
        tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    workspace, project, remote = remote_workspace(tmp_path, tmp_path_factory, monkeypatch)
    write(remote / "policies/hard-deny.yaml", "version: 1\nrules: []\n")
    write(remote / "atc-manifest.yaml", MANIFEST + "workspace:\n"
          "  - {id: workspace-policy, source: policies/hard-deny.yaml, target: policies/hard-deny.yaml, mode: create-only}\n"
          '  - {id: workspace-skills, source: shared/skills/, target: "{harness}/skills/", mode: skill-render}\n')
    run_git(remote, "add", "-A")
    run_git(remote, *COMMIT, "workspace items")
    run_git(remote, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "tag", "-a", "-m", "v0.0.2", "v0.0.2")
    assert sync_project.main(["demo"], root=workspace) == 0
    cache = content.cache_dir("owner/atc")
    assert (cache / "HEAD").is_file()
    assert validator.read_lock(project)["revision"] == git_out(remote, "rev-parse", "HEAD")
    assert (workspace / "policies/hard-deny.yaml").read_text(encoding="utf-8") == "version: 1\nrules: []\n"
    assert (workspace / ".claude/skills/demo-skill/SKILL.md").is_file()
    capsys.readouterr()
    assert sync_project.main(["demo", "--check"], root=workspace) == 0, capsys.readouterr()


@pytest.mark.integration
def test_a_revision_without_a_manifest_is_refused(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str]) -> None:
    """D5: sync names the refusal and writes nothing."""
    root, project = make_workspace(tmp_path, tmp_path_factory, committed=True)
    run_git(root, "rm", "-q", "atc-manifest.yaml")
    run_git(root, *COMMIT, "no manifest")
    bare = git_out(root, "rev-parse", "HEAD")
    run_git(root, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "tag", "-a", "-m", "v0.0.3", "v0.0.3")
    for argv in (["demo"], ["demo", "--revision", bare], ["demo", "--check"]):
        assert sync_project.main(argv, root=root) == 1
        assert "STOP NO_MANIFEST:" in capsys.readouterr().err
    assert not (project / ".atc").exists()
    assert sync_project.main(["demo", "--revision", git_out(root, "rev-parse", RELEASE + "^{commit}")], root=root) == 0


@pytest.mark.integration
def test_a_revision_that_needs_a_newer_atc_is_refused(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str]) -> None:
    """D5: a target whose `min_atc` is above the running atc stops sync before anything is written."""
    root, project = make_workspace(tmp_path, tmp_path_factory, committed=True)
    manifest = root / "atc-manifest.yaml"
    text = manifest.read_text(encoding="utf-8")
    manifest.write_text(re.sub(r"(?m)^min_atc: .*$", "min_atc: 99.0.0", text), encoding="utf-8", newline="\n")
    run_git(root, "add", "atc-manifest.yaml")
    run_git(root, *COMMIT, "needs a newer atc")
    newer = git_out(root, "rev-parse", "HEAD")
    assert sync_project.main(["demo", "--revision", newer], root=root) == 1
    assert "STOP MANIFEST_TOO_NEW:" in capsys.readouterr().err
    assert not (project / ".atc").exists()


@pytest.mark.integration
def test_the_root_adapter_check_renders_from_mains_git_objects_not_the_working_tree(
        tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str]) -> None:
    """Doctor and sync share one check: actual copies from the working tree, expected ones from `main`'s tip."""
    import doctor
    root, project = make_workspace(tmp_path, tmp_path_factory, committed=True)
    plan, checkout = sync_project.workspace_adapter_plan(root, None)
    assert checkout and not sync_project.changes(plan)
    assert doctor.root_adapter_check(root, None).status == "READY"
    skill = root / "shared/skills/demo-skill/SKILL.md"
    skill.write_text(skill.read_text(encoding="utf-8").replace("test skill", "edited skill"), encoding="utf-8")
    assert doctor.root_adapter_check(root, None).status == "READY", "an uncommitted canonical edit is not the expectation"
    sync_project.apply_plan(sync_project.root_adapter_plan(root), "sync")
    check = doctor.root_adapter_check(root, None)
    assert check.status == "ERROR" and "differ from the tip of main" in check.detail
    assert sync_project.main(["demo"], root=root) == 1
    assert "STOP ROOT_ADAPTER_DRIFT:" in capsys.readouterr().err
    run_git(root, "add", "-A")
    run_git(root, *COMMIT, "skill and its copies")
    assert doctor.root_adapter_check(root, None).status == "READY"


@pytest.mark.integration
def test_a_governance_checkout_without_governance_checkout_stops_sync_add_and_doctor(
        tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str]) -> None:
    """Fix 1: the workspace directory is a checkout of the governance repository but workspace.yaml does not say
    so; sync, add and doctor stop with GOVERNANCE_CHECKOUT_UNSET and never fall back to a cache of origin."""
    import bootstrap
    import doctor
    root, project = make_workspace(tmp_path, tmp_path_factory, committed=True)
    path = root / "workspace.yaml"
    path.write_text(path.read_text(encoding="utf-8").replace("governance_checkout: .\n", "")
                    + "governance_source: owner/atc\n", encoding="utf-8")
    capsys.readouterr()
    for argv in (["demo"], ["demo", "--check"], []):
        assert sync_project.main(argv, root=root) == 1
        err = capsys.readouterr().err
        assert "GOVERNANCE_CHECKOUT_UNSET" in err and "add governance_checkout: . to workspace.yaml" in err
    assert not (project / ".atc").exists()
    other = root / "projects" / "other"
    other.mkdir(parents=True)
    run_git(other, "init", "-q", "-b", "main")
    before = path.read_text(encoding="utf-8")
    assert bootstrap.add(root, "other", None, []) == 1
    assert "GOVERNANCE_CHECKOUT_UNSET" in capsys.readouterr().err
    assert not (other / ".atc").exists()
    assert path.read_text(encoding="utf-8") == before
    assert not (root / "worktrees" / "other").exists() and not (root / "state" / "other-data").exists()
    assert bootstrap.add(root, "cloned", "https://example.invalid/cloned.git", []) == 1
    assert "GOVERNANCE_CHECKOUT_UNSET" in capsys.readouterr().err
    assert not (root / "projects" / "cloned").exists() and path.read_text(encoding="utf-8") == before
    checks = {check.name: check for check in doctor.diagnose(root, {})}
    assert checks["sync target"].status == "ERROR"
    assert checks["sync target"].detail.startswith("GOVERNANCE_CHECKOUT_UNSET")
    assert "workspace-managed adapters" not in checks and "projects.demo.integration" not in checks
    assert not content.cache_dir("owner/atc").exists()


@pytest.mark.integration
def test_doctor_reads_the_content_cache_without_fetching(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fix 2: doctor changes nothing: with no cache it warns and fetches nothing; with one it reads it as it is."""
    import doctor
    workspace, project, remote = remote_workspace(tmp_path, tmp_path_factory, monkeypatch)
    checks = {check.name: check for check in doctor.diagnose(workspace, {})}
    assert checks["sync target"].status == "WARN"
    assert checks["sync target"].detail.startswith("CONTENT_CACHE_MISSING")
    assert "workspace-managed adapters" not in checks and "projects.demo.integration" not in checks
    assert not content.cache_dir("owner/atc").exists()
    assert sync_project.main(["demo"], root=workspace) == 0
    content._FETCHED.clear()
    monkeypatch.setattr(content, "remote_url", lambda name: str(tmp_path / "unreachable.git"))
    checks = {check.name: check for check in doctor.diagnose(workspace, {})}
    assert {checks[name].status for name in ("sync target", "workspace-managed adapters",
                                             "projects.demo.integration")} == {"READY"}


@pytest.mark.integration
def test_a_lock_before_the_manifest_is_a_problem_until_sync(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    (root / "atc-manifest.yaml").rename(tmp_path / "held.yaml")
    write(root / ".gitignore", "projects/\n")
    run_git(root, "add", "-A")
    run_git(root, *COMMIT, "before the manifest")
    old = git_out(root, "rev-parse", "HEAD")
    write(project / ".atc/atc.lock", workspace_files.render_lock("unknown", old))
    (tmp_path / "held.yaml").rename(root / "atc-manifest.yaml")
    run_git(root, "add", "-A")
    run_git(root, *COMMIT, "the manifest")
    found = validator.project_problems(root, ["demo"])
    assert any("revision predates atc-manifest.yaml" in problem for problem in found)
