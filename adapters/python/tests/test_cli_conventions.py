"""shared/conformance/CLI.md: help form, metavars, the `--json` envelope, `--root`, refusals and their exit codes."""
from __future__ import annotations

import argparse
import ast
from collections.abc import Callable
from dataclasses import dataclass, field
import io
import json
import re
import shutil
import subprocess
from pathlib import Path

import atc_cli
import cli_conventions
import git_history
import guard
import integration_target
import json_fields
import leftovers  # noqa: F401  (loaded for conftest's _no_host_leftovers)
import pytest
import release_pin
import sync_project
from test_atc_cli import (  # noqa: F401  (fixtures)
    LEAVES, NOT_CANONICAL, PARSERS, SUBCOMMANDS, _a_workspace_above_nothing, ascii_stdout, call, parsers)

from test_tooling import IDENTITY, RELEASE, make_workspace, run_git

pytestmark = pytest.mark.integration
CONTRACT = Path(__file__).resolve().parents[3] / "shared" / "conformance" / "CLI.md"
TASK = "DEMO-0001"

# The first column of the metavar table of CLI.md § Help.
METAVAR_WORDS = {word for row in CONTRACT.read_text(encoding="utf-8").split("| Metavar | Value |")[1].split("\n\n")[0]
                 .splitlines()[2:] for word in re.findall(r"[A-Z_]+", row.split(" | ")[0])}


def metavar_ok(metavar: str) -> bool:
    return all(word in METAVAR_WORDS for word in re.split(r"[=,/:]|\.\.\.", metavar) if word)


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
    ("host",): (["--first", "absent"], 2),
    ("standing",): ([], 0),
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
        f'uv tool install --force --python {release_pin.PYTHON} "git+{source}@TAG#subdirectory=adapters/python"')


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
        worker_pool={"state": "off", "detail": "off"}, host={}, memory=None, leftovers={}) or [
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


# A command in a printed line can be copied (CLI.md § Output)

PACKAGE = Path(atc_cli.__file__).parent
SUBCOMMAND_WORDS = {word for leaf in SUBCOMMANDS for word in leaf} | {"validate", "policies", "release", "check"}
NAMED = re.compile(r"\b(?:atc-maintain|atc)(?= (?:" + "|".join(sorted(SUBCOMMAND_WORDS - {"root"})) + r")\b)"
                   r"((?: [^\s;,:.()`'\"]+)*)")
FIXED_VALUES = {"none", "root", "full"}  # `--tests none`, `--project root`, `--pace full`
OPERAND = re.compile(r"-.*|[A-Z][A-Z0-9_-]*|<.*|\{.*|\N{REPLACEMENT CHARACTER}.*")  # the last is a value filled in
PARSER_TEXTS = {"form", "add_argument", "ArgumentParser", "add_parser", "add_mutually_exclusive_group"}


def printed_texts(source: str) -> list[tuple[int, str]]:
    """The strings of ``source`` outside docstrings, regular expressions and parser texts, an f-string's values each
    one replacement character."""
    found: list[tuple[int, str]] = []

    def walk(node: ast.AST) -> None:
        if isinstance(node, ast.Call) and ast.unparse(node.func).rpartition(".")[2] in PARSER_TEXTS | {"compile"}:
            return
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            found.append((node.lineno, node.value))
        elif isinstance(node, ast.JoinedStr):
            found.append((node.lineno, "".join(part.value if isinstance(part, ast.Constant) else "\N{REPLACEMENT CHARACTER}"
                                               for part in node.values)))
        else:
            for child in ast.iter_child_nodes(node):
                if not (isinstance(child, ast.Expr) and isinstance(child.value, ast.Constant)):
                    walk(child)
    walk(ast.parse(source))
    return found


def running_on(source: str) -> list[tuple[int, str]]:
    """Each command of `atc` in a printed text of ``source`` whose words run into the sentence around it."""
    return [(line, f"{command[0]} <- {word}") for line, text in printed_texts(source) if not text.startswith("usage:")
            for command in NAMED.finditer(text) for given in command[1].partition(" again")[0].split()
            for word in [given.rstrip("\N{REPLACEMENT CHARACTER}") or "-"]
            if word not in SUBCOMMAND_WORDS | FIXED_VALUES and not OPERAND.fullmatch(word)]


def test_a_command_can_be_copied_from_every_text() -> None:
    texts = {path.name: path.read_text(encoding="utf-8") for path in PACKAGE.rglob("*.py")}
    assert sum(len(NAMED.findall(text)) for source in texts.values() for _, text in printed_texts(source)) > 40
    assert {name: found for name, source in texts.items() if (found := running_on(source))} == {}


@pytest.mark.parametrize(("text", "found"), [
    ('f"atc sync {name} pins it"', 2), ('f"atc sync{names}"', 0), ('f"atc sync {name}; then"', 0), ('"run atc add NAME again"', 0),
    ('"to list: atc task list ID -v"', 0), ('"atc integrate {id} --check the one"', 2), ('"atc doctor (or ask)"', 0),
    ('"usage: atc init | add"', 0), ('parser.add_argument("x", help="atc sync pins it")', 0)])
def test_a_command_that_runs_into_its_sentence_is_found(text: str, found: int) -> None:
    assert len(running_on(f"x = {text}\n")) == found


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
    from atc_testkit import host, workers
    tables = {"Refused": integration_stop.NEXT, "stop": integration_stop.NEXT, "SyncStop": sync_project.STOP_HINTS,
              "Result": managed_worktree.HINTS}
    relays = {"task_authority": ("Stop", integration_stop.NEXT), "content": ("ContentError", sync_project.STOP_HINTS),
              "manifest": ("ManifestError", sync_project.STOP_HINTS)}
    needed: list[tuple[str, str, dict]] = [
        ("verification_start", host.TURN_TIMEOUT, integration_stop.NEXT),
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


# One state, one token and one exit code in every command (CLI.md § Tokens)

SHA = "0" * 40
BRANCH = f"claude+{TASK}"
RECORD = f".atc/tasks/{TASK}.yaml"
RECORD_TEXT = f"task_id: {TASK}\ntitle: a task\nrepository: demo\nbranch: {BRANCH}\nscope: s\ntests: none\n" \
              "authority: {edit: true, commit: true, push_topic: false, integrate_main: false, push_main: false, " \
              "deploy: false}\n"
# The answers of a call a state does not stop: exit 0, and exit 0 with the state's token in a warning.
WORKS, WARNS = "works", "warns"
Answer = tuple[str, int] | str


@dataclass(frozen=True)
class Call:
    """One form of a command: its arguments and the narrowest thing it is given. ``TASK`` stands for the task of the
    state, ``SHA`` for the commit of demo and ``REVISION`` for the one of the governance checkout."""
    argv: tuple[str, ...]
    takes: str


def forms(takes: str, *lines: str) -> dict[str, Call]:
    return {line: Call(tuple(line.split()), takes) for line in lines}


RUN = "run TASK --memory 1 --minutes 1 -- git --help"  # a help flag behind `--` is the command's own
CALLS = {
    **forms("workspace", "task list", "task list --all", "task list --project root", "task create t --project root",
            "task cost", "test --timings", "push root --check", "push", "push --check", "push --all", "sync", "sync --check", "doctor", "guard",
            "scratch list", "host", "host --clear", "standing"),
    **forms("project", "task create t --project demo", "task list --project demo", "task cost --project demo",
            "test --timings --project demo", "push demo", "push demo --check", "sync demo", "sync demo --check",
            "add demo", "remove demo --check", "host --first demo"),
    **forms("task", "task update TASK --decision d", "task list TASK", "task resume TASK", "task report TASK --done d",
            "task close TASK --check", "task close TASK --abandon --check", "task cost TASK", "test TASK",
            "test TASK --candidate", "policy render TASK --check", "integrate TASK", "integrate TASK --check",
            "scratch list TASK", "scratch clean TASK", "host --first TASK", RUN),
    **forms("commit", "integrate TASK --sha SHA --check", "test TASK --sha SHA", "test TASK --candidate --sha SHA",
            "checkout demo SHA", "checkout demo SHA --no-git", "checkout demo SHA --no-git --task TASK",
            "sync --revision REVISION"),
    **forms("workspace", "init --governance-source owner/repo"),  # last: it writes a missing map
}


def git_out(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


@dataclass
class World:
    """The throwaway workspace a state is set up in, and what its calls name."""
    root: Path
    demo: Path
    patch: pytest.MonkeyPatch
    task: str = TASK
    sha: str = ""
    revision: str = ""
    checkout: Path = NOT_CANONICAL
    named: bool = True

    @property
    def worktree(self) -> Path:
        return self.root / "worktrees" / "demo" / BRANCH

    def map(self, old: str, new: str) -> None:
        path = self.root / "workspace.yaml"
        text = path.read_text(encoding="utf-8")
        assert text.count(old) == 1, text
        path.write_text(text.replace(old, new), encoding="utf-8")

    def record(self, text: str) -> None:
        commit_file(self.worktree, RECORD, text)

    def declare(self, old: str, new: str) -> None:
        text = (self.demo / "AGENTS.md").read_text(encoding="utf-8")
        assert text.count(old) == 1, text
        commit_file(self.demo, "AGENTS.md", text.replace(old, new))

    def passed(self) -> None:
        """The reviewer's PASS on the branch's tip."""
        tip = git_out(self.demo, "rev-parse", BRANCH)
        path = self.root.parent / "home" / ".atc" / "reports" / f"{TASK}-{tip}-review.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"PASS {TASK} {tip}\n", encoding="utf-8")

    def moved_origin(self, *, diverged: bool) -> None:
        """Origin has a commit demo's main lacks; ``diverged`` gives main one of its own too."""
        commit_file(self.demo, "theirs.txt", "x\n")
        run_git(self.demo, "push", "-q", "origin", "main")
        run_git(self.demo, "reset", "-q", "--hard", "HEAD~1")
        if diverged:
            commit_file(self.demo, "ours.txt", "x\n")

    def lost(self) -> None:
        """The calls name no root and start in a folder that is in no workspace."""
        self.named = False
        self.patch.delenv("ATC_ROOT", raising=False)
        self.patch.chdir(self.root.parent / "home")

    def commit(self, name: str) -> None:
        self.sha = self.revision = name


def commit_file(repo: Path, name: str, text: str) -> str:
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    run_git(repo, "add", "-f", "--", name)
    run_git(repo, "commit", "-q", "-m", name)
    return git_out(repo, "rev-parse", "HEAD")


@pytest.fixture
def world(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch, atc_tmp: Path) -> World:
    """A workspace whose project demo is synced, declares the prefix DEMO and has the task DEMO-0001 open in its
    worktree, with the hook installed in a home of its own."""
    root, demo = make_workspace(tmp_path, tmp_path_factory, committed=True)
    home = tmp_path / "home"
    home.mkdir()
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.chdir(root)
    text = (demo / "AGENTS.md").read_text(encoding="utf-8")
    commit_file(demo, "AGENTS.md", text + "\n## Task records\n\n- Task prefix: DEMO\n")
    world = World(root, demo, monkeypatch)
    (root / ".gitignore").write_text("projects/\nworktrees/\nworkspace.yaml\n", encoding="utf-8")
    run_git(root, "rm", "-q", "--cached", "workspace.yaml")
    run_git(root, "add", ".gitignore")
    run_git(root, *IDENTITY, "commit", "-q", "--amend", "--no-edit")
    run_git(root, *IDENTITY, "tag", "-f", "-a", "-m", f"atc {RELEASE}", RELEASE)
    assert sync_project.main(["demo"], root=root) == 0
    assert guard.main(["--install"], root=root, home=home) == 0
    for repo in (root, demo):
        bare = tmp_path / f"{repo.name}.git"
        run_git(repo, "clone", "-q", "--bare", ".", str(bare))
        run_git(repo, "remote", "add", "origin", str(bare))
    run_git(demo, "worktree", "add", "-q", "-b", BRANCH, str(world.worktree), "main")
    world.record(RECORD_TEXT)
    commit_file(world.worktree, "work.txt", "x\n")
    world.passed()
    world.sha, world.revision = git_out(demo, "rev-parse", "main"), git_out(root, "rev-parse", "main")
    return world


@dataclass(frozen=True)
class State:
    """A state and its answer: ``setup`` makes it of a `World`, ``token`` and ``code`` are what every call says that
    ``takes`` the thing in that state, or that ``calls`` names; ``others`` holds each call with an answer of its own,
    `WORKS` for one the state does not stop."""
    setup: Callable[[World], object]
    token: str
    code: int
    takes: str = "project"
    others: dict[str, Answer] = field(default_factory=dict)
    calls: tuple[str, ...] = ()

    def answers(self) -> dict[str, Answer]:
        def concerned(call: Call) -> bool:
            return (self.takes in ("workspace", "project") or call.takes == self.takes
                    or self.takes == "task" and "TASK" in call.argv)
        labels = self.calls or [label for label, call in CALLS.items() if concerned(call)]
        assert set(self.others) <= set(labels), set(self.others) - set(labels)
        return {label: self.others.get(label, (self.token, self.code)) for label in labels}


def folder(world: World, name: str, *, exists: bool) -> None:
    world.map("repo: projects/demo", f"repo: projects/{name}")
    if exists:
        (world.root / "projects" / name).mkdir()


def off_main(world: World) -> None:
    run_git(world.root, "checkout", "-q", "-b", "side")
    world.checkout = world.root


def without_verification(world: World) -> None:
    world.declare("## Integration verification", "## Other")
    run_git(world.worktree, "rebase", "-q", "main")
    world.passed()


def without_lock(world: World) -> None:
    run_git(world.demo, "rm", "-q", ".atc/atc.lock")
    run_git(world.demo, "commit", "-q", "-m", "no lock")


def gone_beside_a_healthy_project(world: World) -> None:
    second_project(world, "TWIN")
    folder(world, "gone", exists=False)


def origin_without_main(world: World) -> None:
    run_git(world.demo, "init", "-q", "--bare", str(world.root.parent / "empty.git"))
    run_git(world.demo, "remote", "set-url", "origin", str(world.root.parent / "empty.git"))
    run_git(world.demo, "update-ref", "-d", "refs/remotes/origin/main")


def workspace_no_repository(world: World) -> None:
    (world.root / ".git").rename(world.root.parent / "moved.git")
    world.map("governance_checkout: .", "governance_source: owner/repo")


def governance_without_main(world: World) -> None:
    run_git(world.root, "clone", "-q", "--bare", ".", "../gov.git")
    run_git(world.root, "clone", "-q", "../gov.git", "gov")
    run_git(world.root / "gov", "branch", "-m", "main", "trunk")
    world.map("governance_checkout: .", "governance_checkout: gov")


def linked(world: World) -> None:
    run_git(world.demo, "checkout", "-q", "--detach")
    run_git(world.demo, "worktree", "add", "-q", str(world.root / "projects" / "linked"), "main")
    world.map("repo: projects/demo", "repo: projects/linked")


def second_project(world: World, prefix: str) -> Path:
    path = world.root / "projects" / "twin"
    run_git(world.demo, "clone", "-q", ".", str(path))
    run_git(path, "config", "user.name", "t")
    run_git(path, "config", "user.email", "t@example.invalid")
    text = (path / "AGENTS.md").read_text(encoding="utf-8")
    if prefix != "DEMO":
        commit_file(path, "AGENTS.md", text.replace("Task prefix: DEMO", f"Task prefix: {prefix}"))
    with (world.root / "workspace.yaml").open("a", encoding="utf-8") as handle:
        handle.write("  twin:\n    repo: projects/twin\n    worktrees: worktrees/twin\n    state: state/twin-data\n")
    return path


def twin(world: World) -> None:
    second_project(world, "DEMO")


def other_project(world: World) -> None:
    second_project(world, "TWIN")
    world.task = "TWIN-0001"


def hex_branch(world: World) -> None:
    run_git(world.demo, "branch", "abcdefabcdef")
    run_git(world.root, "branch", "abcdefabcdef")
    world.commit("abcdefabcdef")


def two_commits(world: World) -> None:
    world.patch.setattr(integration_target, "MIN_PREFIX", 7)
    world.commit(git_history.colliding_commits((world.demo, world.root), 7)[0][:7])


ROOT_CALLS = ("push", "push root --check", "sync", "sync --check", "sync demo", "task list", "task list --all",
              "task list --project root", "task create t --project root", "doctor", "guard", "add demo")
CREATE = "task create t --project demo"
INTEGRATE_CALLS = ("integrate TASK --check", "integrate TASK", "test TASK --candidate")
CHECKOUT_CALLS = (*INTEGRATE_CALLS, "sync demo", "sync demo --check", "add demo")
PUSH_CALLS = ("push demo", "push demo --check", "push")
WORKTREE_CALLS = ("task update TASK --decision d", "task resume TASK", "test TASK", "policy render TASK --check",
                  "task report TASK --done d")
BRANCH_CALLS = (*INTEGRATE_CALLS, "task report TASK --done d")
PREFIX_CALLS = (*(label for label, call_ in CALLS.items() if "TASK" in call_.argv), CREATE)
REPORTS: dict[str, Answer] = {"task report TASK --done d": WORKS}  # with no folder nothing can be uncommitted
# A task's scratches are read from their registry, never from its record.
SCRATCHES: dict[str, Answer] = {"scratch list TASK": WORKS, "scratch clean TASK": WORKS}
INIT = {"init --governance-source owner/repo": ("WORKSPACE_EXISTS", 1)}
# What the host runs and waits for is read from its registry; for a task it needs the repository that
# declares the prefix, never a record.
HOST: dict[str, Answer] = {"host": WORKS, "host --clear": WORKS}
NO_RECORD: dict[str, Answer] = {**SCRATCHES, "host --first TASK": WORKS, RUN: WORKS}
# A call over every project goes on past one it cannot read, and these read no project's folder.
OVER_ALL: dict[str, Answer] = {
    **INIT, **HOST, "task list": WORKS, "task list --all": WARNS, "task cost": WORKS, "test --timings": WORKS,
    "scratch list": WORKS, "standing": WORKS, **SCRATCHES, "task list --project root": WORKS, "push root --check": WORKS,
    "task create t --project root": ("NO_DECLARATION", 1),
    "remove demo --check": ("WORKTREES_PRESENT", 1)}
MISSING: dict[str, Answer] = {**OVER_ALL, "push": WARNS, "push --check": WARNS, "push --all": WARNS, "sync": WORKS,
                              "sync --check": WORKS, "sync --revision REVISION": WORKS}


def gone_past(token: str) -> dict[str, Answer]:
    """`sync` of every project goes on past one that stops, and ends with the word and the code it has when named."""
    code = 2 if token in ("GIT_FAILED", "NO_MAIN") else 1
    return {**OVER_ALL, **{label: (token, code) for label in ("sync", "sync --check", "sync --revision REVISION")}}


STATES: dict[str, State] = {
    # the workspace
    "no workspace.yaml": State(lambda w: w.lost(), "WORKSPACE_NOT_FOUND", 1, "workspace",
                               {"init --governance-source owner/repo": WORKS, "doctor": ("workspace.yaml", 1)}),
    "bad workspace.yaml": State(lambda w: (w.root / "workspace.yaml").write_text("projects: [\n", encoding="utf-8"),
                                "MAP_INVALID", 2, "workspace",
                                {**INIT, **HOST, "test --timings": WORKS, "doctor": ("workspace.yaml", 1)}),
    "clone off main": State(off_main, "CHECKOUT_NOT_ON_MAIN", 1, "workspace", {"doctor": ("canonical checkout", 1)}),
    "governance_checkout missing": State(lambda w: w.map("governance_checkout: .", "governance_checkout: gone"),
                                         "GOVERNANCE_CHECKOUT_INVALID", 1, "workspace", {"task list --all": WARNS}, ROOT_CALLS),
    "governance_checkout a subfolder": State(lambda w: w.map("governance_checkout: .", "governance_checkout: shared"),
                                             "GOVERNANCE_CHECKOUT_INVALID", 1, "workspace", {"task list --all": WARNS}, ROOT_CALLS),
    "governance_checkout without main": State(governance_without_main, "NO_MAIN", 2, "workspace", {"task list --all": WARNS}, ROOT_CALLS),
    "workspace no repository": State(
        workspace_no_repository, "NOT_A_REPOSITORY", 1, "workspace",
        {"task list --all": WORKS, "push": WORKS},
        ("task list", "task list --project root", "task create t --project root", "push root --check", "task list --all",
         "push")),
    # a project
    "folder missing": State(lambda w: folder(w, "gone", exists=False), "NOT_INITIALIZED", 1, others=MISSING),
    "plain folder": State(lambda w: folder(w, "plain", exists=True), "NOT_A_REPOSITORY", 1,
                          others=gone_past("NOT_A_REPOSITORY")),
    ".git damaged": State(lambda w: (w.demo / ".git" / "HEAD").unlink(), "NOT_A_REPOSITORY", 1,
                          others=gone_past("NOT_A_REPOSITORY")),
    "refused by Git": State(lambda w: (w.demo / ".git" / "config").write_text("[core\n", encoding="utf-8"), "GIT_FAILED", 2,
                            others=gone_past("GIT_FAILED")),
    "no main": State(lambda w: run_git(w.demo, "branch", "-m", "main", "trunk"), "NO_MAIN", 2,
                     others=gone_past("NO_MAIN")),
    "checkout off main": State(lambda w: run_git(w.demo, "checkout", "-q", "-b", "side"), "CHECKOUT_NOT_ON_MAIN", 1,
                               calls=CHECKOUT_CALLS),
    "checkout dirty": State(lambda w: (w.demo / "scripts/integration-verify.json").write_text("[]", encoding="utf-8"), "CHECKOUT_DIRTY", 1,
                            calls=CHECKOUT_CALLS),
    "main behind origin": State(lambda w: w.moved_origin(diverged=False), "MAIN_BEHIND_ORIGIN", 1, calls=(*CHECKOUT_CALLS, *PUSH_CALLS)),
    "main diverged": State(lambda w: w.moved_origin(diverged=True), "MAIN_DIVERGED_FROM_ORIGIN", 1, calls=(*CHECKOUT_CALLS, *PUSH_CALLS)),
    "origin unreachable": State(lambda w: run_git(w.demo, "remote", "set-url", "origin", str(w.root / "none.git")),
                                "FETCH_FAILED", 1, calls=(*INTEGRATE_CALLS, *PUSH_CALLS)),
    "origin without main": State(origin_without_main, "NO_ORIGIN_MAIN", 1, calls=PUSH_CALLS),
    "a linked worktree": State(linked, "REPO_LINKED_WORKTREE", 2, calls=INTEGRATE_CALLS),
    "no verification section": State(without_verification, "VERIFICATION_SECTION_MISSING", 1,
                                     calls=(*INTEGRATE_CALLS, "sync demo", "sync demo --check")),
    "no lock file": State(without_lock, "NO_GOVERNANCE_BINDING", 1, calls=(CREATE,)),
    "no prefix declared": State(lambda w: w.declare("- Task prefix: DEMO\n", ""), "UNKNOWN_TASK", 2,
                                others={**SCRATCHES, CREATE: ("NO_DECLARATION", 1)}, calls=PREFIX_CALLS),
    "prefix invalid": State(lambda w: w.declare("Task prefix: DEMO", "Task prefix: de-mo"), "UNKNOWN_TASK", 2,
                            others={**SCRATCHES, CREATE: ("NO_DECLARATION", 1)}, calls=PREFIX_CALLS),
    "prefix of two projects": State(twin, "UNKNOWN_TASK", 2,
                                    others={**SCRATCHES, CREATE: ("NO_DECLARATION", 1)}, calls=PREFIX_CALLS),
    # a task
    "of a missing project": State(gone_beside_a_healthy_project, "NOT_INITIALIZED", 1, "task", SCRATCHES),
    "not the form of an ID": State(lambda w: setattr(w, "task", "demo-1x"), "TASK_INVALID", 2, "task",
                                    {"host --first TASK": ("UNKNOWN_PROJECT", 2)}),
    "no record": State(lambda w: setattr(w, "task", "DEMO-0009"), "UNKNOWN_TASK", 2, "task", NO_RECORD),
    "no prefix": State(lambda w: setattr(w, "task", "NOPE-0001"), "UNKNOWN_TASK", 2, "task", SCRATCHES),
    "record no mapping": State(lambda w: w.record("- a list\n"), "RECORD_INVALID", 2, "task", NO_RECORD),
    "worktree's folder gone": State(lambda w: shutil.rmtree(w.worktree), "NO_WORKTREE", 1, "task",
                                    REPORTS, WORKTREE_CALLS),
    "no worktree": State(lambda w: run_git(w.demo, "worktree", "remove", "--force", str(w.worktree)), "NO_WORKTREE", 1,
                         "task", REPORTS, WORKTREE_CALLS),
    "branch gone": State(lambda w: w.record(RECORD_TEXT.replace(BRANCH, "claude+gone")), "NO_BRANCH", 1, "task", {},
                         BRANCH_CALLS),
    "integrated": State(lambda w: run_git(w.demo, "merge", "-q", "--ff-only", BRANCH), "ALREADY_MERGED", 1, "task", {},
                        INTEGRATE_CALLS),
    "another project's task": State(other_project, "PROJECT_MISMATCH", 2, "task", {},
                                    ("checkout demo SHA --no-git --task TASK",)),
    # a commit
    "not the form of a commit": State(lambda w: w.commit("HEAD"), "SHA_INVALID", 2, "commit"),
    "no commit": State(lambda w: w.commit(SHA), "SHA_NOT_FOUND", 1, "commit"),
    "a branch with a hexadecimal name": State(hex_branch, "SHA_NOT_FOUND", 1, "commit"),
    "prefix of two commits": State(two_commits, "AMBIGUOUS_SHA", 1, "commit"),
}


def test_every_command_has_a_call() -> None:
    called = {call_.argv for call_ in CALLS.values()}
    assert {leaf for leaf in LEAVES if leaf != (atc_cli.HOOK,)} == {
        leaf for leaf in LEAVES if any(argv[:len(leaf)] == leaf for argv in called)}


def test_a_project_that_cannot_be_read_is_one_line_and_not_a_list_of_what_it_lacks(
        world: World, capsys: pytest.CaptureFixture[str]) -> None:
    STATES["plain folder"].setup(world)
    capsys.readouterr()
    assert call(["--root", str(world.root), "doctor", "-v"]) == 1
    named = [line.split()[1] for line in capsys.readouterr().out.splitlines() if " projects.demo." in line]
    assert named == ["projects.demo.repo:", "projects.demo.worktrees:", "projects.demo.state:"]
    assert call(["--root", str(world.root), "sync", "--check"]) == 1
    lines = [line.strip() for line in capsys.readouterr().out.splitlines()]
    at = lines.index("demo not read")
    assert lines[at + 1].startswith("STOP NOT_A_REPOSITORY: demo: ")
    assert [line for line in lines if line.startswith("PROBLEM ") and "demo" in line] == []


@pytest.mark.parametrize("state", STATES)
def test_a_state_has_one_answer(state: str, world: World, monkeypatch: pytest.MonkeyPatch,
                                capsys: pytest.CaptureFixture[str]) -> None:
    STATES[state].setup(world)
    wrong = []
    for label, answer in STATES[state].answers().items():
        argv = [{"TASK": world.task, "SHA": world.sha, "REVISION": world.revision}.get(word, word)
                for word in CALLS[label].argv]
        capsys.readouterr()
        code = call([*(["--root", str(world.root)] if world.named else []), *argv], checkout=world.checkout)
        printed = capsys.readouterr()  # `push` and `sync` write a repository's lines to stdout
        lines = [line.strip() for line in (printed.out + printed.err).splitlines()]
        at = next((i for i, line in enumerate(lines) if line.startswith(("STOP ", "ERROR "))), None)
        if label == "doctor" and answer != WORKS:
            right = code == 1 and any(line.startswith("ERROR ") and f" {answer[0]}: " in line for line in lines)
            if STATES[state].takes == "project":  # the project's own line names it, whatever other checks say
                right = right and any(line.split()[:3] == ["ERROR", "projects.demo.repo:", f"{answer[0]}:"]
                                      and "; fix: " in line for line in lines)
        elif answer == WARNS:
            right = code == 0 and any(line.startswith(f"WARNING {STATES[state].token} ") for line in lines)
        elif answer == WORKS:
            right = code == 0
        else:
            token, expected = answer
            head = f"STOP {token}: " if expected == 1 else f"ERROR {token} "
            right = (code == expected and at is not None and lines[at].startswith(head)
                     and any(line.startswith("hint: ") for line in lines[at + 1:]))
        if any("fix: fix " in line for line in lines):
            wrong.append(f"{label}: a hint repeats `fix`")
        if not right:
            said = [line for line in lines if line.startswith(("ERROR ", "WARNING "))] if label == "doctor" else (
                lines[at:at + 3] if at is not None else lines[-4:])
            wrong.append(f"{label}: exit {code}, {said}".replace(str(world.root), "ROOT"))
    if wrong:
        pytest.fail("\n".join(wrong), pytrace=False)
