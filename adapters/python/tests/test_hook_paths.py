"""The hook's paths and its temporary directories on Linux and macOS (docs/ENFORCEMENT.md § PreToolUse hook, Table, Ratchet).

The two constants that tell the systems apart are set, so that these run on every system."""
from __future__ import annotations

import json
import os
import time
from functools import partial
from pathlib import Path

import pytest

import doctor
import generate_enforcement as ge
import guard
import hook_report
import hook_state
import pretooluse_hook as hook
import shell_words
import write_targets
from test_hook_table import (_host_has_both, atc_home, built_projects, home, install, norm, paths,  # noqa: F401 - fixtures
                             workspace)
from test_pretooluse_hook import git_repo

pytestmark = pytest.mark.integration
NAMES = ("TEMP", "TMP", "TMPDIR")


@pytest.fixture(autouse=True)
def posix(monkeypatch: pytest.MonkeyPatch) -> None:
    """Linux: names differ by case, and the composing child, which would see the real system, runs in this process."""
    monkeypatch.setattr(shell_words, "WINDOWS", False)
    monkeypatch.setattr(shell_words, "CASELESS", False)
    monkeypatch.setattr(hook_state, "run_child", lambda workspace, home, atc_home, *_: json.loads(
        json.dumps(ge.compose_result(workspace, home, atc_home))))
    for name in NAMES:
        monkeypatch.delenv(name, raising=False)


def form(path: str) -> str:
    return shell_words.native(path, "/")


def table(roots: list[str], temporary: dict[str, list[str]] | None = None, **fields) -> dict:
    return {"version": 1, "commands": [], "filesystem": [], "worktrees": [], "protected": [],
            "write_roots": [form(root) for root in roots],
            **({} if temporary is None else {"temporary": {entry: [*map(form, found)] for entry, found in temporary.items()}}),
            **fields}


def write(rules: dict, path: str) -> str | None:
    return hook.decide({"tool_name": "Write", "tool_input": {"file_path": path}, "cwd": "/home/u/ATC"}, rules, "claude")


# Paths


@pytest.mark.parametrize("windows, path, held, opened", [
    (False, "/home/u/ATC", "\\home\\u\\ATC", "/home/u/ATC"), (False, "C:/Hami/X", "c:\\hami\\x", "c:\\hami\\x"),
    (False, "/c/Hami", "c:\\hami", "c:\\hami"), (True, "/home/u/ATC", "\\home\\u\\atc", "\\home\\u\\atc")])
def test_a_path_keeps_its_case_outside_windows_and_is_opened_as_the_system_writes_it(monkeypatch, windows, path, held, opened):
    monkeypatch.setattr(shell_words, "WINDOWS", windows)
    assert shell_words.native(path, "/") == held and shell_words.on_disk(held) == opened


@pytest.mark.parametrize("caseless, allowed", [(False, False), (True, True)], ids=["linux", "macos"])
def test_a_folder_that_differs_in_case_is_the_write_root_only_where_the_system_says_so(monkeypatch, caseless, allowed):
    monkeypatch.setattr(shell_words, "CASELESS", caseless)
    rules = table(["/home/u/ATC"])
    assert write(rules, "/home/u/ATC/x") is None
    assert (write(rules, "/home/u/atc/x") is None) is allowed


def test_what_refuses_refuses_in_any_case():
    rules = table(["/home/u"], protected=[form("/home/u/ATC/Map")], filesystem=[
        {"id": "state", "glob": "/home/u/ATC/State/**", "modes": ["write"], "scope": None},
        {"id": "secret", "glob": "Secret/**", "modes": ["write"], "scope": [{"base": form("/home/u/ATC"), "depth": 0}]}])
    assert "part of the PreToolUse hook" in write(rules, "/home/u/atc/map")
    assert "`state`" in write(rules, "/home/u/atc/state/x") and "`secret`" in write(rules, "/home/u/atc/SECRET/x")


def test_a_refusal_shows_the_roots_as_the_system_writes_them():
    rules = table(["/home/u/ATC"], {"%TEMP%": ["/tmp"]})
    unresolved = hook.decide({"tool_name": "Bash", "tool_input": {"command": "echo x > $UNKNOWN/x"}, "cwd": "/home/u/ATC"},
                             rules, "claude")
    assert "(/home/u/ATC, /tmp)" in write(rules, "/etc/x") and "(/home/u/ATC, /tmp)" in unresolved


@pytest.mark.parametrize("caseless, status", [(False, "WARN"), (True, "READY")], ids=["linux", "macos"])
def test_doctor_compares_the_reports_folder_as_the_system_does(monkeypatch, caseless, status):
    monkeypatch.setattr(shell_words, "CASELESS", caseless)
    reports = Path("/home/u/.atc/reports")
    assert doctor.write_roots_check([ge._norm("/home/u/.ATC", reports)], reports).status == status


def test_a_warning_and_the_json_report_show_the_roots_as_the_system_writes_them():
    found = {"write_roots": [form("/home/u/ATC")], "retained": {"rules": [], "write_roots": [form("/Tmp")]}}
    assert "not in effect: /Tmp;" in hook_report.warnings(found)[0]
    assert hook_report.shown(found) == {"write_roots": ["/home/u/ATC"], "retained": {"rules": [], "write_roots": ["/Tmp"]}}
    assert hook_report.shown({**found, "write_roots": None})["write_roots"] is None


def test_a_name_whose_lower_case_is_longer_is_refused_as_any_other():
    """`İ` in lower case is two characters."""
    base = "/home/u/İş/ATC"
    rules = table(["/home/u"], protected=[form(f"{base}/Map")], filesystem=[
        {"id": "state", "glob": f"{base}/State/**", "modes": ["write"], "scope": None},
        {"id": "secret", "glob": "Secret/**", "modes": ["write"], "scope": [{"base": form(base), "depth": 1}]}])
    for spelled in (base, base.lower()):
        assert "part of the PreToolUse hook" in write(rules, f"{spelled}/map")
        assert "`state`" in write(rules, f"{spelled}/State/p/x") and "`secret`" in write(rules, f"{spelled}/p/secret/x")
    assert write(rules, f"{base}/p/x") is None


@pytest.mark.parametrize("path, root", [("c:\\\u212a\\x", "c:\\k"), ("c:\\\u0130\\x", "c:\\i\u0307")])
def test_windows_compares_the_folded_forms_exactly(monkeypatch, path, root):
    """The paths are in the form Windows folds them to, which keeps these letters; `ntpath` elsewhere only lowers."""
    monkeypatch.setattr(shell_words, "WINDOWS", True)
    if os.name == "nt":
        assert [shell_words.native(each, "C:\\") for each in (path, root)] == [path, root]
    assert not shell_words.inside(path, root) and not shell_words.within(path, root)
    assert shell_words.inside(shell_words.native("c:/K/x", "C:\\"), shell_words.native("C:\\k", "C:\\"))
    rules = [{"id": "x", "glob": each, "modes": ["write"], "scope": None} for each in (path, path.lower())]
    assert hook_state.filesystem_key(rules[0]) != hook_state.filesystem_key(rules[1])


# A variable in a command


def remove(command: str, tool: str = "Bash") -> bool:
    """Whether a session may run ``command`` with its workspace, `/tmp` and `~/.claude` as write roots."""
    rules = table(["/home/u/ATC", "/home/u/.claude"], {"%TEMP%": ["/tmp"]})
    return hook.decide({"tool_name": tool, "tool_input": {"command": command}, "cwd": "/home/u/ATC"}, rules, "claude") is None


@pytest.mark.parametrize("tool, command", [
    ("Bash", 'rm -rf "$NAME"/*'), ("Bash", "rm -rf ${NAME}/home/u/other"), ("Bash", "echo x > $NAME/f"),
    ("Bash", "cd $NAME/d && rm -rf x"), ("PowerShell", 'Remove-Item -Recurse "$env:NAME/x"'),
    ("PowerShell", "Set-Content $env:NAME/f x")])
@pytest.mark.parametrize("name", NAMES)
def test_only_a_variable_that_is_set_names_the_temporary_directory(monkeypatch, tool, command, name):
    monkeypatch.setattr(hook.w.tempfile, "gettempdir", lambda: "/tmp")  # a write root, so a value made up would pass
    command = command.replace("NAME", name)
    for value, allowed in ((None, False), ("", False), ("/tmp/s", True)):
        if value is not None:
            monkeypatch.setenv(name, value)
        assert remove(command, tool) is allowed, value


def test_only_a_home_that_is_set_stands_for_the_home_directory(monkeypatch):
    monkeypatch.setattr(hook.w.Path, "home", lambda: Path("/home/u"))
    for value, allowed in (("/home/u", True), ("", False)):
        monkeypatch.setenv("HOME", value)
        assert remove('rm -rf "$HOME/.claude/x"') is allowed
    monkeypatch.delenv("HOME")
    assert not remove('rm -rf "$HOME/.claude/x"')


@pytest.mark.parametrize("command, allowed", [
    ("$env:TEMP = '/tmp/s'; Remove-Item $env:TEMP/x", True), ("$env:Temp = '/tmp/s'; Remove-Item $env:TEMP/x", False),
    ("$env:TEMP = '/tmp/s'; $env:Temp = '/etc'; Remove-Item $env:TEMP/x", False),
    ("Remove-Item env:TEMP; Remove-Item $env:TEMP/x", False)])
def test_powershell_tells_variables_apart_by_case_outside_windows(command, allowed):
    assert remove(command, "PowerShell") is allowed


KEPT_OUT = [
    "env -u TMPDIR", "env -uTMPDIR", "env --unset TMPDIR", "env --unset=TMPDIR", "env -vu TMPDIR", "env -u A -u TMPDIR",
    "env -u $NAME", "env -i", "env -", "env -iv", "env --ignore-environment", "env --ignore-env", "env -i A=1", "env --other",
    "env TMPDIR=/etc", "TMPDIR=/etc", "exec -c", "exec -cl", "exec -a name -c", "sudo", "sudo -E", "sudo -u user", "doas",
    "nice -n 5 env -u TMPDIR", "env -u TMPDIR nice -n 5", "env A=1 env -i", "timeout 5 sudo", "command env -i",
    "/usr/bin/env -i", "env -u TMPDIR atc run T-1 --memory 1 --", "atc run T-1 --memory 1 -- env -i",
    "TMPDIR=/etc atc run T-1 --memory 1 --", "atc run T-1 --memory 1 -- env TMPDIR=/etc"]
LEFT_ALONE = ["", "A=1", "env", "env A=1", "env -v", "env -u A", "env --unset=A", "env -a name", "env --argv0=name", "env --",
              "exec", "exec -a c", "nice -n 5", "timeout 5", "atc run T-1 --memory 1 --"]


@pytest.mark.parametrize("wrapper", KEPT_OUT)
def test_a_nested_shell_does_not_know_a_variable_its_wrapper_takes_away(monkeypatch, wrapper):
    monkeypatch.setenv("TMPDIR", "/tmp")
    assert not remove(f"{wrapper} sh -c 'rm -rf $TMPDIR/x'")
    assert not remove(f"{wrapper} sh -c 'nice sh -c \"rm -rf \\$TMPDIR/x\"'")
    assert not remove(f"{wrapper} pwsh -c 'Remove-Item Temp:/x'")
    assert remove(f"{wrapper} sh -c 'TMPDIR=/tmp; rm -rf $TMPDIR/x'")


@pytest.mark.parametrize("wrapper", LEFT_ALONE)
def test_a_nested_shell_knows_a_variable_its_wrapper_leaves(monkeypatch, wrapper):
    monkeypatch.setenv("TMPDIR", "/tmp")
    assert remove(f"{wrapper} sh -c 'rm -rf $TMPDIR/x'")
    assert remove(f"{wrapper} pwsh -c 'Remove-Item Temp:/x'")


@pytest.mark.parametrize("wrapper", ["sudo", "doas"])
def test_the_values_of_a_loop_stay_known_behind_a_wrapper_that_changes_the_environment(wrapper):
    assert remove(f"{wrapper} sh -c 'for d in a b; do rm -rf /tmp/$d; done'")
    assert not remove(f"{wrapper} sh -c 'for d in a /etc; do rm -rf $d; done'")


@pytest.mark.parametrize("tool, before", [
    ("Bash", "source ./f"), ("PowerShell", "[Environment]::SetEnvironmentVariable('TMPDIR','/etc')")])
def test_a_nested_powershell_does_not_know_its_temp_drive_after_a_change_that_names_no_variable(tool, before):
    assert remove("pwsh -c 'Remove-Item Temp:/x'", tool)
    assert not remove(f"{before}; pwsh -c 'Remove-Item Temp:/x'", tool)


@pytest.mark.parametrize("wrapper", ["env -u TMPDIR", "env -i", "sudo"])
def test_a_wrapper_takes_no_variable_away_on_windows(monkeypatch, wrapper):
    monkeypatch.setattr(shell_words, "WINDOWS", True)
    script = ("bash", "rm -rf $TMPDIR/x")
    monkeypatch.setenv("TMPDIR", "C:/t")
    found = write_targets.nested_writes(script, write_targets.Shell("", "C:/h", pwsh=False), (), True, passed=[wrapper.split()])
    assert [target.replace("\\", "/").lower() for target in found] == ["c:/t/x"]


def test_the_temp_drive_is_the_directory_net_takes(monkeypatch):
    monkeypatch.setenv("TEMP", "/etc")
    assert remove("Set-Content Temp:/f x", "PowerShell")
    monkeypatch.setenv("TMPDIR", "/etc")
    assert not remove("Set-Content Temp:/f x", "PowerShell")


# The temporary directory


@pytest.mark.parametrize("entry, environ, expected", [
    ("%TEMP%", {}, ["/tmp"]), ("$TMP", {"TMP": "", "TMPDIR": ""}, ["/tmp"]),
    ("${TEMP}/x", {"TMPDIR": "/var/t"}, ["/var/t/x", "/tmp/x"]),
    ("%TEMP%", {"TEMP": "/own", "TMP": "/other", "TMPDIR": "/var/t"}, ["/own", "/var/t", "/tmp"]),
    ("$TMPDIR", {"TMPDIR": "/var/t"}, ["/var/t"]), ("$TMPDIR", {}, []), ("x/$TEMP", {"TMPDIR": "/var/t"}, [])])
def test_an_entry_stands_for_every_temporary_directory(monkeypatch, entry, environ, expected):
    monkeypatch.setattr(ge.os.path, "realpath", lambda path: path)
    assert ge.is_temporary(entry) and ge.temporary_roots(entry, Path("/home/u"), environ) == expected


@pytest.mark.parametrize("value", [None, "", "t", "./t", "../t", "~/t", "."])
@pytest.mark.parametrize("entry", ["$TMPDIR", "${TMPDIR}/x", "$TMPDIR/$TEMP", "%TEMP%", "%TMP%/x"])
def test_a_value_that_names_no_place_gives_no_root_wherever_it_is_read(monkeypatch, tmp_path, entry, value):
    environ = {} if value is None else dict.fromkeys(NAMES, value)
    found = []
    for name in ("one", "two"):
        (tmp_path / name).mkdir()
        monkeypatch.chdir(tmp_path / name)
        found.append(ge.temporary_roots(entry, Path("/home/u"), environ))
    tail = "/x" if entry.endswith("/x") else ""
    expected = [] if "TMPDIR" in entry else list(dict.fromkeys([f"/tmp{tail}", os.path.realpath(f"/tmp{tail}")]))
    assert found == [expected, expected]


@pytest.mark.parametrize("entry, environ, told", [
    ("$TMPDIR", {}, ["TMPDIR is not set"]), ("$TMPDIR", {"TMPDIR": ""}, ["TMPDIR is empty"]),
    ("%TEMP%", {"TMPDIR": "t"}, ["TMPDIR is relative (t)"]), ("%TEMP%", {"TEMP": "", "TMPDIR": "/t"}, ["TEMP is empty"]),
    ("%TEMP%", {}, []), ("$TMPDIR", {"TMPDIR": "/t"}, []), ("~/.atc", {"TMPDIR": ""}, [])])
def test_a_value_that_gives_no_root_is_told(entry, environ, told):
    assert ge.temporary_notes({"agent_write_roots": [entry]}, environ) == [
        f"  {entry} in agent_write_roots: {why}, so it gives no write root" for why in told]


def test_a_temporary_directory_counts_in_its_resolved_form_too(monkeypatch):
    monkeypatch.setattr(ge.os.path, "realpath", lambda path: "/private" + path)
    assert ge.temporary_roots("%TEMP%", Path("/home/u"), {"TMPDIR": "/var/t"}) == [
        "/var/t", "/private/var/t", "/tmp", "/private/tmp"]


@pytest.mark.parametrize("windows, expected", [(True, ["TEMP", "X", "TMPDIR"]), (False, ["X"])])
def test_the_temporary_variables_are_in_the_key_on_windows_only(monkeypatch, windows, expected):
    monkeypatch.setattr(shell_words, "WINDOWS", windows)
    assert ge.env_names({"agent_write_roots": ["%TEMP%/$X", "$TMPDIR", "~/.atc"]}) == expected
    assert ge.is_temporary("%TEMP%") is not windows


# The ratchet


OWNER = table(["/ws"], {"%TEMP%": ["/var/t", "/tmp"]})


@pytest.mark.parametrize("session", [["/tmp/session", "/tmp"], ["/tmp"], ["/home/x", "/tmp"]],
                         ids=["another TMPDIR", "none", "one outside every root"])
def test_a_sessions_variables_neither_add_nor_take_a_root(session):
    merged, retained = hook_state.ratchet(OWNER, table(["/ws"], {"%TEMP%": session}))
    assert merged == OWNER
    assert retained["write_roots"] == [form(root) for root in session if root == "/home/x"]


@pytest.mark.parametrize("base, fresh, expected", [
    (OWNER, table(["/ws"], {}), ["/ws"]),
    (OWNER, table(["/ws"], {"%TEMP%/a": ["/var/t/a", "/tmp/a"]}), ["/ws", "/var/t/a", "/tmp/a"]),
    (OWNER, table(["/ws", "/tmp"], {}), ["/ws", "/tmp"]),
    (table(["/ws"], {"%TEMP%/a": ["/tmp/a"]}), table(["/ws"], {"%TEMP%": ["/tmp"]}), ["/ws", "/tmp/a"]),
    (table(["/ws", "/x"], {"%TEMP%": ["/tmp"]}), table(["/ws", "/x"], {"%TEMP%": ["/x", "/tmp"]}), ["/ws", "/x", "/tmp"]),
    (table(["/ws"], {}), table(["/ws"], {"%TEMP%": ["/tmp"]}), ["/ws"]),
    (table(["/ws", "/s/a"], {"%TEMP%": ["/tmp"]}), table(["/ws"], {"%TEMP%": ["/s"]}), ["/ws", "/tmp"])],
    ids=["removed", "narrowed", "written out", "widened", "a root that is a session's TMPDIR", "added", "removed below a session's TMPDIR"])
def test_an_edit_of_the_map_tightens_and_only_a_reset_loosens(base, fresh, expected):
    assert shell_words.write_roots(hook_state.ratchet(base, fresh)[0]) == [*map(form, expected)]


def test_a_root_that_differs_in_case_is_another_one():
    merged, retained = hook_state.ratchet(table(["/home/u/atc"], {}), table(["/home/u/ATC"], {}))
    assert merged["write_roots"] == [] and retained["write_roots"] == [form("/home/u/ATC")]


def test_a_baseline_of_1_0_0_takes_the_new_spelling_and_waits_for_the_temporary_directory():
    rule = {"id": "state", "modes": ["write"], "scope": None}
    old = {**table([]), "write_roots": ["\\home\\u\\atc", "\\home\\u\\atc\\%temp%"], "worktrees": ["\\home\\u\\atc\\worktrees"],
           "protected": ["\\home\\u\\atc\\map"], "filesystem": [{**rule, "glob": "/home/u/atc/state/**"}]}
    fresh = table(["/home/u/ATC"], {"%TEMP%": ["/tmp"]}, worktrees=[form("/home/u/ATC/worktrees")],
                  protected=[form("/home/u/ATC/Map")], filesystem=[{**rule, "glob": "/home/u/ATC/State/**"}])
    merged, retained = hook_state.ratchet(old, fresh)
    assert retained == {"rules": [], "write_roots": [form("/tmp")]}
    assert merged == {**fresh, "temporary": {"%TEMP%": []}}
    assert write(merged, "/home/u/ATC/x") is None and write(merged, "/tmp/x") is not None


def test_rules_whose_scope_differs_in_case_are_one():
    rules = [{"id": "env", "glob": "**/.env", "modes": ["write"], "scope": [{"base": form(base), "depth": 0}]}
             for base in ("/home/u/atc", "/home/u/ATC")]
    merged, retained = hook_state.ratchet(table([], filesystem=[rules[0]]), table([], filesystem=[rules[1]]))
    assert retained["rules"] == [] and merged["filesystem"] == [rules[1]]


def test_command_rules_that_differ_in_case_are_two():
    rules = {flag: {"id": flag, "argv_prefix": ["git", "branch", flag]} for flag in ("-D", "-d")}
    merged, retained = hook_state.ratchet(table([], commands=[rules["-D"]]), table([], commands=[rules["-d"]]))
    assert retained["rules"] == ["-D (policy)"] and merged["commands"] == [rules["-d"], rules["-D"]]


# Through the state files


@pytest.fixture
def host(workspace: Path, home: Path, monkeypatch: pytest.MonkeyPatch):  # noqa: F811
    """A map with `%TEMP%`, and the edit of a file in one of the folders `owner` and `other` under a value of `TMPDIR`.
    They lie outside `/tmp`, always a write root here, which holds pytest's own directory on Linux."""
    workspace.write_text(workspace.read_text(encoding="utf-8").replace("  - ~/.atc\n", "  - ~/.atc\n  - \"%TEMP%\"\n"),
                         encoding="utf-8")

    def session(name: str | None) -> None:
        if name is None:
            monkeypatch.delenv("TMPDIR", raising=False)
        else:
            monkeypatch.setenv("TMPDIR", f"/srv/{name}")

    def edit(path: str) -> str | None:
        rules = hook_state.table_for(workspace, home, atc_home(home), time.monotonic() + 30)
        return write(rules, path)

    session.edit = edit
    session.file = lambda name: f"/srv/{name}/n.txt"
    session.baseline = paths(workspace, home)["baseline"]
    return session


def test_two_sessions_with_other_temporary_directories_leave_the_owners(host, workspace, home):  # noqa: F811
    host("owner")
    assert install(workspace, home) == 0
    before = json.loads(host.baseline.read_text(encoding="utf-8"))
    for name in ("other", None, "owner"):
        host(name)
        paths(workspace, home)["cache"].unlink(missing_ok=True)
        assert host.edit(host.file("owner")) is None and host.edit("/tmp/n.txt") is None
        assert "outside the directories" in host.edit(host.file("other"))
    assert json.loads(host.baseline.read_text(encoding="utf-8")) == before


def test_an_install_over_a_baseline_keeps_its_temporary_directory_and_a_reset_replaces_it(  # noqa: F811
        host, workspace, home, capsys):
    host("owner")
    assert install(workspace, home) == 0
    host("other")
    assert install(workspace, home) == 0
    assert host.edit(host.file("owner")) is None and host.edit(host.file("other")) is not None
    capsys.readouterr()
    assert guard.main(["--reset", "--yes", "--json"], root=workspace.parent, home=home) == 0
    plan = json.loads(capsys.readouterr().out)
    assert norm(Path(host.file("other")).parent) in map(form, plan["adds_write_roots"])
    assert norm(Path(host.file("owner")).parent) in map(form, plan["drops_write_roots"])
    assert host.edit(host.file("other")) is None and host.edit(host.file("owner")) is not None


def test_one_reset_puts_the_temporary_directory_in_effect_after_an_upgrade(host, workspace, home, capsys):  # noqa: F811
    """A baseline as 1.0.0 wrote it where TEMP is not set: every path in lower case, and `%temp%` as a folder."""
    assert install(workspace, home) == 0
    record = json.loads(host.baseline.read_text(encoding="utf-8"))
    del record["table"]["temporary"]
    record["table"]["write_roots"] = [*map(str.lower, record["table"]["write_roots"]), norm(workspace.parent).lower() + "\\%temp%"]
    host.baseline.write_text(json.dumps(record), encoding="utf-8")
    assert host.edit("/tmp/n.txt").endswith("the terminal it runs in.")
    assert host.edit(str(workspace.parent / "n.txt")) is None
    capsys.readouterr()
    assert guard.main([], root=workspace.parent, home=home) == 0
    shown = capsys.readouterr().out
    assert "write roots not in effect: /tmp" in shown and "atc guard --reset" in shown
    assert guard.main(["--reset", "--yes"], root=workspace.parent, home=home) == 0
    assert "add write root /tmp" in capsys.readouterr().out
    assert host.edit("/tmp/n.txt") is None


def test_the_reports_of_guard_and_of_a_reset_name_usable_roots(host, workspace, home, capsys):  # noqa: F811
    assert install(workspace, home) == 0

    def told(*argv: str) -> dict:
        capsys.readouterr()
        guard.main([*argv, "--json"], root=workspace.parent, home=home)
        return json.loads(capsys.readouterr().out)

    current = told()
    assert current["verdict"] == "CURRENT" and "/tmp" in current["write_roots"]
    settings = home / ".claude" / "settings.json"
    kept = settings.read_bytes()
    settings.write_text("{}", encoding="utf-8")
    refused = told()
    assert refused["verdict"] != "CURRENT" and "/tmp" in refused["write_roots"]
    settings.write_bytes(kept)
    workspace.write_text(workspace.read_text(encoding="utf-8").replace('  - "%TEMP%"\n', ""), encoding="utf-8")
    assert "/tmp" in told("--reset", "--yes")["drops_write_roots"]


def test_a_reset_says_which_variable_gives_no_root(host, workspace, home, capsys, monkeypatch):  # noqa: F811
    assert install(workspace, home) == 0
    monkeypatch.setenv("TMPDIR", "")
    capsys.readouterr()
    assert guard.main(["--reset", "--yes"], root=workspace.parent, home=home) == 0
    assert "%TEMP% in agent_write_roots: TMPDIR is empty, so it gives no write root" in capsys.readouterr().out


# The disk


class Disk:
    """A Linux file system for the hook's calls: every path exists, and ``links`` lead elsewhere. ``asked`` holds each path
    a call named."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.links: dict[str, str] = {}
        self.closed: set[str] = set()  # directories no one may enter

    def answer(self, name: str, path: str) -> str | bool:
        self.asked.append(str(path))
        return self.links.get(str(path), str(path)) if name == "realpath" else True


@pytest.fixture
def disk(monkeypatch: pytest.MonkeyPatch) -> Disk:
    disk = Disk()
    own = {name: staticmethod(getattr(os.path, name)) for name in dir(os.path) if name[0] != "_"}
    asking = {name: staticmethod(partial(disk.answer, name)) for name in ("exists", "isdir", "realpath")}
    fake = type("Os", (), {"path": type("Path", (), {**own, **asking}), "name": "posix", "environ": {}, "X_OK": os.X_OK,
                           "access": staticmethod(lambda path, mode: str(path) not in disk.closed)})
    monkeypatch.setattr(hook.w, "os", fake)
    monkeypatch.setattr(hook, "os", fake)
    return disk


def test_a_change_to_a_directory_that_cannot_be_entered_is_uncertain(disk):
    disk.closed = {"/home/u/ATC"}
    assert not hook.w.steady(form("/home/u/ATC")) and hook.w.steady(form("/home/u"))


def test_the_worktree_of_a_path_is_cut_by_its_parts(disk, monkeypatch):
    monkeypatch.setattr(shell_words, "CASELESS", True)
    root = form("/home/u/İ/w")
    assert hook.tree_of(form("/home/u/İ/w/x/y".lower()), root) == form("/home/u/İ/w/x")


def test_the_disk_is_read_by_the_systems_own_path(disk):
    """`steady` and `tree_of` open no path with a backslash outside Windows."""
    assert hook.w.steady(form("/home/u/ATC"))
    assert hook.tree_of(form("/home/u/ATC/worktrees/x"), form("/home/u/ATC/worktrees")) == form("/home/u/ATC/worktrees/x")
    opened = [path for path in disk.asked if path != form(path)]
    assert {"/home/u/ATC", "/home/u/ATC/worktrees/x", "/home/u/ATC/worktrees/x/.git"} <= set(opened)


@pytest.mark.parametrize("caseless", [False, True], ids=["linux", "macos"])
def test_a_worktree_that_differs_in_case_is_the_sessions_own_only_where_the_system_says_so(disk, monkeypatch, caseless):
    monkeypatch.setattr(shell_words, "CASELESS", caseless)
    root = form("/home/u/ATC/worktrees")
    assert (hook.tree_of(form("/home/u/atc/worktrees/x"), root) is not None) is caseless
    entered = [("/home/u/ATC/worktrees/x", form("/home/u/ATC/worktrees/x"), root)]
    assert hook.cd_denial("Bash", entered, form("/home/u/ATC/worktrees/x/src")) is None
    assert (hook.cd_denial("Bash", entered, form("/home/u/ATC/worktrees/X/src")) is None) is caseless


@pytest.mark.parametrize("on_main, refused", [("/home/u/ATC/worktrees/t", True), ("/home/u/elsewhere", True), ("/other", False)],
                         ids=["named", "behind a link", "neither"])
def test_a_push_reads_the_branch_of_the_directory_a_subagent_changes_to(disk, monkeypatch, tmp_path, on_main, refused):
    main, topic = git_repo(tmp_path / "main", "main"), git_repo(tmp_path / "topic", "topic")
    monkeypatch.setattr(hook, "Path", lambda path: main if path == on_main else topic)
    rules = table(["/home/u/ATC"], worktrees=[form("/home/u/ATC/worktrees")], commands=[
        {"id": "git-push-main", "argv_prefix": ["git", "push"], "push_targets": ["main"]}])
    payload = {"tool_name": "Bash", "tool_input": {"command": "cd /home/u/ATC/worktrees/t; git push"},
               "cwd": "/home/u/ATC", "agent_id": "a"}
    disk.links = {"/home/u/ATC/worktrees/t": "/home/u/elsewhere"}
    assert ("`git-push-main`" in (hook.decide(payload, rules, "claude") or "")) is refused
