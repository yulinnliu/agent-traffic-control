from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

import git_preflight
import json_fields
import sync_project
from integration_slot import IntegrationSlot
from test_tooling import RELEASE, make_workspace, run_git, user_home, write  # noqa: F401  (user_home: autouse)

pytestmark = pytest.mark.integration

COMMIT = ("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m")


def git_out(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


def committed_workspace(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    """The ATC checkout committed on main and the project as its own repository on main."""
    return make_workspace(tmp_path, tmp_path_factory, committed=True)


def without_identity(repo: Path) -> None:
    """Git finds no identity in ``repo`` on any host: its own empty values override the global and system settings and
    keep Git from deriving one from the account."""
    for key in ("user", "author", "committer"):
        run_git(repo, "config", f"{key}.name", "")
        run_git(repo, "config", f"{key}.email", "")


def records(project: Path) -> list[dict]:
    path = project / ".git" / "atc" / "integrations.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def test_sync_commits_on_main_and_records_it(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str]) -> None:
    root, project = committed_workspace(tmp_path, tmp_path_factory)
    before = git_out(project, "rev-parse", "HEAD")
    assert sync_project.main(["demo"], root=root) == 0
    head = git_out(project, "rev-parse", "HEAD")
    revision = git_out(root, "rev-parse", "HEAD")
    assert head != before and git_out(project, "status", "--porcelain") == ""
    assert f"commit {head[:7]}" in capsys.readouterr().out
    assert git_out(project, "log", "-1", "--format=%s") == f"chore(governance): sync from unknown {RELEASE} ({revision[:7]})"
    assert (project / ".atc/atc.lock").read_text(encoding="utf-8").endswith(f'revision = "{revision}"\n')
    [record] = records(project)
    assert (record["kind"], record["candidate_sha"], record["main_before"], record["source_revision"]) == ("sync", head, before, revision)
    assert record["commits"] == [head]
    assert sync_project.main(["demo"], root=root) == 0
    assert git_out(project, "rev-parse", "HEAD") == head
    assert capsys.readouterr().out == "demo current\n"
    assert len(records(project)) == 1


def commit_root(root: Path, name: str) -> str:
    """A new commit on the ATC checkout's main; its SHA."""
    write(root / f"{name}.txt", f"{name}\n")
    run_git(root, "add", "-A")
    run_git(root, *COMMIT, name)
    return git_out(root, "rev-parse", "HEAD")


@pytest.mark.parametrize("case", ["at tag", "after tag", "no tag"])
def test_the_sync_subject_and_record_name_the_target(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, case: str) -> None:
    root, project = committed_workspace(tmp_path, tmp_path_factory)
    released = git_out(root, "rev-parse", "HEAD")
    run_git(root, "tag", "notes-1")
    if case == "no tag":
        run_git(root, "tag", "-d", RELEASE)
    head = commit_root(root, "notes") if case == "after tag" else released
    run_git(root, "tag", "v1-test")
    run_git(root, "tag", "v9.0")
    named = [] if case == "at tag" else ["--revision", head]
    assert sync_project.main(["demo", *named], root=root) == 0
    label, tag, after = {"at tag": (f"{RELEASE} ({released[:7]})", RELEASE, None),
                         "after tag": (f"{head[:7]} (after {RELEASE})", None, RELEASE),
                         "no tag": (head[:7], None, None)}[case]
    assert git_out(project, "log", "-1", "--format=%s") == f"chore(governance): sync from unknown {label}"
    [record] = records(project)
    assert (record["source_revision"], record["source_tag"], record["source_after"]) == (head, tag, after)
    assert (project / ".atc/atc.lock").read_text(encoding="utf-8").endswith(f'revision = "{head}"\n')


def test_sync_renders_the_latest_release_not_the_checkout(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str]) -> None:
    root, project = committed_workspace(tmp_path, tmp_path_factory)
    write(root / "shared/governance/CORE.md", "# CORE.md\n\nv0.0.2\n")
    newer = commit_root(root, "second")
    run_git(root, "tag", "v0.0.9", RELEASE)
    run_git(root, "tag", "v0.0.10")
    write(root / "shared/governance/CORE.md", "# CORE.md\n\nunreleased\n")
    unreleased = commit_root(root, "third")
    run_git(root, "tag", "v0.1.0-rc")
    assert sync_project.main(["demo", "--check", "--verbose"], root=root) == 1
    assert capsys.readouterr().out.startswith(f"target v0.0.10 ({newer[:7]})\n")
    assert sync_project.main(["demo"], root=root) == 0
    assert (project / ".atc/governance/CORE.md").read_text(encoding="utf-8") == "# CORE.md\n\nv0.0.2\n"
    assert (project / ".atc/atc.lock").read_text(encoding="utf-8").endswith(f'revision = "{newer}"\n')
    assert git_out(project, "log", "-1", "--format=%s") == f"chore(governance): sync from unknown v0.0.10 ({newer[:7]})"
    assert records(project)[-1]["source_revision"] == newer
    capsys.readouterr()
    assert sync_project.main(["demo", "--revision", unreleased, "--verbose"], root=root) == 0
    assert capsys.readouterr().out.startswith(f"target {unreleased[:7]} (named)\n")
    assert (project / ".atc/governance/CORE.md").read_text(encoding="utf-8") == "# CORE.md\n\nunreleased\n"


def test_sync_targets_the_installed_release(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str],
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    """An installed release older than the latest tag: sync renders the installed one, which clears the release-pin
    mismatch, so a project never moves ahead of the tool (docs/WORKFLOW.md § Installing a release)."""
    import release_pin
    from types import SimpleNamespace
    root, project = committed_workspace(tmp_path, tmp_path_factory)
    released = git_out(root, "rev-parse", f"{RELEASE}^{{commit}}")
    write(root / "shared/governance/CORE.md", "# CORE.md\n\nnewer\n")
    commit_root(root, "newer")
    run_git(root, "tag", "v0.0.2")
    release = release_pin.Release(released, RELEASE, "file:///C:/hosts/governance")
    monkeypatch.setattr(sync_project, "installed_release", lambda root: release)
    demo = SimpleNamespace(name="demo", repo=str(project))
    assert release_pin.mismatch(demo, release, root).token == "RELEASE_MISMATCH"
    assert sync_project.main(["demo", "--check", "--verbose"], root=root) == 1
    assert capsys.readouterr().out.startswith(f"target {RELEASE} ({released[:7]})\n")
    assert sync_project.main(["demo"], root=root) == 0
    assert (project / ".atc/atc.lock").read_text(encoding="utf-8").endswith(f'revision = "{released}"\n')
    assert (project / ".atc/governance/CORE.md").read_text(encoding="utf-8") == "# CORE.md\n"
    assert release_pin.mismatch(demo, release, root) is None


def test_a_release_that_changes_no_synced_file_moves_the_lock(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory,
                                                              capsys: pytest.CaptureFixture[str],
                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    """The atc 0.10.0 case: the installed release renders every synced file as the previous one did, so only the
    lock moves; `--check` reports it, sync commits it alone and the release pin then matches."""
    import release_pin
    from types import SimpleNamespace
    root, project = committed_workspace(tmp_path, tmp_path_factory)
    monkeypatch.setattr(sync_project, "installed_release", lambda root: None)
    assert sync_project.main(["demo"], root=root) == 0
    previous = git_out(root, "rev-parse", f"{RELEASE}^{{commit}}")
    released = commit_root(root, "tool-only")
    run_git(root, "tag", "v0.0.2")
    release = release_pin.Release(released, "v0.0.2", "file:///C:/hosts/governance")
    monkeypatch.setattr(sync_project, "installed_release", lambda root: release)
    demo = SimpleNamespace(name="demo", repo=str(project))
    assert release_pin.pin(demo) == previous
    assert release_pin.mismatch(demo, release, root).token == "RELEASE_MISMATCH"
    before = git_out(project, "rev-parse", "HEAD")
    capsys.readouterr()
    assert sync_project.main(["demo", "--check", "--verbose"], root=root) == 1
    out = capsys.readouterr().out
    assert "demo ~1\n  ~ .atc/atc.lock\n" in out
    assert git_out(project, "rev-parse", "HEAD") == before
    assert sync_project.main(["demo"], root=root) == 0
    head = git_out(project, "rev-parse", "HEAD")
    assert git_out(project, "diff", "--name-only", before, head) == ".atc/atc.lock"
    assert git_out(project, "log", "-1", "--format=%s") == f"chore(governance): sync from unknown v0.0.2 ({released[:7]})"
    assert release_pin.mismatch(demo, release, root) is None
    assert sync_project.main(["demo", "--check"], root=root) == 0
    assert capsys.readouterr().out.startswith(f"demo ~1 commit {head[:7]}\ndemo current\n")


def test_the_checkout_as_it_stands_moves_the_lock_only_with_a_file(tmp_path: Path,
                                                                   tmp_path_factory: pytest.TempPathFactory) -> None:
    """`build_plan` without a target renders from the checkout's HEAD, which runs ahead of the release the lock pins: a
    lock that differs from it with every file current is no drift."""
    root, project = committed_workspace(tmp_path, tmp_path_factory)
    assert sync_project.main(["demo"], root=root) == 0
    commit_root(root, "tool-only")
    [lock] = [item for item in sync_project.build_plan(project, root) if item.path == project / ".atc/atc.lock"]
    assert (lock.action, lock.detail) == ("skip", "ATC lock is current")


def test_the_installed_release_is_the_one_atc_records(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import release_pin
    monkeypatch.setattr(release_pin, "direct_url", lambda: {
        "url": "file:///C:/hosts/governance", "vcs_info": {"vcs": "git", "commit_id": "c" * 40,
                                                          "requested_revision": "v0.0.2"}})
    assert sync_project.installed_release(tmp_path) == release_pin.Release("c" * 40, "v0.0.2", "file:///C:/hosts/governance")
    monkeypatch.setattr(release_pin, "direct_url", lambda: {"url": "file:///C:/w", "dir_info": {"editable": True}})
    assert sync_project.installed_release(tmp_path) is None


def test_sync_with_no_installed_release_targets_the_latest_tag(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str],
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    root, project = committed_workspace(tmp_path, tmp_path_factory)
    write(root / "shared/governance/CORE.md", "# CORE.md\n\nnewer\n")
    newer = commit_root(root, "newer")
    run_git(root, "tag", "v0.0.2")
    monkeypatch.setattr(sync_project, "installed_release", lambda root: None)
    assert sync_project.main(["demo"], root=root) == 0
    assert (project / ".atc/atc.lock").read_text(encoding="utf-8").endswith(f'revision = "{newer}"\n')
    assert "v0.0.2" in git_out(project, "log", "-1", "--format=%s")


def test_an_installed_release_off_main_stops_before_any_project(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str],
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    import release_pin
    root, project = committed_workspace(tmp_path, tmp_path_factory)
    run_git(root, "checkout", "-q", "-b", "topic")
    side = commit_root(root, "topic")
    run_git(root, "checkout", "-q", "main")
    commit_root(root, "main moved")
    monkeypatch.setattr(sync_project, "installed_release",
                        lambda root: release_pin.Release(side, "v0.0.2", "file:///C:/hosts/governance"))
    assert sync_project.main(["demo"], root=root) == 1
    err = capsys.readouterr().err
    assert err.startswith(f"STOP RELEASE_NOT_ON_MAIN: the installed release v0.0.2 ({side[:12]}) is not in the history")
    assert "hint: the Owner installs a release tagged on main with uv tool install" in err
    assert not (project / ".atc").exists()


def test_a_main_behind_the_installed_release_stops_with_the_step_that_brings_it_there(
        tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch) -> None:
    import doctor
    import release_pin
    root, project = committed_workspace(tmp_path, tmp_path_factory)
    run_git(root, "checkout", "-q", "-b", "topic")
    newer = commit_root(root, "released")
    run_git(root, "tag", "v0.0.2")
    run_git(root, "checkout", "-q", "main")
    monkeypatch.setattr(sync_project, "installed_release",
                        lambda root: release_pin.Release(newer, "v0.0.2", "file:///C:/hosts/governance"))
    step = f'git -C "{root}" merge --ff-only v0.0.2'
    assert sync_project.main(["demo"], root=root) == 1
    err = capsys.readouterr().err
    assert err.startswith("STOP RELEASE_NOT_ON_MAIN: ") and step in err and "uv tool install" not in err
    assert sync_project.main(["demo", "--check", "--json"], root=root) == 1
    assert step in json.loads(capsys.readouterr().out)["refusal"]["hint"]
    with pytest.raises(sync_project.SyncStop) as stopped:
        sync_project.resolve_target(root, None)
    assert step in doctor._stopped("sync target", stopped.value).detail
    assert not (project / ".atc").exists()
    run_git(root, "merge", "-q", "--ff-only", "v0.0.2")
    assert sync_project.main(["demo"], root=root) == 0


def test_sync_targets_the_release_an_index_install_names(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    """An install from PyPI records nothing; its version's tag in the content repository is the target."""
    import cli_conventions
    import release_pin
    root, _ = committed_workspace(tmp_path, tmp_path_factory)
    released = commit_root(root, "released")
    run_git(root, "tag", "v0.0.2")
    commit_root(root, "after")
    monkeypatch.setattr(release_pin, "direct_url", lambda: None)
    monkeypatch.setattr(cli_conventions, "package_version", lambda: "0.0.2")
    assert sync_project.resolve_target(root, None) == (released, "v0.0.2", False)
    run_git(root, "checkout", "-q", "-b", "topic")
    side = commit_root(root, "topic")
    run_git(root, "tag", "v0.0.3")
    run_git(root, "checkout", "-q", "main")
    monkeypatch.setattr(cli_conventions, "package_version", lambda: "0.0.3")
    with pytest.raises(sync_project.SyncStop) as stopped:
        sync_project.resolve_target(root, None)
    assert stopped.value.token == "RELEASE_NOT_ON_MAIN" and f"v0.0.3 ({side[:12]})" in stopped.value.detail


def test_a_project_ahead_of_the_latest_release_is_left_alone(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str]) -> None:
    root, project = committed_workspace(tmp_path, tmp_path_factory)
    write(root / "shared/governance/CORE.md", "# CORE.md\n\nahead\n")
    ahead = commit_root(root, "ahead")
    assert sync_project.main(["demo", "--revision", ahead], root=root) == 0
    head = git_out(project, "rev-parse", "HEAD")
    capsys.readouterr()
    for mode in (["--check"], []):
        assert sync_project.main(["demo", *mode], root=root) == 0
        assert f"locked at {ahead[:7]}, ahead of {RELEASE}; sync never moves a project back without --revision" \
            in capsys.readouterr().out
    assert git_out(project, "rev-parse", "HEAD") == head
    assert (project / ".atc/governance/CORE.md").read_text(encoding="utf-8") == "# CORE.md\n\nahead\n"
    released = git_out(root, "rev-parse", f"{RELEASE}^{{commit}}")
    assert sync_project.main(["demo", "--revision", released], root=root) == 0
    assert (project / ".atc/governance/CORE.md").read_text(encoding="utf-8") == "# CORE.md\n"
    assert (project / ".atc/atc.lock").read_text(encoding="utf-8").endswith(f'revision = "{released}"\n')


@pytest.mark.parametrize("case", ["no release", "off main", "unknown", "hex branch", "no main"])
def test_an_unresolvable_target_stops_before_any_project(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str], case: str) -> None:
    root, project = committed_workspace(tmp_path, tmp_path_factory)
    named: list[str] = []
    if case == "no release":
        run_git(root, "tag", "-d", RELEASE)
        run_git(root, "tag", "v1.0")
        expected = "NO_RELEASE_TAG"
    elif case == "off main":
        run_git(root, "checkout", "-q", "-b", "topic")
        named = ["--revision", commit_root(root, "topic")]
        run_git(root, "checkout", "-q", "main")
        expected = "NOT_ON_MAIN"
    elif case == "unknown":
        named = ["--revision", "0" * 40]
        expected = "SHA_NOT_FOUND"
    elif case == "hex branch":  # its commit is on main, so only the name is wrong
        run_git(root, "branch", "deadbee", "main")
        named = ["--revision", "deadbee"]
        expected = "SHA_NOT_FOUND"
    else:
        run_git(root, "checkout", "-q", "--detach")
        run_git(root, "branch", "-D", "main")
        expected = "NO_MAIN"
    assert sync_project.main(["demo", *named], root=root) == (2 if case == "no main" else 1)
    captured = capsys.readouterr()
    assert captured.err.startswith("ERROR NO_MAIN " if case == "no main" else f"STOP {expected}: ") and "===" not in captured.out
    assert not (project / ".atc").exists()


def test_the_verification_gate_applies_to_every_target(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str]) -> None:
    """Every revision sync renders carries a manifest and the verifier rule, so the gate is unconditional."""
    root, project = committed_workspace(tmp_path, tmp_path_factory)
    write(project / "AGENTS.md", "# AGENTS.md\n\n## What this is\n\nDemo.\n")
    run_git(project, "commit", "-q", "-am", "no verification section")
    assert sync_project.main(["demo"], root=root) == 1
    assert "STOP VERIFICATION_SECTION_MISSING:" in capsys.readouterr().out
    assert not (project / ".atc").exists()


def test_json_names_the_target(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str]) -> None:
    root, _ = committed_workspace(tmp_path, tmp_path_factory)
    assert sync_project.main(["demo", "--check", "--json"], root=root) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["target"] == {"revision": git_out(root, "rev-parse", f"{RELEASE}^{{commit}}"), "tag": RELEASE, "named": False}
    run_git(root, "tag", "-d", RELEASE)
    assert sync_project.main(["demo", "--check", "--json"], root=root) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["target"]["stops"][0]["reason"] == "NO_RELEASE_TAG"
    assert result["refusal"] == {"verdict": "STOP", "reason": "NO_RELEASE_TAG",
                                 "detail": result["target"]["stops"][0]["detail"],
                                 "hint": sync_project.STOP_HINTS["NO_RELEASE_TAG"]}


@pytest.mark.parametrize("argv", [["--root", "--revision", "0" * 40],
                                  ["--root", "demo"]])
def test_root_takes_neither_revision_nor_project(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, argv: list[str]) -> None:
    root, _ = committed_workspace(tmp_path, tmp_path_factory)
    with pytest.raises(SystemExit) as exit_:
        sync_project.main(["--check", *argv], root=root)
    assert exit_.value.code == 2


def test_the_v0_4_0_release_tree_has_no_manifest_so_it_is_not_a_sync_target(tmp_path: Path) -> None:
    """A revision before the manifest is refused, never rendered (docs/LAYOUT.md § The manifest)."""
    import manifest
    import validate_workspace as validator
    source = sync_project.ROOT
    if subprocess.run(["git", "-C", str(source), "rev-parse", "-q", "--verify", "refs/tags/v0.4.0^{commit}"],
                      capture_output=True).returncode:
        pytest.skip("this checkout has no v0.4.0 tag")
    tree = tmp_path / "v0.4.0"
    validator.export_revision(source, git_out(source, "rev-parse", "v0.4.0^{commit}"), tree)
    with pytest.raises(manifest.ManifestError) as refused:
        manifest.load(tree)
    assert refused.value.token == "NO_MANIFEST"


@pytest.mark.parametrize("case", ["dirty", "branch", "busy", "behind", "diverged"])
def test_project_precondition_stops_before_writing(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str], case: str) -> None:
    root, project = committed_workspace(tmp_path, tmp_path_factory)
    expected = {"dirty": "CHECKOUT_DIRTY", "branch": "CHECKOUT_NOT_ON_MAIN", "busy": "INTEGRATION_BUSY",
                "behind": "MAIN_BEHIND_ORIGIN", "diverged": "MAIN_DIVERGED_FROM_ORIGIN"}[case]
    slot = None
    if case == "dirty":
        write(project / "notes.txt", "work in progress\n")
    elif case == "branch":
        run_git(project, "checkout", "-q", "-b", "topic")
    elif case == "busy":
        slot = IntegrationSlot(project)
        assert slot.acquire(blocking=False)
    else:
        run_git(project, *COMMIT, "ahead", "--allow-empty")
        run_git(project, "update-ref", "refs/remotes/origin/main", "HEAD")
        run_git(project, "reset", "-q", "--hard", "HEAD~1")
        if case == "diverged":
            run_git(project, *COMMIT, "local", "--allow-empty")
    if case != "busy":  # the checkout's own stops come before the identity's
        without_identity(project)
    head = git_out(project, "rev-parse", "HEAD")
    try:
        assert sync_project.main(["demo"], root=root) == 1
    finally:
        if slot is not None:
            slot.release()
    assert f"STOP {expected}:" in capsys.readouterr().out
    assert git_out(project, "rev-parse", "HEAD") == head
    assert not (project / ".atc/atc.lock").exists()
    assert records(project) == []


def test_a_project_git_cannot_compare_with_origin_stops_before_writing(
        tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch) -> None:
    root, project = committed_workspace(tmp_path, tmp_path_factory)

    def unreadable(*_args: object) -> dict:
        raise git_preflight.GitError("git rev-list: bad object")
    monkeypatch.setattr(sync_project.gp, "origin_state", unreadable)
    assert sync_project.main(["demo"], root=root) == 2
    assert " ERROR GIT_FAILED git rev-list: bad object" in capsys.readouterr().out
    assert not (project / ".atc").exists() and records(project) == []


def test_the_main_tip_of_a_checkout_without_main_is_no_main(tmp_path: Path,
                                                            tmp_path_factory: pytest.TempPathFactory) -> None:
    root, _ = committed_workspace(tmp_path, tmp_path_factory)
    run_git(root, "branch", "-m", "main", "trunk")
    with pytest.raises(sync_project.SyncStop) as stopped, sync_project.main_tip_tree(root):
        pass
    assert (stopped.value.token, stopped.value.code) == ("NO_MAIN", 2)


@pytest.mark.parametrize("case", ["topic", "dirty", "adapter"])
def test_atc_checkout_precondition_stops_every_project(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str], case: str) -> None:
    root, project = committed_workspace(tmp_path, tmp_path_factory)
    expected, hint = {
        "topic": ("CHECKOUT_NOT_ON_MAIN", "sync commits render from the ATC checkout on main; switch it back to main"),
        "dirty": ("CHECKOUT_DIRTY", "commit or discard the ATC checkout's tracked changes"),
        "adapter": ("ROOT_ADAPTER_DRIFT", sync_project.STOP_HINTS["ROOT_ADAPTER_DRIFT"])}[case]
    if case == "topic":
        run_git(root, "checkout", "-q", "-b", "topic")
    elif case == "dirty":
        write(root / "CLAUDE.md", "Read AGENTS.md first.\n")
    else:
        (root / ".agents/skills/demo-skill/SKILL.md").unlink()
    assert sync_project.main([], root=root) == 1
    err = capsys.readouterr().err
    assert err.startswith(f"STOP {expected}: ") and f"hint: {hint}" in err
    assert sync_project.main(["--json"], root=root) == 1
    result = json.loads(capsys.readouterr().out)
    assert (result["refusal"]["reason"], result["refusal"]["hint"]) == (expected, hint)
    assert [event["project"] for event in result["checkouts"]] == (["root"] if case == "adapter" else [])
    assert result["target"]["tag"] == RELEASE and all("stops" not in event for event in result["checkouts"])
    assert not (project / ".atc/atc.lock").exists()
    assert case != "adapter" or not (root / ".agents/skills/demo-skill/SKILL.md").exists()


def test_add_names_the_stop_of_the_workspace_root(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory,
                                                  capsys: pytest.CaptureFixture[str]) -> None:
    import bootstrap
    root, project = committed_workspace(tmp_path, tmp_path_factory)
    path = root / "workspace.yaml"
    write(path, path.read_text(encoding="utf-8").split("projects:")[0] + "projects: {}\n")
    write(root / "CLAUDE.md", "Read AGENTS.md first.\n")
    assert bootstrap.add(root, "demo", None, []) == 1
    err = capsys.readouterr().err
    assert err.startswith("STOP CHECKOUT_DIRTY: ") and "NOT_ADDED" not in err
    assert not (project / ".atc").exists()


def test_check_keeps_the_drift_as_the_refusal_beside_project_problems(
        tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch) -> None:
    root, _project = committed_workspace(tmp_path, tmp_path_factory)
    monkeypatch.setattr(sync_project.validator, "project_problems", lambda *_args, **_kwargs: ["demo: a problem"])
    assert sync_project.main(["demo", "--check", "--json"], root=root) == 1
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    assert (result["refusal"]["reason"], result["refusal"]["hint"]) == ("DRIFT", "atc sync demo")
    assert result["problems"] == ["demo: a problem"] and result["check"] is True
    json_fields.held("sync", result)
    json_fields.held("sync --check", result)
    json_fields.held("sync, a checkout with changes", result)
    assert "STOP DRIFT: " in captured.err and "STOP PROJECT_PROBLEMS: 1 found" in captured.err
    assert sync_project.main(["demo", "--json"], root=root) == 0
    result = json.loads(capsys.readouterr().out)
    json_fields.held("sync", result)
    json_fields.held("sync, a committed checkout", result)
    assert "problems" not in result and result["check"] is False
    assert sync_project.main(["demo", "--check", "--json"], root=root) == 1
    result = json.loads(capsys.readouterr().out)
    assert (result["refusal"]["reason"], result["problems"]) == ("PROJECT_PROBLEMS", ["demo: a problem"])


@pytest.mark.parametrize("case", ["collision", "stop"])
def test_a_stopped_or_colliding_project_ends_the_run_with_its_name(
        tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str], case: str) -> None:
    root, project = committed_workspace(tmp_path, tmp_path_factory)
    if case == "collision":
        write(project / ".claude/skills/demo-skill/SKILL.md", "---\nname: demo-skill\ndescription: mine\n---\n")
        run_git(project, "add", "-A")
        run_git(project, *COMMIT, "own skill")
    else:
        write(project / "notes.txt", "mine\n")
    assert sync_project.main(["demo"], root=root) == 1
    assert capsys.readouterr().err == ("STOP CHECKOUTS_STOPPED: demo stopped or collide\n"
                                       "hint: the lines of each one name the fix\n")
    assert sync_project.main(["demo", "--json"], root=root) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["refusal"] == {"verdict": "STOP", "reason": "CHECKOUTS_STOPPED", "detail": "demo stopped or collide",
                                 "hint": "the lines of each one name the fix"}
    [event] = result["checkouts"]
    if case == "collision":
        [item] = [item for item in event["items"] if item["action"] == "collision"]
        assert item["hint"] == sync_project.COLLISION_HINT and "stops" not in event
        assert all("hint" not in item for item in event["items"] if item["action"] != "collision")
    else:
        json_fields.held("sync, a stopped checkout", result)
        [stop] = event["stops"]
        assert (stop["reason"], stop["hint"]) == ("CHECKOUT_DIRTY", sync_project.STOP_HINTS["CHECKOUT_DIRTY"])


def test_json_names_an_absent_checkout(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory,
                                       capsys: pytest.CaptureFixture[str]) -> None:
    root, project = committed_workspace(tmp_path, tmp_path_factory)
    project.rename(tmp_path / "moved")
    assert sync_project.main(["--json"], root=root) == 0
    result = json.loads(capsys.readouterr().out)
    json_fields.held("sync, an absent checkout", result)
    assert result["checkouts"] == [{"project": "demo", "repo": str(project), "status": "NOT_INITIALIZED"}]


def test_a_collision_in_the_workspaces_own_adapters_names_the_workspace(
        tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str]) -> None:
    host, _project = host_workspace(tmp_path, tmp_path_factory)
    write(host / ".agents/skills/demo-skill/SKILL.md", "---\nname: demo-skill\ndescription: mine\n---\n")
    assert sync_project.main(["demo", "--check"], root=host) == 1
    assert "STOP CHECKOUTS_STOPPED: root stopped or collide\n" in capsys.readouterr().err
    assert sync_project.main(["demo"], root=host) == 3
    captured = capsys.readouterr()
    assert "STOP CHECKOUTS_STOPPED: workspace stopped or collide" in captured.err
    assert captured.out.startswith("workspace ")
    assert "STOP CHECKOUTS_STOPPED: workspace stopped or collide; changed: demo\n" in captured.err


# Exit 3 after a change (shared/conformance/CLI.md § Exit codes)

STATES = {"dirty": 1, "collision": 1, "no repository": 1, "not UTF-8": 2}


def three_projects(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, dict[str, Path]]:
    """The released ATC checkout with the projects a, b and c, each due for a sync."""
    root, demo = committed_workspace(tmp_path, tmp_path_factory)
    projects = {name: root / "projects" / name for name in "abc"}
    for place in projects.values():
        shutil.copytree(demo, place)
    text = (root / "workspace.yaml").read_text(encoding="utf-8").split("projects:")[0]
    write(root / "workspace.yaml", text + "projects:\n" + "".join(
        f"  {name}:\n    repo: projects/{name}\n    worktrees: worktrees/{name}\n    state: state/{name}-data\n"
        for name in projects))
    run_git(root, "add", "workspace.yaml")
    run_git(root, *COMMIT, "three projects")
    run_git(root, "tag", "-f", RELEASE)
    return root, projects


def stopping(project: Path, state: str) -> None:
    """Put ``project`` in a state that stops its sync."""
    if state == "dirty":
        write(project / "notes.txt", "mine\n")
    elif state == "collision":
        write(project / ".claude/skills/demo-skill/SKILL.md", "---\nname: demo-skill\ndescription: mine\n---\n")
        run_git(project, "add", "-A")
        run_git(project, *COMMIT, "own skill")
    elif state == "no repository":
        (project / ".git").rename(project.parent.parent / f"{project.name}.git")
    else:
        (project / "AGENTS.md").write_bytes(b"# AGENTS.md\n\ncaf\xe9\n")
        run_git(project, *COMMIT, "latin-1", "-a")


def synced(project: Path) -> bool:
    return (project / ".atc/atc.lock").is_file() and git_out(project, "status", "--porcelain") == ""


@pytest.mark.parametrize("state", list(STATES))
def test_a_run_that_stops_after_a_project_changed_exits_3_and_names_it(
        tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str], state: str) -> None:
    root, projects = three_projects(tmp_path, tmp_path_factory)
    stopping(projects["b"], state)
    alone = STATES[state]
    assert sync_project.main(["b", "--json"], root=root) == alone
    result = json.loads(capsys.readouterr().out)
    assert result["changed"] == [] and result["refusal"]["verdict"] == {1: "STOP", 2: "ERROR"}[alone]
    assert "changed:" not in result["refusal"]["detail"]
    assert sync_project.main(["--json"], root=root) == 3
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    changed = ["a"] if alone == 2 else ["a", "c"]
    token = "RUNTIME" if alone == 2 else "CHECKOUTS_STOPPED"
    assert result["changed"] == changed
    assert (result["refusal"]["verdict"], result["refusal"]["reason"]) == ("PARTIAL", token)
    assert result["refusal"]["detail"].endswith(f"; changed: {', '.join(changed)}")
    assert f"STOP {token}: " in captured.err and "ERROR" not in captured.err
    assert [name for name in "ac" if synced(projects[name])] == changed
    assert not (projects["b"] / ".atc").exists()


def test_a_stop_has_the_word_and_the_code_of_its_token_whether_the_project_is_named_or_not(
        tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch) -> None:
    root, projects = three_projects(tmp_path, tmp_path_factory)
    assert sync_project.main([], root=root) == 0
    real, stops = sync_project.check_project_checkout, {}

    def check(path: Path) -> None:
        if path.name in stops:
            raise sync_project.SyncStop(stops[path.name], "found")
        real(path)

    def ended(*argv: str) -> tuple[int, dict, list[str]]:
        capsys.readouterr()
        code = sync_project.main([*argv, "--json"], root=root)
        printed = capsys.readouterr()  # with `--json` the human lines are on stderr
        return code, json.loads(printed.out), printed.err.splitlines()
    monkeypatch.setattr(sync_project, "check_project_checkout", check)
    with sync_project.exported_target(root, None) as target, monkeypatch.context() as patch:
        # The rendering is the same for every token: one export, and no change to any project.
        patch.setattr(sync_project, "exported_target", lambda *_args, **_kwargs: contextlib.nullcontext(target))
        patch.setattr(sync_project, "build_plan", lambda *_args, **_kwargs: [])
        errors = [token for token in sync_project.STOP_HINTS if token in ("GIT_FAILED", "NO_MAIN")]
        others = [token for token in sync_project.STOP_HINTS if token not in errors]
        for tokens in ([one] for one in errors), (others[at:at + 3] for at in range(0, len(others), 3)):
            for group in tokens:
                stops = dict(zip("abc", group))
                code, word = (2, "ERROR") if group[0] in errors else (1, "STOP")
                for argv in ([], [*stops], *([["--check"], [*stops, "--check"]] if code == 2 else [])):
                    got, result, lines = ended(*argv)
                    refusal = result["refusal"]
                    assert (got, refusal["verdict"], refusal["reason"]) == (code, word, "CHECKOUTS_STOPPED"), argv
                    said = {event["project"]: event for event in result["checkouts"] if "stops" in event}
                    assert list(said) == [*stops]
                    for name, token in stops.items():
                        line = f"  ERROR {token} found" if code == 2 else f"  STOP {token}: found"
                        assert lines[lines.index(f"{name} stopped") + 1] == line and f"{name} current" not in lines
                        assert (said[name]["summary"], said[name]["stops"][0]["verdict"]) == ("stopped", word)
    stops = {}
    for stops["a"], stops["b"] in (("GIT_FAILED", "CHECKOUT_DIRTY"), ("CHECKOUT_DIRTY", "GIT_FAILED")):
        got, result, lines = ended()
        assert (got, result["refusal"]["verdict"]) == (2, "ERROR")
        assert "ERROR CHECKOUTS_STOPPED a, b stopped or collide" in lines
    del stops["a"]
    with monkeypatch.context() as patch:  # two stops of one project, the ERROR first
        patch.setattr(sync_project, "verification_gate", lambda path, _tree: (
            sync_project.SyncStop("VERIFICATION_SECTION_MISSING", "found") if path.name == "b" else None))
        got, _, lines = ended("--check")
        at = lines.index("b stopped")
        assert (got, lines[at + 1], lines[at + 3]) == (2, "  ERROR GIT_FAILED found",
                                                       "  STOP VERIFICATION_SECTION_MISSING: found")
    stops["a"] = "CHECKOUT_DIRTY"
    (projects["b"] / "CLAUDE.md").unlink()  # a stop beside a change keeps the change's counts
    run_git(projects["b"], *COMMIT, "gone", "-a")
    assert "b +1 ~1" in ended("--check")[2]
    del stops["b"]
    got, result, _ = ended()
    assert (got, result["refusal"]["verdict"], result["changed"]) == (3, "PARTIAL", ["b"])


def test_a_change_after_the_stopped_project_counts_too(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory,
                                                       capsys: pytest.CaptureFixture[str]) -> None:
    root, projects = three_projects(tmp_path, tmp_path_factory)
    stopping(projects["a"], "dirty")
    assert sync_project.main(["a", "b"], root=root) == 3
    assert "STOP CHECKOUTS_STOPPED: a stopped or collide; changed: b\n" in capsys.readouterr().err
    assert synced(projects["b"])


@pytest.mark.parametrize("failure", [sync_project.SyncStop("NO_MANIFEST", "gone"), PermissionError("denied")],
                         ids=["stop", "OSError"])
def test_a_run_that_ends_midway_exits_3(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory,
                                        capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
                                        failure: Exception) -> None:
    """A stop outside a project's own ones, and an `OSError` while b is written: a is committed already."""
    root, projects = three_projects(tmp_path, tmp_path_factory)
    name = "behind_lock" if isinstance(failure, sync_project.SyncStop) else "apply_plan"
    real = getattr(sync_project, name)

    def fail_second(*args):
        if projects["b"].as_posix() in str(args).replace("\\\\", "/"):
            raise failure
        return real(*args)
    monkeypatch.setattr(sync_project, name, fail_second)
    assert sync_project.main(["--json"], root=root) == 3
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    stop = isinstance(failure, sync_project.SyncStop)
    assert result["refusal"]["reason"] == ("NO_MANIFEST" if stop else "RUNTIME")
    assert result["changed"] == (["a"] if stop else ["a", "b"])
    assert stop or result["refusal"]["hint"] == "fix what the error names, then run atc sync again"
    assert result["target"]["tag"] == RELEASE and "stops" not in result["target"]
    assert synced(projects["a"]) and not (projects["c"] / ".atc").exists()


def test_a_taken_back_commit_is_no_change(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory,
                                          capsys: pytest.CaptureFixture[str]) -> None:
    root, project = committed_workspace(tmp_path, tmp_path_factory)
    refusing_hook(project)
    assert sync_project.main(["demo", "--json"], root=root) == 2
    result = json.loads(capsys.readouterr().out)
    assert result["changed"] == [] and result["refusal"]["verdict"] == "ERROR"
    assert git_out(project, "status", "--porcelain") == ""


def test_the_workspaces_own_adapters_count_as_a_change(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory,
                                                       capsys: pytest.CaptureFixture[str]) -> None:
    host, project = host_workspace(tmp_path, tmp_path_factory)
    stopping(project, "dirty")
    assert sync_project.main(["demo", "--json"], root=host) == 3
    assert json.loads(capsys.readouterr().out)["changed"] == ["workspace"]
    assert sync_project.main(["demo", "--json"], root=host) == 1  # the workspace's adapters are current now
    assert json.loads(capsys.readouterr().out)["changed"] == []


def test_a_check_changes_nothing_and_exits_1(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory,
                                             capsys: pytest.CaptureFixture[str]) -> None:
    root, projects = three_projects(tmp_path, tmp_path_factory)
    stopping(projects["b"], "collision")
    assert sync_project.main(["--check", "--json"], root=root) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["changed"] == [] and result["refusal"]["reason"] == "CHECKOUTS_STOPPED"
    assert not (projects["a"] / ".atc").exists()


def host_workspace(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    """A workspace directory beside its content repository, whose release also delivers the workspace's own skills:
    the directory and its project demo."""
    checkout, project = committed_workspace(tmp_path, tmp_path_factory)
    with (checkout / "atc-manifest.yaml").open("a", encoding="utf-8") as handle:
        handle.write('workspace:\n  - {id: own-skills, source: shared/skills/, target: "{harness}/skills/", '
                     "mode: skill-render}\n")
    commit_root(checkout, "workspace-items")
    run_git(checkout, "tag", "-f", RELEASE)
    host = tmp_path / "host"
    (host / "projects").mkdir(parents=True)
    project.rename(host / "projects" / "demo")
    write(host / "workspace.yaml", f"version: 1\nworkspace_root: {host.as_posix()}\n"
          "governance_checkout: ../workspace\nprojects:\n  demo:\n    repo: projects/demo\n"
          "    worktrees: worktrees/demo\n    state: state/demo-data\n")
    return host, host / "projects" / "demo"


def test_ignored_synced_files_stop_before_writing(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str]) -> None:
    root, project = committed_workspace(tmp_path, tmp_path_factory)
    write(project / ".git/info/exclude", "/.atc/\n/CLAUDE.md\n")
    head = git_out(project, "rev-parse", "HEAD")
    assert sync_project.main(["demo"], root=root) == 1
    out = capsys.readouterr().out
    assert "STOP IGNORED_OUTPUT: Git ignores or excludes: .atc/README.md, .atc/atc.lock" in out
    assert "CLAUDE.md" in out.split("IGNORED_OUTPUT")[1]
    assert git_out(project, "rev-parse", "HEAD") == head
    assert not (project / ".atc").exists() and git_out(project, "status", "--porcelain") == ""
    assert records(project) == []


@pytest.mark.integration
def test_a_short_windows_path_still_counts_as_the_top_of_its_checkout(tmp_path: Path) -> None:
    """Git prints the long form; an 8.3 path must not switch off the IGNORED_OUTPUT and tracked checks."""
    ctypes = pytest.importorskip("ctypes")
    if not hasattr(ctypes, "windll"):
        pytest.skip("8.3 short paths exist on Windows only")
    repo = tmp_path / "long name repo"
    repo.mkdir()
    run_git(repo, "init", "-q", "-b", "main")
    buffer = ctypes.create_unicode_buffer(1024)
    if not ctypes.windll.kernel32.GetShortPathNameW(str(repo), buffer, 1024) or buffer.value == str(repo):
        pytest.skip("this volume makes no 8.3 short names")
    validator = sync_project.validator
    assert validator.git_toplevel(Path(buffer.value)) and validator.git_toplevel(repo)
    (repo / "sub").mkdir()
    assert not validator.git_toplevel(repo / "sub")


def test_change_outside_the_synced_files_is_left_uncommitted(
    tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    root, project = committed_workspace(tmp_path, tmp_path_factory)
    apply_plan = sync_project.apply_plan

    def apply_and_stray(plan, mode):
        apply_plan(plan, mode)
        write(project / "stray.txt", "written meanwhile\n")

    monkeypatch.setattr(sync_project, "apply_plan", apply_and_stray)
    head = git_out(project, "rev-parse", "HEAD")
    assert sync_project.main(["demo"], root=root) == 3
    captured = capsys.readouterr()
    assert "STOP UNMANAGED_CHANGE: changed outside the synced files, left uncommitted: stray.txt" in captured.out
    assert captured.err.startswith("STOP CHECKOUTS_STOPPED: demo stopped or collide; changed: demo\n")
    assert git_out(project, "rev-parse", "HEAD") == head
    assert records(project) == []


def refusing_hook(project: Path, body: str = "") -> Path:
    hook = project / ".git/hooks/pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f"#!/bin/sh\n{body}\necho refused >&2\nexit 1\n", encoding="utf-8", newline="\n")
    hook.chmod(0o755)
    return hook


def outdated_project(project: Path) -> None:
    """The demo project with a file sync creates, one it updates and one it prunes."""
    from test_tooling import managed_adapter
    write(project / ".claude/skills/demo-skill/SKILL.md", managed_adapter("demo-skill"))
    write(project / ".agents/skills/old-skill/SKILL.md", managed_adapter("old-skill"))
    run_git(project, "add", "-A")
    run_git(project, *COMMIT, "outdated")


def test_without_a_git_identity_sync_writes_nothing(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str]) -> None:
    root, project = committed_workspace(tmp_path, tmp_path_factory)
    without_identity(project)
    assert sync_project.main(["demo"], root=root) == 1
    out = capsys.readouterr().out
    assert "STOP GIT_IDENTITY_MISSING: " in out and "git config --global user.name" in out
    assert git_out(project, "status", "--porcelain") == "" and not (project / ".atc").exists()
    run_git(project, "config", "user.name", "t")
    run_git(project, "config", "user.email", "t@example.invalid")
    assert sync_project.main(["demo"], root=root) == 0
    without_identity(project)
    capsys.readouterr()
    assert sync_project.main(["demo"], root=root) == 0
    assert capsys.readouterr().out == "demo current\n"


@pytest.mark.parametrize("identity", ["AUTHOR", "COMMITTER"])
def test_each_git_identity_is_checked(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str],
                                      identity: str) -> None:
    root, project = committed_workspace(tmp_path, tmp_path_factory)
    without_identity(project)
    other = {"AUTHOR": "committer", "COMMITTER": "author"}[identity]
    run_git(project, "config", f"{other}.name", "t")
    run_git(project, "config", f"{other}.email", "t@example.invalid")
    assert sync_project.main(["demo"], root=root) == 1
    assert "STOP GIT_IDENTITY_MISSING: " in capsys.readouterr().out
    assert git_out(project, "status", "--porcelain") == ""


REWRITE = ("for f in .atc/atc.lock .claude/skills/demo-skill/SKILL.md; do echo hook >> $f; done; "
           "mkdir -p .agents/skills/old-skill; echo hook > .agents/skills/old-skill/SKILL.md")


@pytest.mark.parametrize("case", ["hook refuses", "hook rewrites", "add fails"])
def test_a_failed_commit_takes_the_rendered_files_back(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str],
                                                       case: str) -> None:
    root, project = committed_workspace(tmp_path, tmp_path_factory)
    outdated_project(project)
    if case == "add fails":
        run_git(project, "config", "core.autocrlf", "true")
        run_git(project, "config", "core.safecrlf", "true")
    else:
        hook = refusing_hook(project, REWRITE if case == "hook rewrites" else "")
    head = git_out(project, "rev-parse", "HEAD")
    assert sync_project.main(["demo"], root=root) == 2
    out = capsys.readouterr().out
    assert "ERROR GIT_FAILED " in out and "; the rendered files were taken back" in out
    assert git_out(project, "status", "--porcelain", "--untracked-files=all") == ""
    assert git_out(project, "rev-parse", "HEAD") == head and records(project) == []
    assert not (project / ".atc").exists() and (project / ".agents/skills/old-skill/SKILL.md").is_file()
    if case == "add fails":
        run_git(project, "config", "core.safecrlf", "false")
    else:
        hook.unlink()
    assert sync_project.main(["demo"], root=root) == 0


def test_what_a_refusing_hook_changes_outside_the_synced_files_stays(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    root, project = committed_workspace(tmp_path, tmp_path_factory)
    write(project / "other.md", "old\n")
    run_git(project, "add", "-A")
    run_git(project, *COMMIT, "other")
    refusing_hook(project, "echo theirs >> other.md; echo theirs > .atc/theirs.md")
    assert sync_project.main(["demo"], root=root) == 2
    changed = sorted(sync_project.changed_paths(project))
    assert changed == [".atc/theirs.md", "other.md"]
    assert "theirs" in (project / "other.md").read_text(encoding="utf-8")


def test_files_git_cannot_restore_are_left_and_named(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str]) -> None:
    root, project = committed_workspace(tmp_path, tmp_path_factory)
    write(project / ".git/index.lock", "")
    assert sync_project.main(["demo"], root=root) == 3
    out = capsys.readouterr().out
    assert "index.lock" in out and "; the rendered files are left in the checkout" in out
    assert (project / ".atc/atc.lock").is_file() and (project / "CLAUDE.md").is_file()


@pytest.mark.parametrize("argv", [["demo"], ["demo", "--check"]], ids=["sync", "check"])
def test_a_broken_testkit_contract_has_its_own_stop(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str],
                                                    argv: list[str]) -> None:
    root, project = committed_workspace(tmp_path, tmp_path_factory)
    write(project / "vendor/atc-testkit.json", "{}\n")
    run_git(project, "add", "-A")
    run_git(project, *COMMIT, "record")
    assert sync_project.main(argv, root=root) == 1
    out = capsys.readouterr().out
    assert "STOP TESTKIT_CONTRACT_FAILED: testkit contract unavailable" in out
    assert "hint: correct them in the project and commit (docs/TESTKIT.md § Adoption)" in out and "not ATC-managed" not in out
    assert git_out(project, "status", "--porcelain") == "" and not (project / ".atc").exists()
    assert sync_project.main([*argv, "--json"], root=root) == 1
    [event] = [e for e in json.loads(capsys.readouterr().out)["checkouts"] if e["project"] == "demo"]
    assert [stop["reason"] for stop in event["stops"]] == ["TESTKIT_CONTRACT_FAILED"]
    assert not any(item["action"] == "collision" for item in event["items"])


@pytest.mark.parametrize("argv", [["demo"], ["demo", "--check"]], ids=["sync", "check"])
def test_a_testkit_older_than_the_oldest_accepted_is_sent_to_the_upgrade(
        tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str],
        argv: list[str]) -> None:
    """The problem comes from the real `atc_testkit.check`, so the hint follows the section it names."""
    root, project = committed_workspace(tmp_path, tmp_path_factory)
    write(project / "pyproject.toml", "[project]\nname = 'demo'\n")
    write(project / "vendor/atc-testkit.json", '{"managed_by": "agent-traffic-control", "version": "0.21.9"}\n')
    run_git(project, "add", "-A")
    run_git(project, *COMMIT, "record")
    hint = "follow docs/TESTKIT.md § Upgrading a project's testkit, then run it again"
    assert sync_project.main(argv, root=root) == 1
    out = capsys.readouterr().out
    assert "STOP TESTKIT_CONTRACT_FAILED: atc-testkit 0.21.9 is older than" in out
    assert f"  hint: {hint}\n" in out and "§ Adoption" not in out
    assert sync_project.main([*argv, "--json"], root=root) == 1
    [event] = [e for e in json.loads(capsys.readouterr().out)["checkouts"] if e["project"] == "demo"]
    assert [stop["hint"] for stop in event["stops"]] == [hint]


def test_sync_root_renders_the_topic_checkout_and_commits_nothing(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    root, _ = committed_workspace(tmp_path, tmp_path_factory)
    run_git(root, "checkout", "-q", "-b", "topic")
    adapter = root / ".agents/skills/demo-skill/SKILL.md"
    adapter.unlink()
    head = git_out(root, "rev-parse", "HEAD")
    assert sync_project.root_main(["--root"], root=root) == 0
    assert adapter.exists()
    assert git_out(root, "rev-parse", "HEAD") == head


def test_the_integration_slot_is_held_while_sync_writes(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    root, project = committed_workspace(tmp_path, tmp_path_factory)
    apply_plan = sync_project.apply_plan
    held: list[bool] = []

    def apply_while_probing(plan, mode):
        probe = IntegrationSlot(project)
        got = probe.acquire(blocking=False)
        if got:
            probe.release()
        held.append(not got)
        apply_plan(plan, mode)

    monkeypatch.setattr(sync_project, "apply_plan", apply_while_probing)
    assert sync_project.main(["demo"], root=root) == 0
    assert held == [True]


def test_checkout_dirtied_before_the_slot_is_taken_stops_inside_it(
    tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    root, project = committed_workspace(tmp_path, tmp_path_factory)

    class DirtyingSlot(IntegrationSlot):
        def acquire(self, blocking: bool = True) -> bool:
            write(project / "notes.txt", "written between the checks\n")
            return super().acquire(blocking)

    monkeypatch.setattr(sync_project, "IntegrationSlot", DirtyingSlot)
    head = git_out(project, "rev-parse", "HEAD")
    assert sync_project.main(["demo"], root=root) == 1
    assert "STOP CHECKOUT_DIRTY:" in capsys.readouterr().out
    assert git_out(project, "rev-parse", "HEAD") == head
    assert not (project / ".atc/atc.lock").exists()


def test_project_that_is_not_its_own_repository_stops(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str]) -> None:
    root, project = committed_workspace(tmp_path, tmp_path_factory)
    (project / ".git").rename(tmp_path / "demo.git")
    without_identity(root)
    head = git_out(root, "rev-parse", "HEAD")
    assert sync_project.main(["demo"], root=root) == 1
    assert capsys.readouterr().err.startswith("STOP NOT_A_REPOSITORY: demo: ")
    assert git_out(root, "rev-parse", "HEAD") == head
    assert not (project / ".atc/atc.lock").exists()


def test_root_adapter_collision_stops_every_project(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str]) -> None:
    root, project = committed_workspace(tmp_path, tmp_path_factory)
    write(root / ".agents/skills/demo-skill/SKILL.md", "---\nname: demo-skill\ndescription: local\n---\n\n# Local\n")
    run_git(root, "add", "-A")
    run_git(root, *COMMIT, "unowned adapter")
    assert sync_project.main(["demo"], root=root) == 1
    captured = capsys.readouterr()
    assert captured.err.startswith("STOP ROOT_ADAPTER_DRIFT: ") and "CHECKOUTS_STOPPED" not in captured.err
    assert "root !1" in captured.out
    assert not (project / ".atc/atc.lock").exists()


def test_ownership_stops_at_the_directory_boundary(tmp_path: Path) -> None:
    owner = tmp_path / "skills" / "old-skill"
    assert sync_project._within(owner, owner)
    assert sync_project._within(owner / "SKILL.md", owner)
    assert not sync_project._within(tmp_path / "skills" / "old-skill-2" / "SKILL.md", owner)


def test_push_listing_names_the_sync_source(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    root, project = committed_workspace(tmp_path, tmp_path_factory)
    run_git(project, "update-ref", "refs/remotes/origin/main", "HEAD")
    assert sync_project.main(["demo"], root=root) == 0
    head = git_out(project, "rev-parse", "HEAD")
    revision = git_out(root, "rev-parse", "HEAD")
    lines = git_preflight.render_push(git_preflight.push_listing(project))
    assert lines[1] == f'  integration {head[:12]} task="{revision[:12]}" authority=sync'
    record = git_preflight.read_integrations(project)[-1]
    assert (record["task"], record["authority"], record["records_only"]) == (revision, {"kind": "sync"}, False)
    assert "authority_reference" not in record


def test_validate_fails_on_an_ignored_synced_file_and_notes_an_uncommitted_one(
    tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    import validate_workspace as validator
    root, project = committed_workspace(tmp_path, tmp_path_factory)
    assert sync_project.main(["demo"], root=root) == 0
    monkeypatch.setattr(validator, "ROOT", root)
    canonical = sync_project.canonical_skills(root)
    validator.FAILURES.clear()
    validator.check_tracked(project, "projects.demo", canonical)
    assert validator.FAILURES == []
    run_git(project, "rm", "-q", "--cached", ".atc/atc.lock", ".atc/README.md")
    write(project / ".git/info/exclude", "/.atc/atc.lock\n")
    capsys.readouterr()
    validator.check_tracked(project, "projects.demo", canonical)
    assert validator.FAILURES == ["projects.demo: .atc/atc.lock is written by sync but Git ignores or excludes it; every file sync writes is committed"]
    assert "projects.demo: synced files not committed yet: 1, first .atc/README.md\n" in capsys.readouterr().out
    validator.FAILURES.clear()


def test_validate_compares_a_project_with_its_locked_release(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    from test_tooling import check_registered_projects
    root, project = committed_workspace(tmp_path, tmp_path_factory)
    assert sync_project.main(["demo"], root=root) == 0
    write(root / "shared/governance/CORE.md", "# CORE.md\n\nnewer\n")
    write(root / "shared/skills/demo-skill/SKILL.md",
          "---\nname: demo-skill\ndescription: test skill\nadoption: baseline\n---\n\n# Demo, newer\n")
    write(root / "shared/skills/new-skill/SKILL.md", "---\nname: new-skill\ndescription: later\nadoption: baseline\n---\n\n# New\n")
    sync_project.apply_plan(sync_project.root_adapter_plan(root), "sync")
    commit_root(root, "unreleased")
    assert check_registered_projects(root, monkeypatch) == []
    write(project / ".atc/governance/CORE.md", "# CORE.md\n\nnewer\n")
    write(project / ".claude/skills/demo-skill/SKILL.md", (root / ".claude/skills/demo-skill/SKILL.md").read_text(encoding="utf-8"))
    failures = check_registered_projects(root, monkeypatch)
    assert "projects.demo: .atc/governance/CORE.md differs from shared/governance/CORE.md — run sync" in failures
    assert any(".claude" in failure and "demo-skill" in failure and "drifted" in failure for failure in failures)
    assert not any("new-skill" in failure for failure in failures)


def short_name(path: Path) -> str | None:
    """The Windows 8.3 form of ``path``; ``None`` where the volume keeps no short names."""
    if os.name != "nt":
        return None
    import ctypes
    buffer = ctypes.create_unicode_buffer(1024)
    size = ctypes.windll.kernel32.GetShortPathNameW(str(path), buffer, len(buffer))
    return buffer.value if size and buffer.value.lower() != str(path).lower() else None


def test_a_project_named_by_its_short_path_is_its_checkout(tmp_path: Path) -> None:
    long_project = tmp_path / "project with a long name"
    long_project.mkdir()
    run_git(long_project, "init", "-q", "-b", "main")
    run_git(long_project, *COMMIT, "start", "--allow-empty")
    short = short_name(long_project)
    if short is None:
        pytest.skip("this volume keeps no 8.3 names")
    sync_project.check_project_checkout(Path(short))
