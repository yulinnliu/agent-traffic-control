"""docs/TESTKIT.md § Commands and shared/conformance/CLI.md: help, usage errors, root resolution, the checkout guard,
dispatch of `atc` and `atc-maintain`, and the missing-dependency message."""
from __future__ import annotations

import argparse
import importlib
import io
import json
import re
import os
import subprocess
import sys
from pathlib import Path

import pytest

import atc_cli
import cli_conventions
import git_history
import leftovers  # noqa: F401  (loaded for conftest's _no_host_leftovers)
from atc_cli import maintain
from atc_testkit import check, gate

pytestmark = pytest.mark.integration



def command_tree() -> dict[tuple[str, ...], argparse.ArgumentParser]:
    """Every command and subcommand of `atc` with its parser, from `COMMANDS`; `hook` parses its own arguments."""
    atc_cli.scripts_on_path()
    found: dict[tuple[str, ...], argparse.ArgumentParser] = {}

    def walk(name: tuple[str, ...], parser: argparse.ArgumentParser) -> None:
        found[name] = parser
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction):
                for choice, child in action.choices.items():
                    walk((*name, choice), child)
    for command, module in atc_cli.COMMANDS.items():
        build = importlib.import_module(module).build_parser
        walk((command,), build(command) if module == "bootstrap" else build())
    return found


PARSERS = command_tree()
SUBCOMMANDS = [*PARSERS, (atc_cli.HOOK,)]
# The commands that do something: those with no subcommand of their own.
LEAVES = [name for name in SUBCOMMANDS if not any(other[:-1] == name for other in SUBCOMMANDS)]

# A directory without workspace.yaml is not a canonical checkout, so the guard lets the command through.
NOT_CANONICAL = Path(__file__).resolve().parent


@pytest.fixture()
def parsers(monkeypatch: pytest.MonkeyPatch) -> list[argparse.ArgumentParser]:
    """Every argument parser built while the test runs."""
    built: list[argparse.ArgumentParser] = []
    original = argparse.ArgumentParser.__init__

    def record(self, *args, **kwargs):
        original(self, *args, **kwargs)
        built.append(self)
    monkeypatch.setattr(argparse.ArgumentParser, "__init__", record)
    return built


def ascii_stdout(monkeypatch: pytest.MonkeyPatch) -> io.BytesIO:
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="ascii", errors="strict"))
    return raw


def call(arguments: list[str], checkout: Path = NOT_CANONICAL) -> int:
    try:
        return atc_cli.main(arguments, checkout=checkout)
    except SystemExit as stop:
        return stop.code or 0


@pytest.mark.parametrize("subcommand", SUBCOMMANDS, ids=" ".join)
def test_help_names_the_subcommand_exits_zero_and_escapes_non_ascii(
        subcommand: tuple[str, ...], monkeypatch: pytest.MonkeyPatch,
        parsers: list[argparse.ArgumentParser]) -> None:
    raw = ascii_stdout(monkeypatch)
    code = call([*subcommand, "--help"])
    sys.stdout.flush()
    text = raw.getvalue().decode("ascii")
    assert code == 0
    assert text.startswith(f"usage: atc {' '.join(subcommand)}")
    assert "python -m" not in text and ".py" not in text.splitlines()[0]
    assert all(not parser.allow_abbrev for parser in parsers)


def test_a_usage_error_prints_the_usage_line_and_exits_2(capsys: pytest.CaptureFixture[str]) -> None:
    error = argparse.ArgumentParser.error
    assert call(["sync", "--no-such-option"]) == 2
    err = capsys.readouterr().err
    assert err.startswith("usage: atc sync") and "atc sync: error:" in err
    assert argparse.ArgumentParser.error is error


def test_a_removed_command_is_an_unknown_command_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    assert call(["classify"]) == 2
    assert "unknown command: classify" in capsys.readouterr().err


HINTED = [
    (["task", "show", "DEMO-0001"], "the task: atc task list DEMO-0001; its record is .atc/tasks/DEMO-0001.yaml on its "
                                    "branch"),
    (["task", "show"], "the task: atc task list ID; its record is .atc/tasks/ID.yaml on its branch"),
    (["task", "check", "DEMO-0001"], "the record on the branch: atc integrate DEMO-0001 --check; every record, in an ATC "
                                     "worktree: atc-maintain task check"),
    (["task", "start", "DEMO-0001"], "to open a task: atc task create; to find its worktree: atc task resume DEMO-0001"),
    (["validate"], "in an ATC worktree only: atc-maintain validate"),
    (["policies", "check"], "in an ATC worktree only: atc-maintain policies"),
    (["release"], "in an ATC worktree only: atc-maintain release"),
    (["tmp"], "the registered scratches: atc scratch list"),
    (["taks", "list"], "the closest command: atc task"),
    (["hok"], "the closest command: atc hook"),
    (["task", "crate", "A title"], "the closest command: atc task create"),
    (["scratch", "clen", "DEMO-0001"], "the closest command: atc scratch clean"),
    (["policy", "rendr", "DEMO-0001"], "the closest command: atc policy render"),
]


@pytest.mark.parametrize("arguments, hint", HINTED, ids=lambda value: " ".join(value) if isinstance(value, list) else "")
def test_a_command_that_does_not_exist_names_the_one_that_does_it(arguments: list[str], hint: str,
                                                                  capsys: pytest.CaptureFixture[str]) -> None:
    assert call(arguments) == 2
    lines = capsys.readouterr().err.splitlines()
    grouped = arguments[0] in atc_cli.GROUPED
    error = f"atc {arguments[0]}: error: argument COMMAND: invalid choice: " if grouped else "atc: error: unknown command: "
    assert lines[0].startswith("usage: atc ") and any(line.startswith(error) for line in lines)
    assert lines[-1] == f"hint: {hint}"


@pytest.mark.parametrize("arguments", [["bogus"], ["task", "bogus"], ["task", "remove"], ["scratch", "bogus"], ["task", "update", "DEMO-0001", "--tests", "show"]])
def test_an_unknown_word_without_a_known_counterpart_has_no_hint(arguments: list[str],
                                                                 capsys: pytest.CaptureFixture[str]) -> None:
    assert call(arguments) == 2
    err = capsys.readouterr().err
    assert "error: " in err and "hint: " not in err


def test_help_restores_the_program_name(monkeypatch: pytest.MonkeyPatch) -> None:
    ascii_stdout(monkeypatch)
    before = sys.argv[0]
    assert call(["task", "--help"]) == 0
    assert sys.argv[0] == before


@pytest.mark.parametrize("main", [lambda: check.main(["--help"]), lambda: gate.main(None, ["--help"])],
                         ids=["check", "gate"])
def test_testkit_entry_points_take_no_abbreviation(main, parsers: list[argparse.ArgumentParser],
                                                    capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stop:
        main()
    assert stop.value.code == 0 and parsers and all(not parser.allow_abbrev for parser in parsers)


def test_an_abbreviated_option_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    code = call(["sync", "--chec"])
    assert code == 2 and "unrecognized arguments: --chec" in capsys.readouterr().err


def test_a_missing_dependency_names_the_reinstall_command(monkeypatch: pytest.MonkeyPatch,
                                                          capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setitem(atc_cli.COMMANDS, "doctor", "atc_missing_dependency_probe")
    assert call(["doctor"]) == 2
    err = capsys.readouterr().err
    expected = f'uv sync --locked --directory "{Path(atc_cli.__file__).resolve().parents[2]}"'
    assert err.startswith("ERROR MISSING_DEPENDENCY atc doctor needs the module 'atc_missing_dependency_probe'")
    assert expected in err and "Traceback" not in err
    assert call(["doctor", "--json"]) == 2
    result = json.loads(capsys.readouterr().out)
    assert list(result.values())[:4] == ["atc doctor", "ERROR", 2, expected]
    assert result["refusal"]["reason"] == "MISSING_DEPENDENCY"


@pytest.mark.integration
@pytest.mark.parametrize("unbuffered", ["", "1"], ids=["buffered", "unbuffered"])
@pytest.mark.parametrize(("arguments", "closed", "code"), [
    (["--help"], "stdout", 0),
    (["no-such-command"], "stderr", 2),
    (["hook", "--help"], "stdout", 0),
], ids=["stdout", "stderr", "hook-help"])
def test_a_reader_that_closes_the_pipe_ends_the_command_quietly_with_its_own_code(
        arguments: list[str], closed: str, code: int, unbuffered: str) -> None:
    """Unbuffered, the write fails inside the command; buffered, when the output is flushed."""
    read, write = os.pipe()
    os.close(read)
    other = "stderr" if closed == "stdout" else "stdout"
    try:
        done = subprocess.run([sys.executable, "-m", "atc_cli", *arguments], env={**os.environ,
                              "PYTHONUNBUFFERED": unbuffered}, text=True, timeout=120, check=False,
                              **{closed: write, other: subprocess.PIPE})
    finally:
        os.close(write)
    assert done.returncode == code
    assert getattr(done, other) == ""


@pytest.fixture(autouse=True)
def _a_workspace_above_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Commands resolve a workspace directory of the test's own unless a test names or removes one: the suite's
    working directory need not lie in a workspace."""
    workspace = tmp_path / "default-workspace"
    workspace.mkdir()
    (workspace / "workspace.yaml").write_text("version: 1\n", encoding="utf-8")
    monkeypatch.setenv("ATC_ROOT", str(workspace))


def test_outside_any_workspace_a_command_stops_and_init_doctor_and_help_act_on_the_working_directory(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """There is no fallback to the checkout the code comes from: a workspace is a directory holding workspace.yaml."""
    import doctor
    import sync_project
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.delenv("ATC_ROOT")
    monkeypatch.chdir(outside)
    with pytest.raises(atc_cli.WorkspaceNotFound):
        atc_cli.resolve_root(None, {}, outside)
    monkeypatch.setattr(sync_project, "main", lambda rest, root: pytest.fail("sync ran without a workspace"))
    assert call(["sync"]) == 1
    err = capsys.readouterr().err
    assert err.startswith(f"STOP WORKSPACE_NOT_FOUND: no workspace.yaml in {outside.resolve()} or any parent\n")
    assert "hint: " in err
    assert call(["task", "list", "--json"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert list(result)[:4] == ["command", "verdict", "exit_code", "hint"]
    assert list(result.values())[:3] == ["atc task list", "STOP", 1] and result["hint"] == cli_conventions.NO_WORKSPACE_HINT
    seen: list[Path] = []
    monkeypatch.setattr(doctor, "main", lambda rest, root: seen.append(root) or 0)
    assert call(["doctor"]) == 0 and seen == [outside.resolve()]
    assert call(["task", "--help"]) == 0


def nested_checkouts(tmp_path: Path) -> tuple[Path, Path]:
    """A workspace directory holding workspace.yaml, and a linked worktree inside it without one; neither holds
    shared/governance, which root resolution never asks for."""
    workspace = tmp_path / "workspace"
    worktree = workspace / ".claude" / "worktrees" / "topic"
    for checkout in (workspace, worktree):
        (checkout / "adapters" / "python" / "src" / "atc_cli" / "scripts").mkdir(parents=True)
        (checkout / "adapters" / "python" / "src" / "atc_cli" / "scripts" / "validate_workspace.py").write_text("", encoding="utf-8")
    (workspace / "workspace.yaml").write_text("version: 1\n", encoding="utf-8")
    return workspace, worktree


def test_a_worktree_resolves_to_the_workspace_above_it(tmp_path: Path) -> None:
    workspace, worktree = nested_checkouts(tmp_path)
    cwd = worktree / "adapters" / "python"
    assert atc_cli.resolve_root(None, {}, cwd) == workspace.resolve()
    assert atc_cli.resolve_root(None, {"ATC_ROOT": str(worktree)}, cwd) == worktree.resolve()
    assert atc_cli.resolve_root(str(worktree), {"ATC_ROOT": str(workspace)}, cwd) == worktree.resolve()


@pytest.mark.parametrize("args", [["sync"], ["sync", "demo", "--check"]], ids=" ".join)
def test_sync_dispatch_passes_the_resolved_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                args: list[str]) -> None:
    workspace, worktree = nested_checkouts(tmp_path)
    import sync_project
    seen: dict[str, Path] = {}

    def record(rest: list[str], root: Path) -> int:
        seen["root"] = root
        return 0

    monkeypatch.setattr(sync_project, "main", record)
    monkeypatch.delenv("ATC_ROOT", raising=False)
    monkeypatch.chdir(worktree / "adapters" / "python")
    assert call(args) == 0
    assert seen["root"] == workspace.resolve()


def test_task_dispatch_passes_the_resolved_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import task_command
    seen: dict[str, object] = {}

    def record(rest: list[str], root: Path) -> int:
        seen.update(rest=rest, root=root)
        return 0

    monkeypatch.setattr(task_command, "main", record)
    assert call(["--root", str(tmp_path), "task", "list", "--all"]) == 0
    assert seen == {"rest": ["list", "--all"], "root": tmp_path.resolve()}


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def built_canonical(built: Path) -> None:
    """The canonical checkout's files: on main with one tracked file, and an untracked workspace.yaml naming itself
    the governance checkout."""
    git(built, "init", "-q", "-b", "main")
    git(built, "config", "user.email", "t@example.invalid")
    git(built, "config", "user.name", "t")
    (built / "AGENTS.md").write_text("# root\n", encoding="utf-8")
    git(built, "add", "AGENTS.md")
    git(built, "commit", "-q", "-m", "root")
    (built / "workspace.yaml").write_text("version: 1\ngovernance_checkout: .\n", encoding="utf-8")


@pytest.fixture()
def canonical(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A canonical checkout: holds workspace.yaml naming itself the governance checkout, its git dir is the common dir,
    on main with one tracked file."""
    checkout = tmp_path / "workspace"
    git_history.copied(tmp_path_factory, "atc-cli-canonical", checkout, built_canonical)
    return checkout


def test_the_canonical_checkout_on_main_and_clean_passes_silently(canonical: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert atc_cli._guard("sync", [], canonical) is None
    assert capsys.readouterr().err == ""


def test_the_guard_applies_only_when_the_workspace_directory_is_the_governance_checkout(
        canonical: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    import doctor
    git(canonical, "switch", "-q", "-c", "topic")
    for content in ("version: 1\n", f"version: 1\ngovernance_checkout: {(tmp_path / 'elsewhere').as_posix()}\n"):
        (canonical / "workspace.yaml").write_text(content, encoding="utf-8")
        assert atc_cli._guard("sync", [], canonical) is None
        assert doctor.checkout_check(canonical).status == "READY"
    assert capsys.readouterr().err == ""
    (canonical / "workspace.yaml").write_text("version: 1\ngovernance_checkout: .\n", encoding="utf-8")
    assert atc_cli._guard("sync", [], canonical) == 1


def test_the_guard_applies_to_a_governance_checkout_whose_workspace_yaml_does_not_say_so(
        canonical: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A Git top level holding atc-manifest.yaml is the governance checkout without governance_checkout too."""
    import doctor
    (canonical / "workspace.yaml").write_text("version: 1\n", encoding="utf-8")
    (canonical / "atc-manifest.yaml").write_text("manifest: 1\n", encoding="utf-8")
    git(canonical, "add", "atc-manifest.yaml")
    git(canonical, "commit", "-q", "-m", "manifest")
    assert atc_cli._guard("task", ["list"], canonical) is None
    git(canonical, "switch", "-q", "-c", "topic")
    for command in ("task", "test", "integrate", "push"):
        assert atc_cli._guard(command, [], canonical) == 1
    assert "CHECKOUT_NOT_ON_MAIN" in capsys.readouterr().err
    assert doctor.checkout_check(canonical).status == "ERROR"


def test_a_canonical_checkout_off_main_refuses_every_command_but_doctor_and_help(
    canonical: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    git(canonical, "switch", "-q", "-c", "topic")
    assert atc_cli.main(["sync"], checkout=canonical) == 1
    assert capsys.readouterr().err.startswith(f"STOP CHECKOUT_NOT_ON_MAIN: {canonical} is on topic\n")
    for command in ("task", "test", "integrate", "push", "init", "add", "remove", "sync", "guard"):
        assert atc_cli._guard(command, [], canonical) == 1
    assert atc_cli._guard("doctor", [], canonical) is None
    assert atc_cli._guard("integrate", ["--help"], canonical) is None
    capsys.readouterr()
    assert atc_cli.main(["sync", "--json"], checkout=canonical) == 1
    result = json.loads(capsys.readouterr().out)
    assert list(result.values())[:3] == ["atc sync", "STOP", 1] and result["hint"].startswith("switch it back to main")
    assert result["refusal"]["reason"] == "CHECKOUT_NOT_ON_MAIN"
    git(canonical, "switch", "-q", "--detach")
    assert atc_cli._guard("sync", [], canonical) == 1
    assert "is on a detached HEAD" in capsys.readouterr().err


def test_the_hook_is_removed_without_a_workspace_and_off_main(
        canonical: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    import guard
    home, outside = tmp_path / "home", tmp_path / "outside"
    for path in (home, outside):
        path.mkdir()
    monkeypatch.setattr(guard.ge, "default_home", lambda: home)
    for name in ("ATC_ROOT", "CLAUDE_CONFIG_DIR", "CODEX_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(atc_cli, "GUARDED_CHECKOUT", None)
    git(canonical, "switch", "-q", "-c", "topic")
    for where, others in ((outside, "WORKSPACE_NOT_FOUND"), (canonical, "CHECKOUT_NOT_ON_MAIN")):
        monkeypatch.chdir(where)
        assert atc_cli.main(["guard", "--uninstall"]) == 0
        assert capsys.readouterr().out == "UNINSTALLED guard (0 hook entries removed)\n"
        for argv in (["guard"], ["guard", "--install"], ["guard", "--reset", "--yes"], ["sync", "--", "--uninstall"]):
            assert atc_cli.main(argv) == 1
            assert capsys.readouterr().err.startswith(f"STOP {others}: ")
        with pytest.raises(SystemExit):
            atc_cli.main(["guard", "--uninstall", "--install"])
        assert "not allowed with argument" in capsys.readouterr().err
    assert list(home.iterdir()) == []


def test_a_dirty_canonical_checkout_warns_and_runs(canonical: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (canonical / "AGENTS.md").write_text("# edited\n", encoding="utf-8")
    assert atc_cli._guard("sync", [], canonical) is None
    assert capsys.readouterr().err == (f"WARNING CHECKOUT_DIRTY {canonical} has tracked modifications; "
                                       "atc and sessions read them\n")


def test_the_guard_reads_the_resolved_root_not_the_code_checkout(
    canonical: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """The installed atc is no checkout; the checkout the guard protects is the root it acts on."""
    import sync_project
    monkeypatch.setattr(atc_cli, "GUARDED_CHECKOUT", None)
    monkeypatch.setattr(sync_project, "main", lambda rest, root: 0)
    monkeypatch.delenv("ATC_ROOT", raising=False)
    assert atc_cli.main(["--root", str(canonical), "sync"]) == 0
    git(canonical, "switch", "-q", "-c", "topic")
    assert atc_cli.main(["--root", str(canonical), "sync"]) == 1
    assert capsys.readouterr().err.startswith(f"STOP CHECKOUT_NOT_ON_MAIN: {canonical.resolve()} is on topic\n")
    monkeypatch.setenv("ATC_ROOT", str(canonical))
    assert atc_cli.main(["sync"]) == 1
    monkeypatch.delenv("ATC_ROOT")
    (canonical / "shared" / "governance").mkdir(parents=True)
    monkeypatch.chdir(canonical)
    assert atc_cli.main(["sync"]) == 1


def test_a_linked_worktree_and_a_checkout_without_the_map_are_not_canonical(canonical: Path) -> None:
    linked = canonical / "worktrees" / "root" / "claude+topic"
    git(canonical, "worktree", "add", "-q", "-b", "claude+topic", str(linked))
    (linked / "workspace.yaml").write_text("version: 1\n", encoding="utf-8")
    assert atc_cli._guard("sync", [], linked) is None
    (canonical / "workspace.yaml").unlink()
    git(canonical, "switch", "-q", "-c", "topic")
    assert atc_cli._guard("sync", [], canonical) is None


def test_doctor_lists_the_guard_conditions(canonical: Path) -> None:
    import doctor
    assert doctor.checkout_check(canonical).status == "READY"
    (canonical / "AGENTS.md").write_text("# edited\n", encoding="utf-8")
    assert doctor.checkout_check(canonical).status == "ERROR"
    git(canonical, "stash", "-q")
    git(canonical, "switch", "-q", "-c", "topic")
    check_ = doctor.checkout_check(canonical)
    assert (check_.status, check_.detail.endswith("every other atc command refuses")) == ("ERROR", True)


def test_an_unreadable_canonical_checkout_refuses(canonical: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (canonical / ".git" / "HEAD").write_text("garbage\n", encoding="utf-8")
    assert atc_cli._guard("sync", [], canonical) == 2
    assert capsys.readouterr().err.startswith(f"ERROR CHECKOUT_UNREADABLE {canonical} ")
    assert atc_cli.main(["sync", "--json"], checkout=canonical) == 2
    result = json.loads(capsys.readouterr().out)
    assert list(result.values())[:3] == ["atc sync", "ERROR", 2] and result["hint"].startswith("repair the checkout's")
    import doctor
    assert doctor.checkout_check(canonical).status == "ERROR"


def test_an_inherited_git_dir_does_not_redirect_the_guard(
    canonical: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    other = tmp_path / "other"
    other.mkdir()
    git(other, "init", "-q", "-b", "topic")
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    assert atc_cli._guard("sync", [], canonical) is None


def test_the_console_entry_sets_utf8_for_every_child(monkeypatch: pytest.MonkeyPatch,
                                                    capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("PYTHONIOENCODING", "utf-8:surrogateescape")
    monkeypatch.setattr(atc_cli.sys, "argv", ["atc", "--help"])
    assert atc_cli.main() == 0
    capsys.readouterr()
    assert os.environ["PYTHONIOENCODING"] == "utf-8"


def test_a_call_with_arguments_leaves_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PYTHONIOENCODING", "utf-8:surrogateescape")
    assert atc_cli.main(["--help"]) == 0
    assert os.environ["PYTHONIOENCODING"] == "utf-8:surrogateescape"


def test_root_is_taken_before_or_after_the_command() -> None:
    assert atc_cli.take_root(["--root", "R", "sync"]) == ("R", ["sync"], None)
    assert atc_cli.take_root(["sync", "--root", "R", "--check"]) == ("R", ["sync", "--check"], None)
    assert atc_cli.take_root(["sync", "--root=R"]) == ("R", ["sync"], None)
    assert atc_cli.take_root(["task", "create", "--", "x", "--root", "R"]) == (None, ["task", "create", "--", "x", "--root", "R"], None)
    assert atc_cli.take_root(["sync", "--root"])[2] == "--root needs a directory"


def test_root_without_a_directory_is_a_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    assert atc_cli.main(["sync", "--root"]) == 2
    assert capsys.readouterr().err == ("usage: atc [--root DIR] <command> [<args>]\n"
                                       "atc: error: --root needs a directory\n")


def test_maintainer_commands_refuse_the_canonical_checkout(canonical: Path, monkeypatch: pytest.MonkeyPatch,
                                                           capsys: pytest.CaptureFixture[str]) -> None:
    scripts = canonical / "adapters" / "python" / "src" / "atc_cli" / "scripts"  # maintain finds the checkout by its scripts
    scripts.mkdir(parents=True)
    (scripts / "validate_workspace.py").write_text("", encoding="utf-8")
    monkeypatch.chdir(canonical)
    assert maintain.main(["validate"]) == 2
    assert capsys.readouterr().err.startswith(f"ERROR CHECKOUT_CANONICAL {canonical.resolve()} ")


def test_maintainer_commands_refuse_an_installed_atc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                     capsys: pytest.CaptureFixture[str]) -> None:
    """atc-maintain runs only from an editable install of an ATC checkout, never from the installed release."""
    import release_pin
    _, worktree = nested_checkouts(tmp_path)
    monkeypatch.setattr(release_pin, "direct_url", lambda: {
        "url": "file:///C:/hosts/governance", "subdirectory": "adapters/python",
        "vcs_info": {"vcs": "git", "commit_id": "a" * 40, "requested_revision": "v0.7.0"}})
    monkeypatch.chdir(worktree / "adapters" / "python")  # a worktree it would act on, from a wheel
    assert maintain.code_checkout() is None
    assert maintain.main(["validate"]) == 2
    assert capsys.readouterr().err.startswith("ERROR CHECKOUT_CANONICAL this atc-maintain is not an editable install")
    source = worktree / "adapters" / "python"
    monkeypatch.setattr(release_pin, "direct_url", lambda: {"url": source.as_uri(), "dir_info": {"editable": True}})
    assert maintain.code_checkout() == worktree


def test_maintainer_commands_refuse_to_run_from_the_canonical_checkout(
    canonical: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """Acting on a worktree is not enough: the code must not be the canonical checkout's editable install."""
    _, worktree = nested_checkouts(tmp_path / "other")
    monkeypatch.setattr(maintain, "code_checkout", lambda: canonical)
    monkeypatch.chdir(worktree / "adapters" / "python")
    assert maintain.main(["validate"]) == 2
    assert capsys.readouterr().err.startswith(f"ERROR CHECKOUT_CANONICAL {canonical} is the canonical checkout")


def test_maintainer_commands_dispatch_to_their_modules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    workspace, worktree = nested_checkouts(tmp_path)
    import release_check
    import sync_project
    import task_records
    import validate_workspace
    seen: list = []
    monkeypatch.setattr(maintain, "code_checkout", lambda: worktree)  # a linked worktree is not canonical
    monkeypatch.chdir(worktree / "adapters" / "python")
    monkeypatch.setattr(sync_project, "root_main", lambda argv, root: seen.append(("sync", argv, root)) or 0)
    monkeypatch.setattr(validate_workspace, "main", lambda argv: seen.append(("validate", argv)) or 0)
    monkeypatch.setattr(task_records, "check_main", lambda argv: seen.append(("task", argv)) or 0)
    monkeypatch.setattr(release_check, "main", lambda argv, root: seen.append(("release", argv, root)) or 0)
    assert maintain.main(["sync", "--root", "--check"]) == 0
    assert maintain.main(["validate"]) == 0
    assert maintain.main(["task", "check", "DIR"]) == 0
    assert maintain.main(["release", "check"]) == 0
    assert seen == [
        ("sync", ["--root", "--check"], worktree.resolve()),
        ("validate", ["--root", str(worktree.resolve())]),
        ("task", ["DIR"]),
        ("release", ["check"], worktree.resolve()),
    ]


def test_maintainer_task_without_check_is_a_usage_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                        capsys: pytest.CaptureFixture[str]) -> None:
    _, worktree = nested_checkouts(tmp_path)
    monkeypatch.setattr(maintain, "code_checkout", lambda: worktree)
    monkeypatch.chdir(worktree / "adapters" / "python")
    assert maintain.main(["task", "list"]) == 2
    assert "usage: atc-maintain task check" in capsys.readouterr().err


def test_maintainer_unknown_command_is_a_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    assert maintain.main(["bogus"]) == 2
    assert "unknown command: bogus" in capsys.readouterr().err


def test_doctor_verdict_line_counts_and_lists_only_what_is_not_ready(monkeypatch: pytest.MonkeyPatch,
                                                                     capsys: pytest.CaptureFixture[str]) -> None:
    import doctor
    monkeypatch.setattr(doctor, "diagnose", lambda root, readings=None: [
        doctor.Check("a", "READY", "ok"), doctor.Check("b", "WARN", "w"), doctor.Check("c", "NOT_INITIALIZED", "n")])
    assert doctor.main([], root=NOT_CANONICAL) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "READY doctor: 0 error(s), 1 warning(s), 1 not initialized, 0 note(s)"
    assert any(line.endswith("b: w") for line in lines) and any(line.endswith("c: n") for line in lines)
    assert not any(line.endswith("a: ok") for line in lines)


def test_doctor_verbose_lists_every_check_and_the_worker_pool(monkeypatch: pytest.MonkeyPatch,
                                                              capsys: pytest.CaptureFixture[str]) -> None:
    import doctor
    from atc_testkit import status as pool_status
    monkeypatch.setattr(doctor, "diagnose", lambda root, readings=None: [doctor.Check("a", "READY", "ok")])
    monkeypatch.setattr(pool_status, "collect", lambda environ: {})
    monkeypatch.setattr(pool_status, "lines", lambda state: ["pool-line"])
    assert doctor.main(["-v"], root=NOT_CANONICAL) == 0
    out = capsys.readouterr().out
    assert "READY  " in out and out.count("\n") >= 3
    assert "a: ok" in out and "test workers:" in out and "pool-line" in out


def test_doctor_verbose_names_a_worker_pool_it_cannot_read(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                                           capsys: pytest.CaptureFixture[str]) -> None:
    import doctor
    from atc_testkit import stages
    config = tmp_path / "config.toml"
    config.write_text("not [ toml", encoding="utf-8")
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(stages, "host_config", lambda: config)
    monkeypatch.setattr(doctor, "diagnose", lambda root, readings=None: [doctor.Check("a", "READY", "ok")])
    assert doctor.main(["-v"], root=NOT_CANONICAL) == 0
    assert f"  test workers:\n    not read: ATC_CONFIG_INVALID {config}: " in capsys.readouterr().out


def test_doctor_error_is_not_ready_and_stops_on_stderr(monkeypatch: pytest.MonkeyPatch,
                                                       capsys: pytest.CaptureFixture[str]) -> None:
    import doctor
    monkeypatch.setattr(doctor, "diagnose", lambda root, readings=None: [doctor.Check("x", "ERROR", "bad")])
    assert doctor.main([], root=NOT_CANONICAL) == 1
    captured = capsys.readouterr()
    assert captured.out.startswith("NOT_READY doctor: 1 error(s), 0 warning(s), 0 not initialized, 0 note(s)\n")
    assert captured.err == (
        "STOP NOT_READY: each ERROR line names the check and what it found; a NOTE follows from the installed atc\n"
        "hint: fix the ERROR checks, then run atc doctor again\n")


@pytest.mark.parametrize("name", list(atc_cli.COMMANDS))
def test_every_command_has_a_row_in_the_readme(name: str) -> None:
    readme = Path(__file__).resolve().parents[1] / "README.md"
    section = readme.read_text(encoding="utf-8").split("\n## Commands\n")[1].split("\n### ")[0]
    assert re.search(rf"^\| `{name}(?: \w+)?` \|", section, re.M), f"{readme.name} § Commands has no row for {name}"
