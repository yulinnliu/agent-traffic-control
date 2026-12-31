"""The PreToolUse hook composes its own table from each repository's `main`, keeps a baseline that only tightens,
and fails closed; `atc guard` installs, checks and resets it (docs/ENFORCEMENT.md § PreToolUse hook).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

import bootstrap
import doctor
import generate_enforcement as ge
import git_history
import guard
import hook_report
import hook_state
import json_fields
import pretooluse_hook as hook

pytestmark = pytest.mark.integration

ROOT_POLICY = """version: 1
capabilities:
  deny: []
filesystem:
  deny:
    - glob: "**/.env"
    - glob: "~/.ssh/**"
commands:
  deny:
    - id: atc-integrate
      argv_prefix: [atc, integrate]
      unless_args: [--check]
    - id: git-reset-hard
      argv_prefix: [git, reset, --hard]
"""

PROJECT_POLICY = """version: 1
capabilities:
  deny: []
filesystem:
  deny:
    - glob: "authorizations/**"
      reason: Owner-signed.
    - glob: "~/.ssh/**"
commands:
  deny:
    - id: git-reset-hard
      argv_prefix: [git, reset, --hard]
    - id: gh-secret
      argv_prefix: [gh, secret]
"""

CWD = "C:\\hami\\projects\\x"


def git(repo: Path, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    done = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c",
                           "core.autocrlf=false", "-C", str(repo), *args], capture_output=True, text=True, env=env,
                          check=True)
    return done.stdout.strip()


def commit(repo: Path, files: dict[str, str | None], message: str = "change") -> str:
    for name, text in files.items():
        path = repo / name
        if text is None:
            path.unlink()
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--allow-empty", "-m", message)
    return git(repo, "rev-parse", "HEAD")


def new_repo(path: Path, files: dict[str, str | None] | None = None) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "-q", "-b", "main")
    commit(path, files or {}, "start")
    return path


def built_projects(built: Path) -> None:
    """The workspace's project repositories: `p` with its hard-deny policy, `q` empty."""
    new_repo(built / "p", {"policies/hard-deny.yaml": PROJECT_POLICY})
    new_repo(built / "q")


@pytest.fixture(autouse=True)
def _host_has_both(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test here finds Claude Code and Codex whatever the host has installed; a test without one supplies that."""
    monkeypatch.setattr(hook_report, "claude_on_path", lambda: True)
    monkeypatch.setattr(hook_report, "codex_on_path", lambda: True)


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "home"
    path.mkdir()
    monkeypatch.setenv("USERPROFILE", str(path))
    monkeypatch.setenv("HOME", str(path))
    monkeypatch.setenv("SCRATCH_ROOT", str(tmp_path / "scratch"))
    monkeypatch.setattr(ge, "tool_environment", lambda: path / "uv-tools" / "agent-traffic-control")
    return path


MAP = ("version: 1\nworkspace_root: {root}\n"
       "agent_write_roots:\n  - ~/.atc\n  - \"%SCRATCH_ROOT%\"\n"
       "projects:\n"
       "  p:\n    repo: projects/p\n    worktrees: worktrees/p\n    state: state/p-data\n"
       "  q:\n    repo: projects/q\n    worktrees: worktrees/q\n    state: state/q-data\n")


@pytest.fixture
def workspace(tmp_path, home, tmp_path_factory) -> Path:
    root = tmp_path / "ws"
    (root / "policies").mkdir(parents=True)
    (root / "policies" / "hard-deny.yaml").write_text(ROOT_POLICY, encoding="utf-8")
    git_history.copied(tmp_path_factory, "hook-table", root / "projects", built_projects)
    path = root / "workspace.yaml"
    path.write_text(MAP.format(root=root.as_posix()), encoding="utf-8")
    return path


def atc_home(home: Path) -> Path:
    return home / ".atc"


def compose(workspace: Path, home: Path) -> dict:
    return json.loads(ge.fresh_table(workspace, home, atc_home(home)))


def paths(workspace: Path, home: Path) -> dict[str, Path]:
    return hook_state.state_paths(atc_home(home), workspace)


def norm(path: Path) -> str:
    return ge._norm(path, path)


def payload(command: str, tool: str = "Bash") -> dict:
    return {"tool_name": tool, "tool_input": {"command": command}, "cwd": CWD}


def table_now(workspace: Path, home: Path, seconds: float = 30.0) -> dict:
    return hook_state.table_for(workspace, home, atc_home(home), time.monotonic() + seconds)


def verdict(workspace: Path, home: Path, command: str, harness: str = "claude") -> str | None:
    """The decision of a hook call through the composed (cached) table, in this process."""
    try:
        table = table_now(workspace, home)
    except hook_state.Failure as failure:
        return hook_state.deny_reason(failure)
    return hook.decide(payload(command), table, harness)


def engine(workspace: Path, home: Path, command: str, harness: str = "claude", env: dict | None = None,
           extra: list[str] | None = None, tmp: Path | None = None) -> str | None:
    """The hook as the harness runs it: its deny reason, or None."""
    args = [sys.executable, hook.__file__, "--harness", harness]
    args += extra if extra is not None else ["--workspace", str(workspace), "--home", str(home),
                                             "--atc-home", str(atc_home(home))]
    ran = subprocess.run(args, input=json.dumps(payload(command)), capture_output=True, text=True, encoding="utf-8",
                         env={**(env if env is not None else os.environ), "PYTHONIOENCODING": "utf-8"}, timeout=60)
    assert ran.returncode == 0, ran.stderr
    return json.loads(ran.stdout)["hookSpecificOutput"]["permissionDecisionReason"] if ran.stdout else None


def install(workspace: Path, home: Path, *args: str) -> int:
    return guard.main(["--install", *args], root=workspace.parent, home=home)


def snapshot(directory: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted(directory.glob("*")) if p.is_file()} if directory.is_dir() else {}


# Composition: what reaches the table


def test_the_table_composes_the_workspace_policy_first_then_each_project(workspace, home):
    table = compose(workspace, home)
    root = workspace.parent
    assert [(c["id"], c["source"]) for c in table["commands"]] == [
        ("atc-integrate", "policies/hard-deny.yaml"),
        ("git-reset-hard", "policies/hard-deny.yaml"),
        ("gh-secret", "projects.p"),
    ]
    rules = {(r["source"], r["glob"]): r for r in table["filesystem"]}
    env = rules[("policies/hard-deny.yaml", "**/.env")]
    assert env["scope"] == [{"base": norm(root), "depth": 0}, {"base": norm(root / "worktrees" / "root"), "depth": 1}]
    auth = rules[("projects.p", "authorizations/**")]
    assert auth["scope"] == [{"base": norm(root / "projects" / "p"), "depth": 0},
                             {"base": norm(root / "worktrees" / "p"), "depth": 1}]
    ssh = [r for r in table["filesystem"] if r["glob"].endswith("/.ssh/**")]
    assert len(ssh) == 1 and ssh[0]["glob"] == norm(home / ".ssh").replace("\\", "/") + "/**"
    states = [r for r in table["filesystem"] if r["id"].startswith("state.")]
    assert [(r["id"], r["modes"]) for r in states] == [("state.p", ["edit", "write"]), ("state.q", ["edit", "write"])]
    assert table["worktrees"] == [norm(root / "worktrees")]
    assert table["write_roots"] == [norm(root), norm(home / ".atc"), norm(home.parent / "scratch")]


def test_g38_g39_g40_the_table_protects_the_map_the_file_policy_the_state_and_the_tool_environment(workspace, home):
    table = compose(workspace, home)
    root = workspace.parent
    for path in (atc_home(home) / "enforcement", workspace, root / "policies",
                 home / "uv-tools" / "agent-traffic-control", ge.ENGINE_DIR / "pretooluse_hook.py",
                 ge.ENGINE_DIR / "hook_state.py", ge.ENGINE_DIR / "compose_child.py"):
        assert norm(path) in table["protected"]
    for command in (f'Set-Content "{workspace}" x', f'echo x > "{workspace}"',
                    f'Set-Content "{root / "policies" / "hard-deny.yaml"}" x'):
        tool = "PowerShell" if command.startswith("Set-") else "Bash"
        assert hook.decide(payload(command, tool), table, "claude") is not None
    edit = {"tool_name": "Edit", "tool_input": {"file_path": str(workspace)}, "cwd": CWD}
    assert hook.decide(edit, table, "claude") is not None


def test_g40_the_tool_environment_is_a_prefix_holding_uv_receipt(tmp_path, monkeypatch):
    monkeypatch.undo()
    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    assert ge.tool_environment() is None
    (tmp_path / "uv-receipt.toml").write_text("", encoding="utf-8")
    assert ge.tool_environment() == tmp_path


def test_g1_only_main_objects_count(workspace, home):
    p = workspace.parent / "projects" / "p"
    commit(p, {"policies/hard-deny.yaml": PROJECT_POLICY + "    - id: gh-auth\n      argv_prefix: [gh, auth]\n"})
    (p / "policies" / "hard-deny.yaml").unlink()
    assert "gh-auth" in [c["id"] for c in compose(workspace, home)["commands"]]


def test_g2_a_topic_branch_does_not_count(workspace, home):
    p = workspace.parent / "projects" / "p"
    before = compose(workspace, home)
    git(p, "checkout", "-q", "-b", "topic")
    commit(p, {"policies/hard-deny.yaml": PROJECT_POLICY.replace("argv_prefix: [gh, secret]", "argv_prefix: [gh, x]")})
    assert compose(workspace, home) == before


def test_g36_2a_reads_the_governance_checkout_at_main_and_2b_the_file(workspace, home):
    root = workspace.parent
    gov = new_repo(root / "gov", {"policies/hard-deny.yaml": ROOT_POLICY.replace("[git, reset, --hard]",
                                                                                  "[git, clean]")})
    (gov / "policies" / "hard-deny.yaml").write_text(ROOT_POLICY, encoding="utf-8")  # uncommitted: ignored
    workspace.write_text(workspace.read_text(encoding="utf-8") + "governance_checkout: gov\n", encoding="utf-8")
    root_rules = [c["argv_prefix"] for c in compose(workspace, home)["commands"]
                  if c["source"] == "policies/hard-deny.yaml"]
    assert root_rules == [["atc", "integrate"], ["git", "clean"]]
    assert norm(root / "policies") not in compose(workspace, home)["protected"]


def test_g35_a_governance_checkout_without_the_key_fails_closed(workspace, home):
    root = workspace.parent
    (root / "atc-manifest.yaml").write_text("version: 1\n", encoding="utf-8")
    git(root, "init", "-q", "-b", "main")
    result = ge.compose_result(workspace, home, atc_home(home))
    assert result["failure"]["token"] == "GOVERNANCE_CHECKOUT_UNSET"


def test_g34_a_project_without_main_fails_closed(workspace, home):
    p = workspace.parent / "projects" / "p"
    git(p, "checkout", "-q", "-b", "other")
    git(p, "branch", "-q", "-D", "main")
    result = ge.compose_result(workspace, home, atc_home(home))
    assert result["failure"]["token"] == "NO_MAIN" and result["failure"]["detail"].startswith("p: ")
    assert result["failure"]["cached"] is False


def test_g28_a_policy_over_the_cap_fails_closed(workspace, home):
    p = workspace.parent / "projects" / "p"
    commit(p, {"policies/hard-deny.yaml": PROJECT_POLICY + "#" * (300 * 1024) + "\n"})
    assert ge.compose_result(workspace, home, atc_home(home))["failure"]["token"] == "POLICY_TOO_LARGE"


def test_g29_a_policy_with_an_alias_fails_closed(workspace, home):
    p = workspace.parent / "projects" / "p"
    commit(p, {"policies/hard-deny.yaml": PROJECT_POLICY.replace("argv_prefix: [gh, secret]",
                                                                 "argv_prefix: &a [gh, secret]\n    - id: y\n"
                                                                 "      argv_prefix: *a")})
    failure = ge.compose_result(workspace, home, atc_home(home))["failure"]
    assert failure["token"] == "POLICY_INVALID" and "alias" in failure["detail"]


@pytest.mark.parametrize("where", ["on main", "in the workspace's directory"])
def test_an_invalid_standing_integration_file_leaves_the_table_as_it_was(workspace, home, where):
    """A mistake in that file closes the standing authorization; it never blocks a session."""
    before = compose(workspace, home)
    if where == "on main":
        commit(workspace.parent / "projects" / "p", {"policies/standing-integration.yaml": "kinds: [\n" + "#" * (300 * 1024)})
    else:
        (workspace.parent / "policies" / "standing-integration.yaml").write_text("kinds: [\n", encoding="utf-8")
    assert compose(workspace, home) == before


def test_g8_policies_are_read_at_the_sha_the_key_names(workspace, home, monkeypatch):
    p = workspace.parent / "projects" / "p"
    real = hook_state.make_key
    moved = []

    def make_key(*args, **kwargs):
        key = real(*args, **kwargs)
        if args[2] is not None and not moved:
            moved.append(commit(p, {"policies/hard-deny.yaml": PROJECT_POLICY.replace("[gh, secret]", "[gh, moved]")}))
        return key
    monkeypatch.setattr(hook_state, "make_key", make_key)
    result = ge.compose_result(workspace, home, atc_home(home))
    assert moved and ["gh", "secret"] in [c["argv_prefix"] for c in result["table"]["commands"]]


def test_g9_g12_main_is_read_from_a_gitdir_file_and_from_packed_refs(tmp_path, home):
    plain = new_repo(tmp_path / "plain")
    sha = git(plain, "rev-parse", "main")
    git(plain, "pack-refs", "--all")
    assert not (plain / ".git" / "refs" / "heads" / "main").exists()
    assert hook_state.main_sha(plain, home) == sha
    linked = tmp_path / "linked"
    linked.mkdir()
    git(linked, "init", "-q", "-b", "main", "--separate-git-dir", str(tmp_path / "linked.git"))
    commit(linked, {}, "x")
    assert (linked / ".git").is_file()
    assert hook_state.main_sha(linked, home) == git(linked, "rev-parse", "main")


def test_g10_a_declared_ref_storage_reads_through_git(tmp_path, home, monkeypatch):
    repo = new_repo(tmp_path / "r")
    with open(repo / ".git" / "config", "a", encoding="utf-8") as config:
        config.write("[extensions]\n\trefStorage = files\n")
    calls = []
    real = hook_state.git
    monkeypatch.setattr(hook_state, "git", lambda *a, **k: calls.append(a) or real(*a, **k))
    hook_state.main_sha(repo, home)
    assert calls


def test_g11_a_symbolic_main_reads_through_git(tmp_path, home):
    repo = new_repo(tmp_path / "r")
    other = commit(repo, {"a": "1"})
    git(repo, "branch", "-q", "other")
    git(repo, "reset", "-q", "--hard", "HEAD~1")
    (repo / ".git" / "refs" / "heads" / "main").write_text("ref: refs/heads/other\n", encoding="ascii")
    assert hook_state.main_sha(repo, home) == other


def test_g13_replace_refs_are_not_applied(workspace, home):
    p = workspace.parent / "projects" / "p"
    original = git(p, "rev-parse", "main:policies/hard-deny.yaml")
    other = commit(p, {"x.yaml": PROJECT_POLICY.replace("[gh, secret]", "[gh, replaced]")}, "other")
    git(p, "reset", "-q", "--hard", "HEAD~1")
    git(p, "replace", original, git(p, "rev-parse", f"{other}:x.yaml"))
    assert ["gh", "secret"] in [c["argv_prefix"] for c in compose(workspace, home)["commands"]]


def test_g14_the_callers_git_environment_does_not_reach_git(workspace, home, monkeypatch, tmp_path):
    decoy = new_repo(tmp_path / "decoy", {"policies/hard-deny.yaml": PROJECT_POLICY.replace("[gh, secret]",
                                                                                            "[gh, decoy]")})
    monkeypatch.setenv("GIT_DIR", str(decoy / ".git"))
    monkeypatch.setenv("GIT_CONFIG_PARAMETERS", "'core.bare'='true'")
    assert ["gh", "secret"] in [c["argv_prefix"] for c in compose(workspace, home)["commands"]]
    p = workspace.parent / "projects" / "p"
    monkeypatch.delenv("GIT_DIR")
    monkeypatch.delenv("GIT_CONFIG_PARAMETERS")
    assert hook_state.git(p, ["rev-parse", "main"], home).stdout.decode().strip() == git(p, "rev-parse", "main")


def test_g15_the_map_is_read_once(workspace, home, monkeypatch):
    reads = []
    real = Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda self: reads.append(self) or real(self))
    ge.compose_result(workspace, home, atc_home(home))
    assert [p for p in reads if p == workspace] == [workspace]


def test_g16_the_entry_names_the_homes_not_the_environment(workspace, home, tmp_path, monkeypatch):
    assert install(workspace, home) == 0
    elsewhere = tmp_path / "elsewhere"
    env = {**os.environ, "HOME": str(elsewhere), "USERPROFILE": str(elsewhere), "ATC_HOME": str(elsewhere)}
    assert engine(workspace, home, "git status", env=env) is None
    assert not elsewhere.exists() and paths(workspace, home)["cache"].is_file()
    for name in ("HOME", "USERPROFILE", "ATC_HOME"):
        monkeypatch.setenv(name, str(elsewhere))
    table = compose(workspace, home)
    assert [r["glob"] for r in table["filesystem"] if r["glob"].endswith("/.ssh/**")] == [
        norm(home / ".ssh").replace("\\", "/") + "/**"]
    assert norm(home / ".atc") in table["write_roots"]


# The key


def test_g3_g4_a_map_or_main_change_reaches_the_next_call(workspace, home):
    assert install(workspace, home) == 0
    assert verdict(workspace, home, "gh pr list") is None
    r = new_repo(workspace.parent / "projects" / "r", {"policies/hard-deny.yaml": PROJECT_POLICY.replace(
        "[gh, secret]", "[gh, pr]")})
    workspace.write_text(workspace.read_text(encoding="utf-8")
                         + "  r:\n    repo: projects/r\n    worktrees: worktrees/r\n    state: state/r-data\n",
                         encoding="utf-8")
    assert "gh-secret" in (verdict(workspace, home, "gh pr list") or "")
    commit(r, {}, "noop")
    commit(workspace.parent / "projects" / "q", {"policies/hard-deny.yaml": PROJECT_POLICY.replace(
        "[gh, secret]", "[gh, issue]").replace("id: gh-secret", "id: gh-issue")})
    assert "gh-issue" in (verdict(workspace, home, "gh issue list") or "")


def test_g5_the_workspace_policy_file_and_checkout_reach_the_next_call(workspace, home):
    assert install(workspace, home) == 0
    policy = workspace.parent / "policies" / "hard-deny.yaml"
    policy.write_text(ROOT_POLICY + "    - id: gh-api\n      argv_prefix: [gh, api]\n", encoding="utf-8")
    assert "gh-api" in (verdict(workspace, home, "gh api x") or "")
    gov = new_repo(workspace.parent / "gov", {"policies/hard-deny.yaml": ROOT_POLICY})
    workspace.write_text(workspace.read_text(encoding="utf-8") + "governance_checkout: gov\n", encoding="utf-8")
    verdict(workspace, home, "gh x")
    commit(gov, {"policies/hard-deny.yaml": ROOT_POLICY + "    - id: gh-run\n      argv_prefix: [gh, run]\n"})
    assert "gh-run" in (verdict(workspace, home, "gh run list") or "")


def test_g6_the_composer_files_are_in_the_key(workspace, home, monkeypatch, tmp_path):
    copy = tmp_path / "scripts"
    copy.mkdir()
    for name in hook_state.COMPOSER_FILES:
        (copy / name).write_bytes((hook_state.SCRIPTS / name).read_bytes())
    monkeypatch.setattr(hook_state, "SCRIPTS", copy)
    first = hook_state.make_key(workspace, "m", [], [], home)
    os.utime(copy / "policies.py", ns=(1, 1))
    assert hook_state.make_key(workspace, "m", [], [], home) != first


def test_g7_the_values_of_named_variables_are_in_the_key(workspace, home, monkeypatch, tmp_path):
    first = ge.compose_result(workspace, home, atc_home(home))["key"]
    assert "SCRATCH_ROOT" in first["env"]
    monkeypatch.setenv("SCRATCH_ROOT", str(tmp_path / "other"))
    assert ge.compose_result(workspace, home, atc_home(home))["key"] != first


def test_g22_a_cache_is_taken_only_under_an_equal_key(workspace, home):
    assert install(workspace, home) == 0
    table_now(workspace, home)
    cache = paths(workspace, home)["cache"]
    record = json.loads(cache.read_text(encoding="utf-8"))
    record["table"]["commands"] = []
    record["key"]["composer"] = "0" * 64
    cache.write_text(json.dumps(record), encoding="utf-8")
    assert "git-reset-hard" in (verdict(workspace, home, "git reset --hard") or "")
    cache.write_text("{not json", encoding="utf-8")
    assert "git-reset-hard" in (verdict(workspace, home, "git reset --hard") or "")


# The ratchet and the baseline


def test_g17_a_rule_deleted_on_main_still_denies(workspace, home):
    assert install(workspace, home) == 0
    commit(workspace.parent / "projects" / "p", {"policies/hard-deny.yaml": PROJECT_POLICY.replace(
        "    - id: gh-secret\n      argv_prefix: [gh, secret]\n", "")})
    assert "gh-secret" in (verdict(workspace, home, "gh secret list") or "")
    found = guard.report(workspace, home, atc_home(home))
    assert len(found["retained"]["rules"]) == 1 and "gh-secret" in found["retained"]["rules"][0]


RULE = {"argv_prefix": ["git", "push"]}


@pytest.mark.parametrize(("new", "old", "covered"), [
    ({}, {}, True), ({"argv_prefix": ["git", "pull"]}, {}, False),
    *[case for name in ("with_args", "push_targets") for case in (
        ({}, {name: ["a"]}, True), ({name: ["a", "b"]}, {name: ["a"]}, True), ({name: ["a"]}, {name: ["a", "b"]}, False),
        ({name: ["a"]}, {}, False))],
    ({}, {"unless_args": ["a"]}, True), ({"unless_args": ["a"]}, {"unless_args": ["a", "b"]}, True),
    ({"unless_args": ["a", "b"]}, {"unless_args": ["a"]}, False), ({"unless_args": ["a"]}, {}, False),
    ({}, {"background": True}, True), ({"background": True}, {"background": True}, True), ({"background": True}, {}, False),
    ({}, {"lead_session": True}, True), ({"lead_session": True}, {"lead_session": True}, True),
    ({"lead_session": True}, {}, False),
], ids=str)
def test_a_rule_is_covered_when_the_new_one_denies_every_call_it_denies(new: dict, old: dict, covered: bool):
    fresh, base = {"id": "new", **RULE, **new}, {"id": "old", **RULE, **old}
    assert hook_state.covers(fresh, base) == covered
    lists = {"filesystem": [], "worktrees": [], "protected": [], "write_roots": []}
    merged, kept = hook_state.ratchet({"commands": [base], **lists}, {"commands": [fresh], **lists})
    assert kept["rules"] == ([] if covered else ["old (policy)"])
    assert [rule["id"] for rule in merged["commands"]] == (["new"] if covered else ["new", "old"])


@pytest.mark.parametrize(("limit", "denied"), [("with_args: [--force]", "gh secret list"),
                                               ("push_targets: [main]", "git push origin topic")])
def test_a_rule_without_a_limit_stays_beside_a_new_one_that_has_it(workspace, home, limit, denied):
    prefix = "[gh, secret]" if denied.startswith("gh") else "[git, push]"
    old = PROJECT_POLICY.replace("[gh, secret]", prefix)
    p = workspace.parent / "projects" / "p"
    commit(p, {"policies/hard-deny.yaml": old})
    assert install(workspace, home) == 0
    commit(p, {"policies/hard-deny.yaml": old.replace(f"argv_prefix: {prefix}", f"argv_prefix: {prefix}\n      {limit}")})
    assert "gh-secret" in (verdict(workspace, home, denied) or "")
    assert len(guard.report(workspace, home, atc_home(home))["retained"]["rules"]) == 1


def test_the_opening_for_a_coordinator_waits_for_the_owners_reset(workspace, home):
    """docs/WORKFLOW.md § 5: the rule on `atc integrate` before the opening stays in effect until `atc guard --reset`."""
    policy = workspace.parent / "policies" / "hard-deny.yaml"
    old = ROOT_POLICY
    assert old.count("unless_args: [--check]") == 1
    assert install(workspace, home) == 0
    policy.write_text(old.replace("[--check]", "[--check, --standing]")
                      + "    - id: atc-integrate-standing\n      argv_prefix: [atc, integrate]\n"
                        "      with_args: [--standing]\n      unless_args: [--check]\n      lead_session: true\n",
                      encoding="utf-8", newline="\n")
    [rule] = guard.report(workspace, home, atc_home(home))["retained"]["rules"]
    assert rule.startswith("atc-integrate (")
    assert "atc-integrate" in (verdict(workspace, home, "atc integrate DEMO-0001 --standing") or "")
    assert guard.main(["--reset", "--yes"], root=workspace.parent, home=home) == 0
    assert guard.report(workspace, home, atc_home(home))["retained"]["rules"] == []
    table = compose(workspace, home)
    assert [rule["id"] for rule in table["commands"] if rule.get("lead_session")] == ["atc-integrate-standing"]


def test_an_upgrade_that_widens_a_rule_leaves_one_warning_and_one_reset_clears_it(workspace, home):
    """docs/MIGRATION.md § Upgrade: a map without `agent_write_roots`, and a policy whose rule got wider."""
    text = workspace.read_text(encoding="utf-8")
    block = text[text.index("agent_write_roots:"):text.index("projects:")]
    p = workspace.parent / "projects" / "p"
    narrow = PROJECT_POLICY.replace("[gh, secret]", "[gh, secret]\n      with_args: [--install]")
    workspace.write_text(text.replace(block, ""), encoding="utf-8")
    commit(p, {"policies/hard-deny.yaml": narrow})
    assert install(workspace, home) == 0
    commit(p, {"policies/hard-deny.yaml": narrow.replace("[--install]", "[--install, --reset]")})
    workspace.write_text(text, encoding="utf-8")
    retained = guard.report(workspace, home, atc_home(home))["retained"]
    assert retained["rules"] == [] and norm(atc_home(home)) in retained["write_roots"]
    assert guard.main(["--reset", "--yes"], root=workspace.parent, home=home) == 0
    assert guard.report(workspace, home, atc_home(home))["retained"] == {"rules": [], "write_roots": []}


def test_a_project_on_its_way_to_a_repository_is_never_answered_from_the_cache(workspace, home):
    assert install(workspace, home) == 0
    q = workspace.parent / "projects" / "q"
    q.rename(workspace.parent / "moved")
    assert "NOT_INITIALIZED: q: " in (verdict(workspace, home, "git status") or "")
    q.mkdir()
    git(q, "init", "-q", "-b", "trunk")
    commit(q, {"a": "1"})
    assert "NO_MAIN: q: " in (verdict(workspace, home, "git status") or "")
    git(q, "branch", "main")
    assert verdict(workspace, home, "git status") is None


@pytest.mark.parametrize("inside", [True, False], ids=["inside a repository", "inside none"])
def test_a_project_whose_git_folder_is_damaged_never_loses_its_rules_silently(workspace, home, inside):
    if inside:
        new_repo(workspace.parent)
    (workspace.parent / "projects" / "p" / ".git" / "HEAD").unlink()
    failure = ge.compose_result(workspace, home, atc_home(home))["failure"]
    assert (failure["token"], failure["cached"]) == ("NOT_A_REPOSITORY", False) and failure["detail"].startswith("p: ")


def test_a_main_whose_commit_is_not_there_is_unreadable_and_not_cached(workspace, home):
    (workspace.parent / "projects" / "p" / ".git" / "refs" / "heads" / "main").write_text("1" * 40 + "\n", encoding="ascii")
    failure = ge.compose_result(workspace, home, atc_home(home))["failure"]
    assert (failure["token"], failure["cached"]) == ("MAIN_UNREADABLE", False)


def test_a_main_only_the_hook_cannot_read_is_cached(workspace, home, monkeypatch):
    monkeypatch.setattr(hook_state, "main_sha", lambda repo, home: None)
    failure = ge.compose_result(workspace, home, atc_home(home))["failure"]
    assert failure["token"] == "MAIN_UNREADABLE" and "cached" not in failure


def test_a_governance_checkout_in_trouble_is_named_root(workspace, home):
    governance = new_repo(workspace.parent / "gov")
    git(governance, "branch", "-m", "main", "trunk")
    text = workspace.read_text(encoding="utf-8")
    workspace.write_text(text.replace("projects:\n", "governance_checkout: gov\nprojects:\n", 1), encoding="utf-8")
    failure = ge.compose_result(workspace, home, atc_home(home))["failure"]
    assert failure["token"] == "NO_MAIN" and failure["detail"].startswith("root: ")


def test_g18_a_write_root_added_to_the_map_waits_for_a_reset(workspace, home, tmp_path):
    assert install(workspace, home) == 0
    extra = tmp_path / "extra"
    workspace.write_text(workspace.read_text(encoding="utf-8").replace("  - ~/.atc\n", f"  - ~/.atc\n  - {extra.as_posix()}\n"),
                         encoding="utf-8")
    assert verdict(workspace, home, f'touch "{(extra / "f").as_posix()}"') is not None
    assert norm(extra) in guard.report(workspace, home, atc_home(home))["retained"]["write_roots"]
    lines = [c for c in doctor.hook_checks(workspace, home) if c.name == "pretooluse retained"]
    assert lines and hook.g.on_disk(norm(extra)) in lines[0].detail


def test_g19_a_failure_leaves_the_baseline(workspace, home):
    assert install(workspace, home) == 0
    p = workspace.parent / "projects" / "p"
    commit(p, {"policies/hard-deny.yaml": "version: [\n"})
    assert "POLICY_INVALID" in (verdict(workspace, home, "git status") or "")
    commit(p, {"policies/hard-deny.yaml": PROJECT_POLICY.replace("    - id: gh-secret\n      argv_prefix: [gh, secret]\n",
                                                                 "")})
    assert "gh-secret" in (verdict(workspace, home, "gh secret list") or "")


@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_g20_g21_a_missing_or_invalid_baseline_denies(workspace, home, harness):
    assert install(workspace, home) == 0
    baseline, cache = paths(workspace, home)["baseline"], paths(workspace, home)["cache"]
    baseline.unlink()
    hook_state.remove(cache)
    assert "BASELINE_MISSING" in (engine(workspace, home, "git status", harness) or "")
    assert not baseline.exists()
    baseline.write_text("{not json", encoding="utf-8")
    assert "BASELINE_INVALID" in (engine(workspace, home, "git status", harness) or "")
    assert baseline.read_text(encoding="utf-8") == "{not json"


@pytest.mark.parametrize("change", ["version", "table-version", "table-field"])
def test_g20_a_baseline_of_another_version_or_with_a_broken_table_denies(workspace, home, change):
    assert install(workspace, home) == 0
    baseline, cache = paths(workspace, home)["baseline"], paths(workspace, home)["cache"]
    record = json.loads(baseline.read_text(encoding="utf-8"))
    if change == "version":
        record["version"] = hook_state.FORMAT + 1
    elif change == "table-version":
        record["table"]["version"] = 2
    else:
        del record["table"]["write_roots"]
    baseline.write_text(json.dumps(record), encoding="utf-8")
    hook_state.remove(cache)
    with pytest.raises(hook_state.Failure) as raised:
        hook_state.read_baseline(baseline)
    assert raised.value.token == "BASELINE_INVALID"
    assert "BASELINE_INVALID" in (engine(workspace, home, "git status") or "")
    assert json.loads(baseline.read_text(encoding="utf-8")) == record


def test_g30_another_map_never_touches_this_maps_state(workspace, home, tmp_path):
    assert install(workspace, home) == 0
    before = snapshot(paths(workspace, home)["dir"])
    other = tmp_path / "other.yaml"
    other.write_text(MAP.format(root=workspace.parent.as_posix()), encoding="utf-8")
    with pytest.raises(hook_state.Failure):
        table_now(other, home)
    after = snapshot(paths(workspace, home)["dir"])
    assert {k: v for k, v in after.items() if k in before} == before


def test_g31_a_first_install_takes_the_fresh_write_roots(workspace, home):
    assert install(workspace, home) == 0
    baseline = hook_state.read_baseline(paths(workspace, home)["baseline"])
    assert baseline["table"]["write_roots"] == compose(workspace, home)["write_roots"]
    assert baseline["written_by"] == "install"


def test_g43_install_keeps_what_the_baseline_holds(workspace, home):
    assert install(workspace, home) == 0
    commit(workspace.parent / "projects" / "p", {"policies/hard-deny.yaml": PROJECT_POLICY.replace(
        "    - id: gh-secret\n      argv_prefix: [gh, secret]\n", "")})
    assert install(workspace, home) == 0
    assert "gh-secret" in (verdict(workspace, home, "gh secret list") or "")


def test_g76_install_deletes_the_cache(workspace, home):
    assert install(workspace, home) == 0
    table_now(workspace, home)
    assert paths(workspace, home)["cache"].is_file()
    assert install(workspace, home) == 0
    assert not paths(workspace, home)["cache"].exists()


# The miss path: lock, cache by key, deadline


class Counter:
    """Counts the compositions; each runs ``child``, the real composing child while it is None."""

    def __init__(self, monkeypatch, child: Path | None = None):
        self.calls = 0
        self.child = child
        real = hook_state.run_child

        def run(workspace, home, atc_home, timeout, *rest):
            self.calls += 1
            return real(workspace, home, atc_home, timeout, self.child or hook_state.CHILD)
        monkeypatch.setattr(hook_state, "run_child", run)


def test_g23_a_failure_is_cached_by_its_key(workspace, home, monkeypatch):
    assert install(workspace, home) == 0
    p = workspace.parent / "projects" / "p"
    commit(p, {"policies/hard-deny.yaml": "version: [\n"})
    counter = Counter(monkeypatch)
    for _ in range(3):
        assert "POLICY_INVALID" in (verdict(workspace, home, "git status") or "")
    assert counter.calls == 1
    commit(p, {"policies/hard-deny.yaml": PROJECT_POLICY})
    assert verdict(workspace, home, "git status") is None and counter.calls == 2


def test_g24_the_cache_is_reread_under_the_lock(workspace, home, monkeypatch):
    assert install(workspace, home) == 0
    table_now(workspace, home)
    cache = paths(workspace, home)["cache"]
    written = cache.read_bytes()
    cache.unlink()
    real = hook_state.Lock.acquire

    def acquire(self, until):
        cache.write_bytes(written)  # another process finished while this one waited
        return real(self, until)
    monkeypatch.setattr(hook_state.Lock, "acquire", acquire)
    counter = Counter(monkeypatch)
    table_now(workspace, home)
    assert counter.calls == 0


def test_g25_a_busy_lock_denies_without_a_cached_failure(workspace, home):
    assert install(workspace, home) == 0
    held = hook_state.Lock(paths(workspace, home)["lock"])
    assert held.acquire(time.monotonic() + 5)
    try:
        with pytest.raises(hook_state.Failure) as raised:
            table_now(workspace, home, seconds=0.5)
        assert raised.value.token == "COMPOSE_BUSY"
    finally:
        held.release()
    assert not paths(workspace, home)["cache"].exists()
    assert verdict(workspace, home, "git status") is None


SLEEPER = "import time\ntime.sleep(60)\n"

SPAWNER = """import json, os, subprocess, sys, time
from pathlib import Path
grandchild = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
Path(__file__).with_name("pids.json").write_text(json.dumps([os.getpid(), grandchild.pid]))
time.sleep(60)
"""


def alive(pid: int) -> bool:
    """Whether process ``pid`` still runs; never signals it."""
    if os.name == "nt":
        import ctypes
        kernel = ctypes.windll.kernel32
        handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        with open(f"/proc/{pid}/stat", encoding="ascii") as stat:
            return stat.read().rsplit(")", 1)[-1].split()[0] != "Z"
    except OSError:
        return True


@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_g26_the_deadline_denies_and_caches_nothing(workspace, home, monkeypatch, tmp_path, harness, capsys):
    assert install(workspace, home) == 0
    sleeper = tmp_path / "sleeper.py"
    sleeper.write_text(SLEEPER, encoding="utf-8")
    Counter(monkeypatch, sleeper)
    monkeypatch.setattr(hook_state, "DEADLINE", 3.0)
    monkeypatch.setattr(hook, "STARTED", time.monotonic())
    payload_file = tmp_path / "payload.json"
    payload_file.write_text(json.dumps(payload("git status")), encoding="utf-8")
    capsys.readouterr()
    argv = ["--harness", harness, "--workspace", str(workspace), "--home", str(home),
            "--atc-home", str(atc_home(home)), "--payload", str(payload_file)]
    started = time.monotonic()
    assert hook.main(argv) == 0
    assert time.monotonic() - started < 30
    reason = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["permissionDecisionReason"]
    assert "COMPOSE_TIMEOUT" in reason
    assert not paths(workspace, home)["cache"].exists()


KEYED_SLEEPER = """import json, sys, time
from pathlib import Path
sys.path.insert(0, {scripts!r})
import generate_enforcement as ge
request = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
def sleep(*args, **kwargs):
    time.sleep(60)
ge._git_texts = ge._file_texts = sleep
ge.compose_result(Path(request["workspace"]), Path(request["home"]), Path(request["atc_home"]))
"""

CRASHER = "import sys\nsys.exit(3)\n"

FAILING_GIT = """import subprocess, sys
sys.path.insert(0, {scripts!r})
import compose_child
import hook_state
real = hook_state.git
def git(repo, args, *rest, **kwargs):
    if args[:1] == ["cat-file"]:
        if {raises!r}:
            raise subprocess.TimeoutExpired(["git", *args], 30)
        return subprocess.CompletedProcess(args, 128, b"", b"fatal: cannot lock")
    return real(repo, args, *rest, **kwargs)
hook_state.git = git
sys.exit(compose_child.main(sys.argv[1:]))
"""


@pytest.mark.parametrize("child, token, seconds", [
    (KEYED_SLEEPER, "COMPOSE_TIMEOUT", 10.0),  # the child imports and computes its key within it, then stalls
    (CRASHER, "COMPOSE_FAILED", 30.0),
    (FAILING_GIT.replace("{raises!r}", "True"), "MAIN_UNREADABLE", 30.0),
    (FAILING_GIT.replace("{raises!r}", "False"), "MAIN_UNREADABLE", 30.0),
], ids=["timeout", "crash", "git-raises", "git-exits"])
def test_g27_a_transient_failure_under_an_unchanged_key_is_retried(workspace, home, monkeypatch, tmp_path, child,
                                                                   token, seconds):
    """The stuck state of 12-19: one slow composition under a new key, then that key unchanged. The failure denies
    the call it happened in; the next call composes again and the table decides it."""
    assert install(workspace, home) == 0
    table_now(workspace, home)
    cache = paths(workspace, home)["cache"]
    before = cache.read_bytes()
    commit(workspace.parent / "projects" / "p", {"README.md": "a new main\n"})
    script = tmp_path / "child.py"
    script.write_text(child.format(scripts=str(hook_state.SCRIPTS)), encoding="utf-8")
    counter = Counter(monkeypatch, script)
    for _ in range(2):
        with pytest.raises(hook_state.Failure) as raised:
            table_now(workspace, home, seconds=seconds)
        assert raised.value.token == token and not raised.value.cached
    assert counter.calls == 2 and cache.read_bytes() == before
    counter.child = None
    assert verdict(workspace, home, "git status") is None and counter.calls == 3
    assert json.loads(cache.read_text(encoding="utf-8"))["failure"] is None


def test_g75_a_grandchild_holding_a_handle_does_not_hold_the_deadline(workspace, home, tmp_path):
    spawner = tmp_path / "spawner.py"
    spawner.write_text(SPAWNER, encoding="utf-8")
    started = time.monotonic()
    with pytest.raises(hook_state.Failure) as raised:
        hook_state.run_child(workspace, home, atc_home(home), 10.0, spawner)
    assert raised.value.token == "COMPOSE_TIMEOUT" and time.monotonic() - started < 30
    pids = json.loads((tmp_path / "pids.json").read_text(encoding="utf-8"))
    until = time.monotonic() + 5
    while any(alive(pid) for pid in pids) and time.monotonic() < until:
        time.sleep(0.1)
    assert not [pid for pid in pids if alive(pid)], "the timeout leaves the child or its grandchild running"


# Fail closed, as the harness runs it


@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_g33_a_bad_policy_fails_closed_naming_where(workspace, home, harness):
    assert install(workspace, home) == 0
    p = workspace.parent / "projects" / "p"
    sha = commit(p, {"policies/hard-deny.yaml": PROJECT_POLICY.replace("argv_prefix: [gh, secret]",
                                                                       "argv_prefix: [gh, secret]\n      bogus: 1")})
    reason = engine(workspace, home, "git status", harness) or ""
    assert "POLICY_INVALID" in reason and f"{p}@{sha}" in reason and "atc doctor" in reason
    assert reason.startswith("Refused: the PreToolUse hook cannot compose its table:")


def test_g37_workspace_and_table_together_are_a_usage_deny(workspace, home, tmp_path):
    reason = engine(workspace, home, "git status", extra=["--workspace", str(workspace), "--home", str(home),
                                                          "--atc-home", str(atc_home(home)),
                                                          "--table", str(tmp_path / "t.json")])
    assert reason is not None and "USAGE" in reason


def test_g41_the_static_table_still_decides_and_a_bad_one_denies(tmp_path):
    table = tmp_path / "t.json"
    table.write_text(json.dumps({"version": 1, "commands": [{"id": "git-reset-hard",
                                                             "argv_prefix": ["git", "reset", "--hard"]}],
                                 "filesystem": [], "worktrees": [], "write_roots": ["c:\\hami"], "protected": []}),
                     encoding="utf-8")
    assert "git-reset-hard" in engine(tmp_path, tmp_path, "git reset --hard", extra=["--table", str(table)])
    assert engine(tmp_path, tmp_path, "git status", extra=["--table", str(table)]) is None
    table.write_text("{not json", encoding="utf-8")
    reason = engine(tmp_path, tmp_path, "git status", extra=["--table", str(table)])
    assert "could not decide" in reason and "atc doctor" in reason


@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_a_helper_that_cannot_load_fails_closed(tmp_path, harness):
    scripts = Path(hook.__file__).parent
    for name in ge.ENGINE_FILES:
        (tmp_path / name).write_bytes((scripts / name).read_bytes())
    (tmp_path / "shell_words.py").write_text("raise ImportError('broken helper')\n", encoding="utf-8")
    ran = subprocess.run([sys.executable, str(tmp_path / ge.ENGINE), "--harness", harness],
                         input=json.dumps(payload("git status")), capture_output=True, text=True, encoding="utf-8",
                         timeout=60)
    reason = json.loads(ran.stdout)["hookSpecificOutput"]["permissionDecisionReason"]
    assert "could not decide" in reason and "broken helper" in reason


def test_the_engine_allows_silently_through_the_composed_table(workspace, home):
    assert install(workspace, home) == 0
    assert engine(workspace, home, "git status") is None
    assert "gh-secret" in (engine(workspace, home, "gh secret list", "codex") or "")


# atc guard: install


def test_install_writes_the_baseline_and_replaces_the_managed_entry(workspace, home):
    claude = home / ".claude" / "settings.json"
    claude.parent.mkdir()
    claude.write_text("\ufeff" + json.dumps({"model": "x", "hooks": {"PreToolUse": [
        {"matcher": "Edit|Write", "hooks": [{"type": "command", "command": "bash keep.sh"}]},
        {"matcher": "Bash", "hooks": [{"type": "command", "command": "atc hook --harness claude"}]},
    ], "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "python ctx.py"}]}]}}), encoding="utf-8")
    assert install(workspace, home) == 0
    command = ge.engine_command(workspace, "claude", home, atc_home(home))
    assert command == (f'atc hook --harness claude --workspace "{workspace.absolute().as_posix()}" '
                       f'--home "{home.as_posix()}" --atc-home "{atc_home(home).as_posix()}"')
    settings = json.loads(claude.read_text(encoding="utf-8"))
    assert settings["model"] == "x" and settings["hooks"]["UserPromptSubmit"]
    assert settings["hooks"]["PreToolUse"] == [
        {"matcher": "Edit|Write", "hooks": [{"type": "command", "command": "bash keep.sh"}]},
        {"matcher": "Bash|PowerShell|Edit|Write|NotebookEdit|Read|Grep|Glob", "hooks": [{
            "type": "command", "command": command, "timeout": 10, "onFailure": "block"}]},
    ]
    codex = json.loads((home / ".codex" / "hooks.json").read_text(encoding="utf-8"))
    assert codex["hooks"]["PreToolUse"][0]["hooks"][0]["command"] == ge.engine_command(workspace, "codex", home,
                                                                                       atc_home(home))
    assert paths(workspace, home)["baseline"].is_file()
    assert install(workspace, home) == 0
    assert json.loads(claude.read_text(encoding="utf-8")) == settings
    assert guard.main([], root=workspace.parent, home=home) == 0


def test_install_prints_the_baseline_and_the_settings_files(workspace, home, capsys):
    assert install(workspace, home, "--json") == 0
    result = json.loads(capsys.readouterr().out)
    json_fields.held("guard --install", result)
    assert result["baseline_path"] == str(paths(workspace, home)["baseline"])
    assert result["settings"] == {"claude": str(home / ".claude" / "settings.json"),
                                  "codex": str(home / ".codex" / "hooks.json")}


def test_a_host_without_codex_gets_no_codex_entry_until_it_has_codex(workspace, home, monkeypatch, capsys):
    monkeypatch.setattr(hook_report, "codex_on_path", lambda: False)
    assert install(workspace, home) == 0
    out = capsys.readouterr().out
    assert out.startswith("INSTALLED guard (baseline and 1 hook entry)\n") and "no Codex on this host" in out
    assert not (home / ".codex").exists()
    assert guard.main([], root=workspace.parent, home=home) == 0
    capsys.readouterr()
    assert guard.main(["--json"], root=workspace.parent, home=home) == 0
    assert json.loads(capsys.readouterr().out)["entries"] == {"claude": "current", "codex": "absent"}
    line = {c.name: c for c in doctor.hook_checks(workspace, home)}["pretooluse entries"]
    assert (line.status, line.detail) == ("READY", "claude entry current; no Codex on this host")
    assert guard.main(["--reset", "--yes"], root=workspace.parent, home=home) == 0
    assert uninstall(home) == 0
    assert not (home / ".codex").exists()
    assert install(workspace, home) == 0
    (home / ".codex").mkdir()
    capsys.readouterr()
    assert guard.main([], root=workspace.parent, home=home) == 1
    assert "the codex hook entry" in capsys.readouterr().err
    assert install(workspace, home) == 0
    assert (home / ".codex" / "hooks.json").is_file()


def test_a_host_without_any_entry_and_without_codex_reads_not_initialized(workspace, home, monkeypatch):
    monkeypatch.setattr(hook_report, "codex_on_path", lambda: False)
    [line] = doctor.hook_checks(workspace, home)
    assert line.status == "NOT_INITIALIZED"


@pytest.mark.parametrize("environ, folder, on_path, present", [
    ({}, False, False, False), ({}, True, False, True), ({}, False, True, True),
    ({"CODEX_HOME": "elsewhere"}, False, False, True), ({"CODEX_HOME": ""}, False, False, False)])
@pytest.mark.parametrize("harness, variable", [("claude", "CLAUDE_CONFIG_DIR"), ("codex", "CODEX_HOME")])
def test_a_harness_is_present_by_its_home_folder_its_variable_or_its_command(
        home, monkeypatch, harness, variable, environ, folder, on_path, present):
    monkeypatch.setattr(hook_report, f"{harness}_on_path", lambda: on_path)
    if folder:
        (home / f".{harness}").mkdir()
    environ = {variable: value for value in environ.values()}
    assert getattr(hook_report, f"{harness}_present")(home, environ) is present


def without(monkeypatch, *harnesses: str) -> None:
    for harness in harnesses:
        monkeypatch.setattr(hook_report, f"{harness}_on_path", lambda: False)


def test_a_host_without_claude_code_gets_nothing_of_it_until_it_has_it(workspace, home, monkeypatch, capsys):
    without(monkeypatch, "claude")
    assert install(workspace, home) == 0
    out = capsys.readouterr().out
    assert out.startswith("INSTALLED guard (baseline and 1 hook entry)\n") and SETTING not in out
    assert ("no Claude Code on this host, so nothing is written for it; after installing Claude Code, run atc guard "
            "--install again\n") in out
    assert install(workspace, home, "--json") == 0
    result = json.loads(capsys.readouterr().out)
    json_fields.held("guard --install", result)
    assert result["environment"] == {"path": None, "added": {}}
    assert result["settings"] == {"codex": str(home / ".codex" / "hooks.json")}
    assert guard.main([], root=workspace.parent, home=home) == 0
    assert SETTING not in capsys.readouterr().out
    assert guard.main(["--json"], root=workspace.parent, home=home) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["entries"] == {"claude": "absent", "codex": "current"} and result["working_directory"] is None
    lines = {c.name: c for c in doctor.hook_checks(workspace, home)}
    assert (lines["pretooluse entries"].status, lines["pretooluse entries"].detail) == (
        "READY", "codex entry current; no Claude Code on this host")
    assert "pretooluse working directory" not in lines
    assert uninstall(home) == 0
    assert not (home / ".claude").exists()
    assert install(workspace, home) == 0
    (home / ".claude").mkdir()
    capsys.readouterr()
    assert guard.main([], root=workspace.parent, home=home) == 1
    assert "STOP ENTRY_MISSING: the claude hook entry" in capsys.readouterr().err
    assert install(workspace, home) == 0
    assert claude_env(home) == {SETTING: "1"}


def test_a_host_with_neither_gets_the_baseline_and_a_warning(workspace, home, monkeypatch, capsys):
    without(monkeypatch, "claude", "codex")
    assert [c.status for c in doctor.hook_checks(workspace, home)] == ["NOT_INITIALIZED"]
    assert guard.main([], root=workspace.parent, home=home) == 1
    assert "STOP BASELINE_MISSING" in capsys.readouterr().err
    assert install(workspace, home) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "INSTALLED guard (baseline and 0 hook entries)"
    assert [line.split(",")[0] for line in lines[1:3]] == ["  no Claude Code on this host", "  no Codex on this host"]
    assert paths(workspace, home)["baseline"].is_file()
    assert install(workspace, home, "--json") == 0
    result = json.loads(capsys.readouterr().out)
    json_fields.held("guard --install", result)
    assert (result["settings"], result["moved_hooks"]) == ({}, None)
    warning = ("no Claude Code and no Codex on this host, so no session is checked; after installing one, run atc guard "
               "--install")
    assert guard.main([], root=workspace.parent, home=home) == 0
    assert capsys.readouterr().out == f"CURRENT guard\n  WARN {warning}\n"
    line = {c.name: c for c in doctor.hook_checks(workspace, home)}["pretooluse entries"]
    assert (line.status, line.detail) == ("WARN", warning)
    assert uninstall(home, "--json") == 0
    result = json.loads(capsys.readouterr().out)
    assert (result["settings"], result["moved_hooks"]) == ({}, None)
    assert not (home / ".claude").exists() and not (home / ".codex").exists()


# the entry's place


def entry(command: str, *more: str) -> dict:
    return {"matcher": "Bash", "hooks": [{"type": "command", "command": name} for name in (command, *more)]}


OLD = "atc hook --harness codex"
NEW = ge.hook_group("codex", "atc hook --harness codex --workspace w")


@pytest.mark.parametrize("before, after, moved", [
    ([], [NEW], 0),
    ([entry("a"), entry("b")], [entry("a"), entry("b"), NEW], 0),
    ([entry("a"), NEW, entry("b")], [entry("a"), NEW, entry("b")], 0),
    ([entry("a"), entry(OLD), entry("b")], [entry("a"), NEW, entry("b")], 0),
    ([entry("a"), entry(OLD), entry("b"), NEW, entry("c"), entry("c")],
     [entry("a"), NEW, entry("b"), entry("c"), entry("c")], 2),
    ([entry(OLD, "a", "b"), entry("c")], [entry("a", "b"), entry("c"), NEW], 2),
    ([entry("a", OLD), entry("c")], [entry("a"), entry("c"), NEW], 0),
], ids=["no file entry", "none of atc", "current", "outdated", "two", "before the user's", "behind the user's"])
def test_install_keeps_the_entrys_place(tmp_path, before, after, moved):
    path = tmp_path / "hooks.json"
    path.write_text(json.dumps({"hooks": {"PreToolUse": before}}), encoding="utf-8")
    was = ge._settings(path)
    ge.install_hook(path, NEW)
    assert ge._settings(path)["hooks"]["PreToolUse"] == after
    assert ge.moved_hooks(was, ge._settings(path)) == moved
    written = path.read_bytes()
    ge.install_hook(path, NEW)
    assert path.read_bytes() == written


@pytest.mark.parametrize("own, count", [("before", 0), ("behind", 1)])
def test_guard_says_when_the_users_codex_hooks_changed_place(workspace, home, capsys, own, count):
    codex = files_of(home)["codex"]
    said = (f"  WARN 1 of your own hooks in {codex} changed place, and Codex keeps trust by place: open codex, run "
            "/hooks and trust them again")

    def arrange(*entries: dict) -> None:
        codex.write_text(json.dumps({"hooks": {"PreToolUse": list(entries)}}), encoding="utf-8")
        capsys.readouterr()

    assert install(workspace, home) == 0
    [managed] = json.loads(codex.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
    mine = entry("mine")
    for args in ([], ["--json"]):
        arrange(*((mine, managed) if own == "before" else (managed, mine)))
        assert uninstall(home, *args) == 0
        out = capsys.readouterr().out
        assert json.loads(out)["moved_hooks"] == count if args else (said in out.splitlines()) is bool(count)
        arrange(*((managed, mine, managed) if own == "before" else (managed, managed, mine)))
        assert install(workspace, home, *args) == 0
        out = capsys.readouterr().out
        # the second entry of atc goes, so only a hook behind it moves
        assert json.loads(out)["moved_hooks"] == count if args else (said in out.splitlines()) is bool(count)


SETTING = "CLAUDE_BASH_MAINTAIN_PROJECT_WORKING_DIR"


def claude_env(home: Path) -> dict | None:
    return json.loads((home / ".claude" / "settings.json").read_text(encoding="utf-8")).get("env")


def test_install_adds_the_working_directory_setting_once(workspace, home, capsys):
    claude = home / ".claude" / "settings.json"
    claude.parent.mkdir()
    claude.write_text(json.dumps({"env": {"OTHER": "x"}}), encoding="utf-8")
    assert install(workspace, home) == 0
    assert claude_env(home) == {"OTHER": "x", SETTING: "1"}
    assert f"  env {SETTING}=1 {claude}\n" in capsys.readouterr().out
    assert "env" not in json.loads((home / ".codex" / "hooks.json").read_text(encoding="utf-8"))
    before = claude.read_bytes()
    assert install(workspace, home, "--json") == 0
    assert json.loads(capsys.readouterr().out)["environment"] == {"path": str(claude), "added": {}}
    assert claude.read_bytes() == before


def test_install_keeps_a_setting_the_file_already_has(workspace, home, capsys):
    claude = home / ".claude" / "settings.json"
    claude.parent.mkdir()
    claude.write_text(json.dumps({"env": {SETTING: "0"}}), encoding="utf-8")
    assert install(workspace, home) == 0
    assert claude_env(home) == {SETTING: "0"} and "  env " not in capsys.readouterr().out


def test_an_env_that_is_no_object_is_not_overwritten(workspace, home, capsys):
    claude = home / ".claude" / "settings.json"
    claude.parent.mkdir()
    claude.write_text('{"env": []}', encoding="utf-8")
    assert install(workspace, home) == 3
    assert "env is not a JSON object" in capsys.readouterr().err
    assert claude.read_text(encoding="utf-8") == '{"env": []}'


@pytest.mark.parametrize("value, state", [("1", "reset"), (" On ", "reset"), (1, "reset"), ("0", "carried"), (None, "unset")])
def test_guard_and_doctor_report_the_working_directory_setting(workspace, home, capsys, value, state):
    assert install(workspace, home) == 0
    claude = home / ".claude" / "settings.json"
    settings = json.loads(claude.read_text(encoding="utf-8"))
    settings["env"] = {} if value is None else {SETTING: value}
    claude.write_text(json.dumps(settings), encoding="utf-8")
    capsys.readouterr()
    assert guard.main([], root=workspace.parent, home=home) == 0
    assert ("WARN a cd in a main session stays for its later calls" in capsys.readouterr().out) is (state == "unset")
    assert guard.main(["--json"], root=workspace.parent, home=home) == 0
    assert json.loads(capsys.readouterr().out)["working_directory"] == state
    lines = {c.name: c for c in doctor.hook_checks(workspace, home)}
    assert "pretooluse retained" not in lines and ("pretooluse working directory" in lines) is (state == "unset")
    if state == "unset":
        line = lines["pretooluse working directory"]
        assert line.status == "WARN" and "atc guard --install" in line.detail and SETTING in line.detail


def uninstall(home: Path, *args: str) -> int:
    return guard.main(["--uninstall", *args], root=home / "no workspace", home=home)


def files_of(home: Path) -> dict[str, Path]:
    return {"claude": home / ".claude" / "settings.json", "codex": home / ".codex" / "hooks.json"}


def test_uninstall_removes_both_entries_and_names_what_stays(workspace, home, capsys):
    assert install(workspace, home) == 0
    settings, baseline = files_of(home), paths(workspace, home)["baseline"]
    capsys.readouterr()
    assert uninstall(home) == 0
    assert capsys.readouterr().out.splitlines() == [
        "UNINSTALLED guard (2 hook entries removed)", f"  claude {settings['claude']}", f"  codex {settings['codex']}",
        f"  kept the baseline under {baseline.parent}", f"  kept {SETTING} in {settings['claude']}"]
    assert json.loads(settings["claude"].read_text(encoding="utf-8")) == {"env": {SETTING: "1"}}
    assert json.loads(settings["codex"].read_text(encoding="utf-8")) == {} and baseline.is_file()
    before = {name: (path.read_bytes(), path.stat().st_mtime_ns) for name, path in settings.items()}
    assert uninstall(home, "--json") == 0
    result = json.loads(capsys.readouterr().out)
    json_fields.held("guard --uninstall", result)
    assert (result["verdict"], result["settings"], len(result["keeps"])) == ("UNINSTALLED", {}, 2)
    assert {name: (path.read_bytes(), path.stat().st_mtime_ns) for name, path in settings.items()} == before


def test_uninstall_where_nothing_was_installed_creates_nothing(home, capsys):
    assert uninstall(home) == 0
    assert capsys.readouterr().out == "UNINSTALLED guard (0 hook entries removed)\n" and list(home.iterdir()) == []


def test_uninstall_keeps_the_users_hooks_and_the_other_file(workspace, home, capsys):
    own = {"type": "command", "command": "bash keep.sh"}
    managed = {"type": "command", "command": "atc hook --harness claude"}
    claude, codex = files_of(home).values()
    claude.parent.mkdir()
    claude.write_text(json.dumps({"hooks": {"PreToolUse": [
        {"matcher": "Bash", "hooks": [managed, own]}, {"matcher": "Edit", "hooks": [managed]},
        {"matcher": "Read", "hooks": [own]}], "Stop": [{"hooks": [own]}]}, "model": "x"}), encoding="utf-8")
    assert uninstall(home) == 0
    assert "(1 hook entries removed)" in capsys.readouterr().out
    after = json.loads(claude.read_text(encoding="utf-8"))
    assert list(after) == ["hooks", "model"] and after["hooks"] == {"PreToolUse": [
        {"matcher": "Bash", "hooks": [own]}, {"matcher": "Read", "hooks": [own]}], "Stop": [{"hooks": [own]}]}
    assert not codex.parent.exists()


@pytest.mark.parametrize("text", ["{no json", "[]", '{"hooks": []}', '{"hooks": {"PreToolUse": {}}}',
                                  '{"hooks": {"PreToolUse": ["x"]}}', '{"hooks": {"PreToolUse": [{"hooks": {}}]}}',
                                  '{"hooks": {"PreToolUse": []}, "a": "\\xff"}'],
                         ids=["not JSON", "a list", "hooks", "PreToolUse", "entry", "entry hooks", "not UTF-8"])
@pytest.mark.parametrize("broken", ["claude", "codex"])
def test_uninstall_changes_neither_file_when_one_cannot_be_read(workspace, home, capsys, broken, text):
    assert install(workspace, home) == 0
    settings = files_of(home)
    settings[broken].write_bytes(text.encode("latin-1").replace(b"\\xff", b"\xff"))
    before = {name: path.read_bytes() for name, path in settings.items()}
    capsys.readouterr()
    assert uninstall(home) == 1
    line, hint = capsys.readouterr().err.splitlines()
    assert line.startswith(f"STOP SETTINGS_INVALID: {settings[broken]}: ") and line.count(str(settings[broken])) == 1
    assert hint == "hint: fix the file's JSON, then run atc guard --uninstall again"
    assert {name: path.read_bytes() for name, path in settings.items()} == before


def test_uninstall_refuses_an_env_that_is_no_object(home, capsys):
    claude = files_of(home)["claude"]
    claude.parent.mkdir()
    claude.write_text('{"env": 3}', encoding="utf-8")
    assert uninstall(home) == 1
    assert capsys.readouterr().err.startswith(f"STOP SETTINGS_INVALID: {claude}: ")
    assert claude.read_text(encoding="utf-8") == '{"env": 3}'


@pytest.mark.parametrize("locked", ["claude", "codex"])
def test_uninstall_says_which_file_it_wrote_before_one_it_could_not(workspace, home, capsys, monkeypatch, locked):
    assert install(workspace, home) == 0
    settings, write = files_of(home), ge.write_settings

    def failing(path, doc):
        if path == settings[locked]:
            raise PermissionError("locked")
        write(path, doc)
    monkeypatch.setattr(ge, "write_settings", failing)
    capsys.readouterr()
    assert uninstall(home) == (2 if locked == "claude" else 3)
    line, hint = capsys.readouterr().err.splitlines()
    detail = f"{settings[locked]}: locked"
    assert line == (f"ERROR WRITE_FAILED {detail}" if locked == "claude"
                    else f"STOP WRITE_FAILED: {detail}; changed: {settings['claude']}")
    assert hint == "hint: make the path the line names writable, then run it again"


def test_install_keeps_the_order_of_the_users_file(workspace, home):
    claude = files_of(home)["claude"]
    claude.parent.mkdir()
    claude.write_text('{"hooks": {"PreToolUse": [], "Stop": []}, "model": "x"}', encoding="utf-8")
    assert install(workspace, home) == 0 and install(workspace, home) == 0
    after = json.loads(claude.read_text(encoding="utf-8"))
    assert list(after) == ["hooks", "model", "env"] and list(after["hooks"]) == ["PreToolUse", "Stop"]


def test_g42_install_composes_before_writing(workspace, home):
    commit(workspace.parent / "projects" / "p", {"policies/hard-deny.yaml": "version: [\n"})
    assert install(workspace, home) == 1
    assert not (home / ".claude" / "settings.json").exists() and not paths(workspace, home)["baseline"].exists()


@pytest.mark.parametrize("broken", ["claude", "codex"])
def test_a_settings_file_install_cannot_write_exits_3_after_the_baseline(workspace, home, capsys, broken):
    settings = {"claude": home / ".claude" / "settings.json", "codex": home / ".codex" / "hooks.json"}
    settings[broken].parent.mkdir()
    settings[broken].write_text("{no json", encoding="utf-8")
    assert install(workspace, home, "--json") == 3
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    changed = "baseline" if broken == "claude" else "baseline, claude"
    assert (result["verdict"], result["refusal"]["reason"]) == ("PARTIAL", "INSTALL_FAILED")
    assert result["refusal"]["detail"].endswith(f"; changed: {changed}")
    assert captured.err.startswith("STOP INSTALL_FAILED: ")
    assert paths(workspace, home)["baseline"].is_file() and settings["claude"].exists()
    assert settings[broken].read_text(encoding="utf-8") == "{no json"


@pytest.mark.parametrize("failing, code", [("write_json", 2), ("remove", 3)])
def test_a_state_file_install_cannot_write_is_a_refusal(workspace, home, capsys, monkeypatch, failing, code):
    def locked(*args, **kwargs):
        raise PermissionError("locked")
    monkeypatch.setattr(guard.hook_state, failing, locked)
    assert install(workspace, home) == code
    err = capsys.readouterr().err
    assert err.startswith("STOP INSTALL_FAILED: locked; changed: baseline\n" if code == 3
                          else "ERROR INSTALL_FAILED locked\n")


def _no_writes(workspace, home):
    return snapshot(paths(workspace, home)["dir"]), [(home / f).exists() for f in (".claude/settings.json",
                                                                                     ".codex/hooks.json")]


@pytest.mark.parametrize("damage", ["replace", "alternates", "diverged"])
def test_g46_g47_g48_g80_install_and_reset_refuse_a_doubtful_main(workspace, home, tmp_path, damage, capsys):
    assert install(workspace, home) == 0
    p = workspace.parent / "projects" / "p"
    if damage == "replace":
        blob = git(p, "rev-parse", "main:policies/hard-deny.yaml")
        other = commit(p, {"y": "1"}, "y")
        git(p, "reset", "-q", "--hard", "HEAD~1")
        git(p, "replace", blob, git(p, "rev-parse", f"{other}:y"))
        token = "REPLACE_REFS_PRESENT"
    elif damage == "alternates":
        (p / ".git" / "objects" / "info").mkdir(parents=True, exist_ok=True)
        (p / ".git" / "objects" / "info" / "alternates").write_text(str(tmp_path / "objects") + "\n", encoding="utf-8")
        token = "ALTERNATES_PRESENT"
    else:
        side = commit(p, {"z": "1"}, "side")
        git(p, "update-ref", "refs/remotes/origin/main", side)
        git(p, "reset", "-q", "--hard", "HEAD~1")
        commit(p, {"w": "1"}, "rewritten")
        token = "MAIN_DIVERGED_FROM_ORIGIN"
    before = _no_writes(workspace, home)
    capsys.readouterr()
    assert install(workspace, home) == 1
    assert token in capsys.readouterr().err
    assert guard.main(["--reset", "--yes"], root=workspace.parent, home=home) == 1
    assert token in capsys.readouterr().err
    assert _no_writes(workspace, home) == before


def put_behind(repo: Path) -> None:
    git(repo, "update-ref", "refs/remotes/origin/main", commit(repo, {"z": "1"}, "newer"))
    git(repo, "reset", "-q", "--hard", "HEAD~1")


def test_install_and_reset_name_a_main_that_is_only_behind(workspace, home, capsys):
    assert install(workspace, home) == 0
    p = workspace.parent / "projects" / "p"
    put_behind(p)
    before = _no_writes(workspace, home)
    capsys.readouterr()
    for argv in (["--install"], ["--reset", "--yes"]):
        assert guard.main(argv, root=workspace.parent, home=home) == 1
        err = capsys.readouterr().err
        assert err.startswith("STOP MAIN_BEHIND_ORIGIN: ") and "1 commits behind origin/main" in err
        assert f'hint: git -C "{p}" merge --ff-only origin/main, then run atc guard {argv[0]} again' in err
    assert _no_writes(workspace, home) == before
    git(p, "merge", "-q", "--ff-only", "origin/main")
    assert install(workspace, home) == 0


def test_install_and_reset_refuse_when_git_cannot_compare_main_with_origin(workspace, home, tmp_path, capsys):
    """origin/main names a commit whose parent is missing, as after an interrupted fetch: it resolves, and
    `git rev-list` on it fails."""
    assert install(workspace, home) == 0
    p = workspace.parent / "projects" / "p"
    body = tmp_path / "commit"
    who = "t <t@example.invalid> 1700000000 +0000"
    body.write_text(f"tree {git(p, 'rev-parse', 'main^{tree}')}\nparent {'1' * 40}\nauthor {who}\ncommitter {who}\n\nx\n",
                    encoding="utf-8", newline="\n")
    broken = git(p, "hash-object", "-t", "commit", "-w", str(body))
    (p / ".git" / "refs" / "remotes" / "origin").mkdir(parents=True, exist_ok=True)
    (p / ".git" / "refs" / "remotes" / "origin" / "main").write_text(broken + "\n", encoding="utf-8", newline="\n")
    before = _no_writes(workspace, home)
    capsys.readouterr()
    for argv in (["--install"], ["--reset", "--yes"]):
        assert guard.main(argv, root=workspace.parent, home=home) == 2
        line, *_, hint = capsys.readouterr().err.splitlines()
        assert line.startswith("ERROR GIT_FAILED ") and str(p) in line and "rev-list" in line
        assert hint == "hint: fix what Git's message names, then run it again"
    assert _no_writes(workspace, home) == before


def test_a_behind_main_beside_another_refusal_keeps_both_steps(workspace, home, capsys):
    p = workspace.parent / "projects" / "p"
    put_behind(p)
    git(p, "replace", git(p, "rev-parse", "main:policies/hard-deny.yaml"), git(p, "rev-parse", "origin/main:z"))
    assert install(workspace, home) == 1
    err = capsys.readouterr().err
    assert "refs/replace/*" in err and "merge --ff-only origin/main; fix the others, then run" in err


SETTINGS = {"claude": ("CLAUDE_CONFIG_DIR", ".claude", "settings.json"), "codex": ("CODEX_HOME", ".codex", "hooks.json")}


def short_form(path: Path) -> str:
    """The Windows 8.3 form of ``path``, or the path itself where there is none."""
    if os.name != "nt":
        return str(path)
    import ctypes
    buffer = ctypes.create_unicode_buffer(1024)
    size = ctypes.windll.kernel32.GetShortPathNameW(str(path), buffer, len(buffer))
    return buffer.value if size else str(path)


def edit_verdict(workspace: Path, home: Path, path: str, harness: str) -> str | None:
    return hook.decide({"tool_name": "Edit", "tool_input": {"file_path": path}, "cwd": CWD},
                       table_now(workspace, home), harness)


@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_the_hook_goes_where_the_agent_reads_its_settings(workspace, home, tmp_path, monkeypatch, capsys, harness):
    variable, folder, name = SETTINGS[harness]
    moved = tmp_path / "a moved settings folder" / name
    monkeypatch.setenv(variable, str(moved.parent))
    assert install(workspace, home) == 0
    assert f"  {harness} {moved}" in capsys.readouterr().out.splitlines()
    assert moved.is_file() and not (home / folder / name).exists()
    assert guard.main([], root=workspace.parent, home=home) == 0
    capsys.readouterr()
    assert guard.main(["--json"], root=workspace.parent, home=home) == 0
    result = json.loads(capsys.readouterr().out)
    json_fields.held("guard", result)
    assert result["settings"][harness] == str(moved)
    monkeypatch.setenv(variable, "")
    missing = f"the {harness} hook entry in {home / folder / name} is missing"
    for argv in ([], ["--reset", "--yes"]):
        assert guard.main(argv, root=workspace.parent, home=home) == 1
        err = capsys.readouterr().err
        assert "STOP ENTRY_MISSING" in err and missing in err
    line = {c.name: c for c in doctor.hook_checks(workspace, home)}["pretooluse entries"]
    assert line.status == "ERROR" and f"ENTRY_MISSING: the {harness} entry in {home / folder / name} is missing" in line.detail


def test_a_settings_folder_is_expanded_and_absolute(home, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    found = guard.settings_files(home, {"CLAUDE_CONFIG_DIR": "~/mine", "CODEX_HOME": "relative"})
    assert found == {"claude": home / "mine" / "settings.json", "codex": tmp_path / "relative" / "hooks.json"}


@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_a_moved_settings_file_is_write_protected_by_install_and_by_reset(workspace, home, monkeypatch, harness):
    variable, _, name = SETTINGS[harness]
    moved = home / ".atc" / "a moved settings folder" / name  # below a write root of the map
    monkeypatch.setenv(variable, str(moved.parent))
    assert install(workspace, home) == 0
    for _ in ("install", "reset"):
        for form in (str(moved), str(moved).swapcase() if os.name == "nt" else str(moved), short_form(moved)):
            assert "its harness entries" in (edit_verdict(workspace, home, form, harness) or ""), form
        assert edit_verdict(workspace, home, str(moved.parent / "other.json"), harness) is None
        assert guard.main(["--reset", "--yes"], root=workspace.parent, home=home) == 0
    protected = hook_state.read_baseline(paths(workspace, home)["baseline"])["table"]["protected"]
    assert protected.count(norm(moved)) == 1


# atc guard: reset


def drop_gh_secret(workspace):
    return commit(workspace.parent / "projects" / "p", {"policies/hard-deny.yaml": PROJECT_POLICY.replace(
        "    - id: gh-secret\n      argv_prefix: [gh, secret]\n", "")}, "drop gh-secret\n\nloosen")


def test_g49_g51_reset_lists_what_it_drops_and_writes_fresh(workspace, home, capsys, tmp_path):
    p = workspace.parent / "projects" / "p"
    git(p, "update-ref", "refs/remotes/origin/main", "main")
    assert install(workspace, home) == 0
    table_now(workspace, home)
    sha = drop_gh_secret(workspace)
    workspace.write_text(workspace.read_text(encoding="utf-8").replace("  - ~/.atc\n", ""), encoding="utf-8")
    capsys.readouterr()
    assert guard.main(["--reset"], root=workspace.parent, home=home, answer=lambda _: "y") == 0
    out = capsys.readouterr().out
    assert "drop rule gh-secret" in out and f"drop write root {hook.g.on_disk(norm(home / '.atc'))}" in out
    assert f"{p}@{sha}" in out and "1 commits ahead of origin/main" in out and "drop gh-secret" in out
    baseline = hook_state.read_baseline(paths(workspace, home)["baseline"])
    fresh = guard.compose(workspace, home, atc_home(home))["table"]
    assert baseline["table"] == guard.with_settings(fresh, workspace, home)
    assert baseline["written_by"] == "reset"
    assert not paths(workspace, home)["cache"].exists()
    assert verdict(workspace, home, "gh secret list") is None


def test_g50_reset_writes_only_on_yes(workspace, home, capsys):
    assert install(workspace, home) == 0
    drop_gh_secret(workspace)
    before = paths(workspace, home)["baseline"].read_bytes()
    assert guard.main(["--reset"], root=workspace.parent, home=home, answer=lambda _: "n") == 1
    assert "STOP DECLINED" in capsys.readouterr().err
    assert guard.main(["--reset", "--json"], root=workspace.parent, home=home) == 1
    planned = json.loads(capsys.readouterr().out)
    assert (planned["verdict"], planned["hint"]) == ("STOP", "pass --yes to write it")
    assert (planned["refusal"]["reason"], planned["refusal"]["hint"]) == ("DECLINED", planned["hint"])
    assert any("gh-secret" in rule for rule in planned["drops_rules"])
    json_fields.held("guard --reset", planned)
    assert paths(workspace, home)["baseline"].read_bytes() == before
    assert guard.main(["--reset", "--json", "--yes"], root=workspace.parent, home=home) == 0
    json_fields.held("guard --reset", json.loads(capsys.readouterr().out))
    assert paths(workspace, home)["baseline"].read_bytes() != before


def test_g45_g77_reset_needs_current_entries_with_this_home(workspace, home, capsys, tmp_path):
    assert install(workspace, home) == 0
    before = paths(workspace, home)["baseline"].read_bytes()
    codex = home / ".codex" / "hooks.json"
    ge.install_hook(codex, ge.hook_group("codex", ge.engine_command(workspace, "codex", home, tmp_path / "other")))
    assert guard.main(["--reset", "--yes"], root=workspace.parent, home=home) == 1
    assert "ENTRY_OUTDATED" in capsys.readouterr().err
    assert guard.main([], root=workspace.parent, home=home) == 1
    ge.install_hook(codex, ge.hook_group("codex", "atc hook --harness codex"))
    assert guard.report(workspace, home, atc_home(home))["entries"]["codex"] == "outdated"
    assert paths(workspace, home)["baseline"].read_bytes() == before


def test_g44_an_entry_without_the_homes_is_outdated(workspace, home, capsys):
    assert install(workspace, home) == 0
    ge.install_hook(home / ".claude" / "settings.json",
                    ge.hook_group("claude", f'atc hook --harness claude --workspace "{workspace.as_posix()}"'))
    assert guard.main([], root=workspace.parent, home=home) == 1
    assert "STOP ENTRY_OUTDATED" in capsys.readouterr().err


def test_g78_without_a_baseline_reset_compares_with_the_cache(workspace, home, capsys):
    assert install(workspace, home) == 0
    table_now(workspace, home)
    drop_gh_secret(workspace)
    paths(workspace, home)["baseline"].unlink()
    capsys.readouterr()
    assert guard.main(["--reset"], root=workspace.parent, home=home, answer=lambda _: "n") == 1
    out = capsys.readouterr().out
    assert "no baseline: compared with the cache" in out and "drop rule gh-secret" in out


# atc guard and atc doctor: the report


def test_g52_check_and_doctor_write_nothing(workspace, home):
    assert install(workspace, home) == 0
    drop_gh_secret(workspace)
    before = snapshot(paths(workspace, home)["dir"])
    guard.main([], root=workspace.parent, home=home)
    doctor.hook_checks(workspace, home)
    assert snapshot(paths(workspace, home)["dir"]) == before


def test_g53_retained_rules_are_a_warning(workspace, home, capsys):
    assert install(workspace, home) == 0
    drop_gh_secret(workspace)
    capsys.readouterr()
    assert guard.main([], root=workspace.parent, home=home) == 0
    out = capsys.readouterr().out
    assert out.startswith("CURRENT guard") and "WARN 1 rules that the policies no longer have still deny (" in out


def test_a_retained_rule_and_a_waiting_write_root_have_a_line_each():
    lines = hook_report.warnings({"retained": {"rules": ["a", "b"], "write_roots": ["c:\\x"]}})
    assert lines == [
        "2 rules that the policies no longer have still deny (a, b); to drop them, the Owner runs: atc guard --reset",
        "write roots not in effect: c:\\x; to put them in effect, the Owner runs: atc guard --reset"]
    assert hook_report.warnings({"retained": {"rules": [], "write_roots": []}}) == []


def test_an_agent_can_save_a_report_on_a_map_init_wrote_and_doctor_warns_on_one_that_leaves_it_out(
        workspace, home, monkeypatch):
    monkeypatch.setenv("TEMP", str(home.parent / "temp"))
    report = atc_home(home) / "reports" / "DEMO-0001-abc-review.md"
    text = workspace.read_text(encoding="utf-8")
    block = text[text.index("agent_write_roots:"):text.index("projects:")]
    for roots, allowed in ((bootstrap.WRITE_ROOTS, True), ("", False)):
        workspace.write_text(text.replace(block, roots), encoding="utf-8")
        paths(workspace, home)["baseline"].unlink(missing_ok=True)
        assert install(workspace, home) == 0
        assert (edit_verdict(workspace, home, str(report), "claude") is None) is allowed
        line = {c.name: c for c in doctor.hook_checks(workspace, home)}["pretooluse write roots"]
        assert line.status == ("READY" if allowed else "WARN") and str(report.parent) in line.detail


def test_g79_doctor_reports_the_baseline(workspace, home):
    assert [c.status for c in doctor.hook_checks(workspace, home)] == ["NOT_INITIALIZED"]
    assert install(workspace, home) == 0
    lines = {c.name: c for c in doctor.hook_checks(workspace, home)}
    assert lines["pretooluse baseline"].status == "READY" and "written by install" in lines["pretooluse baseline"].detail
    assert lines["pretooluse entries"].status == "READY" and lines["pretooluse table"].status == "READY"
    baseline = paths(workspace, home)["baseline"]
    baseline.write_text("{not json", encoding="utf-8")
    line = {c.name: c for c in doctor.hook_checks(workspace, home)}["pretooluse baseline"]
    assert line.status == "ERROR" and line.detail.startswith("BASELINE_INVALID")
    baseline.unlink()
    line = {c.name: c for c in doctor.hook_checks(workspace, home)}["pretooluse baseline"]
    assert line.status == "ERROR" and line.detail.startswith("BASELINE_MISSING")


def test_guard_reports_a_table_that_does_not_compose(workspace, home, capsys):
    assert install(workspace, home) == 0
    commit(workspace.parent / "projects" / "p", {"policies/hard-deny.yaml": "version: [\n"})
    capsys.readouterr()
    assert guard.main(["--json"], root=workspace.parent, home=home) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["refusal"]["reason"] == result["table"]["reason"] == "POLICY_INVALID"
    line = {c.name: c for c in doctor.hook_checks(workspace, home)}["pretooluse table"]
    assert line.status == "ERROR" and line.detail.startswith("POLICY_INVALID")


@pytest.mark.parametrize("old, new, cause", [
    ("workspace_root: ", "workspace_root: relative/", "workspace_root must be an absolute path"),
    ("  - ~/.atc\n", "  - 3\n", "agent_write_roots holds a non-string"),
    ("  - ~/.atc\n", "  - ' '\n", "agent_write_roots holds a non-string or empty entry"),
    ("version: 1\n", "version: &v 1\n", "anchor"),
], ids=["root", "write root", "empty write root", "an anchor"])
@pytest.mark.parametrize("action", [[], ["--install"]], ids=["check", "install"])
def test_a_map_the_table_cannot_take_is_map_invalid(workspace, home, capsys, action, old, new, cause):
    if not action:
        assert install(workspace, home) == 0
    text = workspace.read_text(encoding="utf-8")
    assert old in text
    workspace.write_text(text.replace(old, new, 1), encoding="utf-8")
    capsys.readouterr()
    assert guard.main(action, root=workspace.parent, home=home) == 2
    err = capsys.readouterr().err
    assert err.startswith("ERROR MAP_INVALID ") and cause in err.splitlines()[0]
    assert paths(workspace, home)["baseline"].exists() is (not action)


def test_a_map_the_hook_cannot_read_is_map_invalid(workspace, home):
    workspace.unlink()
    failure = hook_report.compose(workspace, home, atc_home(home))["failure"]
    assert failure["token"] == "MAP_INVALID" and f"{workspace} cannot be read" in failure["detail"]


def test_guard_refuses_a_missing_workspace_and_a_bare_yes(tmp_path, home, capsys):
    assert guard.main([], root=tmp_path, home=home) == 2
    assert capsys.readouterr().err.startswith("ERROR MAP_INVALID ")
    with pytest.raises(SystemExit) as stopped:
        guard.main(["--yes"], root=tmp_path, home=home)
    assert stopped.value.code == 2 and "error: --yes goes with --reset" in capsys.readouterr().err


def test_g55_sync_check_only_reports_the_hook(workspace, home, capsys, monkeypatch):
    import validate_workspace as validator
    monkeypatch.setattr(ge, "default_home", lambda: home)
    validator.FAILURES.clear()
    validator.report_hook(workspace)
    assert "pretooluse hook ENTRY_MISSING" in capsys.readouterr().out
    assert install(workspace, home) == 0
    commit(workspace.parent / "projects" / "p", {"policies/hard-deny.yaml": "version: [\n"})
    capsys.readouterr()
    validator.report_hook(workspace)
    assert "pretooluse hook POLICY_INVALID" in capsys.readouterr().out and not validator.FAILURES


def test_install_replaces_the_entry_of_an_engine_named_by_path(tmp_path):
    """An entry that runs the engine of a release copy by path is managed; install keeps one managed entry."""
    settings = tmp_path / "settings.json"
    old = {"type": "command", "command": 'python "C:/x/.atc/releases/v0.6.0/adapters/python/scripts/pretooluse_hook.py"'
                                        " --harness claude"}
    mine = {"type": "command", "command": "my-own-hook"}
    settings.write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [old, mine]}]}}),
                        encoding="utf-8")
    ge.install_hook(settings, ge.hook_group("claude", "atc hook --harness claude"))
    ge.install_hook(settings, ge.hook_group("claude", "atc hook --harness claude"))
    entries = json.loads(settings.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
    commands = [hook["command"] for entry in entries for hook in entry["hooks"]]
    assert sorted(commands) == ["atc hook --harness claude", "my-own-hook"]
    assert all(ge._managed({"command": c}) for c in ("atc hook --harness codex", '"C:/bin/atc.exe" hook', "atc.exe hook"))
    assert not any(ge._managed({"command": c}) for c in ("my-own-hook", "hatc hook", "atc hooks", "atc doctor"))


@pytest.mark.parametrize("harness, option", [("claude", "--live-claude-hooks"), ("codex", "--live-codex-hooks")])
def test_a_live_check_compares_the_installed_entry(workspace, home, monkeypatch, capsys, harness, option):
    monkeypatch.setattr(ge, "default_home", lambda: home)
    settings = home / "settings.json"
    command = ge.engine_command(workspace, harness, home, atc_home(home))
    argv = ["--workspace", str(workspace), "--check", option, str(settings)]
    ge.install_hook(settings, ge.hook_group(harness, command))
    assert ge.main(argv) == 0
    ge.install_hook(settings, ge.hook_group(harness, command + " --payload x"))
    capsys.readouterr()
    assert ge.main(argv) == 1
    assert f"DRIFT {option[2:]} ({settings})" in capsys.readouterr().out


@pytest.mark.parametrize("args, message", [
    (["--install-hooks"], "unrecognized arguments: --install-hooks"),
    (["--workspace", "w.yaml", "--live-claude-hooks", "t.json"], "require --check"),
    (["--workspace", "w.yaml", "--check", "--hook-out", "d"], "--hook-out writes; --check compares"),
    (["--policies", "p"], "unrecognized arguments: --policies"),
    (["--hook-out", "d"], "require --workspace"),
    ([], "give --hook-out DIR"),
])
def test_usage_errors(args, message, capsys):
    with pytest.raises(SystemExit) as raised:
        ge.main(args)
    assert raised.value.code == 2 and message in capsys.readouterr().err


# The state token: a project policy's `${state}/` glob resolves to that project's state root in the map


STATE_POLICY = PROJECT_POLICY.replace('''    - glob: "~/.ssh/**"
''', '''    - glob: "~/.ssh/**"
    - glob: "${state}/demo/**"
      reason: Owner-only records.
    - glob: "${state}/imports/**"
      modes: [edit, write]
''')


def test_a_state_glob_resolves_to_the_projects_state_root(workspace, home):
    commit(workspace.parent / "projects" / "p", {"policies/hard-deny.yaml": STATE_POLICY})
    table = compose(workspace, home)
    root = norm(workspace.parent / "state" / "p-data").replace("\\", "/")
    rules = {r["glob"]: r for r in table["filesystem"] if r["source"] == "projects.p"}
    demo, imports = rules[root + "/demo/**"], rules[root + "/imports/**"]
    assert (demo["modes"], demo["scope"]) == (["read", "edit", "write"], None)
    assert (imports["modes"], imports["scope"]) == (["edit", "write"], None)
    read = {"tool_name": "Read", "tool_input": {"file_path": str(workspace.parent / "state/p-data/demo/a.json")},
            "cwd": CWD}
    assert "filesystem.deny[2]" in hook.decide(read, table, "claude")
    read["tool_input"]["file_path"] = str(workspace.parent / "state/p-data/imports/a.json")
    assert hook.decide(read, table, "claude") is None


def test_a_state_glob_of_a_project_without_state_adds_no_rule(workspace, home):
    workspace.write_text(workspace.read_text(encoding="utf-8").replace("    state: state/p-data\n", ""),
                         encoding="utf-8")
    commit(workspace.parent / "projects" / "p", {"policies/hard-deny.yaml": STATE_POLICY})
    table = compose(workspace, home)
    assert not [r for r in table["filesystem"] if "/demo/" in r["glob"] or "${" in r["glob"]]


def test_a_state_glob_in_the_workspace_policy_fails_closed(workspace, home):
    policy = workspace.parent / "policies" / "hard-deny.yaml"
    policy.write_text(ROOT_POLICY.replace('    - glob: "~/.ssh/**"\n', '    - glob: "${state}/x/**"\n'),
                      encoding="utf-8")
    with pytest.raises(hook_state.Failure) as failure:
        compose(workspace, home)
    assert failure.value.token == "POLICY_INVALID"
    assert "only a project policy's glob may start with ${state}/" in failure.value.detail


# Trust in Codex


HOME_A, HOME_B = "C:/Users/dev", "C:/Users/zoë/工作"


def documented_entry(home: str) -> dict:
    return {"matcher": "Bash|apply_patch", "hooks": [{"type": "command", "command": (
        f'atc hook --harness codex --workspace "C:/work/atc/workspace.yaml" --home "{home}" --atc-home "{home}/.atc"'),
        "timeout": 10}]}


@pytest.mark.parametrize("group, expected", [
    (documented_entry(HOME_A), "951249102e335bdbe60a1e5809f3597d683cb4ff0d5e9dc3aeccec62f426c74e"),
    (documented_entry(HOME_B), "8fe05d20f2dacf6b11fd5fb8566cfd54d43f21f2e0c38a2675c3340228d61ad8"),
    ({"hooks": [{"type": "command", "command": "my-own-hook", "timeout": 5}]},
     "5577f540955ebe357fc16f2a5159a2c1df317682c9d7e897a4f298baf1fb0e29"),
], ids=["ascii", "not ascii", "no matcher"])
def test_the_hash_is_the_one_codex_reported(group, expected):
    assert hook_report.codex_hash(group) == f"sha256:{expected}"


GROUP = documented_entry(HOME_A)
HASH = hook_report.codex_hash(GROUP)


def trust_file(folder: Path, states: dict[str, str], extra: str = "", place: int = 0) -> None:
    """`hooks.json` with atc's entry behind ``place`` others, and `config.toml` with ``states``: the text of each
    folder's table."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "hooks.json").write_text(json.dumps({"hooks": {"PreToolUse": [
        *(entry(f"mine {i}") for i in range(place)), GROUP]}}), encoding="utf-8")
    tables = [f"[hooks.state.{json.dumps(os.path.join(where, 'hooks.json') + f':pre_tool_use:{place}:0')}]\n{text}\n"
              for where, text in states.items()]
    (folder / "config.toml").write_text("\n".join([extra, *tables]), encoding="utf-8")


def recorded(value: str = HASH, more: str = "") -> str:
    return f'trusted_hash = "{value}"\n{more}'


@pytest.mark.parametrize("state, extra, expected", [
    (None, "[broken", "unknown"),
    (None, 'features = "x"', "unknown"),
    (None, 'hooks = "x"', "unknown"),
    (recorded(), '[features]\nhooks = "x"\n', "unknown"),
    (recorded(), "\ufeff", "recorded"),
    ("trusted_hash = 3", "", "unknown"),
    (recorded(more="enabled = 3"), "", "unknown"),
    (recorded(), "[features]\nhooks = false\n", "hooks_off"),
    (recorded(), "[features]\nhooks = true\n", "recorded"),
    (None, "", "missing"),
    ("enabled = false", "", "missing"),
    (recorded(more="enabled = false"), "", "disabled"),
    (recorded(), "", "recorded"),
    (recorded(more="enabled = true"), "", "recorded"),
    (recorded("sha256:00"), "", "changed"),
])
@pytest.mark.parametrize("place", [0, 2])
def test_the_trust_codex_recorded(home, state, extra, expected, place):
    folder = Path(os.path.realpath(home)) / ".codex"
    trust_file(folder, {} if state is None else {str(folder): state}, extra, place)
    assert hook_report.codex_trust(folder.parent, GROUP, {}) == expected


def test_trust_without_a_config_file_or_at_another_place_is_missing(home):
    folder = Path(os.path.realpath(home)) / ".codex"
    trust_file(folder, {str(folder): recorded()}, place=1)
    (folder / "hooks.json").write_text(json.dumps({"hooks": {"PreToolUse": [GROUP]}}), encoding="utf-8")
    assert hook_report.codex_trust(folder.parent, GROUP, {}) == "missing"
    (folder / "config.toml").unlink()
    assert hook_report.codex_trust(folder.parent, GROUP, {}) == "missing"


def test_a_key_in_another_letter_case_is_unknown(home):
    folder = Path(os.path.realpath(home)) / ".codex"
    trust_file(folder, {str(folder).swapcase(): recorded()})
    assert hook_report.codex_trust(folder.parent, GROUP, {}) == "unknown"


def linked(link: Path, target: Path) -> None:
    target.mkdir(parents=True)
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True,
                       stdin=subprocess.DEVNULL)
    else:
        link.symlink_to(target, target_is_directory=True)


@pytest.mark.parametrize("spelling", ["link", pytest.param("case", marks=pytest.mark.skipif(
    os.name != "nt", reason="a folder in another letter case is the same one on Windows"))])
def test_under_codex_home_only_the_real_path_counts(home, tmp_path, spelling):
    real = Path(os.path.realpath(tmp_path)) / "real"
    if spelling == "link":
        named = tmp_path / "named"
        linked(named, real)
    else:
        real.mkdir()
        named = real.with_name("REAL")
    environ = {"CODEX_HOME": str(named)}
    right, given = str(real), str(named)  # as text: two Windows paths that differ in letter case are equal
    for states, expected in (({right: recorded()}, "recorded"),
                             ({given: recorded()}, "missing" if spelling == "link" else "unknown"),
                             ({right: recorded(), given: recorded("sha256:00")}, "recorded"),
                             ({right: recorded("sha256:00"), given: recorded()}, "changed")):
        trust_file(real, states)
        assert hook_report.codex_trust(home, GROUP, environ) == expected, states


def test_a_linked_home_folder_is_known_only_when_both_spellings_agree(home, tmp_path):
    real = Path(os.path.realpath(tmp_path)) / "real"
    linked(home / ".codex", real)
    given = home / ".codex"
    for states, expected in (({real: recorded(), given: recorded()}, "recorded"), ({}, "missing"),
                             ({real: recorded()}, "unknown"), ({given: recorded()}, "unknown"),
                             ({real: recorded(), given: recorded("sha256:00")}, "unknown")):
        trust_file(real, {str(path): text for path, text in states.items()})
        assert hook_report.codex_trust(home, GROUP, {}) == expected, states


@pytest.mark.parametrize("value, starts", [
    ("missing", "Codex has no trust recorded for the hook in {}, so it skips the hook, under codex exec without a word; "
                "open codex, run /hooks and trust the entry of atc"),
    ("changed", "the trust recorded in {} is not for the hook's entry as it is now, so Codex skips the hook, under codex "
                "exec without a word; open codex, run /hooks and trust the entry of atc"),
    ("hooks_off", "all hooks are switched off in {}, so Codex skips the hook; remove hooks = false under [features]"),
    ("disabled", "the hook is switched off in {}; open codex, run /hooks and switch the entry of atc on"),
    ("unknown", "{} does not tell whether Codex trusts the hook; look in codex, /hooks"),
    ("recorded", None), (None, None)])
def test_the_text_of_each_trust(tmp_path, value, starts):
    found = {"settings": {"codex": str(tmp_path / "hooks.json")}, "codex_trust": value}
    assert hook_report.trust_warning(found) == (starts and starts.format(tmp_path / "config.toml"))


def test_guard_and_doctor_warn_until_codex_trusts_the_entry(workspace, home, monkeypatch, capsys):
    folder = home / ".codex"
    config = folder / "config.toml"
    warning = f"  WARN Codex has no trust recorded for the hook in {config}, so it skips the hook"

    def trust(*args: str) -> str | None:
        capsys.readouterr()
        assert guard.main([*args, "--json"], root=workspace.parent, home=home) == 0
        return json.loads(capsys.readouterr().out)["codex_trust"]

    assert install(workspace, home) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[2] == f"  codex {folder / 'hooks.json'}" and lines[3].startswith(warning)
    assert guard.main([], root=workspace.parent, home=home) == 0
    assert warning in capsys.readouterr().out
    assert trust() == trust("--install") == "missing"
    line = {c.name: c for c in doctor.hook_checks(workspace, home)}["pretooluse trust"]
    assert line.status == "WARN" and line.detail == lines[3].removeprefix("  WARN ")
    assert not config.exists()

    [group] = json.loads((folder / "hooks.json").read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
    keys = {str(folder), os.path.realpath(folder)}
    config.write_text("\n".join(
        f"[hooks.state.{json.dumps(os.path.join(where, 'hooks.json') + ':pre_tool_use:0:0')}]\n"
        + recorded(hook_report.codex_hash(group)) for where in keys), encoding="utf-8")
    before = config.read_bytes()
    assert install(workspace, home) == 0
    assert "WARN" not in capsys.readouterr().out
    assert trust() == trust("--install") == "recorded"
    line = {c.name: c for c in doctor.hook_checks(workspace, home)}["pretooluse trust"]
    assert (line.status, line.detail) == ("READY", f"trust recorded in {config}")

    ge.install_hook(folder / "hooks.json", ge.hook_group("codex", "atc hook --harness codex"))
    capsys.readouterr()
    assert guard.main(["--json"], root=workspace.parent, home=home) == 1
    result = json.loads(capsys.readouterr().out)
    assert (result["refusal"]["reason"], result["codex_trust"]) == ("ENTRY_OUTDATED", None)
    assert "pretooluse trust" not in {c.name for c in doctor.hook_checks(workspace, home)}
    assert install(workspace, home) == 0 and uninstall(home) == 0
    assert config.read_bytes() == before
