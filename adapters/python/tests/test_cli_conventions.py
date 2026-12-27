"""shared/conformance/CLI.md: help form, metavars, the `--json` envelope, `--root`, refusals and their exit codes."""
from __future__ import annotations

import argparse
import ast
import io
import json
import re
from pathlib import Path

import atc_cli
import cli_conventions
import json_fields
import leftovers  # noqa: F401  (loaded for conftest's _no_host_leftovers)
import pytest
from test_atc_cli import (  # noqa: F401  (fixtures)
    LEAVES, NOT_CANONICAL, PARSERS, SUBCOMMANDS, _a_workspace_above_nothing, ascii_stdout, call, parsers)

from test_tooling import make_workspace, run_git

pytestmark = pytest.mark.integration
CONTRACT = Path(__file__).resolve().parents[3] / "shared" / "conformance" / "CLI.md"
TASK = "DEMO-0001"

# The first column of the metavar table of CLI.md § Help.
METAVAR_WORDS = {word for row in CONTRACT.read_text(encoding="utf-8").split("| Metavar | Value |")[1].split("\n\n")[0]
                 .splitlines()[2:] for word in re.findall(r"[A-Z_]+", row.split(" | ")[0])}


def metavar_ok(metavar: str) -> bool:
    return all(word in METAVAR_WORDS for word in re.split(r"[=,/]|\.\.\.", metavar) if word)


@pytest.mark.parametrize("subcommand", SUBCOMMANDS, ids=" ".join)
def test_every_argument_has_help_and_a_typed_metavar(subcommand: tuple[str, ...], monkeypatch: pytest.MonkeyPatch,
                                                     parsers: list[argparse.ArgumentParser]) -> None:  # noqa: F811
    ascii_stdout(monkeypatch)
    assert call([*subcommand, "--help"]) == 0
    for parser in parsers:
        for action in parser._actions:
            if isinstance(action, (argparse._HelpAction, argparse._SubParsersAction)):
                if isinstance(action, argparse._SubParsersAction):
                    assert all(choice.help for choice in action._choices_actions), parser.prog
                continue
            assert action.help, f"{parser.prog} {action.option_strings or action.dest} has no help"
            takes_value = action.nargs != 0 and not isinstance(action, (argparse._StoreTrueAction,
                                                                        argparse._StoreConstAction))
            if takes_value and action.choices is None:
                assert action.metavar and metavar_ok(action.metavar), \
                    f"{parser.prog} {action.option_strings or action.dest}: metavar {action.metavar!r}"


def test_every_metavar_of_the_table_is_shown(capsys: pytest.CaptureFixture[str]) -> None:
    for command in [*SUBCOMMANDS, ("hook",)]:
        assert call([*command, "--help"]) == 0
    shown = set(re.findall(r"\b[A-Z_]+(?=s?\b)", capsys.readouterr().out.replace("y/N", "")))
    assert METAVAR_WORDS and METAVAR_WORDS <= shown, METAVAR_WORDS - shown


def test_every_top_level_help_page_builds_and_names_its_parsers(parsers: list[argparse.ArgumentParser],
                                                               capsys: pytest.CaptureFixture[str]) -> None:  # noqa: F811
    for name in atc_cli.COMMANDS:
        assert call([name, "--help"]) == 0
    capsys.readouterr()
    assert parsers and all(parser.prog.startswith("atc ") for parser in parsers), [p.prog for p in parsers]


@pytest.mark.parametrize("subcommand", SUBCOMMANDS, ids=" ".join)
def test_every_help_page_ends_with_exit_and_see_lines(subcommand: tuple[str, ...],
                                                      capsys: pytest.CaptureFixture[str]) -> None:
    assert call([*subcommand, "--help"]) == 0
    block = capsys.readouterr().out.rstrip().split("\n\n")[-1].splitlines()
    assert block[0].startswith("Exit: ") and re.fullmatch(r"See: \S.+", block[-1]), block
    assert sum(line.startswith(("Exit: ", "See: ")) for line in block) == 2, block
    for reference in block[-1].removeprefix("See: ").split("; "):
        assert re.fullmatch(r"\S+\.md § \S.*", reference), f"{reference!r} names no document and section"


def test_top_level_help_groups_every_command(capsys: pytest.CaptureFixture[str]) -> None:
    assert atc_cli.main(["--help"]) == 0
    out = capsys.readouterr().out
    for group in ("Task lifecycle:", "Workspace:"):
        assert group in out
    listed = {line.split()[0] for line in out.splitlines() if line.startswith("  ") and line.split()}
    assert set(atc_cli.COMMANDS) <= listed
    assert ".py" not in out


def test_version_names_both_packages(capsys: pytest.CaptureFixture[str]) -> None:
    import tomllib

    from atc_testkit import __version__
    pyproject = Path(atc_cli.__file__).resolve().parents[2] / "pyproject.toml"
    project = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]
    assert project["name"] == "agent-traffic-control"
    assert atc_cli.main(["--version"]) == 0
    out = capsys.readouterr().out
    assert out.startswith(f"atc {project['version']} ") and f"(atc-testkit {__version__})" in out


def test_the_envelope_leads_with_command_verdict_exit_code_and_hint() -> None:
    wrapped = cli_conventions.envelope("atc x", 1, {"command": "x", "verdict": "STOP", "hint": "do y", "detail": 1})
    assert list(wrapped)[:4] == ["command", "verdict", "exit_code", "hint"]
    assert wrapped == {"command": "atc x", "verdict": "STOP", "exit_code": 1, "hint": "do y", "detail": 1}
    refused = cli_conventions.envelope("atc x", 1, {"refusal": {"verdict": "STOP", "hint": "do z"}})
    assert (refused["verdict"], refused["hint"]) == ("STOP", "do z")
    stopped = cli_conventions.envelope("atc x", 3, {"verdict": "FF", "refusal": {"verdict": "PARTIAL"}})
    assert stopped["verdict"] == "PARTIAL"
    assert cli_conventions.envelope("atc tests list", 0, [1], "scratches") == {
        "command": "atc tests list", "verdict": "OK", "exit_code": 0, "hint": None, "scratches": [1]}
    assert cli_conventions.envelope("atc y", 3, {})["verdict"] == "PARTIAL"


def test_atc_wraps_a_json_result_and_keeps_the_exit_code(monkeypatch: pytest.MonkeyPatch,
                                                         capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(atc_cli, "_dispatch", lambda command, rest, root: print(json.dumps({"tasks": []})) or 1)
    assert atc_cli.main(["task", "list", "--json"], checkout=NOT_CANONICAL) == 1
    assert json.loads(capsys.readouterr().out) == {"command": "atc task list", "verdict": "STOP", "exit_code": 1,
                                                   "hint": None, "tasks": []}


def without_json() -> dict[tuple[str, ...], set[str]]:
    """The commands CLI.md § Output lists as taking no `--json`, each with the options it takes it with."""
    table = CONTRACT.read_text(encoding="utf-8").split("These commands take no `--json`:")[1].split("\n\n")[1]
    found: dict[tuple[str, ...], set[str]] = {}
    for row in table.splitlines()[2:]:
        cell = row.split("|")[1]
        command, _, excepted = cell.partition("except with")
        [name] = re.findall(r"`atc ([^`]+)`", command)
        found[tuple(name.split())] = set(re.findall(r"`(--[a-z]+)`", excepted))
    return found


def forms_of_test() -> dict[str, list[str]]:
    """The arguments of each form of `atc test`: the plain run under "", the others under their option."""
    [group] = PARSERS[("test",)]._mutually_exclusive_groups
    forms = {"": [TASK]}
    for action in group._group_actions:
        [option] = action.option_strings
        forms[option] = [TASK, option, *(["mutants.json"] if action.nargs != 0 else [])]
    forms["--timings"], forms["--private"] = ["--timings"], ["--private"]
    return forms


def test_every_command_takes_json_or_is_listed_as_taking_none(capsys: pytest.CaptureFixture[str]) -> None:
    listed = without_json()
    assert set(listed) <= set(LEAVES), "a row names no command"
    assert {name for name, excepted in listed.items() if excepted} == {("test",)}
    for name in LEAVES:
        takes = name in PARSERS and any("--json" in action.option_strings for action in PARSERS[name]._actions)
        assert takes == (name not in listed or bool(listed[name])), " ".join(name)
    forms = forms_of_test()
    assert listed[("test",)] <= set(forms)
    for form, arguments in forms.items():
        if form in listed[("test",)]:
            continue
        tail = ["--", "x"] if form == "--private" else []
        assert call(["test", *arguments, "--json", *tail]) == 2, form
        captured = capsys.readouterr()
        assert "--json goes with --candidate or --timings" in captured.err and captured.out == "", form


# One call per command that takes `--json`, and per form of `atc test` that does: its arguments and its exit code.
SHAPES = {
    ("task", "create"): (["a title", "--project", "absent"], 2),
    ("task", "update"): ([TASK, "--decision", "x"], 2),
    ("task", "list"): (["--project", "demo"], 0),
    ("task", "resume"): ([TASK], 2),
    ("task", "report"): ([TASK], 2),
    ("task", "close"): ([TASK], 2),
    ("task", "cost"): (["--project", "demo"], 0),
    ("policy", "render"): ([TASK], 2),
    ("integrate",): ([TASK, "--check"], 2),
    ("push",): (["root", "--check"], 1),
    ("init",): (["--governance-source", "owner/repo"], 1),
    ("add",): (["Bad_Name"], 2),
    ("remove",): (["demo", "--check"], 0),
    ("sync",): (["demo", "--check"], 1),
    ("doctor",): ([], 1),
    ("guard",): ([], 1),
    ("checkout",): (["demo", "0" * 40], 1),
    ("scratch", "list"): ([], 0),
    ("scratch", "clean"): ([TASK], 0),
    ("test", "--candidate"): ([TASK, "--candidate"], 2),
    ("test", "--timings"): (["--timings"], 0),
}


def test_every_json_result_starts_with_the_same_four_keys(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory,
                                                          monkeypatch: pytest.MonkeyPatch, atc_tmp: Path,
                                                          capsys: pytest.CaptureFixture[str]) -> None:
    listed = without_json()
    assert set(SHAPES) == ({name for name in LEAVES if name not in listed}
                           | {(*name, form) for name, forms in listed.items() for form in forms})
    root, project = make_workspace(tmp_path, tmp_path_factory, committed=True)
    with (project / "AGENTS.md").open("a", encoding="utf-8") as handle:
        handle.write("\n## Task records\n\n- Task prefix: DEMO\n")
    run_git(project, "commit", "-q", "-am", "declare the prefix")
    home = tmp_path / "home"
    home.mkdir()
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.setenv("ATC_ROOT", str(root))
    monkeypatch.chdir(root)
    wrong = {}
    for command, (arguments, expected) in SHAPES.items():
        words = [word for word in command if not word.startswith("-")]
        capsys.readouterr()
        code = call(["--root", str(root), *words, *arguments, "--json"])
        captured = capsys.readouterr()
        try:
            result = json.loads(captured.out)
        except ValueError:
            wrong[command] = (code, captured.out, captured.err)
            continue
        if (list(result)[:4] != ["command", "verdict", "exit_code", "hint"] or result["exit_code"] != code
                or result["command"] != "atc " + " ".join(words) or code != expected
                or not isinstance(result["hint"], str | None)
                or "refusal" in result and (not {"verdict", "reason", "detail", "hint"} <= set(result["refusal"])
                                            or result["refusal"]["verdict"] != result["verdict"])):
            wrong[command] = (code, result, captured.err)
    assert not wrong, "\n".join(f"{command}: {found}" for command, found in wrong.items())


def test_init_prints_its_result(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                capsys: pytest.CaptureFixture[str]) -> None:
    import bootstrap
    monkeypatch.setattr(bootstrap.shutil, "which", lambda name: "atc")
    assert call(["--root", str(tmp_path), "init", "--governance-source", "owner/repo", "--json"]) == 0
    captured = capsys.readouterr()
    json_fields.held("init", json.loads(captured.out))
    assert json.loads(captured.out) == {
        "command": "atc init", "verdict": "INITIALIZED", "exit_code": 0, "hint": None,
        "workspace": str(tmp_path.resolve()), "governance_source": "owner/repo", "install": None}
    assert captured.err.startswith("INITIALIZED workspace.yaml")
    monkeypatch.setattr(bootstrap.shutil, "which", lambda name: None)
    assert call(["--root", str(tmp_path), "init", "--governance-source", "owner/repo", "--force", "--json"]) == 0
    source = tmp_path.resolve().as_uri()
    assert json.loads(capsys.readouterr().out)["install"] == (
        f'uv tool install --force "git+{source}@TAG#subdirectory=adapters/python"')


@pytest.mark.parametrize(("reply", "code"), [("y\n", 0), ("n\n", 1), ("", 1)], ids=["yes", "no", "end of input"])
def test_remove_asks_on_stderr_and_an_end_of_input_is_no(
        tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str], reply: str, code: int) -> None:
    root, project = make_workspace(tmp_path, tmp_path_factory)
    path = root / "workspace.yaml"
    path.write_text(path.read_text(encoding="utf-8").replace("governance_checkout: .\n", "")
                    + "skill_harnesses:\n  demo: [claude]\n", encoding="utf-8")
    (root / "atc-manifest.yaml").unlink()  # a workspace directory that is no governance checkout
    worktrees = root / "worktrees" / "demo"
    worktrees.mkdir(parents=True)
    before = path.read_bytes()
    listing = {"project": "demo", "drops": ["projects.demo", "skill_harnesses.demo"],
               "removes": [str(worktrees.resolve())],
               "keeps": [str(project.resolve()), str((root / "state" / "demo-data").resolve())]}
    assert call(["--root", str(root), "remove", "demo", "--check", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {"command": "atc remove", "verdict": "CHECK", "exit_code": 0,
                                                   "hint": None, **listing}
    monkeypatch.setattr("sys.stdin", io.StringIO(reply))
    assert call(["--root", str(root), "remove", "demo", "--json"]) == code
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    assert "remove demo? [y/N] " in captured.err and "  drop projects.demo from workspace.yaml" in captured.err
    if code == 0:
        json_fields.held("remove", result)
        assert result == {"command": "atc remove", "verdict": "REMOVED", "exit_code": 0, "hint": None, **listing}
        assert not worktrees.exists() and path.read_bytes() != before
    else:
        assert (result["verdict"], result["refusal"]["reason"]) == ("STOP", "DECLINED") and "drops" not in result
        assert worktrees.is_dir() and path.read_bytes() == before


UNNAMED_HINT = "docs/TESTKIT.md and docs/ATC_HOME.md say what TMP_UNSUITABLE asks for"  # no TESTKIT_HINTS row


@pytest.mark.parametrize(("command", "argv"), [("test", ["--candidate"]), ("integrate", [])],
                         ids=["candidate", "integrate"])
def test_a_candidate_run_the_testkit_refuses_prints_its_refusal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                capsys: pytest.CaptureFixture[str], command: str,
                                                                argv: list[str]) -> None:
    import git_integrate

    def refuse(*_args, **_kwargs):
        raise git_integrate.locations.Refusal("TMP_UNSUITABLE", "too long")
    monkeypatch.setattr(git_integrate.locations, "enter", refuse)
    assert call(["--root", str(tmp_path), command, TASK, *argv, "--json"]) == 9
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    assert list(result.values())[:4] == [f"atc {command}", "REFUSED", 9, UNNAMED_HINT]
    assert (result["refusal"]["verdict"], result["refusal"]["reason"]) == ("REFUSED", "TMP_UNSUITABLE")
    assert captured.err == f"STOP TMP_UNSUITABLE: too long\nhint: {UNNAMED_HINT}\n"


@pytest.mark.parametrize("argv", [["create", "a title"], ["update", TASK, "--title", "t"], ["list"], ["resume", TASK],
                                  ["report", TASK], ["close", TASK], ["cost"]], ids=lambda argv: argv[0])
def test_a_task_command_the_testkit_refuses_prints_its_refusal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                               capsys: pytest.CaptureFixture[str],
                                                               argv: list[str]) -> None:
    import task_command

    def refuse(*_args, **_kwargs):
        raise task_command.locations.Refusal("TMP_UNSUITABLE", "too long")
    monkeypatch.setattr(task_command.hw, "workspace", refuse)
    assert call(["--root", str(tmp_path), "task", *argv]) == 9
    err = f"STOP TMP_UNSUITABLE: too long\nhint: {UNNAMED_HINT}\n"
    assert capsys.readouterr() == ("", err)
    assert call(["--root", str(tmp_path), "task", *argv, "--json"]) == 9
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {
        "command": f"atc task {argv[0]}", "verdict": "REFUSED", "exit_code": 9, "hint": UNNAMED_HINT,
        "refusal": {"verdict": "REFUSED", "reason": "TMP_UNSUITABLE", "detail": "too long", "hint": UNNAMED_HINT}}
    assert captured.err == err


@pytest.mark.parametrize(("name", "token"), [("Bad_Name", "PROJECT_NAME_INVALID"), ("root", "PROJECT_NAME_RESERVED")])
def test_bootstrap_add_exits_2_on_an_invalid_name(name: str, token: str, tmp_path: Path,
                                                  capsys: pytest.CaptureFixture[str]) -> None:
    import bootstrap
    assert bootstrap.add(tmp_path, name, None, []) == 2
    assert capsys.readouterr().err.startswith(f"ERROR {token} ")
    assert bootstrap.add(tmp_path, "fine", "not a url", []) == 2
    assert capsys.readouterr().err.startswith("ERROR URL_INVALID ")


@pytest.mark.parametrize("source", ["bad source!", "owner", "owner/repo/extra", "/repo", "owner/"])
def test_bootstrap_init_exits_2_on_an_invalid_governance_source_and_writes_nothing(
        source: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    import bootstrap
    assert bootstrap.init(tmp_path, source, force=False) == 2
    assert capsys.readouterr().err.startswith("ERROR GOVERNANCE_SOURCE_INVALID ")
    assert not (tmp_path / "workspace.yaml").exists()
    assert bootstrap.init(tmp_path, "owner-1/repo.name_2", force=False) == 0


def test_sync_names_an_unknown_project(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    import sync_project
    (tmp_path / "workspace.yaml").write_text(f"version: 1\nworkspace_root: {tmp_path.as_posix()}\nprojects: {{}}\n",
                                             encoding="utf-8")
    assert sync_project.main(["absent"], root=tmp_path) == 2
    assert capsys.readouterr().err.startswith("ERROR UNKNOWN_PROJECT ")


@pytest.mark.parametrize("argv", [["task", "cleanup"], ["worktree", "audit"], ["onboard", "demo"], ["classify"]],
                         ids=" ".join)
def test_a_removed_form_is_an_argparse_usage_error(argv: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    assert call(argv) == 2
    err = capsys.readouterr().err
    assert "usage:" in err or "unknown command" in err


def test_doctor_takes_json_and_refuses_unknown_arguments(monkeypatch: pytest.MonkeyPatch,
                                                         capsys: pytest.CaptureFixture[str]) -> None:
    import doctor
    monkeypatch.setattr(doctor, "diagnose", lambda root, readings: readings.update(
        worker_pool={"state": "off", "detail": "off"}, verifier_turn={}, memory=None, leftovers={}) or [
        doctor.Check("x", "ERROR", "d"), *[doctor.Check("w", "WARN", "d")] * 2, doctor.Check("n", "NOT_INITIALIZED", "d")])
    assert doctor.main(["--json"]) == 1
    result = json.loads(capsys.readouterr().out)
    json_fields.held("doctor", result)
    assert (result["verdict"], result["refusal"]["reason"]) == ("STOP", "NOT_READY")
    assert [result[f"{name}_count"] for name in ("error", "warning", "note", "not_initialized")] == [1, 2, 0, 1]
    assert result["checks"][:1] == [{"name": "x", "status": "ERROR", "detail": "d"}]
    with pytest.raises(SystemExit) as stop:
        doctor.main(["--bogus"])
    assert stop.value.code == 2


@pytest.mark.parametrize(("argv", "root", "rest"), [
    (["--root", "R", "sync", "--check"], "R", ["--check"]),
    (["--root=R", "sync", "demo"], "R", ["demo"]),
    (["sync", "demo"], None, ["demo"]),
], ids=["global root before", "global root equals", "no root"])
def test_the_global_root_is_resolved_before_the_subcommand_sees_its_arguments(
        argv: list[str], root: str | None, rest: list[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen: list = []
    (tmp_path / "workspace.yaml").write_text("version: 1\n", encoding="utf-8")
    monkeypatch.setenv("ATC_ROOT", str(tmp_path))
    monkeypatch.setattr(atc_cli, "_dispatch", lambda command, rest, resolved: seen.append((command, rest, resolved)) or 0)
    assert atc_cli.main(argv, checkout=NOT_CANONICAL) == 0
    assert seen == [("sync", rest, Path(root).resolve() if root else tmp_path.resolve())]


def test_every_command_a_hint_names_exists() -> None:
    from atc_cli import maintain
    leaves = {" ".join(("atc", *leaf)) for leaf in SUBCOMMANDS}
    for program, hints in cli_conventions.HINTS.items():
        for word, hint in hints.items():
            assert f"{program} {word}" not in leaves
            named = re.findall(r"\b(atc(?:-maintain)?) ([a-z]+)(?: ([a-z]+))?", hint)
            assert named, hint
            for tool, command, leaf in named:
                if tool == "atc-maintain":
                    assert command in maintain.COMMANDS, hint
                else:
                    assert {f"atc {command}", f"atc {command} {leaf}"} & leaves, hint
    assert {word for word, hint in cli_conventions.HINTS["atc"].items() if "atc-maintain" in hint} == (
        set(maintain.COMMANDS) - set(atc_cli.COMMANDS))


# Every refusal carries its fix (CLI.md § Output)

SCRIPTS = Path(cli_conventions.__file__).parent
MAINTAINER = {"maintain", "release_check", "validate_workspace", "policies"}  # serve atc-maintain alone
HINT_THIRD = {"Refusal", "_stop", "_error", "_refuse", "refused"}
TOKEN = re.compile(r"[A-Z][A-Z0-9]*(_[A-Z0-9]+)+|[A-Z]{2,}")


def constructed() -> list[tuple[str, ast.Call, str]]:
    """Each call by a plain or a dotted name in the modules of `atc`, with its module and the name's last part."""
    found = []
    for path in sorted(SCRIPTS.glob("*.py")):
        if path.stem in MAINTAINER:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and ast.unparse(node.func) != "locations.Refusal":
                found.append((path.stem, node, ast.unparse(node.func).rpartition(".")[2]))
    return found


def tokens_of(node: ast.expr) -> set[str]:
    return {part.value for part in ast.walk(node)
            if isinstance(part, ast.Constant) and isinstance(part.value, str) and TOKEN.fullmatch(part.value)}


def hint_of(call: ast.Call, position: int | None) -> ast.expr | None:
    named = next((keyword.value for keyword in call.keywords if keyword.arg == "hint"), None)
    return named or (call.args[position] if position is not None and len(call.args) > position else None)


def test_no_refusal_is_made_without_a_hint() -> None:
    seen, wrong = 0, []
    for module, call_, name in constructed():
        if name not in HINT_THIRD or not call_.args:
            continue
        seen += 1
        hint = hint_of(call_, 2)
        if hint is None or (isinstance(hint, ast.Constant) and not hint.value) or ".get(" in ast.unparse(hint):
            wrong.append(f"{module}:{call_.lineno}")
    assert seen > 80 and wrong == []


def test_each_token_that_takes_its_hint_from_a_table_has_a_row() -> None:
    """The literals of the calls, and those a relay hands on: a missing row is a KeyError in the refusal."""
    import git_preflight
    import integration_stop
    import managed_worktree
    import push
    import sync_project
    import verifier_turn
    from atc_testkit import workers
    tables = {"Refused": integration_stop.NEXT, "stop": integration_stop.NEXT, "SyncStop": sync_project.STOP_HINTS,
              "Result": managed_worktree.HINTS}
    relays = {"task_authority": ("Stop", integration_stop.NEXT), "content": ("ContentError", sync_project.STOP_HINTS),
              "manifest": ("ManifestError", sync_project.STOP_HINTS)}
    needed: list[tuple[str, str, dict]] = [
        ("verifier_turn", verifier_turn.TIMEOUT, integration_stop.NEXT),
        ("integration_candidate", workers.WAIT_TIMEOUT, integration_stop.NEXT)]
    for module, call_, name in constructed():
        if not call_.args:
            continue
        where = f"{module}:{call_.lineno}"
        if name in tables and hint_of(call_, None) is None:
            needed += [(where, token, tables[name]) for token in tokens_of(call_.args[0]) - {"OK"}]
        elif module in relays and name == relays[module][0]:
            needed += [(where, token, relays[module][1]) for token in tokens_of(call_.args[0])]
        elif module == "git_preflight" and name in ("report", "unpublished_stop"):
            stops = tokens_of(call_.args[0]) == {"STOP"}
            needed += [(where, token, git_preflight.NEXT) for token in tokens_of(call_.args[-1] if len(call_.args) < 3
                                                                                 else call_.args[1]) if stops]
    origin = next(node for node in ast.parse((SCRIPTS / "git_preflight.py").read_text(encoding="utf-8")).body
                  if isinstance(node, ast.FunctionDef) and node.name == "origin_stop")
    behind = {token for node in ast.walk(origin) if isinstance(node, ast.Return) and node.value
              for token in tokens_of(node.value)}
    assert behind == {"MAIN_BEHIND_ORIGIN", "MAIN_DIVERGED_FROM_ORIGIN"}
    for token in (*behind, "FETCH_FAILED"):
        needed += [("push", token, push.REFUSE_HINTS), ("git_preflight", token, git_preflight.NEXT)]
    assert len(needed) > 80
    assert [(where, token) for where, token, table in needed if not table.get(token)] == []


def test_every_refusal_class_prints_its_hint_and_then_its_extra_lines() -> None:
    import integration_stop
    import managed_worktree
    import sync_project
    from atc_testkit import locations
    refusals = [cli_conventions.Refusal("X", "d", "fix it"), integration_stop.Refused("RUNTIME", "d"),
                integration_stop.stop("REF_DRIFT", "d"), sync_project.SyncStop("NO_MANIFEST", "d"),
                managed_worktree.refusal(managed_worktree.Result("ALREADY_EXISTS", "t"), "DEMO-0001"),
                cli_conventions.from_testkit(locations.Refusal("MUTANTS_RUNNING", "d"))]
    for refusal in refusals:
        refusal.extra = ["  more"]
        assert refusal.hint and refusal.lines()[1:] == [f"hint: {refusal.hint}", "  more"]
        assert refusal.as_dict()["hint"] == refusal.hint
    assert refusals[4].hint == "atc task resume DEMO-0001"
    assert [refusal.code for refusal in refusals] == [1, 2, 1, 1, 1, 9]


@pytest.mark.parametrize("argv", [
    ["push", "--all", "demo"], ["push", "demo", "--yes"], ["push", "--yes"], ["push", "--all", "--yes", "--check"],
    ["remove", "demo", "--yes", "--check"], ["guard", "--yes"], ["guard", "--uninstall", "--yes"], ["task", "create"], ["task", "create", "--scope", "s"],
    ["task", "create", "a title", "--file", "TITLED"], ["task", "create", "--file", "UNTITLED"], ["integrate"],
], ids=" ".join)
@pytest.mark.parametrize("as_json", [[], ["--json"]], ids=["text", "json"])
def test_a_usage_error_found_after_parsing_is_text_and_changes_nothing(
        argv: list[str], as_json: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    """The workspace has no map worth reading, so a command that read it first would refuse with another token."""
    root = tmp_path / "ws"
    root.mkdir()
    for name, text in (("TITLED", "# a title\n"), ("UNTITLED", "## Scope\n\ns\n")):
        (tmp_path / name).write_text(text, encoding="utf-8")
    argv = [str(tmp_path / part) if part in ("TITLED", "UNTITLED") else part for part in argv]
    assert call(["--root", str(root), *argv, *as_json]) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err.startswith("usage: atc ") and ": error: " in captured.err
    assert list(root.iterdir()) == []


@pytest.mark.parametrize(("given", "example"), [("demo-0001", "DEMO-0001"), ("demo", "TRIP-0001")])
def test_a_malformed_task_id_shows_the_form(given: str, example: str) -> None:
    import task_records
    with pytest.raises(cli_conventions.Refusal) as stopped:
        task_records.require_id(given)
    assert (stopped.value.token, stopped.value.code) == ("TASK_INVALID", 2)
    assert stopped.value.hint == f"task IDs are upper case, a prefix and a number: {example}"


@pytest.mark.parametrize(("value", "kept"), [
    ("2026-11-17", "2026-11-17"), ("2026-11-17Z", "2026-11-17"), ("2026-11-17T08", "2026-11-17T08"),
    ("2026-11-17T08:00Z", "2026-11-17T08:00"), ("2026-11-17T08:00:01Z", "2026-11-17T08:00:01"),
    ("yesterday", None), ("2026-13-01", None), ("2026-11-17T25:00", None), ("2026-11-17 08:00", None), ("20261117", None),
    ("2026-W47-2", None), ("2026-11-17T08:00+02:00", None), ("", None)])
def test_a_date_is_utc_and_compares_with_the_stored_times(value: str, kept: str | None) -> None:
    if kept is not None:
        assert cli_conventions.utc_date(value) == kept
        return
    with pytest.raises(argparse.ArgumentTypeError, match="expects a UTC date or time such as 2026-11-17"):
        cli_conventions.utc_date(value)


@pytest.mark.parametrize("argv", [["task", "cost", "--since", "yesterday"], ["test", "--timings", "--since", "yesterday"]],
                         ids=lambda argv: argv[0])
def test_a_since_that_is_no_date_is_a_usage_error(argv: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    assert call(argv) == 2
    assert "argument --since: expects a UTC date or time" in capsys.readouterr().err


@pytest.mark.parametrize(("value", "shortest", "ok"), [
    ("ABCDEF1", 7, True), ("a" * 40, 7, True), ("abcdef", 7, False), ("a" * 41, 7, False), ("HEAD", 7, False),
    ("a" * 11, 12, False), ("a" * 12, 12, True)])
def test_a_commit_is_named_by_hex_characters(value: str, shortest: int, ok: bool) -> None:
    if ok:
        assert cli_conventions.commit_sha(value, "--sha", shortest) == value.lower()
        return
    with pytest.raises(cli_conventions.Refusal) as refused:
        cli_conventions.commit_sha(value, "--sha", shortest)
    assert refused.value.lines() == [f"ERROR SHA_INVALID --sha {value} is not {shortest} to 40 hex characters",
                                     "hint: name the commit's SHA"]


# One condition, one token and one exit code (CLI.md § Tokens)

@pytest.fixture
def tasks_root(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A workspace whose project demo declares the prefix DEMO and holds the record DEMO-0001 on main."""
    root, project = make_workspace(tmp_path, tmp_path_factory, committed=True)
    text = (project / "AGENTS.md").read_text(encoding="utf-8")
    if "## Task records" not in text:
        (project / "AGENTS.md").write_text(text + "\n## Task records\n\n- Task prefix: DEMO\n", encoding="utf-8")
    (project / ".atc" / "tasks").mkdir(parents=True)
    (project / ".atc" / "tasks" / f"{TASK}.yaml").write_text(
        f"task_id: {TASK}\ntitle: a task\nrepository: demo\nbranch: claude+{TASK}\ntests: strict\n", encoding="utf-8")
    run_git(project, "add", "-A")
    run_git(project, "commit", "-q", "-m", "a record")
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.chdir(project)
    return root


SHA = "0" * 40
CONDITIONS = {
    # condition: (token, exit code, the commands)
    "map": ("MAP_INVALID", 2, [
        ["task", "create", "t"], ["task", "update", TASK, "--decision", "d"], ["task", "list"], ["task", "list", TASK],
        ["task", "resume", TASK], ["task", "report", TASK], ["task", "close", TASK], ["task", "cost"], ["test", TASK],
        ["test", TASK, "--candidate"], ["test", "--timings", "--project", "demo"], ["integrate", TASK, "--check"],
        ["push"], ["checkout", "demo", SHA], ["sync"], ["policy", "render", TASK], ["scratch", "list"],
        ["scratch", "clean", TASK], ["add", "other"], ["remove", "demo"], ["guard"]]),
    "project": ("UNKNOWN_PROJECT", 2, [
        ["task", "create", "t", "--project", "nope"], ["task", "list", "--project", "nope"],
        ["task", "cost", "--project", "nope"], ["test", "--timings", "--project", "nope"], ["push", "nope"],
        ["checkout", "nope", SHA], ["sync", "nope"], ["sync", "root"], ["remove", "nope"]]),
    "task": ("UNKNOWN_TASK", 2, [
        [*command, task] for task in ("DEMO-0009", "NOPE-0001") for command in (
            ["task", "update", "--decision", "d"], ["task", "list"], ["task", "resume"], ["task", "report"],
            ["task", "close"], ["test"], ["test", "--candidate"], ["integrate", "--check"], ["policy", "render"])]),
    "sha form": ("SHA_INVALID", 2, [
        ["integrate", TASK, "--check", "--sha", "HEAD"], ["integrate", TASK, "--check", "--sha", "0" * 11],
        ["test", TASK, "--sha", "HEAD"], ["test", TASK, "--lint", "--sha", "0" * 6],
        ["test", TASK, "--candidate", "--sha", "0" * 11], ["checkout", "demo", "main"], ["checkout", "demo", "0" * 6],
        ["sync", "--revision", "HEAD"], ["sync", "--revision", "0" * 41]]),
    "task form": ("TASK_INVALID", 2, [
        [*command, "demo-1x"] for command in (
            ["scratch", "list"], ["scratch", "clean"], ["task", "resume"], ["task", "close"], ["test"], ["integrate"],
            ["policy", "render"], ["checkout", "demo", SHA, "--no-git", "--task"])]),
    "no commit": ("SHA_NOT_FOUND", 1, [
        ["integrate", TASK, "--check", "--sha", SHA], ["test", TASK, "--candidate", "--sha", SHA],
        ["checkout", "demo", SHA], ["checkout", "demo", SHA, "--no-git", "--task", TASK], ["sync", "--revision", SHA]]),
    "no branch": ("NO_BRANCH", 1, [["integrate", TASK, "--check"], ["test", TASK, "--candidate"],
                                   ["task", "report", TASK]]),
    "no worktree": ("NO_WORKTREE", 1, [["task", "resume", TASK], ["test", TASK], ["policy", "render", TASK],
                                       ["task", "update", TASK, "--decision", "d"]]),
    "no main": ("NO_MAIN", 2, [["push", "demo"], ["task", "list"]]),
}


@pytest.mark.parametrize("condition", CONDITIONS)
def test_one_condition_has_one_token_and_one_exit_code(condition: str, tasks_root: Path,
                                                       capsys: pytest.CaptureFixture[str]) -> None:
    token, code, commands = CONDITIONS[condition]
    if condition == "map":
        (tasks_root / "workspace.yaml").write_text("version: 1\nprojects: [\n", encoding="utf-8")
    elif condition == "no main":
        run_git(tasks_root / "projects" / "demo", "branch", "-m", "main", "trunk")
    head = f"STOP {token}: " if code == 1 else f"ERROR {token} "
    wrong = []
    for command in commands:
        found = call(["--root", str(tasks_root), *command])
        printed = capsys.readouterr()  # `push` writes its line per repository to stdout
        lines = [line.strip() for line in (printed.out + printed.err).splitlines()]
        at = next((i for i, line in enumerate(lines) if line.startswith(("STOP ", "ERROR "))), None)
        if found != code or at is None or not lines[at].startswith(head) or not lines[at + 1].startswith("hint: "):
            wrong.append((" ".join(command), found, lines))
    assert wrong == []
