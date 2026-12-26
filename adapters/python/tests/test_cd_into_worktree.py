"""The engine refuses a top-level directory change into a worktrees root (the cd rule of docs/ENFORCEMENT.md § PreToolUse hook)."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

import pretooluse_hook as hook

pytestmark = pytest.mark.unit

ROOT = r"C:\Users\Some One\Hami"
TREE = "worktrees/hami-quant-trading/claude+exp007-demo-confirm"
WIN = rf"{ROOT}\worktrees\hami-quant-trading\claude+exp007-demo-confirm"
FWD = WIN.replace("\\", "/")
POSIX = "/c" + FWD[2:]
QUANT = "/c" + ROOT[2:].replace("\\", "/") + "/worktrees/hami-quant/claude+signal-feed-job-object"
TABLE = {"version": 1, "commands": [], "filesystem": [], "worktrees": [ROOT.lower() + "\\worktrees"],
         "write_roots": [ROOT], "protected": []}


BOTH = pytest.mark.parametrize("tool, change", [("Bash", "cd"), ("PowerShell", "Set-Location")])


@pytest.fixture(autouse=True)
def no_setting(monkeypatch):
    for name in (hook.MAINTAIN, "CDPATH"):
        monkeypatch.delenv(name, raising=False)


def check(tool: str, command: str, cwd: str = ROOT, harness: str = "claude", table: dict | None = None,
          **payload) -> str | None:
    payload = {"tool_name": tool, "tool_input": {"command": command}, "cwd": cwd, **payload}
    return hook.decide(payload, table or TABLE, harness)


@pytest.mark.parametrize("command", [
    f'cd "{POSIX}"',
    f"cd '{POSIX}'",
    f'cd "{FWD}"',
    f'cd "{WIN}"',
    f"cd {POSIX.replace(' ', chr(92) + ' ')}",
    f"cd {WIN.replace(' ', chr(92) + ' ')}",
    f'cd "{POSIX}" && git status',
    f'git status; cd "{POSIX}"',
    f'pushd "{POSIX}"',
    f'cd -P "{POSIX}"',
    f'cd "{ROOT}/worktrees"',
    f"cd {TREE}",
    f'if true; then cd "{POSIX}"; fi',
    f'{{ cd "{POSIX}"; git status; }}',
    f'cd "{POSIX.upper()}"',
])
def test_bash_top_level_cd_into_worktrees_is_refused(command):
    assert check("Bash", command) is not None


@pytest.mark.parametrize("command", [
    f'( cd "{POSIX}" && git status )',
    f'(cd "{WIN}"; git log -1)',
    f'git -C "{POSIX}" status',
    f'git -C "{WIN}" log --oneline -3',
    f'cd "{ROOT}" && git status',
    f'cd "{ROOT}/adapters/python" && uv run --locked pytest',
    f'cd "{ROOT}/worktrees-old"',
    f'echo "$(cd "{POSIX}" && pwd)"',
    f'echo "cd {POSIX}"',
    f"git commit -F - <<'EOF'\ncd \"{POSIX}\"\nEOF\ngit status",
    f'git status # then; cd "{POSIX}"',
    f'echo `cd "{POSIX}"; pwd`',
    "cd -",
    "cd",
    'cd "$WT"',
])
def test_bash_subshell_git_c_and_other_paths_are_allowed(command):
    assert check("Bash", command) is None


@pytest.mark.parametrize("command", [
    f'Set-Location "{WIN}"',
    f"Set-Location -Path '{WIN}'",
    f'Set-Location -LiteralPath "{FWD}"',
    f'sl "{WIN}"',
    f'cd "{WIN}"',
    f'Push-Location "{WIN}"; git status; Pop-Location',
    f'& {{ cd "{WIN}" }}',
    f'git status; set-location "{WIN}"',
    f"cd {TREE}",
    f'Set-Location -ErrorAction Stop -Path "{WIN}"',
    f'Set-Location -ea 0 "{WIN}"',
])
def test_powershell_location_change_into_worktrees_is_refused(command):
    assert check("PowerShell", command) is not None


@pytest.mark.parametrize("command", [
    f'git -C "{WIN}" status',
    f'Set-Location "{ROOT}"',
    f'Set-Location "{ROOT}\\adapters\\python"; uv run atc validate',
    f'Get-ChildItem "{WIN}"',
    f'Write-Output "cd {WIN}"',
    f"git commit -m @'\nDon't run:\nSet-Location \"{WIN}\"\n'@",
    f'<#\nSet-Location "{WIN}"\n#>\ngit status',
    f'git status # then; Set-Location "{WIN}"',
])
def test_powershell_other_commands_are_allowed(command):
    assert check("PowerShell", command) is None


@pytest.mark.parametrize("command, cwd", [
    (f'W="{QUANT}"; cd "$W" && git log --oneline -1 && for f in a b; do echo "===== $f"; cat -n "$f"; done',
     rf"{ROOT}\projects\hami-quant"),
    (f'W="{QUANT}"; cd "$W"; wc -l docs/runbooks/COLLECTOR_INSTALLED_RUNTIME.md', ROOT),
    (f'export W="{QUANT}"; cd "${{W}}"', ROOT),
    (f"W={QUANT.replace(' ', chr(92) + ' ')}; cd $W", ROOT),
    (f"declare -x W='{ROOT}'; cd \"$W/worktrees\"", ROOT),
    (f'W="{ROOT}"; W="{QUANT}"; pushd ${{W}}/docs', ROOT),
    (f'W="{ROOT}"; W+=/worktrees/x; cd "$W"', ROOT),
    (f'if true; then export W="{QUANT}"; fi; cd "$W"', ROOT),
])
def test_bash_cd_to_a_literal_variable_is_refused(command, cwd):
    assert check("Bash", command, cwd) is not None


def test_refusal_names_the_resolved_path_with_later_variables_left_as_written():
    assert f"{QUANT}/$Y" in check("Bash", f'W="{QUANT}"; cd "$W/$Y"')


@pytest.mark.parametrize("command", [
    f'W="{QUANT}"; ( cd "$W" && git status )',
    f'( W="{QUANT}" ); cd "$W"',
    f'W="{QUANT}"; W="$OTHER"; cd "$W"',
    f'W+="{QUANT}"; cd "$W"',
    'W="$HOME/Hami/worktrees/x"; cd "$W"',
    f"W={TREE}`date`; cd \"$W\"",
    f'W="{QUANT}`date`"; cd "$W"',
    f"W={TREE}$(date); cd \"$W\"",
    f'W="{QUANT}" git status; cd "$W"',
])
def test_bash_cd_to_a_nested_or_expanded_variable_is_allowed(command):
    assert check("Bash", command) is None


@pytest.mark.parametrize("command", [
    f"$w = '{WIN}'; Set-Location $w",
    f'$w = "{WIN}"\ncd $w',
    f"$W='{WIN}'; Set-Location -Path $w",
    f'$w ="{ROOT}"; sl "$W\\worktrees"',
    f"[string]$w = '{WIN}'; Set-Location $w",
])
def test_powershell_location_change_to_a_literal_variable_is_refused(command):
    assert check("PowerShell", command) is not None


@pytest.mark.parametrize("command", [
    f'$env:W = "{WIN}"; Set-Location $env:W',
    '$w = "$(Get-Location)\\worktrees"; Set-Location $w',
    f'$w = "{WIN}"; $w = "$HOME"; Set-Location $w',
    f'$w = "{ROOT}" + "\\worktrees"; Set-Location $w',
    f'$w = "{WIN}$suffix"; Set-Location $w',
    f'$w = "{WIN}" * 0; Set-Location $w',
])
def test_powershell_variable_from_an_expression_is_allowed(command):
    assert check("PowerShell", command) is None


def test_relative_target_resolves_against_the_session_cwd():
    assert check("Bash", "cd ..", cwd=WIN) is not None
    assert check("Bash", "cd ../../..", cwd=WIN) is None


def test_other_tools_and_the_codex_harness_are_not_checked():
    assert check("Read", f'cd "{POSIX}"') is None
    assert check("Bash", f'cd "{POSIX}"', harness="codex") is None


def test_the_refusals_name_the_alternatives():
    bash = check("Bash", f'cd "{POSIX}"')
    for alternative in ("git -C <path>", "absolute", "( cd <path> && ... )", "`PYTHONPATH`"):
        assert alternative in bash
    assert "`PYTHONPATH` to its `packages/*/src`" in check("PowerShell", f'Set-Location "{WIN}"')


# A location change that does not stay with the session


@BOTH
def test_a_subagents_location_change_is_allowed(tool, change):
    command = f'{change} "{FWD}"'
    assert check(tool, command, agent_id="a1", agent_type="general") is None
    for payload in ({"agent_type": "general"}, {"agent_id": ""}, {"agent_id": None}, {"agent_id": 1}):
        assert check(tool, command, **payload) is not None


@BOTH
def test_a_background_location_change_is_refused(tool, change):
    assert check(tool, f'{change} "{FWD}"',
                 tool_input={"command": f'{change} "{FWD}"', "run_in_background": True}) is not None


@BOTH
@pytest.mark.parametrize("value, passes", [("1", True), ("true", True), (" ON ", True), ("yes", True), (None, False),
                                           ("", False), ("0", False), ("off", False)])
def test_the_setting_allows_a_location_change(monkeypatch, tool, change, value, passes):
    if value is not None:
        monkeypatch.setenv("CLAUDE_BASH_MAINTAIN_PROJECT_WORKING_DIR", value)
    assert (check(tool, f'{change} "{FWD}"') is None) is passes


@pytest.fixture
def trees(tmp_path, monkeypatch) -> tuple[Path, dict]:
    """A worktrees root with the worktrees `x/one` and `x/one-more`, the first on a topic branch and the second on
    `main`, under a checkout on a topic branch, and a table for it."""
    if os.name != "nt":
        pytest.skip("the hook reads the directories of a call as Windows paths")
    monkeypatch.setenv("TEMP", "C:\\tmpok")
    base = tmp_path.resolve() / "ws"
    one = base / "worktrees" / "x" / "one"
    for tree, branch in ((base, "topic"), (one, "topic"), (one.with_name("one-more"), "main")):
        (tree / ".git").mkdir(parents=True)
        (tree / ".git" / "HEAD").write_text(f"ref: refs/heads/{branch}\n", encoding="utf-8")
        (tree / "sub").mkdir()
    (base / "worktrees" / "scratch" / "sub").mkdir(parents=True)
    push = {"id": "git-push-main", "argv_prefix": ["git", "push"], "push_targets": ["main"]}
    guard = {"id": "atc-integrate", "argv_prefix": ["atc", "integrate"]}
    return base, {**TABLE, "commands": [push, guard], "worktrees": [str(base / "worktrees").lower()],
                  "write_roots": [str(base).lower()]}


@BOTH
def test_a_session_in_the_worktree_may_change_inside_it(trees, tool, change):
    base, table = trees
    one = base / "worktrees" / "x" / "one"
    for target in ("sub", "..", one.as_posix(), (one / "sub").as_posix()):
        assert check(tool, f'{change} "{target}"', str(one if target != ".." else one / "sub"), table=table) is None
    for target in ("../one-more", "..", "../..", (one.parent / "one-more" / "sub").as_posix(), "../missing"):
        assert check(tool, f'{change} "{target}"', str(one), table=table) is not None
    assert check(tool, f'{change} "{one.as_posix()}"', str(one.parent), table=table) is not None


@BOTH
def test_a_relative_target_follows_the_calls_own_change(trees, tool, change):
    base, table = trees
    (base / "out" / "sub").mkdir(parents=True)
    out, inside = (base / "out").as_posix(), base / "worktrees" / "scratch"
    uncertain = "x" if tool == "Bash" else "-PassThru"
    assert check(tool, f'{change} "{out}"; {change} sub', str(inside), table=table) is None
    assert check(tool, f'{change} "{out}" | true; {change} sub', str(inside), table=table) is not None
    assert check(tool, f'{change} "{out}" {uncertain}; {change} sub', str(inside), table=table) is not None
    assert check(tool, f'{change} "{base.as_posix()}"; {change} worktrees', str(base / "out"), table=table) is not None
    assert check(tool, f'{change} "{base.as_posix()}"; {change} out', str(base / "out"), table=table) is None


@BOTH
@pytest.mark.parametrize("setting", [False, True])
def test_an_allowed_location_change_hides_no_write(monkeypatch, trees, tool, change, setting):
    base, table = trees
    if setting:
        monkeypatch.setenv(hook.MAINTAIN, "1")
    who = {} if setting else {"agent_id": "a1"}
    topic, main = (f'{change} "{(base / "worktrees" / "x" / name).as_posix()}"; ' for name in ("one", "one-more"))
    write = "echo x > {}"

    def denied(command: str) -> str | None:
        return check(tool, command, str(base), table=table, **who)

    assert denied(topic + write.format("sub/n.txt")) is None and denied(topic + write.format("../../../n.txt")) is None
    assert "outside the directories" in denied(topic + write.format("../../../../n.txt"))
    assert "`atc-integrate`" in denied(topic + "atc integrate X-1")
    assert denied(topic + "git push") is None
    assert "`git-push-main`" in denied(main + "git push")
    if tool == "PowerShell":
        assert denied(topic + "$g=(Get-Command git).Source; & $g push") is None
        assert "`git-push-main`" in denied(main + "$g=(Get-Command git).Source; & $g push")


def test_a_command_behind_a_variable_is_judged_in_each_directory_the_call_may_be_in(trees):
    base, table = trees
    (base / "main" / ".git").mkdir(parents=True)
    (base / "main" / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    push = "$g=(Get-Command git).Source; & $g push"
    assert check("PowerShell", push, str(base), table=table) is None
    for change in (f"Set-Location '{base / 'main'}'; ", "Set-Location $x; "):
        assert "`git-push-main`" in check("PowerShell", change + push, str(base), table=table)
