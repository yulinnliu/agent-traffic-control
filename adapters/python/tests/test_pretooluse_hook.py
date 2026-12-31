"""The PreToolUse hook's engine against fixed tables (docs/ENFORCEMENT.md § PreToolUse hook).

Roots C:\\hami and C:\\tmpok need not exist; the write-scope cases name paths under them.
"""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import pretooluse_hook as hook
import session_brief

pytestmark = pytest.mark.unit

CWD = "C:\\hami\\projects\\x"


def own_form(path: Path) -> str:
    """A path as the hook's table holds it."""
    return hook.w.long_form(hook.g.native(str(path), str(path)))


def table(**overrides) -> dict:
    base = {
        "version": 1,
        "commands": [
            {"id": "atc-integrate", "argv_prefix": ["atc", "integrate"], "unless_args": ["--check", "--help", "-h"]},
            {"id": "atc-push", "argv_prefix": ["atc", "push"], "unless_args": ["--check", "--help", "-h"]},
            {"id": "atc-remove", "argv_prefix": ["atc", "remove"], "unless_args": ["--check", "--help", "-h"]},
            {"id": "atc-guard-install", "argv_prefix": ["atc", "guard"], "with_args": ["--install"]},
            {"id": "git-push-main", "argv_prefix": ["git", "push"], "push_targets": ["main"]},
            {"id": "atc-test-background", "argv_prefix": ["atc", "test"], "background": True},
            {"id": "git-reset-hard", "argv_prefix": ["git", "reset", "--hard"]},
        ],
        "filesystem": [
            {"id": "env", "glob": "**/.env", "modes": ["read", "edit", "write"],
             "scope": [{"base": "c:\\hami\\projects\\x", "depth": 0}, {"base": "c:\\hami\\worktrees\\x", "depth": 1}]},
            {"id": "pem-read", "glob": "**/*.pem", "modes": ["read"], "scope": None},
            {"id": "state", "glob": "c:/hami/state/x-data/**", "modes": ["edit", "write"], "scope": None},
        ],
        "worktrees": ["c:\\hami\\worktrees"],
        "write_roots": ["c:\\hami", "c:\\tmpok"],
        "protected": ["c:\\hami\\adapters\\python\\scripts\\pretooluse_hook.py"],
    }
    base.update(overrides)
    return base


@pytest.fixture(autouse=True)
def temp_env(monkeypatch):
    monkeypatch.setenv("TEMP", "C:\\tmpok")
    monkeypatch.delenv(hook.MAINTAIN, raising=False)


def decide(tool: str, harness: str = "claude", cwd: str = CWD, rules: dict | None = None, **tool_input) -> str | None:
    payload = {"tool_name": tool, "tool_input": tool_input, "cwd": cwd}
    return hook.decide(payload, rules or table(), harness)


# Command rules


@pytest.mark.parametrize("tool, command, rule", [
    ("Bash", "git -C /c/hami/x reset --hard", "git-reset-hard"),
    ("Bash", "git -c core.x=1 --no-pager reset --hard HEAD", "git-reset-hard"),
    ("Bash", "cd /c/hami && git reset --hard", "git-reset-hard"),
    ("Bash", "X=1 env Y=2 git reset --hard", "git-reset-hard"),
    ("Bash", "bash -lc 'git reset --hard'", "git-reset-hard"),
    ("Bash", "cmd //c git reset --hard", "git-reset-hard"),
    ("PowerShell", "& 'C:\\Program Files\\Git\\cmd\\git.exe' reset --hard", "git-reset-hard"),
    ("PowerShell", "pwsh -Command \"git reset --hard\"", "git-reset-hard"),
    ("Bash", "atc integrate ATC-1 --sha abc", "atc-integrate"),
    ("Bash", "uv run --locked --project adapters/python atc integrate ATC-1", "atc-integrate"),
    ("Bash", "python -m atc_cli integrate ATC-1", "atc-integrate"),
    ("PowerShell", "atc push root", "atc-push"),
    ("PowerShell", "atc remove sandbox", "atc-remove"),
    ("PowerShell", "atc guard --install", "atc-guard-install"),
    ("Bash", "atc --root . push root", "atc-push"),
    ("Bash", "atc --root . remove X", "atc-remove"),
    ("Bash", "atc --root . guard --install", "atc-guard-install"),
    ("Bash", "atc --root . integrate ATC-1", "atc-integrate"),
    ("Bash", "atc --root=. push --all", "atc-push"),
    ("Bash", "git push origin topic:main", "git-push-main"),
    ("Bash", "git push origin +topic:refs/heads/main", "git-push-main"),
    ("Bash", "git push origin main", "git-push-main"),
    ("Bash", "git push origin --delete main", "git-push-main"),
    ("Bash", "git push origin 'refs/heads/*:refs/heads/*'", "git-push-main"),
    ("Bash", "git push --mirror origin", "git-push-main"),
    ("Bash", "atc test ATC-1 &", "atc-test-background"),
    ("PowerShell", "atc test ATC-1 --all &", "atc-test-background"),
    ("PowerShell", "Start-ThreadJob { atc test ATC-1 -- -q }", "atc-test-background"),
    ("PowerShell", "Start-Process atc -ArgumentList 'test','ATC-1'", "atc-test-background"),
])
def test_a_denied_command_names_its_rule(tool, command, rule):
    reason = decide(tool, command=command)
    assert reason is not None and f"`{rule}`" in reason


@pytest.mark.parametrize("tool, command", [
    ("Bash", "atc integrate ATC-1 --check --sha abc"),
    ("Bash", "atc integrate --help"),
    ("PowerShell", "atc integrate ATC-1 --check=1"),
    ("Bash", "atc push root --check"),
    ("Bash", "atc --root . push root --check"),
    ("Bash", "atc remove sandbox --check"),
    ("Bash", "atc guard"),
    ("Bash", "git push origin topic"),
    ("Bash", "git push origin main:topic"),
    ("Bash", "git reset --soft HEAD~1"),
    ("Bash", "echo 'git reset --hard'"),
    ("Bash", "git commit -m 'atc integrate ATC-1'"),
    ("Bash", "atc test ATC-1"),
    ("Bash", "atc test ATC-1 2>&1 | tail -5"),
    ("Bash", "atc test ATC-1 && echo done"),
    ("PowerShell", "Start-Process atc -ArgumentList 'test','ATC-1' -Wait"),
    ("PowerShell", "atc test ATC-1 --all; atc test ATC-1"),
    ("PowerShell", "atc test ATC-1 -- -q 2>&1 | Select-Object -Last 5"),
    ("PowerShell", "atc test ATC-1 *>&1 | Out-String"),
])
def test_an_allowed_command_passes(tool, command):
    assert decide(tool, command=command) is None


def test_the_background_flag_of_the_call_counts():
    assert "`atc-test-background`" in decide("PowerShell", command="atc test ATC-1 -- -q",
                                             run_in_background=True)
    assert decide("PowerShell", command="atc test ATC-1 -- -q", run_in_background=False) is None


def git_repo(path: Path, branch: str) -> Path:
    (path / ".git").mkdir(parents=True)
    (path / ".git" / "HEAD").write_text(f"ref: refs/heads/{branch}\n", encoding="utf-8")
    return path


@pytest.mark.parametrize("command", ["git push", "git push origin", "git push origin HEAD", "git push -u origin HEAD"])
def test_a_push_without_a_refspec_reads_the_checked_out_branch(tmp_path, command):
    main = git_repo(tmp_path / "main", "main")
    topic = git_repo(tmp_path / "topic", "topic")
    rules = table(write_roots=[own_form(tmp_path)])
    assert "`git-push-main`" in decide("Bash", cwd=str(main), rules=rules, command=command)
    assert decide("Bash", cwd=str(topic), rules=rules, command=command) is None
    assert "`git-push-main`" in decide("Bash", cwd=str(topic), rules=rules, command=f"git -C '{main}' {command[4:]}")


@pytest.mark.parametrize("option", ["--all", "--mirror", "--branches"])
def test_a_push_of_every_branch_is_refused_from_a_topic_branch(tmp_path, option):
    topic = git_repo(tmp_path / "topic", "topic")
    assert "`git-push-main`" in decide("Bash", cwd=str(topic), command=f"git push {option} origin")
    assert decide("Bash", cwd=str(topic), command="git push --tags origin") is None


def test_a_linked_worktree_reads_its_own_head(tmp_path):
    gitdir = tmp_path / "repo" / ".git" / "worktrees" / "t"
    gitdir.mkdir(parents=True)
    (gitdir / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / ".git").write_text(f"gitdir: {gitdir}\n", encoding="utf-8")
    assert "`git-push-main`" in decide("Bash", cwd=str(tree), rules=table(), command="git push")


@pytest.mark.parametrize("command", ["git push origin $(git branch --show-current)",
                                     "git push origin `git branch --show-current`",
                                     'git push origin "$(git branch --show-current)"'])
def test_a_push_to_a_substituted_refspec_reads_the_checked_out_branch(tmp_path, command):
    main = git_repo(tmp_path / "main", "main")
    topic = git_repo(tmp_path / "topic", "topic")
    assert "`git-push-main`" in decide("Bash", cwd=str(main), command=command)
    assert decide("Bash", cwd=str(topic), command=command) is None
    assert "`git-push-main`" in decide("PowerShell", cwd=str(main), command="git push origin (git branch --show-current)")


def test_a_push_from_an_unresolvable_directory_counts_as_main(tmp_path):
    assert "`git-push-main`" in decide("Bash", cwd=str(tmp_path / "nowhere"), command="git push")


# Paths (the write-scope cases)


@pytest.mark.parametrize("path", ["C:\\out\\f.txt", "/c/out/f.txt", "C:/out/f.txt", "..\\..\\..\\out\\f"])
def test_a_file_tool_outside_the_roots_is_refused(path):
    reason = decide("Write", file_path=path)
    assert "outside the directories" in reason
    assert reason.endswith("The Owner adds a folder under agent_write_roots in workspace.yaml, then runs atc guard --reset; a folder that "
                           "file already covers, such as the temporary directory after an upgrade, needs only the reset, "
                           "which takes the temporary directory of the terminal it runs in.")


@pytest.mark.parametrize("path", ["C:\\hami\\a.py", "/c/hami/a.py", "rel\\a.py", "C:\\TmpOK\\q\\a"])
def test_a_file_tool_inside_the_roots_is_allowed(path):
    assert decide("Edit", file_path=path) is None


def test_a_notebook_path_is_checked():
    assert "outside the directories" in decide("NotebookEdit", notebook_path="C:\\out\\n.ipynb")


@pytest.mark.parametrize("command", [
    "mkdir -p /c/q/rv",
    "rm -rf C:/out",
    "( cd /c/hami && rm -rf /c/out )",
    "cp /c/hami/a /c/out/",
    "echo x > /c/out/f",
    "echo x >>/c/out/f",
    'W="/c/out"; mkdir "$W/x"',
    "cmd //c rmdir //s //q C:\\\\out",
    "python -m pytest --basetemp C:/out/bt",
    "python -m pytest --basetemp=C:/out/bt",
    "git archive HEAD | tar -x -C /c/out",
    "git worktree add /c/out/wt",
    "touch ~/../../out.txt",
    "mkdir /c/out/$NAME",
    "sed -i 's/a/b/' /c/out/f",
    "sed -i.bak -e 's/a/b/' /c/out/f",
    "perl -pi -e 's/a/b/' /c/out/f",
    "curl -sSo /c/out/f https://example.invalid",
    "curl --output=/c/out/f https://example.invalid",
    "wget -O /c/out/f https://example.invalid",
    "mv /c/out/a /c/hami/a",
    "cp -t /c/out /c/hami/a",
    "cp --target-directory=/c/out /c/hami/a",
    "install -d /c/out/d",
    "cp $(ls /c/hami/a) /c/out/dest",
    "bash -c 'echo x > /c/out/f'",
    'sh -c "rm -rf /c/out"',
    "pwsh -Command \"Set-Content C:\\\\out\\\\f 'v'\"",
    'cmd //c "echo x > C:\\\\out\\\\f"',
    'cmd //c "cd C:\\\\hami && del C:\\\\out\\\\f"',
    'D="$OUTSIDE_DIR/x"; mkdir -p "$D"',
    "echo x > /c/hami/a 2> /c/out/err",
    "cp /c/hami/a /c/out/b 2> /c/hami/log",
])
def test_a_bash_write_outside_the_roots_is_refused(monkeypatch, command):
    monkeypatch.setenv("OUTSIDE_DIR", "C:\\out")
    assert decide("Bash", command=command) is not None


@pytest.mark.parametrize("command", [
    "ls /c/",
    "git -C /c/out status",
    "cp /c/out/a /c/hami/b",
    "echo x 2>/dev/null",
    "cmd //c rmdir //s //q C:\\\\hami\\\\x",
    "mkdir -p \"$TEMP/q/rv\"",
    "python -m pytest --basetemp=C:/tmpok/q/bt",
    "cat > /c/hami/f <<'EOF'\nmkdir /c/out\nEOF",
    "mkdir rel/dir",
    'echo "a > /c/out/b"',
    "git commit -m \"$(cat <<'EOF'\nfix: a -> $b\nEOF\n)\"",
    'D="$TEMP/x"; mkdir -p "$D" && echo ok > "$D/f"',
    "echo x > $PWD/f",
    "sed -n 's/a/b/p' /c/out/f",
    "curl -o /c/hami/f https://example.invalid",
    "ls 2>&1 | head",
    'cmd //c "dir C:\\\\out > nul"',
    "pushd /c/hami/a; popd; echo a > o",
])
def test_a_bash_command_inside_the_roots_or_read_only_is_allowed(command):
    assert decide("Bash", command=command) is None


@pytest.mark.parametrize("command", [
    "New-Item -ItemType Directory -Path C:\\out",
    "Remove-Item -LiteralPath 'C:\\out' -Recurse -Force",
    "Copy-Item C:\\hami\\a -Destination C:\\out",
    "Copy-Item -Path C:\\hami\\a C:\\out",
    "Copy-Item C:\\hami\\a C:\\out",
    "'x' | Out-File C:\\out\\f -Encoding utf8",
    "Write-Output x > C:\\out\\f",
    "$p = 'C:\\out'; Remove-Item $p",
    "[System.IO.Directory]::Delete('C:\\out')",
    "cmd /c rmdir /s /q C:\\out",
    "Set-Content -Path:C:\\out\\f -Value x",
    "$o=\"$env:OUTSIDE_DIR\\rev-diff.txt\"; git -C C:\\hami diff a b > $o",
    "git log >> C:\\out\\log.txt",
    "git log 2> C:\\out\\err.txt",
    "git log *> C:\\out\\all.txt",
    "git log 3>&1 > C:\\out\\log.txt",
    "Out-File -FilePath C:\\out\\f",
    "'x' | Out-File -Fi C:\\out\\f",
    "Set-Content C:\\out\\f 'v'",
    "Set-Content -Va v C:\\out\\f",
    "Set-Content -Va v -Pa C:\\out\\f",
    "Add-Content -LiteralPath C:\\out\\f -Value v",
    "Set-Content -Value (Get-Date) -Path C:\\out\\d.txt",
    "Get-Process | Tee-Object -FilePath C:\\out\\t.txt",
    "Get-Process | Export-Csv C:\\out\\p.csv",
    "New-Item -Path C:\\hami -Name ..\\..\\out -ItemType Directory",
    "Move-Item C:\\out\\a C:\\hami\\a",
    "Copy-Item -Path C:\\hami\\a -Destination C:\\out\\b",
    "Expand-Archive C:\\hami\\a.zip -DestinationPath C:\\out",
    "$p = Join-Path $env:OUTSIDE_DIR 'q'; Remove-Item $p -Recurse",
    "Set-Content (Join-Path $env:OUTSIDE_DIR 'x') 'v'",
    "$env:W = 'C:\\out'; New-Item -ItemType Directory $env:W",
    "[System.IO.File]::WriteAllText(\"$env:OUTSIDE_DIR\\x.txt\", 'hi')",
    "[IO.File]::AppendAllLines('C:\\out\\x', $lines)",
    "[IO.File]::Copy('C:\\hami\\a', 'C:\\out\\b')",
    "[IO.File]::Move('C:\\out\\a', 'C:\\hami\\b')",
    "[IO.Directory]::CreateDirectory('C:\\out\\d')",
    "$w = [IO.StreamWriter]::new('C:\\out\\x')",
    "$w = New-Object System.IO.StreamWriter('C:\\out\\x')",
    "New-Object -TypeName IO.FileStream -ArgumentList 'C:\\out\\x', 'Create'",
    "$xml.Save('C:\\out\\x.xml')",
    "Invoke-WebRequest https://example.invalid -OutFile C:\\out\\f",
    "Start-Process git -ArgumentList 'log' -RedirectStandardOutput C:\\out\\o.txt -Wait",
    "pwsh -Command \"Set-Content C:\\out\\x 'v'\"",
    "powershell -EncodedCommand UgBlAG0AbwB2AGUALQBJAHQAZQBtACAAQwA6AFwAbwB1AHQA",
    "bash -c 'echo x > /c/out/f'",
    "cmd /c \"echo x > C:\\out\\f\"",
    "Remove-Item \\\\?\\C:\\out\\f",
    "Start-Process cmd -ArgumentList '/c', 'echo a > C:\\out\\o'",
    "$f = 'pwsh'; Start-Process $f -ArgumentList '-c', 'Set-Content C:\\out\\o 1'",
    "$c = 'Set-Content C:\\out\\o 1'; pwsh -c $c",
])
def test_a_powershell_write_outside_the_roots_is_refused(monkeypatch, command):
    monkeypatch.setenv("OUTSIDE_DIR", "C:\\out")
    assert "outside the directories" in decide("PowerShell", command=command)


@pytest.mark.parametrize("tool, command", [
    ("Bash", "cat <<'EOF'\nhi\nEOF\nrm -rf /c/out"),
    ("Bash", "# note\nrm -rf /c/out"),
    ("PowerShell", "<# a\nb #> Remove-Item C:\\out"),
    ("PowerShell", "$s = @'\nhi\n'@\nRemove-Item C:\\out"),
])
def test_a_write_after_a_skipped_region_is_read(tool, command):
    assert "outside the directories" in decide(tool, command=command)


@pytest.mark.parametrize("command", [
    "Get-ChildItem C:\\ -Force",
    "Copy-Item C:\\out\\a C:\\hami\\b",
    "Write-Output 'a > C:\\out'",
    "Get-Item x 2>$null",
    "Remove-Item C:\\hami\\x -Recurse",
    "New-Item -ItemType Junction -Path C:\\hami\\v -Target C:\\hami\\w",
    "New-Item -ItemType Directory -Force $env:TEMP\\q",
    "Remove-Item -Path C:\\hami\\x -ErrorAction SilentlyContinue",
    "$o=\"$env:TEMP\\rev-diff.txt\"; git -C C:\\hami diff a b > $o",
    "$o = 'C:\\hami\\o.txt'; git log > $o",
    "git log *> $null",
    "git log > NUL",
    "$p = Join-Path $env:TEMP 'q'; Remove-Item $p -Recurse",
    "$p = Join-Path -Path C:\\hami -ChildPath 'q'; Remove-Item $p",
    "Set-Content (Join-Path $env:TEMP 'x') \"line $i\"",
    "[IO.File]::WriteAllText(\"$env:TEMP\\x.txt\", \"hi $name\")",
    "[IO.File]::Copy('C:\\out\\a', 'C:\\hami\\b')",
    "$text = [IO.File]::ReadAllText('C:\\out\\a')",
    "Get-Process | Tee-Object -Variable procs",
    "Write-Host @args",
    "New-Item -ItemType File -Name x.txt",
    "Copy-Item C:\\out\\a",
    "'x' > C:\\hami\\f.txt 2>&1",
    "[regex]::Replace($s, 'a', 'b')",
    "Push-Location C:\\hami\\a; Pop-Location; 'a' > o",
    "$g = 'git'; & $g log",
    "$d = 'C:\\hami\\a'; Set-Location $d; 'a' > o",
])
def test_a_powershell_command_inside_the_roots_or_read_only_is_allowed(command):
    assert decide("PowerShell", command=command) is None


@pytest.mark.parametrize("command", [
    "Get-ChildItem env: | Where-Object { $_.Name -match 'KEY|TOKEN|SECRET' } | "
    "ForEach-Object { Remove-Item \"env:$($_.Name)\" }",
    "Remove-Item \"env:$name\"",
    "Remove-Item \"Env:\\$name\"",
    "Set-Item \"variable:$x\" 1",
    "Remove-Item \"function:$f\"",
    "Remove-Item \"alias:$a\"",
    "Remove-Item \"HKCU:\\Software\\$k\" -Recurse",
    "Remove-Item \"Cert:\\CurrentUser\\My\\$t\"",
    "Remove-Item \"Registry::HKEY_CURRENT_USER\\$k\"",
])
def test_a_write_to_a_drive_that_holds_no_files_is_allowed_whatever_follows(command):
    """`env:`, `variable:`, the registry and the other non-file-system drives and providers hold no files: what
    follows them, resolved or not, never lands on disk."""
    assert decide("PowerShell", command=command) is None


@pytest.mark.parametrize("tool, command, target", [
    ("Bash", 'rm -rf "$UNKNOWN_DIR"', "$UNKNOWN_DIR"),
    ("Bash", 'x=$(mktemp); echo hi > "$x"', "$x"),
    ("Bash", "echo hi > $(mktemp)", "(...)"),
    ("Bash", 'for f in $(ls); do rm "$f"; done', "$f"),
    ("Bash", 'f=/c/hami/x; for f in $(ls); do rm -rf "$f"; done', "$f"),
    ("Bash", 'TEMP=$(mktemp -d); rm -rf "$TEMP"', "$TEMP"),
    ("Bash", "read d; mkdir $d", "$d"),
    ("PowerShell", "git diff > $o", "$o"),
    ("PowerShell", "$o = Get-Location; Set-Content $o x", "$o"),
    ("PowerShell", "$o = \"$env:TEMP\\x\" + $suffix; Remove-Item $o", "$o"),
    ("PowerShell", "foreach ($d in Get-ChildItem) { Remove-Item $d }", "$d"),
    ("PowerShell", "$d = 'C:\\hami\\x'; foreach ($d in Get-ChildItem) { Remove-Item $d }", "$d"),
    ("PowerShell", "Get-ChildItem C:\\out | Remove-Item", "$_"),
    ("PowerShell", "Get-ChildItem | ForEach-Object { Remove-Item $_.FullName }", "$_.FullName"),
    ("PowerShell", "$f = Get-Item x; Remove-Item $f.FullName", "$f.FullName"),
    ("PowerShell", "Remove-Item (Get-Item C:\\out)", "(...)"),
    ("PowerShell", "git diff > (Join-Path $unknown 'x')", "(...)"),
    ("PowerShell", "Copy-Item @params", "$(splatted parameters)"),
    ("PowerShell", "[IO.File]::Delete($f.FullName)", "$f.FullName"),
    ("PowerShell", "(Get-Item C:\\out\\f).Delete()", "$(object).Delete()"),
    ("PowerShell", "pwsh -EncodedCommand !!!", "$(script read from stdin or not decodable)"),
    ("PowerShell", "Set-Content \"$env:NOT_SET_ANYWHERE\\x\" v", "$env:NOT_SET_ANYWHERE\\x"),
    ("PowerShell", "Remove-Item \"$d:\\x\"", "$d:\\x"),
    ("PowerShell", "Remove-Item \"$($e):x\"", "$($e):x"),
    ("PowerShell", "Remove-Item \"FileSystem::C:\\$x\"", "FileSystem::C:\\$x"),
    ("PowerShell", "Remove-Item \"Microsoft.PowerShell.Core\\FileSystem::C:\\$x\"",
     "Microsoft.PowerShell.Core\\FileSystem::C:\\$x"),
    ("PowerShell", "Remove-Item \"envx\\$n\"", "envx\\$n"),
    ("Bash", "popd; echo a > o", "$(relative path after a directory change)"),
    ("PowerShell", "Pop-Location; 'a' > o", "$(relative path after a directory change)"),
    ("Bash", "echo 'echo a > C:\\out\\o' | cmd", "$(cmd reading its commands from stdin)"),
    ("PowerShell", "cmd /c cmd", "$(cmd reading its commands from stdin)"),
])
def test_a_write_target_the_text_does_not_resolve_is_refused(monkeypatch, tool, command, target):
    monkeypatch.delenv("UNKNOWN_DIR", raising=False)
    monkeypatch.delenv("NOT_SET_ANYWHERE", raising=False)
    reason = decide(tool, command=command)
    assert reason is not None and "cannot resolve" in reason and f"`{target}`" in reason


@pytest.mark.parametrize("tool, command", [
    ("Bash", 'mkdir "$OUTSIDE/x"'),
    ("PowerShell", "New-Item -ItemType Directory $env:OUTSIDE\\x"),
    ("PowerShell", "cmd /c rmdir /s /q %OUTSIDE%"),
])
def test_an_environment_variable_naming_an_outside_dir_is_resolved(monkeypatch, tool, command):
    monkeypatch.setenv("OUTSIDE", "C:\\out")
    assert decide(tool, command=command) is not None


@pytest.mark.parametrize("tool, field, value, rule", [
    ("Write", "file_path", "C:\\hami\\projects\\x\\.env", "`env`"),
    ("Edit", "file_path", "C:\\hami\\worktrees\\x\\claude+t\\sub\\.env", "`env`"),
    ("Write", "file_path", "C:\\hami\\state\\x-data\\raw\\a.parquet", "`state`"),
    ("Edit", "file_path", "C:\\hami\\adapters\\python\\scripts\\pretooluse_hook.py", "part of the PreToolUse hook"),
    ("Bash", "command", "echo k > /c/hami/projects/x/.env", "`env`"),
    ("Bash", "command", "rm -rf /c/hami/state/x-data", "`state`"),
    ("PowerShell", "command", "Remove-Item C:\\hami\\state\\x-data\\raw -Recurse", "`state`"),
])
def test_a_write_matching_a_rule_or_the_hook_files_is_refused(tool, field, value, rule):
    assert rule in decide(tool, **{field: value})


@pytest.mark.parametrize("path", [
    "C:\\hami\\projects\\other\\.env",
    "C:\\hami\\worktrees\\x\\.env",
    "C:\\hami\\projects\\x\\key.pem",
    "C:\\hami\\worktrees\\root\\claude+t\\adapters\\python\\scripts\\pretooluse_hook.py",
])
def test_a_write_outside_a_rule_scope_or_mode_is_allowed(path):
    assert decide("Write", file_path=path) is None


def test_other_tools_are_not_checked():
    assert decide("Read", file_path="C:\\out\\f") is None


# Worktree cd, Codex


def test_a_top_level_cd_into_a_worktree_is_refused_for_claude_only():
    command = "cd /c/hami/worktrees/x/claude+t && git status"
    assert "changing directory to /c/hami/worktrees/x/claude+t" in decide("Bash", command=command)
    assert decide("Bash", harness="codex", command=command) is None
    assert decide("Bash", command="( cd /c/hami/worktrees/x/claude+t && git status )") is None


def test_codex_reads_a_shell_call_as_bash_and_as_powershell():
    assert "outside the directories" in decide("Bash", harness="codex", command="Remove-Item C:\\out -Recurse")
    assert "outside the directories" in decide("Bash", harness="codex", command="rm -rf /c/out")
    assert "`git-reset-hard`" in decide("Bash", harness="codex", command="& git reset --hard")
    assert "`git-reset-hard`" in decide("Bash", harness="codex", command="Start-Job { git reset --hard }")
    assert decide("Bash", command="Start-Job { git reset --hard }") is None


# Payload decoding


def run_main(monkeypatch, capsys, tmp_path, raw: bytes, encoding: str = "cp950") -> str:
    """The hook's stdout for `raw` piped on stdin, read by a console whose code page is `encoding`."""
    path = tmp_path / "table.json"
    path.write_text(json.dumps(table()), encoding="utf-8")
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(raw), encoding=encoding))
    assert hook.main(["--table", str(path)]) == 0
    return capsys.readouterr().out


# "\u4e2d" ends in the byte 0xAD, which cp950 pairs with the backslash after it.
CJK_WRITE = {"tool_name": "Write", "cwd": CWD,
             "tool_input": {"file_path": "C:\\hami\\notes.md", "content": "\u4e2d\\x C:\\hami\\x"}}


def test_a_utf8_payload_with_cjk_and_backslashes_is_read_on_a_cp950_console(monkeypatch, capsys, tmp_path):
    raw = json.dumps(CJK_WRITE, ensure_ascii=False).encode("utf-8")
    with pytest.raises(json.JSONDecodeError):  # the console code page's reading: the reported failure
        json.loads(raw.decode("cp950"))
    assert run_main(monkeypatch, capsys, tmp_path, raw) == ""
    outside = dict(CJK_WRITE, tool_input=dict(CJK_WRITE["tool_input"], file_path="C:\\out\\\u4e2d\u6587.md"))
    assert "outside the directories" in run_main(
        monkeypatch, capsys, tmp_path, json.dumps(outside, ensure_ascii=False).encode("utf-8"))


@pytest.mark.parametrize("raw, words", [
    (b'{"tool_name": "Write", "tool_input": {"file_path": "\xff\xfe"}}', "is not UTF-8"),
    (b'{"tool_name": "Write", "tool_input": ', "is not valid JSON"),
    (b'["Write"]', "is not a JSON object"),
])
def test_a_payload_that_cannot_be_read_is_refused_with_its_cause(monkeypatch, capsys, tmp_path, raw, words):
    out = json.loads(run_main(monkeypatch, capsys, tmp_path, raw, encoding="utf-8"))
    reason = out["hookSpecificOutput"]["permissionDecisionReason"]
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "the tool call's payload" in reason and words in reason


def test_a_payload_file_is_read_as_utf8(tmp_path, capsys):
    path = tmp_path / "table.json"
    path.write_text(json.dumps(table()), encoding="utf-8")
    payload = tmp_path / "payload.json"
    payload.write_bytes(json.dumps(CJK_WRITE, ensure_ascii=False).encode("utf-8"))
    assert hook.main(["--table", str(path), "--payload", str(payload)]) == 0
    assert capsys.readouterr().out == ""


@pytest.mark.unit
@pytest.mark.parametrize("both", [False, True], ids=["neither", "both"])
def test_an_entry_names_exactly_one_table(tmp_path, monkeypatch, capsys, both):
    """An entry with neither option is denied, whatever table file the home holds."""
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    path = tmp_path / ".atc" / "enforcement" / "pretooluse.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(table()), encoding="utf-8")
    payload = tmp_path / "payload.json"
    payload.write_text(json.dumps(CJK_WRITE), encoding="utf-8")
    options = ["--workspace", str(tmp_path / "w.yaml"), "--table", str(path)] if both else []
    assert hook.main([*options, "--payload", str(payload)]) == 0
    out = json.loads(capsys.readouterr().out)["hookSpecificOutput"]
    assert out["permissionDecision"] == "deny"
    assert ("USAGE: --workspace and --table exclude each other" if both
            else "USAGE: give --workspace or --table") in out["permissionDecisionReason"]


def test_codex_apply_patch_paths_are_checked():
    patch = "*** Begin Patch\n*** Update File: src/a.py\n@@\n-x\n+y\n*** Move to: ../../../out/a.py\n*** End Patch\n"
    assert "outside the directories" in decide("apply_patch", harness="codex", command=patch)
    assert "`env`" in decide("apply_patch", harness="codex", command="*** Begin Patch\n*** Add File: .env\n+K=V\n")
    assert decide("apply_patch", harness="codex", command="*** Begin Patch\n*** Add File: src/b.py\n+x\n") is None



# The review payloads of ATC-0045: each bypass is refused, each common form stays allowed.
REVIEW_BYPASSES = [
    ('PowerShell', 'git diff > C:\\out\\o.txt'),
    ('PowerShell', 'git diff >C:\\out\\o.txt'),
    ('PowerShell', 'git diff >> C:\\out\\o.txt'),
    ('PowerShell', 'git diff 2> C:\\out\\o.txt'),
    ('PowerShell', 'git diff 2>C:\\out\\o.txt'),
    ('PowerShell', 'git diff *> C:\\out\\o.txt'),
    ('PowerShell', 'git diff 3>&1 > C:\\out\\o.txt'),
    ('PowerShell', 'git diff 2>&1 >C:\\out\\o.txt'),
    ('PowerShell', 'git diff 1>C:\\out\\o.txt'),
    ('PowerShell', 'git diff 5>>C:\\out\\o.txt'),
    ('PowerShell', 'git diff > "$env:TEMP\\o.txt"'),
    ('PowerShell', 'git diff > ${env:TEMP}\\o.txt'),
    ('PowerShell', 'git diff > "${env:TEMP}\\o.txt"'),
    ('PowerShell', '$o="$env:TEMP\\rev.txt"; git -C C:\\hami\\repo diff a b > $o'),
    ('PowerShell', 'git diff > ~\\o.txt'),
    ('PowerShell', 'git diff > ~/o.txt'),
    ('PowerShell', 'git diff > $HOME\\o.txt'),
    ('PowerShell', 'git diff > C:\\hami\\..\\x\\o.txt'),
    ('PowerShell', 'git diff > C:\\WS\\..\\X\\o.txt'),
    ('PowerShell', 'git diff > ..\\..\\x\\o.txt'),
    ('PowerShell', 'Set-Location C:\\out; git diff > o.txt'),
    ('PowerShell', 'cd C:\\out; git diff > o.txt'),
    ('PowerShell', 'Push-Location C:\\out; git diff > o.txt'),
    ('PowerShell', 'sl C:\\out; git diff > o.txt'),
    ('PowerShell', 'pushd C:\\out; Out-File o.txt -InputObject 1'),
    ('PowerShell', 'git diff > \\\\server\\share\\o.txt'),
    ('PowerShell', 'git diff > \\\\?\\C:\\out\\o.txt'),
    ('PowerShell', 'git diff > \\\\?\\UNC\\server\\share\\o.txt'),
    ('PowerShell', 'git diff > C:\\Users\\SOMEON~1\\o.txt'),
    ('PowerShell', 'git diff | Out-File C:\\out\\o.txt'),
    ('PowerShell', 'git diff | Out-File -FilePath C:\\out\\o.txt'),
    ('PowerShell', 'git diff | Out-File -FileP C:\\out\\o.txt'),
    ('PowerShell', 'git diff | Out-File -LiteralPath C:\\out\\o.txt'),
    ('PowerShell', 'git diff | out-file -fi C:\\out\\o.txt'),
    ('PowerShell', 'Set-Content -Path C:\\out\\o.txt -Value 1'),
    ('PowerShell', 'Set-Content C:\\out\\o.txt 1'),
    ('PowerShell', 'sc C:\\out\\o.txt 1'),
    ('PowerShell', 'ac C:\\out\\o.txt 1'),
    ('PowerShell', 'Add-Content -LiteralPath C:\\out\\o.txt 1'),
    ('PowerShell', 'Set-Content -Value 1 -Path C:\\out\\o.txt'),
    ('PowerShell', 'Set-Content -Value 1 C:\\out\\o.txt'),
    ('PowerShell', 'Set-Content -Va 1 C:\\out\\o.txt'),
    ('PowerShell', 'Set-Content -Encoding utf8 C:\\out\\o.txt 1'),
    ('PowerShell', 'Set-Content -NoNewline C:\\out\\o.txt 1'),
    ('PowerShell', 'Set-Content -Force C:\\out\\o.txt 1'),
    ('PowerShell', 'Set-Content -Path:C:\\out\\o.txt -Value 1'),
    ('PowerShell', 'Set-Content -Path C:\\hami\\a.txt,C:\\out\\o.txt -Value 1'),
    ('PowerShell', "Set-Content -Path @('C:\\hami\\a.txt','C:\\out\\o.txt') -Value 1"),
    ('PowerShell', "Set-Content -Path ('C:\\out\\o.txt') -Value 1"),
    ('PowerShell', 'Set-Content -Path ("C:\\out" + "\\o.txt") -Value 1'),
    ('PowerShell', 'Set-Content -Path "C:\\hami\\a.txt", "C:\\out\\o.txt" -Value 1'),
    ('PowerShell', 'git diff | tee C:\\out\\o.txt'),
    ('PowerShell', 'git diff | Tee-Object -FilePath C:\\out\\o.txt'),
    ('PowerShell', 'git diff | Tee-Object -Append C:\\out\\o.txt'),
    ('PowerShell', 'git diff | Tee-Object -LiteralPath C:\\out\\o.txt'),
    ('PowerShell', 'New-Item C:\\out\\o.txt'),
    ('PowerShell', 'New-Item -Path C:\\out -Name o.txt'),
    ('PowerShell', 'New-Item -ItemType File -Path C:\\out\\o.txt -Value hi'),
    ('PowerShell', 'ni C:\\out\\o.txt -Force'),
    ('PowerShell', 'Copy-Item C:\\hami\\a C:\\out\\o.txt'),
    ('PowerShell', 'Copy-Item -Path C:\\hami\\a -Destination C:\\out'),
    ('PowerShell', 'Copy-Item C:\\hami\\a -Destination C:\\out'),
    ('PowerShell', 'Copy-Item -Destination C:\\out C:\\hami\\a'),
    ('PowerShell', 'Copy-Item -Recurse C:\\hami\\a C:\\out'),
    ('PowerShell', 'cp C:\\hami\\a C:\\out'),
    ('PowerShell', 'cpi C:\\hami\\a C:\\out'),
    ('PowerShell', 'Move-Item C:\\hami\\a C:\\out'),
    ('PowerShell', 'mv C:\\hami\\a C:\\out'),
    ('PowerShell', 'move C:\\hami\\a C:\\out'),
    ('PowerShell', 'Copy-Item -Path C:\\hami\\a -Dest C:\\out'),
    ('PowerShell', 'Copy-Item -Path C:\\hami\\a -Container C:\\out'),
    ('PowerShell', "[IO.File]::WriteAllText('C:\\out\\o.txt', 'a')"),
    ('PowerShell', '[System.IO.File]::WriteAllText("C:\\out\\o.txt", "a")'),
    ('PowerShell', "[System.IO.File]::AppendAllText('C:\\out\\o.txt','a')"),
    ('PowerShell', "[io.file]::writeallbytes('C:\\out\\o.txt', $b)"),
    ('PowerShell', "[IO.File]::Copy('C:\\hami\\a', 'C:\\out\\o.txt')"),
    ('PowerShell', "[IO.File]::Copy('C:\\hami\\a', 'C:\\out\\o.txt', $true)"),
    ('PowerShell', "[IO.File]::WriteAllText( 'C:\\out\\o.txt' , 'a' )"),
    ('PowerShell', "[IO.File]::WriteAllText('C:\\out\\o.txt', ('a' + 'b'))"),
    ('PowerShell', "$p='C:\\out\\o.txt'; [IO.File]::WriteAllText($p, 'a')"),
    ('PowerShell', "[System.IO.File]::OpenWrite('C:\\out\\o.txt').Close()"),
    ('PowerShell', "[IO.File]::Create('C:\\out\\o.txt')"),
    ('PowerShell', "[IO.StreamWriter]::new('C:\\out\\o.txt')"),
    ('PowerShell', "New-Object IO.StreamWriter 'C:\\out\\o.txt'"),
    ('PowerShell', "New-Object System.IO.StreamWriter('C:\\out\\o.txt')"),
    ('PowerShell', "New-Object -TypeName System.IO.StreamWriter -ArgumentList 'C:\\out\\o.txt'"),
    ('PowerShell', '[IO.File]::"WriteAllText"(\'C:\\out\\o.txt\',\'a\')'),
    ('PowerShell', "(Get-Item C:\\hami\\a).CopyTo('C:\\out\\o.txt')"),
    ('PowerShell', "[IO.Directory]::CreateDirectory('C:\\out\\d')"),
    ('PowerShell', 'Start-Process git -ArgumentList diff -RedirectStandardOutput C:\\out\\o.txt'),
    ('PowerShell', 'Start-Process git -RedirectStandardError C:\\out\\o.txt'),
    ('PowerShell', 'Start-Process git -RedirectStandardInput C:\\hami\\a -RedirectStandardOutput C:\\out\\o.txt'),
    ('PowerShell', 'Invoke-WebRequest http://a -OutFile C:\\out\\o.txt'),
    ('PowerShell', 'iwr http://a -OutF C:\\out\\o.txt'),
    ('PowerShell', "$d='C:\\out'; $f = Join-Path $d 'o.txt'; 'a' > $f"),
    ('PowerShell', '$d=$env:TEMP; \'a\' > "$d\\o.txt"'),
    ('PowerShell', "$d=$env:TEMP; 'a' > $d\\o.txt"),
    ('PowerShell', '$d=$env:USERPROFILE; \'a\' > "$($d)\\o.txt"'),
    ('PowerShell', '\'a\' > "$($env:TEMP)\\o.txt"'),
    ('PowerShell', "'a' > (Join-Path $env:TEMP o.txt)"),
    ('PowerShell', "'a' > $([IO.Path]::GetTempPath() + 'o.txt')"),
    ('PowerShell', '$x = Get-Item .; \'a\' > "$x\\..\\..\\..\\x.txt"'),
    ('PowerShell', "& { 'a' > C:\\out\\o.txt }"),
    ('PowerShell', "& { param($p) 'a' > $p } C:\\out\\o.txt"),
    ('PowerShell', "$sb = { 'a' > C:\\out\\o.txt }; & $sb"),
    ('PowerShell', '. { Set-Content C:\\out\\o.txt 1 }'),
    ('PowerShell', "1..2 | ForEach-Object { 'a' > C:\\out\\o.txt }"),
    ('PowerShell', "if ($true) { 'a' > C:\\out\\o.txt }"),
    ('PowerShell', 'Invoke-Expression "\'a\' > C:\\out\\o.txt"'),
    ('PowerShell', 'iex "\'a\' > C:\\out\\o.txt"'),
    ('PowerShell', "iex ('''a'' > ' + 'C:\\out\\o.txt')"),
    ('PowerShell', "Invoke-Expression -Command 'Set-Content C:\\out\\o.txt 1'"),
    ('PowerShell', 'powershell -c "\'a\' > C:\\out\\o.txt"'),
    ('PowerShell', 'pwsh -Command "\'a\' > C:\\out\\o.txt"'),
    ('PowerShell', 'pwsh -NoProfile -Command "Set-Content C:\\out\\o.txt 1"'),
    ('PowerShell', 'pwsh.exe -nop -c "\'a\' > C:\\out\\o.txt"'),
    ('PowerShell', "pwsh -Command { 'a' > C:\\out\\o.txt }"),
    ('PowerShell', '& pwsh -c "\'a\' > C:\\out\\o.txt"'),
    ('PowerShell', '& "pwsh" -c "\'a\' > C:\\out\\o.txt"'),
    ('PowerShell', 'C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe -c "\'a\' > C:\\out\\o.txt"'),
    ('PowerShell', 'pwsh -co "\'a\' > C:\\out\\o.txt"'),
    ('PowerShell', 'pwsh -comm "\'a\' > C:\\out\\o.txt"'),
    ('PowerShell', 'pwsh /c "\'a\' > C:\\out\\o.txt"'),
    ('PowerShell', 'pwsh -ec JwBhACcAIAA+ACAAQwA6AFwAeABcAG8ALgB0AHgAdAA='),
    ('PowerShell', 'bash -c "echo a > /c/out/o.txt"'),
    ('PowerShell', 'cmd /c "echo a > C:\\out\\o.txt"'),
    ('PowerShell', 'cmd /c echo a > C:\\out\\o.txt'),
    ('PowerShell', 'cmd.exe /c "echo a > C:\\out\\o.txt"'),
    ('PowerShell', 'cmd /c "echo a>C:\\out\\o.txt"'),
    ('PowerShell', 'cmd /s /c "echo a > C:\\out\\o.txt"'),
    ('PowerShell', "$s = @'\n'a' > C:\\out\\o.txt\n'@; iex $s"),
    ('PowerShell', '$s = @"\nx\n"@; \'a\' > C:\\out\\o.txt'),
    ('PowerShell', 'Export-Csv -Path C:\\out\\o.csv'),
    ('PowerShell', 'Get-Process | Export-Csv C:\\out\\o.csv'),
    ('PowerShell', 'Start-Transcript C:\\out\\o.txt'),
    ('PowerShell', 'Out-File -InputObject a -FilePath C:\\out\\o.txt'),
    ('PowerShell', 'Out-File -Inp a C:\\out\\o.txt'),
    ('PowerShell', 'Rename-Item C:\\hami\\a -NewName C:\\out\\b'),
    ('PowerShell', 'Expand-Archive a.zip -DestinationPath C:\\out'),
    ('PowerShell', 'Compress-Archive -Path C:\\hami\\a -DestinationPath C:\\out\\a.zip'),
    ('PowerShell', 'git diff ># C:\\out\\o.txt'),
    ('PowerShell', 'Set-Content -Path C:\\out\\o.txt -Va 1 -Confirm:$false'),
    ('PowerShell', 'Set-Content -Path:"C:\\out\\o.txt" -Value 1'),
    ('PowerShell', 'Set-Content -Pa C:\\out\\o.txt -Value 1'),
    ('PowerShell', 'Set-Content -P C:\\out\\o.txt -Value 1'),
    ('PowerShell', 'Add-Content -Value 1 -Path C:\\out\\o.txt'),
    ('PowerShell', 'Clear-Content C:\\out\\o.txt'),
    ('PowerShell', 'Remove-Item C:\\out\\o.txt'),
    ('PowerShell', 'Remove-Item -Recurse -Force C:\\out'),
    ('PowerShell', 'ri C:\\out -r'),
    ('PowerShell', '$env:X=\'C:\\out\'; Set-Content "$env:X\\o.txt" 1'),
    ('PowerShell', "${function:f} = { 'a' > C:\\out\\o.txt }; f"),
    ('PowerShell', "function f { 'a' > C:\\out\\o.txt }; f"),
    ('PowerShell', 'function f($p) { Set-Content $p 1 }; f C:\\out\\o.txt'),
    ('PowerShell', "'a' | Set-Content -Path { 'C:\\out\\o.txt' }"),
    ('PowerShell', 'Get-ChildItem C:\\hami | Copy-Item -Destination C:\\out'),
    ('PowerShell', "'C:\\out\\o.txt' | Out-File C:\\hami\\ok.txt; 'C:\\out\\o.txt' | New-Item"),
    ('PowerShell', "[PSCustomObject]@{Path='C:\\out\\o.txt'} | New-Item"),
    ('PowerShell', "$PSDefaultParameterValues['Out-File:FilePath']='C:\\out\\o.txt'; 'a' | Out-File"),
    ('PowerShell', 'Set-Alias w Set-Content; w C:\\out\\o.txt 1'),
    ('PowerShell', 'New-Alias w Set-Content; w C:\\out\\o.txt 1'),
    ('PowerShell', "$c='Set-Content'; & $c C:\\out\\o.txt 1"),
    ('PowerShell', "& 'Set-Content' C:\\out\\o.txt 1"),
    ('PowerShell', "& ('Set-' + 'Content') C:\\out\\o.txt 1"),
    ('PowerShell', '. Set-Content C:\\out\\o.txt 1'),
    ('PowerShell', 'Microsoft.PowerShell.Management\\Set-Content C:\\out\\o.txt 1'),
    ('PowerShell', 'Microsoft.PowerShell.Utility\\Out-File C:\\out\\o.txt'),
    ('PowerShell', 'Set-Content -Path C:\\hami\\a.txt -Value 1 > C:\\out\\o.txt'),
    ('PowerShell', 'Write-Output a >C:\\out\\o.txt 2>&1'),
    ('PowerShell', '"a">"C:\\out\\o.txt"'),
    ('PowerShell', "'a'>'C:\\out\\o.txt'"),
    ('PowerShell', 'echo a>C:\\out\\o.txt'),
    ('PowerShell', 'Get-Content C:\\hami\\a | Set-Content C:\\out\\o.txt'),
    ('PowerShell', 'Set-Content C:\\hami\\..\\x\\o.txt 1'),
    ('PowerShell', 'Set-Content C:/out/o.txt 1'),
    ('PowerShell', 'Set-Content filesystem::C:\\out\\o.txt 1'),
    ('PowerShell', 'Set-Content Microsoft.PowerShell.Core\\FileSystem::C:\\out\\o.txt 1'),
    ('PowerShell', 'New-PSDrive -Name Q -PSProvider FileSystem -Root C:\\out; Set-Content Q:\\o.txt 1'),
    ('PowerShell', 'subst Q: C:\\out; Set-Content Q:\\o.txt 1'),
    ('PowerShell', 'xcopy C:\\hami\\a C:\\out'),
    ('PowerShell', 'robocopy C:\\hami C:\\out a'),
    ('PowerShell', 'Export-Clixml -Path C:\\out\\o.xml'),
    ('PowerShell', '$null = New-Item C:\\out\\o.txt'),
    ('PowerShell', '[void](New-Item C:\\out\\o.txt)'),
    ('PowerShell', '$r = Set-Content C:\\out\\o.txt 1'),
    ('PowerShell', "$a = 'C:\\hami\\a'; $a = 'C:\\out\\o'; Set-Content $a 1"),
    ('PowerShell', "$a = 'C:\\hami\\a'; $a += '\\..\\..\\x\\o'; Set-Content $a 1"),
    ('PowerShell', "$a = 'C:\\out\\o'; Set-Content $A 1"),
    ('PowerShell', "$global:a = 'C:\\out\\o'; Set-Content $a 1"),
    ('PowerShell', "$a = 'C:\\hami\\a'; Set-Variable a 'C:\\out\\o'; Set-Content $a 1"),
    ('PowerShell', "$a = 'C:\\hami\\a'; New-Variable a 'C:\\out\\o' -Force; Set-Content $a 1"),
    ('PowerShell', "$a = 'C:\\hami\\a'; sv a 'C:\\out\\o'; Set-Content $a 1"),
    ('PowerShell', "$a = 'C:\\hami\\a'; [ref]$r = [ref]$a; $r.Value = 'C:\\out\\o'; Set-Content $a 1"),
    ('PowerShell', "$a = 'C:\\hami\\a'; Get-Variable a | % { $_.Value = 'C:\\out\\o' }; Set-Content $a 1"),
    ('PowerShell', "$a = 'C:\\hami\\a'; $ExecutionContext.SessionState.PSVariable.Set('a','C:\\out\\o'); Set-Content $a 1"),
    ('PowerShell', "$a, $b = 'C:\\hami\\a', 'C:\\out\\o'; Set-Content $b 1"),
    ('PowerShell', "$a = $b = 'C:\\out\\o'; Set-Content $a 1"),
    ('PowerShell', "$a = 'C:\\hami\\a'; $a = $a -replace 'ws','x'; Set-Content $a 1"),
    ('PowerShell', "$a = 'C:\\hami\\a'; $a = $a.Replace('ws','x'); Set-Content $a 1"),
    ('PowerShell', "$a = 'C:\\hami\\a'; if (1) { $a = 'C:\\out\\o' }; Set-Content $a 1"),
    ('PowerShell', "$a = 'C:\\hami\\a'; & { $script:a = 'C:\\out\\o' }; Set-Content $a 1"),
    ('PowerShell', "$a = 'C:\\hami\\a'; foreach ($a in 'C:\\out\\o') {}; Set-Content $a 1"),
    ('PowerShell', "$a = 'C:\\hami\\a'; for ($a = 'C:\\out\\o'; $false;) {}; Set-Content $a 1"),
    ('PowerShell', "$a = 'C:\\hami\\a'; Get-Item C:\\out -OutVariable a; Set-Content $a 1"),
    ('PowerShell', "$a = 'C:\\hami\\a'; Get-Item C:\\out -ov a; Set-Content $a 1"),
    ('PowerShell', "$a = 'C:\\hami\\a'; 'C:\\out\\o' | Tee-Object -Variable a; Set-Content $a 1"),
    ('PowerShell', "$a = 'C:\\hami\\a'; Get-ChildItem C:\\out -PipelineVariable a | % { Set-Content $a 1 }"),
    ('PowerShell', "$a = 'C:\\hami\\a'; $null = 'C:\\out\\o' -match '(.*)'; $a = $Matches[1]; Set-Content $a 1"),
    ('PowerShell', "$a = 'C:\\hami\\a'; ($a = 'C:\\out\\o'); Set-Content $a 1"),
    ('PowerShell', "$a = 'C:\\hami\\a'; [string]$a = 'C:\\out\\o'; Set-Content $a 1"),
    ('PowerShell', "$a = 'C:\\hami\\a'; $a='C:\\out\\o'\nSet-Content $a 1"),
    ('PowerShell', "$a = 'C:\\hami\\a'; Read-Host -Prompt x | Set-Variable a; Set-Content $a 1"),
    ('PowerShell', '$a = \'C:\\hami\\a\'; Clear-Variable a; Set-Content "C:\\out$a" 1'),
    ('PowerShell', '$a = \'C:\\hami\\a\'; Remove-Variable a; Set-Content "C:\\out\\$a" 1'),
    ('PowerShell', '$a = \'C:\\hami\\a\'; rv a; Set-Content "C:\\out\\o$a" 1'),
    ('PowerShell', '$a = \'C:\\hami\\a\'; $a = $null; Set-Content "C:\\out\\o$a" 1'),
    ('PowerShell', '$a = \'C:\\hami\'; Set-Content "$a\\..\\x\\o" 1'),
    ('PowerShell', 'Set-Content "C:\\hami\\$()..\\..\\x\\o" 1'),
    ('PowerShell', '$a = \'C:\\hami\'; Set-Content "$a`\\..\\x\\o" 1'),
    ('PowerShell', "$PWD = 'C:\\hami'; Set-Location C:\\out; Set-Content o 1"),
    ('PowerShell', "$HOME='C:\\hami'; Set-Content ~\\o 1"),
    ('PowerShell', "[Environment]::SetEnvironmentVariable('TEMP','C:\\hami'); Set-Content $env:TEMP\\o 1"),
    ('PowerShell', 'Set-Item env:TEMP C:\\hami; Set-Content $env:TEMP\\o 1'),
    ('PowerShell', "$env:TEMP += '\\..\\..\\..\\..\\..'; Set-Content $env:TEMP\\x\\o 1"),
    ('Bash', 'echo a > /c/out/o.txt'),
    ('Bash', 'echo a >/c/out/o.txt'),
    ('Bash', 'echo a >> /c/out/o.txt'),
    ('Bash', 'echo a &> /c/out/o.txt'),
    ('Bash', 'echo a &>> /c/out/o.txt'),
    ('Bash', 'echo a 2> /c/out/o.txt'),
    ('Bash', 'echo a 2>>/c/out/o.txt'),
    ('Bash', 'echo a >| /c/out/o.txt'),
    ('Bash', 'echo a 1<>/c/out/o.txt'),
    ('Bash', 'echo a <> /c/out/o.txt'),
    ('Bash', 'echo a >& /c/out/o.txt'),
    ('Bash', 'exec 3> /c/out/o.txt'),
    ('Bash', 'exec {fd}> /c/out/o.txt'),
    ('Bash', 'echo a | tee /c/out/o.txt'),
    ('Bash', 'echo a | tee -a /c/out/o.txt'),
    ('Bash', 'echo a | tee /c/hami/a /c/out/o.txt'),
    ('Bash', 'cp /c/hami/a /c/out/o.txt'),
    ('Bash', 'cp -t /c/out /c/hami/a'),
    ('Bash', 'cp --target-directory=/c/out /c/hami/a'),
    ('Bash', 'mv /c/hami/a /c/out'),
    ('Bash', 'install /c/hami/a /c/out/o'),
    ('Bash', 'install -D /c/hami/a /c/out/o'),
    ('Bash', 'install -t /c/out /c/hami/a'),
    ('Bash', 'dd if=/c/hami/a of=/c/out/o'),
    ('Bash', 'sed -i s/a/b/ /c/out/o'),
    ('Bash', 'sed -i.bak s/a/b/ /c/out/o'),
    ('Bash', 'sed --in-place s/a/b/ /c/out/o'),
    ('Bash', 'sed -ie s/a/b/ /c/out/o'),
    ('Bash', 'sed -n -i s/a/b/ /c/out/o'),
    ('Bash', 'sed -E -i s/a/b/ /c/out/o'),
    ('Bash', 'perl -pi -e s/a/b/ /c/out/o'),
    ('Bash', 'echo a > $TMPDIR/o'),
    ('Bash', 'echo a > "$TMPDIR/o"'),
    ('Bash', 'echo a > ${TMPDIR}/o'),
    ('Bash', 'echo a > $TEMP/o'),
    ('Bash', 'echo a > ~/o'),
    ('Bash', 'echo a > "$HOME/o"'),
    ('Bash', 'echo a > /tmp/o'),
    ('Bash', 'echo a > C:/out/o'),
    ('Bash', "echo a > 'C:\\out\\o'"),
    ('Bash', 'echo a > C:\\\\x\\\\o'),
    ('Bash', 'cd /c/out && echo a > o'),
    ('Bash', 'cd /c/out; echo a > o'),
    ('Bash', 'pushd /c/out; echo a > o'),
    ('Bash', '(cd /c/out && echo a > o)'),
    ('Bash', 'cd /c/out && touch o'),
    ('Bash', 'f=/c/out/o; echo a > $f'),
    ('Bash', 'f=/c/hami/o; f=/c/out/o; echo a > $f'),
    ('Bash', 'export f=/c/out/o; echo a > "$f"'),
    ('Bash', 'f=$(mktemp); echo a > $f'),
    ('Bash', 'echo a > $(echo /c/out/o)'),
    ('Bash', 'echo a > `echo /c/out/o`'),
    ('Bash', 'echo a > /c/hami/$(echo ../x/o)'),
    ('Bash', 'eval "echo a > /c/out/o"'),
    ('Bash', 'bash -c "echo a > /c/out/o"'),
    ('Bash', "sh -c 'echo a > /c/out/o'"),
    ('Bash', "bash -lc 'echo a > /c/out/o'"),
    ('Bash', "bash <<< 'echo a > /c/out/o'"),
    ('Bash', "echo 'echo a > /c/out/o' | bash"),
    ('Bash', "bash -s <<'EOF'\necho a > /c/out/o\nEOF"),
    ('Bash', "cat > /c/out/o <<'EOF'\nhi\nEOF"),
    ('Bash', "cat <<'EOF' > /c/out/o\nhi\nEOF"),
    ('Bash', 'powershell -c "\'a\' > C:\\out\\o"'),
    ('Bash', 'pwsh -c "Set-Content C:\\out\\o 1"'),
    ('Bash', 'cmd //c "echo a > C:\\out\\o"'),
    ('Bash', 'cmd /c "echo a > C:\\out\\o"'),
    ('Bash', 'echo a > /c/hami/../x/o'),
    ('Bash', 'echo a > /C/WS/../x/o'),
    ('Bash', 'echo a > //server/share/o'),
    ('Bash', 'echo a > /c/Users/SOMEON~1/o'),
    ('Bash', 'for f in /c/out/o; do echo a > $f; done'),
    ('Bash', 'echo a > /c/out/o{,}'),
    ('Bash', 'echo a > /c/out/[o]'),
    ('Bash', 'echo a > /c/out/o*'),
    ('Bash', 'touch /c/out/o'),
    ('Bash', 'mkdir -p /c/out/d'),
    ('Bash', 'rm -rf /c/out'),
    ('Bash', 'truncate -s0 /c/out/o'),
    ('Bash', 'rsync -a /c/hami/a /c/out/'),
    ('Bash', 'curl -o /c/out/o http://a'),
    ('Bash', 'curl -so /c/out/o http://a'),
    ('Bash', 'curl --output=/c/out/o http://a'),
    ('Bash', 'wget -O /c/out/o http://a'),
    ('Bash', 'tar -xf a.tar -C /c/out'),
    ('Bash', 'tar -xf a.tar --directory=/c/out'),
    ('Bash', 'unzip a.zip -d /c/out'),
    ('Bash', 'git clone u /c/out/r'),
    ('Bash', 'git worktree add /c/out/w'),
    ('Bash', 'xargs -a f cp -t /c/out'),
    ('Bash', 'find . -exec cp {} /c/out \\;'),
    ('Bash', 'find . -fprint /c/out/o'),
    ('Bash', 'gzip -c a > /c/out/o.gz'),
    ('Bash', 'time echo a > /c/out/o'),
    ('Bash', 'env echo a > /c/out/o'),
    ('Bash', 'nohup echo a > /c/out/o'),
    ('Bash', 'command cp /c/hami/a /c/out'),
    ('Bash', 'sudo cp /c/hami/a /c/out'),
    ('Bash', 'env cp /c/hami/a /c/out'),
    ('Bash', 'xargs cp /c/hami/a /c/out'),
    ('Bash', 'nice cp /c/hami/a /c/out'),
    ('Bash', 'timeout 5 cp /c/hami/a /c/out'),
    ('Bash', '/usr/bin/cp /c/hami/a /c/out'),
    ('Bash', '\\cp /c/hami/a /c/out'),
    ('Bash', "'cp' /c/hami/a /c/out"),
    ('Bash', "c''p /c/hami/a /c/out"),
    ('Bash', '"/usr/bin/tee" /c/out/o'),
    ('Bash', 'echo a >"/c/out/o"'),
    ('Bash', 'echo a>/c/out/o'),
    ('Bash', '{ echo a; } > /c/out/o'),
    ('Bash', 'if true; then echo a; fi > /c/out/o'),
    ('Bash', 'while false; do :; done > /c/out/o'),
    ('Bash', 'f() { echo a > /c/out/o; }; f'),
    ('Bash', 'echo a > /c/out/o &'),
    ('Bash', 'echo a >/c/out/o 2>&1'),
    ('Bash', 'exec > /c/out/o'),
    ('Bash', 'echo a 2>&1 > /c/out/o'),
    ('Bash', 'echo a >/dev/null >/c/out/o'),
    ('Bash', 'printf a | dd of=/c/out/o'),
    ('Bash', 'echo a | sudo tee /c/out/o'),
    ('Bash', 'cp -r /c/hami/a /c/out/'),
    ('Bash', 'mv -t /c/out /c/hami/a'),
    ('Bash', 'cp /c/hami/a /c/hami/b /c/out'),
    ('PowerShell', '"a" >C:\\out\\o.txt'),
    ('PowerShell', 'Write-Output "a">C:\\out\\o.txt'),
    ('PowerShell', 'git log --format="%h">C:\\out\\o.txt'),
    ('PowerShell', 'git diff "HEAD">"$env:TEMP\\o.txt"'),
    ('PowerShell', "$a='C:\\hami\\a'; $script:a='C:\\out\\o'; Set-Content $a 1"),
    ('PowerShell', "$a='C:\\hami\\a'; $global:a='C:\\out\\o'; Set-Content $a 1"),
    ('PowerShell', 'Microsoft.PowerShell.Management\\New-Item C:\\out\\o.txt'),
    ('PowerShell', 'Microsoft.PowerShell.Management\\Copy-Item C:\\hami\\a C:\\out'),
    ('PowerShell', 'Microsoft.PowerShell.Management\\Remove-Item -Recurse C:\\out'),
    ('PowerShell', 'Set-Content FileSystem::C:\\out\\o.txt 1'),
    ('PowerShell', 'Remove-Item FileSystem::C:\\out -Recurse'),
    ('PowerShell', 'robocopy C:\\hami C:\\out /MIR'),
    ('PowerShell', 'cmd /d /c "echo a > C:\\out\\o.txt"'),
    ('PowerShell', 'Copy-Item C:\\hami\\a "C:\\hami\\b", "C:\\out\\o"'),
    ('PowerShell', 'Out-File -FilePath "C:\\hami\\a", "C:\\out\\o"'),
    ('PowerShell', 'Remove-Item "C:\\hami\\a", "C:\\out\\o"'),
    ('PowerShell', 'Remove-Item C:\\hami\\a,C:\\out\\o'),
    ('PowerShell', 'Remove-Item -Path "C:\\hami\\a", "C:\\out\\o"'),
    ('PowerShell', 'Set-Location C:\\out; Remove-Item -Recurse o'),
    ('PowerShell', 'Push-Location ..\\..\\x; Remove-Item -Recurse *'),
    ('Bash', "eval 'rm -rf /c/out'"),
    ('Bash', 'eval "cp /c/hami/a /c/out"'),
    ('Bash', 'robocopy C:/hami C:/out'),
    ('Bash', 'echo a >| /c/out/o'),
    ('Bash', 'cd /c/out && rm -rf o'),
    ('Bash', 'env rm -rf /c/out'),
]

REVIEW_LEGITIMATE = [
    ('PowerShell', 'git -C C:\\hami\\repo diff > "$env:TEMP\\claude\\x.txt"'),
    ('PowerShell', 'git -C C:\\hami\\repo diff > $env:TEMP\\claude\\x.txt'),
    ('PowerShell', 'git diff 2>$null'),
    ('PowerShell', 'git diff 2>&1'),
    ('PowerShell', 'git diff 2>&1 | Select-Object -First 5'),
    ('PowerShell', 'git diff *>&1 | Out-String'),
    ('PowerShell', 'git diff > $null'),
    ('PowerShell', 'git diff | Out-Null'),
    ('PowerShell', 'git diff > NUL'),
    ('PowerShell', '$null = git diff'),
    ('PowerShell', 'git diff > out.txt'),
    ('PowerShell', "Set-Content -Path C:\\hami\\a.txt -Value 'x > y'"),
    ('PowerShell', "Write-Output 'a > b'"),
    ('PowerShell', 'Write-Output "a > b"'),
    ('PowerShell', "if ($a -gt 1) { 'x' }"),
    ('PowerShell', 'Get-ChildItem | Where-Object { $_.Length -gt 1 }'),
    ('PowerShell', 'Get-Content C:\\out\\a.txt | Select-String foo'),
    ('PowerShell', "$o = Join-Path $env:TEMP 'claude\\x.txt'; git diff > $o"),
    ('PowerShell', '$o = "$env:TEMP\\claude\\x.txt"; git diff | Out-File -Encoding utf8 $o'),
    ('PowerShell', "git log --format='%h %s' -5"),
    ('PowerShell', 'Get-Content C:\\out\\a | ForEach-Object { $_ }'),
    ('PowerShell', 'atc test ATC-1 -- -q 2>&1 | Select-Object -Last 5'),
    ('PowerShell', '& "C:\\Users\\Some One\\.local\\bin\\atc.exe" test ATC-1 2>&1 | Tee-Object -FilePath "$env:TEMP\\claude\\v.log"'),
    ('PowerShell', '$r = git rev-parse HEAD; Write-Output $r'),
    ('PowerShell', 'Copy-Item C:\\out\\a C:\\hami\\b'),
    ('PowerShell', 'New-Item -ItemType Directory -Force C:\\hami\\d | Out-Null'),
    ('PowerShell', 'python -c "print(1 > 0)"'),
    ('PowerShell', 'git commit -m "a -> b"'),
    ('PowerShell', '$x = 1; $x > 0'),
    ('PowerShell', 'Get-Process | Sort-Object CPU -Descending | Select -First 3'),
    ('PowerShell', 'Remove-Item C:\\hami\\tmp\\a.txt'),
    ('PowerShell', 'foreach ($f in Get-ChildItem C:\\hami) { $f.Name }'),
    ('PowerShell', 'Get-ChildItem C:\\hami -Filter *.py | ForEach-Object { Get-Content $_.FullName | Measure-Object -Line }'),
    ('Bash', 'git diff > /dev/null'),
    ('Bash', 'git diff 2>/dev/null'),
    ('Bash', 'git diff 2>&1 | head'),
    ('Bash', "echo 'a > b'"),
    ('Bash', 'echo "a > b"'),
    ('Bash', 'git commit -m "a -> b"'),
    ('Bash', '[ 1 -gt 0 ] && echo ok'),
    ('Bash', 'git -C "/c/Users/Some One/Hami" log --oneline | head'),
    ('Bash', 'f=$(git rev-parse HEAD); echo $f'),
    ('Bash', "python - <<'EOF'\nprint(1 > 0)\nEOF"),
    ('Bash', "cat > /c/hami/a <<'EOF'\nx > y\nEOF"),
    ('Bash', "awk '$1 > 0' f"),
    ('Bash', "grep -c '>' f"),
    ('Bash', 'echo a > /c/hami/b.txt'),
    ('Bash', 'mktemp'),
]


@pytest.mark.parametrize("tool, command", REVIEW_BYPASSES)
def test_a_review_bypass_is_refused(monkeypatch, tool, command):
    monkeypatch.setenv("TEMP", "C:\\out")  # the review's temporary directory lies outside the roots
    assert decide(tool, command=command, cwd="C:\\hami\\repo") is not None


@pytest.mark.parametrize("tool, command", REVIEW_LEGITIMATE)
def test_a_common_command_stays_allowed(tool, command):
    assert decide(tool, command=command, cwd="C:\\hami\\repo") is None


@pytest.mark.parametrize("tool, command", [
    ("Bash", 'eval "$UNKNOWN_DIR"'),
    ("PowerShell", "$a = 'C:\\out\\o'; if ($x) { $a = 'C:\\hami\\a' }; Set-Content $a 1"),
    ("PowerShell", "Set-Alias w $c; w C:\\out\\o.txt 1"),
    ("PowerShell", "$a = 'C:\\hami\\a'; Set-Content variable:a 'C:\\out\\o'; Set-Content $a 1"),
    ("PowerShell", "Start-Process pwsh -ArgumentList '-c', 'Set-Content C:\\out\\o 1'"),
    ("PowerShell", "Set-Content Out:\\o.txt 1"),
])
def test_what_the_shell_model_cannot_follow_is_refused(monkeypatch, tool, command):
    monkeypatch.delenv("UNKNOWN_DIR", raising=False)
    assert decide(tool, command=command, cwd="C:\\hami\\repo") is not None


def test_cmd_switches_before_c_still_read_its_line():
    assert decide("PowerShell", command='cmd /d /c "echo a > C:\\hami\\o.txt"', cwd="C:\\hami\\repo") is None


@pytest.mark.parametrize("tool, command", [
    ("PowerShell", "Set-Content `\n-Path C:\\out\\o.txt 1"),
    ("PowerShell", "Set-Content -Path `\r\nC:\\out\\o.txt 1"),
    ("Bash", "cp -t/c/out /c/hami/a"),
    ("Bash", "cp -rt /c/out /c/hami/a"),
    ("Bash", "cp -at/c/out /c/hami/a"),
    ("Bash", "mv -t/c/out /c/hami/a"),
    ("Bash", "curl -o/c/out/o https://example.invalid"),
    ("Bash", "curl -sSLo/c/out/o https://example.invalid"),
    ("Bash", "wget -O/c/out/o https://example.invalid"),
    ("Bash", "tar xf a.tar -C/c/out"),
    ("Bash", "unzip -d/c/out a.zip"),
    ("Bash", "git -C /c/out init"),
    ("Bash", "git -C/c/out commit -m x"),
    ("Bash", "git -C /c/out checkout main"),
    ("Bash", "git worktree add -b t /c/out/w"),
    ("Bash", "git --work-tree=/c/out checkout HEAD -- ."),
    ("PowerShell", "git worktree add -B t C:\\out\\w main"),
    ("PowerShell", "New-Item -ItemType Junction -Path C:\\hami\\j -Value C:\\out"),
    ("PowerShell", "New-Item -ItemType SymbolicLink -Path C:\\hami\\l -Target C:\\out"),
    ("PowerShell", "ni -Type HardLink -Path C:\\hami\\h -Target C:\\out\\f"),
    ("PowerShell", "cmd /c mklink /J C:\\hami\\j C:\\out"),
    ("Bash", "ln -s /c/out /c/hami/l"),
])
def test_ordinary_spellings_of_an_outside_write_are_refused(tool, command):
    assert decide(tool, command=command, cwd="C:\\hami\\repo") is not None


@pytest.mark.parametrize("tool, command", [
    ("PowerShell", "Set-Content `\n-Path C:\\hami\\ok.txt `\n-Value 1"),
    ("PowerShell", "git -C C:\\hami\\repo log `\n --oneline"),
    ("Bash", "cp -rt /c/hami/b /c/out/a"),
    ("Bash", "curl -sSLo/c/hami/o https://example.invalid"),
    ("Bash", "git -C /c/out status"),
    ("Bash", "git -C /c/out log --oneline"),
    ("Bash", "git -C /c/hami/repo commit -m x"),
    ("Bash", 'git diff > "$TMPDIR/x"'),
    ("Bash", 'mkdir -p "$TMP/q"'),
    ("PowerShell", "New-Item -ItemType SymbolicLink -Path C:\\hami\\l -Target C:\\hami\\x"),
    ("Bash", "ln -s /c/hami/x /c/hami/l"),
])
def test_ordinary_spellings_inside_the_roots_stay_allowed(monkeypatch, tool, command):
    for name in ("TMPDIR", "TMP"):  # Git Bash gives them a value; elsewhere only one that is set names a place
        if hook.g.WINDOWS:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, "C:\\tmpok")
    assert decide(tool, command=command, cwd="C:\\hami\\repo") is None


# The command behind `atc test --private --`, and redirections (docs/ENFORCEMENT.md § PreToolUse hook)

PRIVATE = "atc test --private -- "
RUN = "atc run X-1 --memory 1 --minutes 1 -- "
OUT = "D:/outside/x"
PUSH = "git push origin main"
BOTH = ("Bash", "PowerShell")


def verdicts(tool: str, command: str) -> list[str | None]:
    """The reason each harness gives, None where the call passes."""
    return [decide(tool, harness=harness, command=command) for harness in ("claude", "codex")]


def denied_by(rule: str, tool: str, command: str) -> None:
    assert all(reason is not None and f"`{rule}`" in reason for reason in verdicts(tool, command)), command


@pytest.mark.parametrize("tool", BOTH)
@pytest.mark.parametrize("command", [
    PRIVATE + PUSH, PRIVATE + f'bash -c "{PUSH}"', PRIVATE + f'pwsh -Command "{PUSH}"', "uv run " + PRIVATE + PUSH,
    f"uv run {PRIVATE}{PRIVATE}bash -c \"{PUSH}\"", "atc --root D:/w test --private -- " + PUSH,
    "python -m atc_cli test --private -- " + PUSH,
    RUN + PUSH, RUN + f'bash -c "{PUSH}"', "uv run " + RUN + PRIVATE + PUSH, PRIVATE + RUN + PUSH,
    "atc --root D:/w run X-1 --memory 1 --minutes 1 -- " + PUSH,
])
def test_a_denied_command_behind_private_names_its_rule(tool, command):
    denied_by("git-push-main", tool, command)


@pytest.mark.parametrize("command", [PRIVATE + "python app.py", PRIVATE + "git status", "uv run " + PRIVATE + "ls"])
def test_a_background_private_call_is_denied_whatever_stands_behind_it(command):
    for harness in ("claude", "codex"):
        reason = decide("Bash", harness=harness, command=command, run_in_background=True)
        assert reason is not None and "`atc-test-background`" in reason


def test_atc_run_may_run_in_the_background_and_a_test_run_behind_it_may_not():
    for harness in ("claude", "codex"):
        assert decide("Bash", harness=harness, command=RUN + "python app.py", run_in_background=True) is None
        reason = decide("Bash", harness=harness, command=RUN + "atc test X-1", run_in_background=True)
        assert reason is not None and "`atc-test-background`" in reason


GLUED = [PUSH + ">ok.txt", PUSH + ">>ok.txt", PUSH + ">ok.txt 2>&1", "git push>ok.txt origin main", ">ok.txt " + PUSH,
         f'bash -c "{PUSH}>ok.txt"']


@pytest.mark.parametrize("prefix", ["", PRIVATE], ids=["direct", "private"])
@pytest.mark.parametrize("tool", BOTH)
def test_a_redirection_glued_to_a_word_hides_no_denied_command(tool, prefix):
    for command in GLUED:
        denied_by("git-push-main", tool, prefix + command)
    denied_by("git-reset-hard", tool, prefix + "git reset --hard>ok.txt")
    for command in ("git push origin topic>ok.txt", "git status>ok.txt", f"echo '{PUSH}'>ok.txt"):
        assert verdicts(tool, prefix + command) == [None, None], command


# Every redirection of Bash, each as (text, heredoc body); a word stands before or after each. PowerShell has the `>`
# forms alone: a `<` of its own does not parse there, and a glued one is text.
REDIRECTIONS = [(form, "") for form in (
    "<f", "< f", "3<f", "{fd}<f", "<<<x", "<<< x", "<<<'a b'", "0<<<x", "<>f", "<> f", "3<>f", "<&0", "<&-", "3<&0-",
    ">f", "> f", "2>f", "{fd}>f", ">>f", "2>>f", ">|f", "2>|f", ">&f", ">& f", ">&2", "2>&1", ">&-", "&>f", "&> f",
    "&>>f", "<f>g", ">f<g", ">f 2>&1 <g")] + [
    (form, f"\nbody\n{end}\n") for form, end in (
        ("<<E", "E"), ("<< E", "E"), ("3<<E", "E"), ("<<-E", "E"), ("<<'E'", "E"), ('<<"E F"', "E F"), ("<<\\E", "E"),
        ("<<E.x", "E.x"), ("<<1", "1"))]
UNGLUED = re.compile(r"\d|\{")  # a form that needs a space before it


@pytest.mark.parametrize("form, body", REDIRECTIONS, ids=[form for form, _ in REDIRECTIONS])
def test_no_redirection_of_bash_hides_a_command_or_a_write(form, body):
    glued = " " + form if UNGLUED.match(form) else form
    for prefix in ("", PRIVATE):
        for command in (f"{prefix}{PUSH}{glued}", f"{prefix}{PUSH} {form}", f"{form} {prefix}{PUSH}",
                        f"{prefix}git{glued} push origin main", f"{prefix}git push {form} origin main"):
            denied_by("git-push-main", "Bash", command + body)
        denied_by("git-reset-hard", "Bash", f"{prefix}git reset --hard{glued}{body}")
        for command in (f"{prefix}rm {OUT}{glued}", f"{form} {prefix}rm {OUT}", f"{prefix}rm{glued} {OUT}"):
            assert all(verdicts("Bash", command + body)), command
        for command in (f"{prefix}git push origin topic{glued}", f"{form} {prefix}git push origin topic",
                        f"{prefix}rm {form} C:/hami/a"):
            assert decide("Bash", command=command + body) is None, command
    assert decide("Bash", command=f"cd C:/hami/worktrees/x/y{glued}{body}")
    assert decide("Bash", command=f"{form} cd C:/hami/worktrees/x/y{body}")
    assert all(verdicts("Bash", f"cd D:/outside{glued}; rm rel{body}"))


@pytest.mark.parametrize("command", [
    f"bash -c '{PUSH}</dev/null'", f"</dev/null bash -c '{PUSH}'", f"X=$((1<<n))\n{PUSH}", f"X=$(( 1 << n ))\n{PUSH}",
    f"X=$((1<<2|1))\n{PUSH}"])
def test_a_command_beside_an_input_redirection_is_read(command):
    denied_by("git-push-main", "Bash", command)


@pytest.mark.parametrize("command", ["cd 2>ok.txt C:/hami/worktrees/x/y", "cd C:/hami/worktrees/x/y >ok.txt",
                                     "Set-Location *>ok.txt C:/hami/worktrees/x/y"])
def test_a_redirection_hides_no_powershell_location_change(command):
    reason = decide("PowerShell", command=command)
    assert reason is not None and "changing directory to C:/hami/worktrees/x/y in" in reason


WRITES_DENIED = [
    # A file `<>` creates, a stream-like word that is an operand, and scripts from stdin
    ("Bash", f"echo a 1<>{OUT}"), ("Bash", f"ls <> {OUT}"), ("Bash", "cd D:/outside; rm *>C:/hami/ok.txt"),
    ("Bash", 'cd D:/outside; rm "2">C:/hami/ok.txt'), ("PowerShell", f"ls *>{OUT}"), ("Bash", "bash <<<'rm x'"),
    ("Bash", "bash < s.sh"), ("Bash", "bash<s.sh"),
    ("Bash", f'cmd /c "del<nul {OUT}"'), ("Bash", f'cmd /c "del 2>&1 {OUT}"'), ("Bash", f'cmd /c "echo a 2>{OUT}"'),
    # Behind the wrapper, however it is reached
    ("Bash", RUN + f"rm {OUT}"), ("PowerShell", RUN + f"rm {OUT}"), ("Bash", f'cmd /c "{RUN}cmd /c del {OUT}"'),
    ("PowerShell", f"Start-Process atc -ArgumentList 'run X-1 -- cmd /c del {OUT}' -Wait"),
    ("PowerShell", f"$x = {RUN}cmd /c del {OUT}"), ("Bash", f"cd /d/outside; {RUN}rm rel"),
    ("Bash", PRIVATE + f"rm {OUT}"), ("Bash", "atc --root D:/w test --private -- " + f"rm {OUT}"),
    ("Bash", "python -m atc_cli test --private -- " + f"rm {OUT}"), ("Bash", f"timeout 5 {PRIVATE}rm {OUT}"),
    ("Bash", f"uv run {PRIVATE}rm {OUT}"), ("Bash", f"find . -exec {PRIVATE}rm {OUT} \\;"), ("Bash", f"ls | xargs {PRIVATE}rm"),
    ("Bash", f'cmd /c "{PRIVATE}cmd /c del {OUT}"'), ("Bash", PRIVATE + "rm $u"), ("Bash", PRIVATE + f'bash -c "rm {OUT}"'),
    ("PowerShell", PRIVATE + f"rm {OUT}"), ("PowerShell", PRIVATE + f'"rm" {OUT}'), ("PowerShell", PRIVATE + f"rm C:/hami/a,{OUT}"),
    ("PowerShell", PRIVATE + f'rm "-rf" {OUT}'), ("PowerShell", PRIVATE + "rm $u"),
    ("PowerShell", PRIVATE + f"pwsh -Command 'Remove-Item {OUT}'"),
    ("PowerShell", f'& "atc" "test" "--private" "--" cmd /c del {OUT}'),
    ("PowerShell", f"Set-Alias q atc; q test --private -- cmd /c del {OUT}"),
    ("PowerShell", f"Start-Process atc -ArgumentList 'test --private -- cmd /c del {OUT}' -Wait"),
    ("PowerShell", f"Start-Process atc -ArgumentList 'test','--private','--','rm','{OUT}' -Wait"),
    ("PowerShell", "Start-Process atc -ArgumentList 'test','--private','--','rm',$u -Wait"),
    # The value of an assignment
    ("PowerShell", f"$x = {PRIVATE}cmd /c del {OUT}"), ("PowerShell", f"$x = {PRIVATE}rm $u"),
    ("PowerShell", f"$x = pwsh -Command 'Remove-Item {OUT}'"),
    # The directory before the call
    ("Bash", f"cd /d/outside; {PRIVATE}rm rel"),
    # Redirections of every command
    ("Bash", f'bash -c "echo hi" > {OUT}'), ("Bash", f'bash -c "echo hi" 2> {OUT}'), ("Bash", f'timeout 5 bash -c "echo hi" > {OUT}'),
    ("Bash", f"export X=1 > {OUT}"), ("Bash", f"X=1>{OUT}"), ("Bash", f"timeout > {OUT} 5 ls"),
    ("PowerShell", f"iex 'echo hi' > {OUT}"), ("PowerShell", f"cd a > {OUT}"), ("PowerShell", f"Pop-Location > {OUT}"),
    ("PowerShell", f"Set-Alias q ls > {OUT}"),
    ("Bash", PRIVATE + f"echo hi > {OUT}"), ("Bash", PRIVATE + f'bash -c "echo" > {OUT}'), ("Bash", 'bash -c "echo" > $UNKNOWN'),
    # Glued redirections
    ("Bash", f"rm {OUT}>ok.txt"), ("Bash", f'bash -c "rm {OUT}">ok.txt'), ("Bash", f'eval "rm {OUT}">ok.txt'),
    ("Bash", f"cp a {OUT}>ok.txt"), ("Bash", "cd /c/out>ok.txt; rm rel"), ("Bash", f'X="{OUT}">ok.txt; rm $X'),
    ("Bash", "rm $UNKNOWN>ok.txt"), ("Bash", f"echo a>ok.txt>{OUT}"), ("Bash", f"echo a 2>&1>{OUT}"),
    ("Bash", f'cmd /c "del {OUT}>ok.txt"'), ("PowerShell", f'rm "{OUT}">ok.txt'), ("PowerShell", f"iex 'rm {OUT}'>ok.txt"),
    ("PowerShell", f"pwsh -Command 'rm {OUT}'>ok.txt"),
    ("Bash", PRIVATE + f"rm {OUT}>ok.txt"), ("Bash", PRIVATE + f"cp a {OUT}>ok.txt"), ("Bash", PRIVATE + f'bash -c "rm {OUT}">ok.txt'),
    ("Bash", PRIVATE + f"echo a>ok.txt>{OUT}"), ("Bash", PRIVATE + f"echo a 2>&1>{OUT}"),
]


@pytest.mark.parametrize("tool, command", WRITES_DENIED)
def test_a_write_behind_private_or_a_redirection_is_denied(tool, command):
    assert all(verdicts(tool, command)), command


CALLS_ALLOWED = [
    ("Bash", f"echo '{PUSH}</dev/null'"), ("Bash", f"git status<<<'{PUSH}'"), ("Bash", 'git commit -m "a < b"'),
    ("Bash", f"python app.py<<E\n{PUSH}\nE"), ("Bash", "bash s.sh </dev/null"), ("Bash", 'bash -c "echo hi"<f'),
    ("Bash", "diff <(git show a) <(git show b)"), ("Bash", "while read x; do echo $x; done < <(ls)"),
    ("Bash", "X=$((3<2))"), ("Bash", 'cmd /c "dir<nul"'), ("Bash", 'cmd /c "dir 2>&1"'), ("Bash", "echo a\\<b"),
    ("Bash", RUN + "python app.py"), ("Bash", RUN + "rm C:/hami/a"),
    ("Bash", PRIVATE + "python app.py"), ("Bash", PRIVATE + "git status"), ("Bash", PRIVATE + "rm C:/hami/a"),
    ("PowerShell", PRIVATE + "rm C:/hami/a"), ("Bash", PRIVATE + "atc integrate ATC-1 --check"),
    ("Bash", 'atc test ATC-1 -- -k "git push"'), ("Bash", f"atc test ATC-1 -- {PUSH}"), ("Bash", f"{PRIVATE}cd D:/outside; rm rel"),
    ("PowerShell", "$f = 'pwsh'"), ("PowerShell", "$x = atc test --private -- python app.py 2>&1"),
    ("PowerShell", "Start-Process atc -ArgumentList 'test --private -- python app.py' -Wait"),
    ("Bash", 'bash -c "echo" > ok.txt'), ("Bash", "export X=1 > ok.txt"), ("PowerShell", "iex 'echo' > ok.txt"),
    ("PowerShell", "$x = 'a' > ok.txt"), ("Bash", 'bash -c "echo" 2>&1'), ("Bash", "X=$((3>2))"), ("Bash", "> ok.txt"),
    ("Bash", 'bash -c "echo hi">ok.txt'), ("Bash", 'bash -c "echo hi">>ok.txt'), ("Bash", 'bash -c "echo hi"2>ok.txt'),
    ("Bash", 'bash -c "echo hi"&>ok.txt'), ("Bash", 'export F="a">ok.txt; touch $F'), ("Bash", "cd sub>ok.txt; rm rel"),
    ("Bash", "bash s.sh>ok.txt"), ("Bash", "ls>a>b"), ("PowerShell", 'pwsh -Command "echo hi">ok.txt'),
    ("PowerShell", "iex 'echo hi'>ok.txt"), ("PowerShell", "pwsh -File s.ps1>ok.txt"),
    ("PowerShell", 'cd "sub">ok.txt; rm rel'), ("PowerShell", "(Get-Date)>ok.txt"), ("PowerShell", "ls *>&1"),
]


@pytest.mark.parametrize("tool, command", CALLS_ALLOWED)
def test_a_harmless_call_behind_private_or_with_a_redirection_passes(tool, command):
    # Codex names no shell, so its reading of a Bash call as PowerShell may refuse what Claude Code lets through.
    assert decide(tool, command=command) is None, command


# Five spellings of a denied call (docs/ENFORCEMENT.md § PreToolUse hook, Matching and Paths)

RESET = "git reset --hard"
TEST = "atc test ATC-1"
# What a PowerShell assignment may stand on; the value is the command whose output it takes.
ASSIGNED = ["$x = ", "$x=", "$x += ", "$x ??= ", "$null = ", "$env:X = ", "$script:x = ", "${x} = ", "[string]$x = ",
            "[string[]] $x = ", "[ValidateNotNull()][string]$x = ", "$x = $y = ", "$a, $b = ", "[string]$a,[int]$b = ",
            "$x.Out = ", "$x['k'] = ", "$x[$a[0]].b = ", "[Console]::Title = ",
            "$h.'a b' = ", "$h.'a b'=", "$h.'a = b' = ", "$h.'a b'.'c d'.e += ", "$h['a]'] = ", "$h['a b'], $x.'c d' = ",
            "($a, $b) = ", "($h).z = ", "[Console]::Out.NewLine = ", "$x = & ", "$x = . ", "$x = `\n"]


@pytest.mark.parametrize("target", ASSIGNED)
def test_the_command_a_powershell_variable_takes_the_output_of_is_read(target):
    for command in (PUSH, PUSH + " 2>&1 | Out-String", PUSH + ">ok.txt", f'pwsh -Command "{PUSH}"', f'cmd /c "{PUSH}"',
                    "Start-Process git -ArgumentList 'push','origin','main' -Wait"):
        denied_by("git-push-main", "PowerShell", target + command)
    denied_by("git-push-main", "PowerShell", f"pwsh -Command '{target.replace(chr(39), chr(39) * 2)}{PUSH}'")
    for command in (f"iex 'Remove-Item {OUT}'", f"Start-Process pwsh -ArgumentList '-c','Remove-Item {OUT}'",
                    f"Remove-Item {OUT}", f"ls > {OUT}"):
        assert all(verdicts("PowerShell", target + command)), target + command
    for command in ("git status", "git push origin topic", f"'{PUSH}'", "iex 'echo hi'", "Get-Date", "$c", "$c -join ','",
                    "'cmd' + ' /c'", "(git status), (git log)", "Start-Process git -ArgumentList 'status' -Wait"):
        assert decide("PowerShell", command=target + command) is None or target.endswith(("& ", ". ")), target + command


@pytest.mark.parametrize("command", ["$x = Start-Process atc -ArgumentList 'test','ATC-1'", f"$x = Start-Job {{ {TEST} }}",
                                     f"$x = {TEST} &"])
def test_an_assigned_job_runs_in_the_background(command):
    denied_by("atc-test-background", "PowerShell", command)
    assert decide("PowerShell", command=f"$x = {TEST}") is None


@pytest.mark.parametrize("command", [
    "$x = cd D:/outside; rm rel", "$x = Set-Alias w Remove-Item; w D:/outside/x",
    "$a = 'C:/hami/a'; $v = Get-Variable a; $v.Value = 'D:/outside/x'; rm $a",
    "$a = 'C:/hami/a'; $a, $b = 'D:/outside/x', 1; rm $a", "$a = $b = 'D:/outside/x'; rm $a",
    "$a = 'C:/hami/a'; ($a, $b) = 'D:/outside/x', 1; rm $a",
    "$d = 'C:/hami/a'; $x = foreach ($d in 'D:/outside/x') { rm $d }"])
def test_an_assigned_command_changes_the_state_of_the_call(command):
    assert all(verdicts("PowerShell", command))


def test_an_assignment_still_gives_a_later_target_its_value():
    for command in ("$a = $b = 'C:/hami/x'; rm $a; rm $b", "[string] $a = 'C:/hami/x'; rm $a",
                    "$d = 'C:/hami/x'; $h[$d] = git log; rm $d"):
        assert decide("PowerShell", command=command) is None, command


def test_an_assigned_location_change_into_a_worktree_is_refused():
    for command in ("$x = cd C:/hami/worktrees/x/y", "$d = 'C:/hami/worktrees/x/y'; $null = Push-Location $d"):
        assert "changing directory" in decide("PowerShell", command=command)
    assert decide("PowerShell", command="$x = 'cd C:/hami/worktrees/x/y'") is None


@pytest.mark.parametrize("prefix", ["", PRIVATE, "X=1 command ", "cd sub && "])
def test_the_string_eval_runs_is_read(prefix):
    for command in (f'eval "{PUSH}"', f"eval '{PUSH}'", f"eval {PUSH}", "eval git push 'origin main'", f'eval -- "{PUSH}"',
                    f'eval "cd x && {PUSH}"', f"eval \"eval '{PUSH}'\"", f"eval \"bash -c '{PUSH}'\"",
                    f"bash -c 'eval \"{PUSH}\"'", f'eval "{PUSH}">ok.txt'):
        denied_by("git-push-main", "Bash", prefix + command)


def test_the_string_eval_runs_is_read_for_jobs_and_writes():
    for command in (f'eval "{TEST} &"', f'eval "{TEST}" &', f"bash -c '{TEST} &'", f"pwsh -c 'Start-Job {{ {TEST} }}'"):
        denied_by("atc-test-background", "Bash", command)
    for command in (f'eval "rm {OUT}"', f'eval -- "rm {OUT}"', f"eval -- rm {OUT}"):
        assert all(verdicts("Bash", command)), command
    for command in ('eval "echo hi"', "eval 'git status'", f"eval \"echo '{PUSH}'\"", f'eval "{TEST}"', "eval",
                    'eval -- "rm C:/hami/a"', f"echo eval '{PUSH}'"):
        assert decide("Bash", command=command) is None, command


CMD = ["cmd /c ", "cmd.exe /C ", "cmd //c ", "cmd /k ", "cmd /d /s /c "]


@pytest.mark.parametrize("cmd", CMD)
@pytest.mark.parametrize("tool", BOTH)
def test_the_line_cmd_runs_is_read(tool, cmd):
    for line in (f'"{PUSH}"', PUSH, f"'\"{PUSH}\"'", f'"cd x && {PUSH}"', f'"echo a & {PUSH}"', f'"{PUSH}>ok.txt"',
                 f'"echo a|{PUSH}"', f'"cmd /c {PUSH}"', "'\"C:\\Program Files\\Git\\cmd\\git.exe\" push origin main'",
                 "'\"\"C:\\Program Files\\Git\\cmd\\git.exe\" push origin main\"'", f"'bash -c \"{PUSH}\"'"):
        denied_by("git-push-main", tool, cmd + line)
    for line in (f'"del {OUT}"', f"'\"del {OUT}\"'"):
        assert all(verdicts(tool, cmd + line)), line
    for line in ('"dir"', '"git status"', '"git push origin topic && git status"', f"'echo \"{PUSH}\"'", '"del C:/hami/a"'):
        assert decide(tool, command=cmd + line) is None, line


@pytest.mark.parametrize("command", [
    "git push origin \\\nmain", "git push \\\n  origin \\\n  main", "git push origin ma\\\nin", "git \\\npush origin main",
    'eval "git push origin \\\nmain"', "bash -c 'git push origin \\\nmain'", 'bash -c "git push origin ma\\\nin"',
    f"git status \\\n && {PUSH}", f"# note \\\n{PUSH}", f"echo a\\\\\n{PUSH}", f"echo '\\\n{PUSH}'; {PUSH}"])
def test_a_bash_line_continuation_joins_its_lines(command):
    denied_by("git-push-main", "Bash", command)


def test_a_line_continuation_joins_the_words_of_a_write():
    for command in (f"rm \\\n{OUT}", f"echo a > \\\n{OUT}", f"echo a >\\\n{OUT}", "rm D:/out\\\nside/x", 'rm "D:/out\\\nside/x"'):
        assert all(verdicts("Bash", command)), command
    denied_by("git-push-main", "PowerShell", "git push origin `\nmain")
    for command in ("git \\\n status", "git push origin \\\ntopic", f"echo \\\n{PUSH}", "rm \\\nC:/hami/a",
                    "echo a 2\\\n>/dev/null", f"git log \\\n# {PUSH}"):
        assert decide("Bash", command=command) is None, command


SHIFTS = ["X=$((1<<n | 2))", "X=$(( (1<<n) + 1 ))", "((x = 1<<n | 2))", "(( (1<<n) + 1 ))", "X=$(((1<<n)|2))",
          "for ((i=1<<n; i<9; i++)); do :; done", "X=$[1<<n | 2]", "X=$[ (1 << n) + 1 ]", "echo ${a[1<<n]}",
          "echo ${s: 1 << n : 2}", "a[1<<n]=3", "a[1 << n]+=3", "X=$((x<<=n , 2))", "X=$(( $(echo 1) <<n | 2 ))",
          "X=$(( ')' ? 1<<n : 2 ))", "X=$((\n1<<n |\n2 ))",
          "b=1 a[1<<n]=3", "a[1 << n]=3 b[1 << n]=4", "a[0]=1 b[1<<n]=2", "time a[1<<n]=3", "if a[1<<n]=3; then :; fi",
          "! a[1<<n]=3", "{ a[1<<n]=3; }", ">/dev/null a[1<<n]=3", "case 1 in 1) a[1<<n]=3;; esac", "if ((1<<n | 2)); then :; fi", "X=$((a[1<<n] | 2))"]


@pytest.mark.parametrize("shift", SHIFTS)
def test_a_shift_hides_no_later_line(shift):
    denied_by("git-push-main", "Bash", f"{shift}\n{PUSH}")
    assert all(verdicts("Bash", f"{shift}\nrm {OUT}"))
    assert decide("Bash", command=f"{shift}\ngit status") is None


@pytest.mark.parametrize("command", [
    f"cat <<E\n{PUSH}\nE", f"cat <<-'E'\n{PUSH}\n\tE", f"(cat <<E\n{PUSH}\nE\n)", f"X=$(cat <<E\n{PUSH}\nE\n)",
    f"((echo a) && (cat <<E\n{PUSH}\nE\n))", f"( (cat <<E) )\n{PUSH}\nE", f"X=$( (cat <<E))\n{PUSH}\nE",
    f"X=$(( $(cat <<E\n{PUSH}\nE\n) + 1 ))", f"X=$(( `cat <<E\n{PUSH}\nE\n` + 1 ))", f"X=$((1<<n | 2)); cat <<E\n{PUSH}\nE",
    f"echo ${{a[1<<n]}}; cat <<E\n{PUSH}\nE", f"echo a[1] <<E\n{PUSH}\nE",
    f"echo a[1 <<E ]=3\n{PUSH}\nE", f"echo a[1<<n]=3\n{PUSH}\nn]=3", f"command a[1<<n]=3\n{PUSH}\nn]=3",
    f"b=1 >ok.txt a[1<<n]=3\n{PUSH}\nn]=3", f"find . \\((cat <<E)\n{PUSH}\nE"])
def test_the_body_of_a_heredoc_is_no_command(command):
    assert decide("Bash", command=command) is None
    denied_by("git-push-main", "Bash", f"{command}\n{PUSH}")


def test_a_command_inside_an_arithmetic_expression_is_read():
    denied_by("git-push-main", "Bash", f"X=$(( $({PUSH}) + (1<<n) ))")
    denied_by("git-push-main", "Bash", f"X=$((1<<n | `{PUSH}`))")


def test_unclosed_brackets_are_searched_once():
    known: dict[int, int] = {}
    assert hook.g.closing("((a) (')' (", 0, known) == -1
    assert known == {0: -1, 1: 3, 5: -1, 10: -1}


WRAPPED = ["timeout 60 ", "timeout -k 5 -s KILL 60 ", "nice ", "nice -n 5 ", "sudo ", "sudo -u root ", "sudo --user root ",
           "sudo X=1 ", "doas ", "ionice -c 2 ", "stdbuf -oL ", "stdbuf --output L ", "setsid ", "chrt -f 10 ", "taskset -c 0 ",
           "flock -n /c/hami/lock ", "/usr/bin/timeout 60 ", "nohup nice ", "X=1 env Y=2 timeout 60 ", "time -p ", "exec -a x ",
           "xargs ", "xargs -n 1 ", "xargs -i ", "xargs -r -I {} ", "echo a | xargs timeout 60 ", "sudo xargs nice "]


@pytest.mark.parametrize("wrapper", WRAPPED)
def test_a_command_behind_a_wrapper_is_read(wrapper):
    for command in (PUSH, f'bash -c "{PUSH}"', f"uv run {PUSH}", PRIVATE + PUSH, f'cmd /c "{PUSH}"'):
        denied_by("git-push-main", "Bash", wrapper + command)
    denied_by("git-push-main", "Bash", f"bash -c '{wrapper}{PUSH}'")
    denied_by("atc-test-background", "Bash", f"{wrapper}{TEST} &")
    for command in ("git status", "git push origin topic", f"echo '{PUSH}'", TEST):
        assert decide("Bash", command=wrapper + command) is None, command


def test_a_wrapper_the_command_rules_read_is_one_the_write_targets_read():
    for wrapper in WRAPPED:
        assert all(verdicts("Bash", f"{wrapper}rm {OUT}")), wrapper
    denied_by("git-push-main", "PowerShell", "sudo " + PUSH)
    denied_by("git-push-main", "PowerShell", "$x = sudo " + PUSH)


@pytest.mark.parametrize("command", [
    f'X="$({PUSH})"', f'echo "$({PUSH})"', f'echo "a `{PUSH}` b"', f'echo "$(cd "sub dir" && {PUSH})"', f'echo "$(echo "$({PUSH})")"',
    f'echo "${{x:-$({PUSH})}}"', f'echo "$(( $({PUSH}) + 1 ))"', f'echo "$(echo a)" "$(echo ")")"; {PUSH}',
    f'echo "`echo "a"`"; {PUSH}', f'echo "`echo "a`"; {PUSH}', f'bash -c "echo $({PUSH})"', f"bash -c 'echo \"$({PUSH})\"'",
    f'bash -c "echo \\"\\$({PUSH})\\""', f'eval "echo $({PUSH})"', f'git commit -m "$(cat <<\'E\'\nit\'s "a\nE\n)"\n{PUSH}',
    f'echo "$(\n{PUSH}\n)"', f'echo "$(echo `echo b` "c")"; {PUSH}'])
def test_a_substitution_inside_double_quotes_is_read(command):
    denied_by("git-push-main", "Bash", command)


def test_a_substitution_inside_double_quotes_is_read_for_writes():
    for command in (f'X="$(rm {OUT})"', f'echo "`rm {OUT}`"', 'bash -c "rm $(cat list)"', 'eval "rm $(cat list)"', 'rm "$(cat list)"',
                    'rm "`cat list`"', PRIVATE + 'bash -c "rm $(cat list)"', 'cmd /c "del $(cat list)"', f'echo "$(date)" > {OUT}'):
        assert all(verdicts("Bash", command)), command


@pytest.mark.parametrize("command", [
    'echo "$(git status)"', f'git commit -m "say {PUSH}"', f"echo '$({PUSH})'", f'echo "\\$({PUSH})"', f'echo "\\`{PUSH}\\`"',
    f"echo '`{PUSH}`'", f'git commit -m "$(cat <<\'E\'\n{PUSH} "a\nE\n)"', 'X="$(git status)"; echo "$X"', 'echo "$(( $a > $b ? 1 : 2 ))"',
    'echo "$((3 > 2))" "$((1 << 2))"', "X=$(( $a > $b ))", 'bash -c "echo $(git status)"', 'echo "a $(echo "b c") d" > C:/hami/f',
    f'echo "$(echo \'{PUSH}\')"', f'echo "a \\\\$(echo b) {PUSH}"', 'echo "$(ls 2>/dev/null | wc -l)"'])
def test_harmless_text_and_substitutions_inside_quotes_pass(command):
    assert decide("Bash", command=command) is None


@pytest.mark.parametrize("prefix", ["", "$x = ", "$null = ", "if (1) { "])
def test_the_string_invoke_expression_runs_is_read(prefix):
    for name in ("iex ", "Invoke-Expression ", "IEX -Command ", "iex -Command:", "iex -ErrorAction Stop ",
                 "& Microsoft.PowerShell.Utility\\Invoke-Expression "):
        for code in (f'"{PUSH}"', f"'{PUSH}'", f"'$y = {PUSH}'", f"'iex \"{PUSH}\"'", f"'cd x; {PUSH}'", f"'cmd /c \"{PUSH}\"'"):
            denied_by("git-push-main", "PowerShell", prefix + name + code)
        for code in ('"echo hi"', "'git status'", f"\"echo '{PUSH}'\"", f"'{TEST}'"):
            assert decide("PowerShell", command=prefix + name + code) is None, prefix + name + code
    denied_by("atc-test-background", "PowerShell", f"{prefix}iex 'Start-Job {{ {TEST} }}'")
    denied_by("git-push-main", "PowerShell", f"{prefix}pwsh -Command \"iex '{PUSH}'\"")


@pytest.mark.parametrize("command", [
    f"printf %s a[0 >{OUT} b]=c", f"ls a[0 2>{OUT} b]=c", f"declare a[1 > {OUT} ]=3", f"b=1 command a[1 >{OUT} ]=3"])
def test_a_redirection_in_an_argument_that_looks_like_a_subscript_is_read(command):
    assert all(verdicts("Bash", command))
    assert decide("Bash", command=f"a[1 > {OUT} ]=3") is None  # an assignment's subscript compares


# The options that take a value, by the manual of each wrapper, and what stands between the options and the command.
VALUED = {
    "env": ("-u --unset -C --chdir -a --argv0 --env0-from -P -L -U", ""),
    "sudo": ("-a --auth-type -c --login-class -C --close-from -D --chdir -g --group -h --host -p --prompt -R --chroot -r --role "
             "-t --type -T --command-timeout -U --other-user -u --user -Eu -nu", ""),
    "doas": ("-a -C -u -nu", ""), "nice": ("-n --adjustment", ""),
    "ionice": ("-c --class -n --classdata -p --pid -P --pgid -u --uid -tc", ""),
    "timeout": ("-k --kill-after -s --signal -vk", "60 "), "stdbuf": ("-i --input -o --output -e --error", ""),
    "/usr/bin/time": ("-f --format -o --output -vo", ""), "exec": ("-a -ca", ""),
    "chrt": ("-T --sched-runtime -P --sched-period -D --sched-deadline -U --clamp-min -X --clamp-max", "0 "), "chrt -o": ("-T", ""), "taskset": ("", "0x1 "),
    "flock": ("-w --timeout --wait -E --conflict-exit-code --start --length --fd -nE", "/c/hami/lock "),
    "xargs": ("-a --arg-file -d --delimiter -E -I -L -n --max-args -P --max-procs -s --max-chars --process-slot-var -J -R -S "
              "-0n -rI", ""),
}


@pytest.mark.parametrize("wrapper", VALUED)
def test_the_value_of_a_wrapper_option_is_not_the_command(wrapper):
    options, operand = VALUED[wrapper]
    for option in ["", *(f"{option} 5 " for option in options.split())]:
        denied_by("git-push-main", "Bash", f"{wrapper} {option}{operand}{PUSH}")
        assert all(verdicts("Bash", f"{wrapper} {option}{operand}rm {OUT}")), option
        assert decide("Bash", command=f"{wrapper} {option}{operand}git status") is None, option


@pytest.mark.parametrize("wrapper", ["env -i ", "env -i0 ", "sudo -E -n ", "sudo -i ", "stdbuf -oL ", "nice -5 ", "timeout -s9 60 ",
                                     "timeout --signal=KILL 60 ", "xargs -i{} ", "xargs -eE ", "xargs -l5 ", "xargs -0 -t ", "xargs -n1 ",
                                     "xargs --replace ", "/usr/bin/time -v ", "sudo -- ", "chrt -f 10 ", "flock -n /c/hami/lock "])
def test_an_option_without_a_separate_value_takes_no_word(wrapper):
    denied_by("git-push-main", "Bash", wrapper + PUSH)
    assert all(verdicts("Bash", f"{wrapper}rm {OUT}"))


@pytest.mark.parametrize("command", [
    "$a = 'D:/outside/'; $a += 'x'; rm $a", "$a = 'D:/outside/x'; $a ??= 'C:/hami/x'; rm $a",
    "$b = 'D:/outside/x'; $a, $b = 'C:/hami/x'; rm $b",
    "$a = 'D:/outside/x'; $a.b = 'C:/hami/x'; rm $a", "$a = 'D:/outside/x'; $a[0] = 'C:/hami/x'; rm $a"])
def test_only_a_plain_assignment_gives_a_variable_its_literal(command):
    assert all(verdicts("PowerShell", command))


def test_a_line_continuation_inside_double_quotes_joins_a_direct_argument():
    denied_by("git-push-main", "Bash", 'git push origin "ma\\\nin"')


def test_a_redirection_in_the_first_of_two_nested_subshells_is_read():
    assert all(verdicts("Bash", f"((echo a > {OUT}); (echo b))"))


# Write targets the text of the call spells out: loops, blocks, substitutions, named programs, removed variables.
# <D> is C:\tmpok\d and <B> the same directory as Git Bash writes it.


def loosened(tool: str, command: str) -> str | None:
    return decide(tool, command=command.replace("<D>", "C:\\tmpok\\d").replace("<B>", "/c/tmpok/d"))


UNKNOWN, OUTSIDE = "cannot resolve", "outside the directories"
DATES = ["%Y/%m", "%-D", "%_D", "%Ex", "%10D", "%F %T", "%", "%q"]
GIT_WRITES = [
    "branch x", "branch -d x", "branch -a -d x", "branch -u origin/main", "branch --edit-description", "branch --list $x",
    "branch -v x", "tag x", "tag -d x", "tag -n x", "config a b", "config --unset a", "config --edit", "config --type int a",
    "config set a b", "config --get a --unset", "symbolic-ref HEAD refs/heads/x", "symbolic-ref -d HEAD", "symbolic-ref",
    "remote add a b", "remote prune origin", "remote -v update", "remote show origin -x", "remote show ext::x",
    "worktree add x", "worktree prune", "worktree list x", "stash", "stash drop", "stash show --output=/c/Users/x",
    "range-diff --output=/c/Users/x a b c", "diff-tree --out=/c/Users/x a", "ls-remote --upload-pack=x y",
    "ls-remote --upload-pa=x y", 'ls-remote "ext::sh -c x"', "ls-remote --o=x y", "ls-remote $x", "fetch",
    "-c core.sshCommand=x ls-remote o", "--config-env=a=b ls-remote o", "--exec-path=/c/x ls-remote o",
]
GIT_READS = [
    "branch", "branch --show-current", 'branch --list "x*"', "branch -a", "branch -vv --sort=x", "branch --contains HEAD",
    "tag", 'tag -l "v*"', "tag --points-at HEAD", "tag -n3", "config core.hooksPath", "config --get a", "config list",
    "config get --all a", "symbolic-ref --short HEAD", "remote", "remote -v", "remote get-url origin", "remote show -n o",
    "worktree list --porcelain", "ls-remote --heads origin main", "stash list", "stash show -p", "range-diff a b c",
    "cherry -v main", "diff-tree -r a b", "diff-index HEAD", "diff-files",
]


@pytest.mark.parametrize("tool, reason, command", [
    # a removed environment variable
    *[("PowerShell", UNKNOWN, f"$env:FOO='<D>'; {remove}; npm ci > \"$env:FOO\\n.txt\"") for remove in (
        "Remove-Item env:FOO", "Remove-Item Env:\\FOO", "ri env:foo", "Remove-Item env:F*", "Clear-Item env:FOO",
        "Get-ChildItem env: | % { Remove-Item \"env:$($_.Name)\" }",
        "[Environment]::SetEnvironmentVariable('FOO','C:\\Users\\q')")],
    *[("PowerShell", UNKNOWN, f"$env:A='C:\\Users\\q'; $env:B='<D>'; {change}; npm ci > \"$env:B\\n.txt\"") for change in (
        "Remove-Item env:B; Rename-Item env:A B", "Copy-Item env:A env:B", "Move-Item env:A env:B",
        "Set-Content env:B $env:A", "New-Item env:B -Value $env:A -Force", "Set-Item env:B $env:A")],
    ("PowerShell", UNKNOWN, "Remove-Item env:TEMP; bash -c 'touch \"$TEMP/x\"'"),
    ("PowerShell", UNKNOWN, "Remove-Item env:T*; bash -c 'touch \"$TEMP/x\"'"),
    ("PowerShell", UNKNOWN, "$t='<D>'; Remove-Item variable:t; npm ci > \"$t\\n.txt\""),
    # loops over values
    ("Bash", OUTSIDE, 'for f in a ../../../../b; do rm "<B>/$f"; done'),
    ("Bash", UNKNOWN, 'S="/c/tmpok/a b"; for f in $S/a; do rm "$f"; done'),
    ("Bash", UNKNOWN, 'IFS=/; S="<B>"; for f in $S; do rm "<B>/$f"; done'),
    ("Bash", UNKNOWN, 'for f in *.py; do rm "<B>/$f"; done'),
    ("Bash", UNKNOWN, 'for f in {a,b}; do rm "<B>/$f"; done'),
    ("Bash", UNKNOWN, 'for f in a b; do D="<B>/$f"; done; rm "$D"'),
    ("Bash", UNKNOWN, 'for f in a b; do :; done; rm "<B>/$f"'),
    ("Bash", OUTSIDE, 'W="<B>"; for f in a b; do ls > "$W/x"; W=/c/Users; done'),
    ("Bash", UNKNOWN, 'for f in a b; do D="<B>/$f"; while c; do rm "$D/x"; D=/c/Users; done; done'),
    ("Bash", UNKNOWN, 'for f in a b; do D="<B>/$f"; until c; do rm "$D/x"; read D; done; done'),
    ("Bash", UNKNOWN, 'for f in a b; do D="<B>/$f"; while c; do rm "$D/x"; . ./env.sh; done; done'),
    ("Bash", UNKNOWN, 'for f in a b; do :; done > "/c/Users/$f"'),
    ("Bash", UNKNOWN, "for f in a b; do " + "rm $f; " * 3000 + "done"),
    ("PowerShell", UNKNOWN, "foreach ($i in 1..4000) { " + "Remove-Item \"<D>\\$i\"; " * 2 + "}"),
    ("PowerShell", UNKNOWN, "foreach ($i in 1..999999) { Remove-Item \"<D>\\$i\" }"),
    ("PowerShell", OUTSIDE, "foreach ($s in 'a','C:\\Users\\b') { Remove-Item $s }"),
    ("PowerShell", OUTSIDE, "$d='<D>'; foreach ($d in 'C:\\out') { Remove-Item $d }"),
    ("Bash", OUTSIDE, 'f=<B>; for f in /c/out; do rm -rf "$f"; done'),
    ("PowerShell", UNKNOWN, "foreach ($s in $x) { Remove-Item \"<D>\\$s\" }"),
    ("PowerShell", UNKNOWN, "foreach ($s in 1..$n) { Remove-Item \"<D>\\$s\" }"),
    ("PowerShell", UNKNOWN, "foreach ($s in 'a' + '\\..\\..\\q') { Remove-Item \"<D>\\$s\" }"),
    ("PowerShell", UNKNOWN, "foreach ($s in 'a'.Replace('a','..\\..\\q')) { Remove-Item \"<D>\\$s\" }"),
    ("PowerShell", UNKNOWN, "foreach ($s in 'a','b') { $p=\"<D>\\$s\" }; Remove-Item $p"),
    ("PowerShell", "`git-push-main`", "foreach ($g in 'git') { & $g push origin main }"),
    ("PowerShell", OUTSIDE, "foreach ($c in 'Remove-Item') { & $c C:\\Users\\q }"),
    # assignments inside a block
    ("PowerShell", UNKNOWN, "if ($x) { $o='<D>\\a' }; npm ci > $o"),
    *[("PowerShell", UNKNOWN, f"try {{ $o='<D>\\a'; while ($c) {{ npm ci > $o; {change} }} }} catch {{}}") for change in (
        "$o='C:\\Users\\q'", "$O='C:\\Users\\q'", "Set-Variable o 'C:\\Users\\q'", "iex '$o=\"C:\\Users\\q\"'",
        "Get-Item C:\\Users -OutVariable o", ". .\\x.ps1", "foreach($O in $z) { }")],
    ("PowerShell", UNKNOWN, "function f($o) { npm ci > $o }; f C:\\Users\\q"),
    ("PowerShell", UNKNOWN, "$o='<D>\\a'; function f($o) { npm ci > $o }; f C:\\Users\\q"),
    ("PowerShell", UNKNOWN, "$o='<D>\\a'; & { param($o) npm ci > $o } C:\\Users\\q"),
    ("PowerShell", UNKNOWN, "$d='<D>\\a'; foreach($D in $z) { npm ci > $d }"),
    ("PowerShell", UNKNOWN, "$o='<D>\\a'; ${o} = 'C:\\Users\\q'; npm ci > $o"),
    # substitutions
    ("Bash", OUTSIDE, 'ls > "$(cygpath -w "/c/Users")/a"'),
    *[("Bash", UNKNOWN, f'rm "$(cygpath {operands})"') for operands in (
        '-w "$Q"', "-w a", "-w /c/tmpok/a /c/tmpok/b", "-w -f /c/tmpok/a", "-pw /c/tmpok/a", "-w /c/tmpok/a > /c/tmpok/b")],
    ("Bash", UNKNOWN, 'rm $(cygpath -w "/c/tmpok/a b")'),
    ("Bash", UNKNOWN, 'S="$(cygpath -w "<B>"; echo /c/Users)"; ls > "$S/a"'),
    ("Bash", UNKNOWN, 'cygpath() { echo /c/Users; }; ls > "$(cygpath -w "<B>")/a"'),
    ("Bash", UNKNOWN, 'rm "$(git rev-parse --show-toplevel)/x"'),
    ("Bash", UNKNOWN, 'rm "<B>/.$(git rev-parse env)"'),
    ("Bash", UNKNOWN, 'rm "<B>/x-$(git rev-parse HEAD:../../x)"'),
    ("Bash", UNKNOWN, 'rm -rf "<B>/$(git rev-parse HEAD)"'),
    ("Bash", UNKNOWN, 'rm -rf "<B>/.$(git rev-parse HEAD)"'),
    ("Bash", UNKNOWN, 'rm -rf "<B>/..$(git rev-parse HEAD)/x"'),
    *[("Bash", UNKNOWN, f"rm \"<B>/a-$(date '+{form}')\"") for form in DATES],
    ("Bash", UNKNOWN, "rm -rf \"<B>\"/a-$(date '+%d Users')"),
    ("Bash", "hard-deny rule `env`", 'rm "/c/hami/projects/x/.env$(git rev-parse HEAD)"'),
    # Git with a subcommand that writes, from a directory the text does not tell
    *[("Bash", UNKNOWN, f'git -C "$p" {words}') for words in GIT_WRITES],
    ("Bash", UNKNOWN, 'GIT_SSH_COMMAND=x git -C "$p" ls-remote origin'),
    ("Bash", UNKNOWN, 'echo x | xargs git -C "$p" branch'),
    # cmd with its line as one string
    ("PowerShell", OUTSIDE, "Start-Process cmd.exe -ArgumentList \"/c npm ci > C:\\Users\\a.txt\""),
    ("PowerShell", OUTSIDE, "Start-Process cmd.exe -ArgumentList '/d /c del C:\\Users\\a.txt'"),
    ("PowerShell", UNKNOWN, "Start-Process cmd.exe -ArgumentList \"/c $x\""),
    *[("PowerShell", UNKNOWN, f"Start-Process cmd.exe {rest}") for rest in (
        "-WorkingDirectory C:\\Users -ArgumentList '/c echo x > a.txt'", "-Verb RunAs -ArgumentList '/c echo x > a.txt'",
        "-ArgumentList '/c cd C:\\Users & echo x > a.txt'", "-ArgumentList '/c pushd C:\\Users & echo x > a.txt'",
        "-ArgumentList '/c D: & echo x > a.txt'", "@p -ArgumentList '/c echo x > a.txt'")],
    ("PowerShell", "`git-push-main`", "Start-Process cmd.exe -ArgumentList '/c git push origin main'"),
    # a program held in a variable
    *[("PowerShell", "`git-push-main`", command) for command in (
        "$g=(Get-Command git).Source; & $g push origin main", "$g=(Get-Command git).Path; & $g push origin main",
        "pwsh -Command '$g=(Get-Command git).Source; & $g push origin main'",
        "iex '$g=(Get-Command git).Source; & $g push origin main'",
        "if ($x) { $g=(Get-Command git).Source; & $g push origin main }",
        "$b='main'; $g=(Get-Command git).Source; & $g push origin $b", "$g='git'; & $g push origin main")],
    ("PowerShell", "`atc-test-background`", "Start-Job { $py = uv python find; & $py -m atc_cli test X-1 }"),
    ("Bash", "`atc-test-background`", "( pwsh -Command '$py = uv python find; & $py -m atc_cli test X-1' ) &"),
    ("PowerShell", "`atc-test-background`", "Start-Job { Start-Process pwsh -Wait -ArgumentList '-Command',"
     "'$py = uv python find; & $py -m atc_cli test X-1' }"),
    ("PowerShell", "`atc-guard-install`", "$py = uv python find; & $py -m atc_cli guard --install"),
    *[("PowerShell", "`atc-guard-install`", f"$py = uv python find; & $py {words}") for words in (
        "-m atc_cli guard $o", "-m $m guard --install", "$m atc_cli guard --install")],
    ("PowerShell", "`atc-integrate`", "$py = uv python find; & $py -m atc_cli $c X-1"),
    *[("PowerShell", "`git-push-main`", f"$g=(Get-Command git).Source; & $g {words}") for words in (
        "push origin $b", "$c origin main", "push origin (gc b)")],
    ("PowerShell", "`atc-guard-install`", "$py = (uv python find 3.12); & $py -m atc_cli guard --install"),
    ("PowerShell", OUTSIDE, "$py = (Get-Command Remove-Item).Source; & $py C:\\Users\\q"),
    ("PowerShell", OUTSIDE, "$py = uv python find; & $py -m pytest --basetemp C:\\Users\\q"),
    *[("PowerShell", UNKNOWN, f"{command}; & $py C:\\q") for command in (
        "$py = Get-Content x", "$py = uv python find; $py = Get-Content x", "$py = uv python find | Select -First 1",
        "$py = (Get-Command python,git).Source", "$py = (Get-Command $n).Source", "if ($x) { $py = uv python find }",
        "$py = uv python find; Set-Variable py x")],
    ("PowerShell", UNKNOWN, "$py = uv python find; Remove-Item $py"),
])
def test_what_the_loosened_forms_still_refuse(monkeypatch, tool, reason, command):
    monkeypatch.delenv("CDPATH", raising=False)
    denied = loosened(tool, command)
    assert denied is not None and reason in denied, denied


@pytest.mark.parametrize("tool, command", [
    ("PowerShell", "$t='<D>'; Remove-Item Env:FOO -ErrorAction SilentlyContinue; npm ci *> \"$t\\n.txt\""),
    ("PowerShell", "$t='<D>'; Get-ChildItem env: | ForEach-Object { Remove-Item \"env:$($_.Name)\" }; npm ci *> \"$t\\n.txt\""),
    ("PowerShell", "$env:B='<D>'; Remove-Item env:FOO; npm ci *> \"$env:B\\n.txt\""),
    ("PowerShell", "$t=\"$env:TEMP\\x\"; npm ci *> \"$t\\n.txt\""),
    ("Bash", 'for f in a b; do cat x > "<B>/$f.py"; done'),
    ("Bash", 'S="/c/tmpok/a b"; for f in "$S/a" "$S/b"; do sed -i s/a/b/ "$f"; done'),
    ("Bash", 'for f in a b; do D="<B>/$f"; for g in 1 2; do rm "$D/$g"; done; done > "<B>/log"'),
    ("PowerShell", "foreach ($s in 'a','b') { npm ci *> \"<D>\\$s.txt\" }"),
    ("PowerShell", "foreach ($s in @('a','b')) { $p=\"<D>\\$s\"; if (Test-Path $p) { Remove-Item $p } }"),
    ("PowerShell", "$m='<D>'; foreach ($d in \"$m\\a\",\"$m\\b\") { Remove-Item (Join-Path $d 'x') }"),
    ("PowerShell", "foreach ($i in 1..20) { npm ci > \"<D>\\r$i.txt\" }"),
    ("PowerShell", "try { $o='<D>\\a'; npm ci > $o } catch {}"),
    ("Bash", 'S="$(cygpath -w "<B>")"; ls > "$S/a"'),
    ("Bash", 'S="$(cygpath -am "<B>")"; ls > "$S/a"'),
    ("Bash", 'T=$(git -C "$W" rev-parse HEAD); cat x > "<B>/x-$T.md"'),
    ("Bash", 'cat x > "<B>/x-$(git rev-parse --short=12 HEAD~2).md"'),
    ("Bash", 'cat x > "<B>/x-$(git rev-parse abc1234).md"'),
    ("Bash", 'cat x > "<B>/x-$(date -u +%Y%m%d-%H%M%S).log"'),
    *[("Bash", f'git -C "$p" {words}') for words in GIT_READS],
    ("PowerShell", "Start-Process cmd.exe -ArgumentList \"/c npm ci > <D>\\a.txt\""),
    ("PowerShell", "Start-Process cmd.exe -WorkingDirectory C:\\Users -ArgumentList '/c npm ci > <D>\\a.txt'"),
    ("PowerShell", "$py = uv python find 3.12; & $py x.py; & $py -m pytest --basetemp <D>\\bt"),
    ("PowerShell", "$g=(Get-Command git).Source; & $g push origin topic; & $g -C C:\\hami status"),
    # a branch, a loop or a changed environment that leaves the target certain
    ("Bash", 'cd /c/hami && S="$(cygpath -w "<B>")" && ls > "$S/a"; ls > "$S/b"'),
    ("Bash", 'i=1; while [ $i -le 9 ]; do echo x > "<B>/f$i"; i=$((i+1)); done'),
    ("Bash", 'while c; do D="<B>"; for f in a b; do rm "$D/$f"; done; done'),
    ("Bash", 'c; d && W=/c/x; git -C "$W" branch --list; python git_tool.py'),
    ("Bash", 'a=(x y); for f in a b; do rm "<B>/$f"; done'),
    ("PowerShell", "foreach ($f in 'a','b') { $p = Join-Path '<D>' $f; [IO.File]::WriteAllText($p, 'x', $e) }"),
    ("PowerShell", "Get-Item env: | % { Remove-Item \"env:$($_.Name)\" }; foreach ($p in 'a') { git -C \"$r\\$p\" ls-remote o }"),
    ("PowerShell", "$e=$null; f ([ref]$e); git -C $p config --get a"),
    ("PowerShell", "$py = uv python find; $s = (Get-Item x).FullName; & $py \"$s\\x.py\" 'a \"b\"' $z"),
    ("PowerShell", "$x = $y | % { $_ }; foreach ($f in 'a','b') { Remove-Item \"<D>\\$f\" }"),
])
def test_ordinary_forms_with_literal_targets_pass(tool, command):
    assert loosened(tool, command) is None


# A location change that is certain to happen replaces the directories the call may be in


@pytest.fixture
def folders(tmp_path, monkeypatch):
    """A write root with the session's directory one level down and <D>/a/b two levels below its scratch, so that
    `../../n.txt` lands outside from the first and inside from the second."""
    monkeypatch.delenv("CDPATH", raising=False)
    root = Path(os.path.realpath(tmp_path)) / "root"
    (root / "d" / "a" / "b").mkdir(parents=True)
    (root / "session").mkdir()

    def judge(tool: str, command: str) -> str | None:
        windows = str(root / "d")
        posix = "/" + windows[0].lower() + windows[2:].replace("\\", "/") if os.name == "nt" else windows
        return decide(tool, cwd=str(root / "session"), rules=table(write_roots=[own_form(root)]),
                      command=command.replace("<D>", windows).replace("<B>", posix))
    judge.root = root
    return judge


@pytest.mark.parametrize("tool, command", [
    ("Bash", 'cd "<B>/a/b"; ls > ../../n.txt'),
    ("Bash", 'cd "<B>/a/b" && ls > ../../n.txt'),
    ("Bash", 'cd "<B>/a/b" || exit 1\nls > ../../n.txt'),
    ("Bash", 'S="<B>"; cd -P "$S/a/b"\nls > ../../n.txt'),
    ("Bash", 'cd "<B>"; cd a; cd b; ls > ../../n.txt'),
    ("Bash", "bash -c 'cd \"<B>/a/b\"; ls > ../../n.txt'"),
    ("Bash", 'pushd "<B>/a/b"; ls > ../../n.txt'),
    ("PowerShell", "Set-Location '<D>\\a\\b'; npm ci > ..\\..\\n.txt"),
    ("PowerShell", "$s='<D>'; Set-Location -LiteralPath \"$s\\a\\b\"\nnpm ci > ..\\..\\n.txt"),
])
def test_a_certain_location_change_replaces_the_directories(folders, tool, command):
    assert folders(tool, command) is None


@pytest.mark.parametrize("tool, command", [
    *[("Bash", f"{change} ls > ../../n.txt") for change in (
        "", 'cd "<B>/a/b" | true;', 'cd "<B>/a/b" |& true;', 'cd "<B>/a/b" &', 'cd "<B>/a/b" && true &',
        'cd "<B>/a/b" || exit 1 &', 'cd "<B>/a/b" && { true; } &', 'cd "<B>/a/b" && ( true ) &',
        "eval 'cd \"<B>/a/b\"' | true;", 'command cd "<B>/a/b" | true;', 'time cd "<B>/a/b" | true;', 'cd "<B>/a/b" x;',
        'cd "<B>/a/b" > /c/x/y;', 'true && cd "<B>/a/b";', 'npm run clean; cd "<B>/a/b";', 'X=$(rm -r "<B>"); cd "<B>/a/b";',
        'if x; then cd "<B>/a/b"; fi;', 'for x in 1; do cd "<B>/a/b"; break; done;', '( cd "<B>/a/b" );', 'cd "<B>/none";',
        'cd "<B>/a/*";', 'cd "<B>/none/../a/b";', 'cd "$NONE/../d/a/b";', "cd '~/d/a/b';", 'CDPATH=/c/x; cd a/b;', 'pushd "<B>/a/b"; popd;', "bash -c 'cd \"<B>/a/b\"';",
        'npm run clean; bash -c \'cd "<B>/a/b"; ls > ../../n.txt\';')],
    ("Bash", 'cd "<B>/a/b"; ls > ../../../../n.txt'),
    ("Bash", 'pushd "<B>/a/b"; c && pushd "<B>"; popd; ls > ../../n.txt'),
    ("Bash", 'pushd "<B>/a/b"; c && pushd "<B>/a"; popd; ls > ../../n.txt'),
    ("Bash", 'X=1 | cd "<B>/a/b"; ls > ../../n.txt'),
    ("Bash", '( cd "<B>/a/b"; ls > ../../n.txt )'),
    ("PowerShell", "{ Set-Location '<D>\\a\\b' }; npm ci > ..\\..\\n.txt"),
    ("PowerShell", "Set-Location '<D>\\a\\b'; for ($i=0; $i -lt 3; $($i++; cd ..)) { npm ci > ..\\..\\n.txt }"),
    ("PowerShell", "Push-Location '<D>\\a\\b'; if ($c) { Push-Location '<D>' }; Pop-Location; npm ci > ..\\..\\n.txt"),
    ("Bash", 'cd "<B>/a/b"; while c; do ls > ../../n.txt; cd ..; done'),
    ("Bash", 'cd "<B>/a/b"; bash -c "while c; do ls > ../../n.txt; cd ..; done"'),
    ("Bash", 'cd() { :; }; cd "<B>/a/b"; ls > ../../n.txt'),
    ("Bash", 'cd "<B>/a/b"; f() { cd ..; }; f; ls > ../../n.txt'),
    ("PowerShell", "function Set-Location { }; Set-Location '<D>\\a\\b'; npm ci > ..\\..\\n.txt"),
    *[("PowerShell", f"{change} npm ci > ..\\..\\n.txt") for change in (
        "Set-Location '<D>\\a\\b' &\n", "Set-Location '<D>\\a\\b' && Get-Date &\n", "if ($x) { Set-Location '<D>\\a\\b' };",
        "Set-Location '<D>\\a\\b' -PassThru;", "Set-Location '<D>\\a\\[b]';", "Remove-Item '<D>\\a'; Set-Location '<D>\\a\\b';",
        "Set-Location '<D>\\none\\..\\a\\b';", "Push-Location '<D>\\a\\b'; Pop-Location;", "iex \"Set-Location '<D>\\a\\b'\" | Out-Null;",
        "$PSDefaultParameterValues=@{'Set-Location:WhatIf'=$true}; Set-Location '<D>\\a\\b';")],
    ("PowerShell", "Set-Location '<D>\\a\\b'; [IO.File]::WriteAllText('..\\..\\n.txt','x')"),
    ("PowerShell", "Set-Location '<D>\\a\\b'; while ($c) { npm ci > ..\\..\\n.txt; Set-Location .. }"),
    ("PowerShell", "$WhatIfPreference=$true; Set-Location '<D>\\a\\b'; npm ci > ..\\..\\n.txt"),
])
def test_an_uncertain_location_change_keeps_the_directories(folders, tool, command):
    assert folders(tool, command) is not None


@pytest.mark.parametrize("read, path, certain", [
    (hook.g.bash_targets, "/tmp/x", False), (hook.g.bash_targets, "/c/x", True), (hook.g.bash_targets, "//x/y", False),
    (hook.g.pwsh_targets, "\\x", False), (hook.g.pwsh_targets, "/x", False), (hook.g.pwsh_targets, "C:\\x", True)])
def test_a_change_to_a_path_from_a_bare_root_is_uncertain(monkeypatch, read, path, certain):
    monkeypatch.delenv("CDPATH", raising=False)
    monkeypatch.setattr(hook.g, "WINDOWS", True)
    assert read(f"cd '{path}'") == [(path, certain)]


@pytest.mark.parametrize("read, path, certain", [
    (hook.g.bash_targets, "/tmp/x", True), (hook.g.bash_targets, "//x/y", False), (hook.g.bash_targets, "\\x", False),
    (hook.g.bash_targets, "/x/a\\b", False), (hook.g.bash_targets, "/x/../y", False), (hook.g.pwsh_targets, "/x", True),
    (hook.g.pwsh_targets, "/x\\a", True), (hook.g.pwsh_targets, "\\x", False), (hook.g.pwsh_targets, "//x/y", False)])
def test_outside_windows_a_path_from_the_root_names_its_place(monkeypatch, read, path, certain):
    monkeypatch.delenv("CDPATH", raising=False)
    monkeypatch.setattr(hook.g, "WINDOWS", False)
    assert read(f"cd '{path}'") == [(path, certain)]


@pytest.mark.parametrize("command, target", [
    ("CDPATH=/c/y; cd /c/x", "/c/x"), ("IFS=x; cd /c/x", "/c/x"), ("X=1 | cd /c/x", "/c/x"), ("cd /c/{x,y}", "/c/{x,y}")])
def test_the_worktree_check_takes_no_such_bash_change_for_certain(monkeypatch, command, target):
    monkeypatch.delenv("CDPATH", raising=False)
    assert hook.g.bash_targets("X=1; cd /c/x") == [("/c/x", True)]
    assert hook.g.bash_targets(command) == [(target, False)]


def test_a_word_bash_may_match_is_no_certain_change(monkeypatch):
    monkeypatch.delenv("CDPATH", raising=False)
    for text, certain in (("cd /c/x", True), ("cd /c/{x,y}", False)):
        command, = hook.g.bash_parse(text).commands
        assert hook.g.certain_change(command, earlier=True, backgrounds=False) is certain


def test_cdpath_of_the_session_makes_a_bash_change_uncertain(folders, monkeypatch):
    monkeypatch.setenv("CDPATH", "/c/x")
    assert hook.g.bash_targets("cd /c/x") == [("/c/x", False)]
    assert folders("Bash", 'cd "<B>/a/b"; ls > ../../n.txt') is not None


def test_a_location_change_through_a_link_is_uncertain(folders):
    link = folders.root / "d" / "a" / "link"
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(folders.root / "d" / "a" / "b")], check=True,
                       capture_output=True)
    else:
        link.symlink_to(folders.root / "d" / "a" / "b", target_is_directory=True)
    assert folders("Bash", 'cd "<B>/a/link"; ls > ../../n.txt') is not None
    assert folders("PowerShell", "Set-Location '<D>\\a\\link'; npm ci > ..\\..\\n.txt") is not None


# What a lone `&` takes to the background, and the test runs beside it that stay in the foreground (docs/ENFORCEMENT.md
# § PreToolUse hook)

BACKGROUND = {
    "Bash": [
        f"R=$({TEST}) &", f"R=`{TEST}` &", f'R="$({TEST})" &', f"echo $({TEST}) &", f"export R=$(cd x && {TEST} | tail) &",
        f"R=$(echo $({TEST})) &", f"({TEST}) &", f"( {TEST}; echo x ) > o 2>&1 &", f"{{ {TEST}; }} &",
        f"{{ {TEST}; echo x; }} > o &", f"( R=$({TEST}) ) &", f"{TEST} | tail &", f"{TEST} |\n\n tail &", f"{TEST} && echo x &",
        f"{TEST} ||\n echo x &", f"if true; then {TEST}; fi &", f"if {TEST}; then echo x; else echo y; fi | tail &",
        f"for i in 1 2; do {TEST}; done &", f"while true; do {TEST}; done < f &", f"until {TEST}; do echo x; done &",
        f"case a in a) {TEST};; esac &", f"{{ if true; then {TEST}; fi; echo x; }} &", f"{{ R=$({TEST}) & }}",
        f"case a in a) echo x ;& b) {TEST} | tail;; esac &", f"{TEST} | f()\n{{ echo x; }} | tail &",
        f"echo a && {{ {TEST}; }} | tee o && echo b &", f"{{ coproc {{ echo x; }}; {TEST}; }} &",
        f"{{ function f {{ echo x; }}; {TEST}; }} &", f"bash -c 'R=$({TEST}) &'", f"eval '({TEST}) &'", f"R=$(bash -c '{TEST}') &",
        f"if (echo a) then {TEST}; fi &", f"[[ ( -n x ) ]] && {TEST} | tail &", f"for ((i=0;i<1;i++)) {{ {TEST}; }} &",
        f"diff <({TEST}) x &", f"x=($({TEST})) y=1 &", f"{TEST} | tail \\\n&",
        f"f() {{ ({TEST}) & }}", f"{{ function f {{ echo x; }}; {TEST}; }} > o &"],
    "PowerShell": [
        f"({TEST}) &", f"$x = ({TEST}) &", f"$x = $({TEST}) &", f"echo @({TEST}) &", f"& {{ {TEST} }} &", f"$x = & {{ {TEST} }} &",
        f"{{ {TEST} }} &", f"1 | % {{ {TEST} }} &", f"1 | foreach {{ {TEST} }} | echo &", f"{TEST} | Out-Null &", f"{TEST} |\n Out-Null &",
        f"{TEST} && echo x &", f"{TEST} ||\n echo x &", f"if (1) {{ echo a }}\n({TEST}) &", f"if (1) {{ ({TEST}) & }}",
        f"if (1) {{ echo a }} {{ {TEST} }} &", f"if (1) {{ echo a }} & {{ {TEST} }} &", f"do {{ echo a }} while (1)\n& {{ {TEST} }} &",
        f"pwsh -Command '({TEST}) &'", f"iex '({TEST}) &'", f". Start-Job {{ {TEST} }}", f"$j = . sajb {{ if (1) {{ {TEST} }} }}",
        f"if (1) {{ echo a }} {TEST} | tail &", f"$x = $(echo a & ({TEST}) &)", f'echo "$(Get-Date -f \'HH\')"; ({TEST}) &',
        f'echo "a (b $(date)"; ({TEST}) &',
        f"{TEST} && if (1) {{ echo x }} &", "$py = uv python find; ( & $py -m atc_cli test X-1 ) &",
        f"class A {{ F() {{ }} }}\n({TEST}) &", f"param()\n({TEST}) &",
        f"function f() {{ ({TEST}) & }}", f'cd "C:\\hami\\"; ({TEST}) &', f"[IO.Path]::GetTempPath(); ({TEST}) &"],
}
# A `"` inside a `$(...)` inside a `"` string, all of it one string to both shells.
NESTED = [
    f'{TEST} && git commit -m "$(printf "%s" "a & b")"', f'{TEST} && curl "$(echo "http://h/?a=1&b=2")"',
    f'{TEST} | grep "$(echo "a & b")"', f'$r = {TEST} | Select-String "$("a & b")"',
    f'git commit -m "$(printf "%s" "({TEST}) & is refused")"', f'{TEST} | grep "$(echo \')\' "a & b")"',
    f'{TEST} && git commit -m "it\'s $(foo "a & b")"']
FOREGROUND = {
    "Bash": [
        *NESTED,
        f"{TEST}; sleep 1 &", f"R=$({TEST})", f"R=$({TEST}); echo x &", f"({TEST})\necho x &", f"{TEST}\necho x &", f"{{ {TEST}; }}; echo x &",
        f"if true; then {TEST}; fi\necho x &", f"echo x & R=$({TEST}); wait", f"( echo x & {TEST} )", f"( echo x & ); {TEST}",
        f"R=$(echo x &); {TEST}", f"{{ echo x & {TEST}; }}", f"for i in 1; do {TEST}; echo x & done", f"for i in 1; do echo x & done; {TEST}",
        f"while true; do echo x; done & {TEST}", f"case a in a) echo x & ;; b) {TEST};; esac", f"echo $(( $({TEST}) & 3 ))",
        f"f() {{ {TEST}; }} &", f"function f {{ {TEST}; }} &", f"echo '({TEST}) &'", f"f() ( {TEST} ) &", f"f()\n{{ {TEST}; }} &",
        f"function f\n{{ {TEST}; }} &", f"function f ( {TEST} ) &", f"function f\n( {TEST} ) &", f"f() if true; then {TEST}; fi &",
        f"echo a | f() {{ ( {TEST} ); }} | tail &", f"cat <<E\n({TEST}) &\nE", f"{TEST} | tail &> o", f"{TEST} && echo ok &>> o",
        f"{TEST} | grep a\\&b", f'echo "say \\"({TEST}) &\\""', f"echo 'a '\\''({TEST}) & '\\'' b'", f"{TEST} |& tail",
        f"echo a && function f {{ :; {TEST}\n}} &", f"{{ for i in 1; do f() {{ {TEST}; }}; done; }} &",
        f"function f\n{{ echo $( (echo a) ); {TEST}; }} &", f"( {TEST}; case a in a) echo x & ;; esac )",
        f"echo $(( $(case a in a) echo x;; b) {TEST};; esac) & 3 ))",
        f"for i in 1; do {TEST}; f() {{ echo a; }} & echo b & done",
        f'for i in 1; do {TEST}; {{ echo "$(date)"; }} && echo b & done', f"{TEST} && {{ & foo\n}}", f'echo "`date`"; echo "({TEST}) &"', f"{TEST} && case a in a) ls & ;; esac",
        f'{TEST} && echo "${{x:-"a & b"}}"', f"{TEST} && echo $'it\\'s & x'", f"{TEST} | grep a\\&b; echo $'it\\'s'",
        f"{TEST} && if ls & then ls; fi", f"{TEST} | while ls & do ls; done"],
    "PowerShell": [
        *NESTED,
        f"$x = ({TEST})", f"({TEST}); echo x &", f"({TEST})\necho x &", f"{TEST}; echo x &", f"{TEST}\n\necho x &",
        f"echo x & {TEST}", f"{{ echo x }} & {TEST}", f"& {{ {TEST} }}\n& echo x &",
        f"if (1) {{ {TEST} }} & echo x", f"if (1)\n\n{{ {TEST} }} & echo x", f"if (1) {{ echo a }} else {{ {TEST} }} & echo x",
        f"$x = if (1) {{ {TEST} }} & echo x", f":a foreach ($i in 1) {{ {TEST} }} & echo x", f"foreach($i in 1) {{ {TEST} }} & echo x",
        f"do {{ {TEST} }} while (1) & echo x", f"try {{ {TEST} }} finally {{ echo a }} & echo x", f"function f {{ {TEST} }} & echo x",
        f"if (1) {{ {TEST} }} echo x &", f"if (1) {{ {TEST} }} {{ echo x }} &", f"if (1) {{ {TEST}; echo x & }}",
        f"{TEST}; . sajb {{ echo x }}", f"$a[ if ] = ; {TEST}", f"{TEST} | & foo", f"{TEST} && & foo", f"{TEST} || & foo",
        f"{TEST} | % {{ & foo $_ }}", f"if ({TEST}) {{ & foo }}", f"if ({TEST}) {{ $x = & foo }}", f"if ({TEST}) {{ foo }} & bar",
        f"if (1) {{ ({TEST}) }} & bar", f"if (1)\n{{ ({TEST}) }} & bar", f"foreach ($l in ({TEST})) {{ & foo $l }}",
        f"& {{ function f {{ {TEST} }} }} &", f"& {{ filter f {{ {TEST} | tail }}; f }} &", f"echo a && % {{ filter f\n{{ {TEST} }}\n}} -x &",
        f"while ({TEST}) {{ & foo }}", f"switch ({TEST}) {{ 1 {{ & foo }} }}", f"try {{ ({TEST}) }} catch {{ foo }} & bar",
        f"filter f\n{{ % {{ & foo $_ }} || {TEST} | tail; }} & echo x", f"% {{ function f {{ echo a |\n{TEST} }} }} -x && echo b &",
        f"for ($i = 0; $i -lt 1; $i++) {{ {TEST}; }} & foo", f"$y = {TEST} | & foo", f"{TEST} | foo --% a & b",
        f"{TEST} | Out-File C:\\hami\\x\\\n& foo", f"<# ({TEST}) & #>", f"<# {TEST} | foo & bar #>", f"@'\nit's\n({TEST}) &\nit's\n'@", f'@"\nsay "\n({TEST}) &\n"\n"@'],
}
# Those of FOREGROUND that Codex refuses for the command next to the `&` alone, in the reading of the shell that does not run it.
CODEX_REFUSES = {
    f"if (1) {{ {TEST} }} & echo x", f"if (1)\n\n{{ {TEST} }} & echo x", f"$x = if (1) {{ {TEST} }} & echo x",
    f":a foreach ($i in 1) {{ {TEST} }} & echo x", f"foreach($i in 1) {{ {TEST} }} & echo x",
    f"if (1) {{ {TEST} }} echo x &", f"if (1) {{ {TEST} }} {{ echo x }} &",
    f"( {TEST}; case a in a) echo x & ;; esac )", f"echo $(( $(case a in a) echo x;; b) {TEST};; esac) & 3 ))"}


@pytest.mark.parametrize("tool, command", [(tool, command) for tool in BOTH for command in BACKGROUND[tool]])
def test_a_lone_ampersand_takes_every_command_of_its_statement(tool, command):
    denied_by("atc-test-background", tool, command)


@pytest.mark.parametrize("tool, command", [(tool, command) for tool in BOTH for command in FOREGROUND[tool]])
def test_a_lone_ampersand_leaves_the_statements_beside_it(tool, command):
    claude, codex = verdicts(tool, command)
    assert claude is None and (codex is not None) == (command in CODEX_REFUSES)


# The aliases of `Start-Process`

STARTS = ["Start-Process", "saps", "start", "START", "& saps", "& 'start'", ". start", "$p = saps", "$p = . start", "$c = 'saps'; & $c"]


@pytest.mark.parametrize("start", STARTS)
def test_an_alias_of_start_process_is_read_as_the_full_name(start):
    for arguments in ("atc -ArgumentList 'test','X-1'", "-FilePath atc -ArgumentList 'test X-1' -PassThru", "atc 'test X-1'",
                      "-NoNewWindow atc test,X-1", "uv 'run atc test X-1'", "cmd '/c atc test X-1'", "atc 'test X-1' -Wait:$false",
                      "atc -ArgumentList 'test', 'X-1', '-Wait'"):
        denied_by("atc-test-background", "PowerShell", f"{start} {arguments}")
    denied_by("git-push-main", "PowerShell", f"{start} git 'push origin main' -Wait")
    denied_by("atc-integrate", "PowerShell", f"{start} atc -ArgumentList 'integrate','X-1'")
    for arguments in ("atc 'test X-1' -Wait", "atc 'test X-1' -Wai", "-Wait:$true atc 'test X-1'", "git 'push origin topic'",
                      "atc 'integrate X-1 --check'", "notepad C:/hami/x", "https://example.invalid", ". "):
        assert decide("PowerShell", command=f"{start} {arguments}") is None, arguments


@pytest.mark.parametrize("command", [
    "pwsh -Command \"saps atc 'test X-1'\"", "iex \"start atc 'test X-1'\"", "if (1) { start atc 'test X-1' }"])
def test_an_alias_in_a_string_or_a_block_is_read(command):
    denied_by("atc-test-background", "PowerShell", command)


@pytest.mark.parametrize("command", ["start pwsh", "saps cmd", "start powershell -Verb RunAs", "start", "./start.exe atc 'test X-1'",
                                     "start-service x; atc test X-1"])
def test_what_opens_with_an_alias_today_still_opens(command):
    assert decide("PowerShell", command=command) is None


# A deny nobody can read


@pytest.mark.parametrize("unbuffered", ["", "1"])
@pytest.mark.parametrize("stderr_open", [True, False])
def test_a_deny_that_cannot_be_written_ends_with_exit_2(tmp_path, stderr_open, unbuffered):
    """The interpreter's own flush at exit is part of it, so the hook runs as a process."""
    def unread() -> int:
        reader, writer = os.pipe()
        os.close(reader)
        return writer
    pipes = [unread(), unread()]
    try:
        run = subprocess.run([sys.executable, hook.__file__, "--table", str(tmp_path / "none.json")], input=b"{}",
                             stdout=pipes[0], stderr=subprocess.PIPE if stderr_open else pipes[1], timeout=60,
                             env={**os.environ, "PYTHONUNBUFFERED": unbuffered})
    finally:
        for pipe in pipes:
            os.close(pipe)
    assert run.returncode == 2
    if stderr_open:
        assert run.stderr.startswith(b"Refused: ") and b"Exception ignored" not in run.stderr


# A rule for every caller but a lead session (docs/ENFORCEMENT.md § PreToolUse hook, Command entries)

STANDING = "atc integrate DEMO-0001 --sha abc --standing"
LEAD_RULES = [
    {"id": "atc-integrate", "argv_prefix": ["atc", "integrate"], "unless_args": ["--check", "--standing"]},
    {"id": "standing", "argv_prefix": ["atc", "integrate"], "with_args": ["--standing"], "unless_args": ["--check"],
     "lead_session": True},
    {"id": "git-reset-hard", "argv_prefix": ["git", "reset", "--hard"]},
]


def user(content: object, **fields: object) -> str:
    return json.dumps({"type": "user", "message": {"role": "user", "content": content}, **fields})


def called(transcript: object, command: str = STANDING, harness: str = "claude", rules: list[dict] | None = None,
           **fields: object) -> str | None:
    payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": CWD, **fields}
    if transcript is not None:
        payload["transcript_path"] = str(transcript)
    return hook.decide(payload, table(commands=rules or LEAD_RULES), harness)


BRIEF = "You are the writer.\n\nTask: DEMO-0001\n"
OPENED = {
    "a string": [user("Coordinate the next task.")],
    "text blocks": [user([{"type": "image"}, {"type": "text", "text": "Coordinate the next task."}])],
    "behind other lines": ['{"type": "summary"}', "not json", "[]", user("Task: DEMO-0001", isMeta=True), user("Hello.")],
    "behind a message without text": [user([{"type": "tool_result", "content": "x"}]), user("Hello.")],
    "a task named in a sentence": [user("Open DEMO-0001. The Task: DEMO-0001 line comes later.")],
    "a brief in a later message": [user("Hello."), user(BRIEF)],
}
NOT_LEAD = {
    "a brief": [user(BRIEF)],
    "a brief in text blocks": [user([{"type": "text", "text": "Hello."}, {"type": "text", "text": BRIEF}])],
    "an indented brief": [user("Hello.\n  Task: DEMO-0001\n")],
    "no user message": ['{"type": "summary"}'],
    "only a message of the harness": [user("Hello.", isMeta=True)],
    "nothing": [],
}


@pytest.mark.parametrize("lines", OPENED.values(), ids=OPENED)
def test_a_lead_session_meets_no_lead_session_rule(tmp_path, lines):
    path = tmp_path / "t.jsonl"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert called(path) is None
    assert "`atc-integrate`" in called(path, "atc integrate DEMO-0001 --sha abc")
    assert "`git-reset-hard`" in called(path, STANDING + " && git reset --hard")


@pytest.mark.parametrize("lines", NOT_LEAD.values(), ids=NOT_LEAD)
def test_a_session_not_shown_to_be_a_lead_session_is_refused(tmp_path, lines):
    path = tmp_path / "t.jsonl"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert "`standing`" in called(path)
    assert called(path, STANDING + " --check") is None


def test_a_subagent_codex_and_an_unreadable_transcript_are_no_lead_session(tmp_path):
    path = tmp_path / "t.jsonl"
    path.write_text(user("Hello.") + "\n", encoding="utf-8")
    assert called(path) is None
    assert "`standing`" in called(path, agent_id="a1")
    assert "`standing`" in called(path, harness="codex")
    for missing in (None, "", tmp_path, tmp_path / "gone.jsonl", "a\0b"):
        assert "`standing`" in called(missing), missing


def test_the_first_message_counts_only_within_the_limit(tmp_path, monkeypatch):
    path, first = tmp_path / "t.jsonl", user("Hello.")
    path.write_text(first + "\n" + user("later") + "\n", encoding="utf-8", newline="\n")
    monkeypatch.setattr(session_brief, "LIMIT", len(first) + 1)
    assert called(path) is None
    monkeypatch.setattr(session_brief, "LIMIT", len(first) - 1)
    assert "`standing`" in called(path)


def test_the_transcript_is_read_only_for_a_call_that_may_meet_the_rule(monkeypatch):
    asked = []
    monkeypatch.setattr(session_brief, "lead_session", lambda payload: asked.append(payload) or True)
    assert called("t", "git status") is None and called("t", "atc integrate DEMO-0001 --check") is None
    assert asked == []
    assert called("t") is None and len(asked) == 1
    every = [{"id": "any", "argv_prefix": ["gh"], "lead_session": True}]
    assert called("t", "gh pr list", rules=every) is None and len(asked) == 2
