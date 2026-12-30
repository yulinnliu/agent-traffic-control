"""usage: atc [--root DIR] <command> [<args>]
       atc --version

Agent Traffic Control: governed task lifecycle for agent-written changes.

Task lifecycle:
  task        create / update / list / resume / report / close a task, and its cost
  test        run a task's tests, mutants or integration candidate
  run         run a command for a task when the host has room for it
  policy      render a project task's enforcement files from its hard-deny policy
  integrate   fast-forward main to a task's reviewed tip
  push        push integrated main to origin after checking every commit

Workspace:
  init        set up this directory as a workspace
  add         register a project and create its ATC files
  remove      unregister a project
  sync        write and commit the files ATC owns in projects, or --check them
  doctor      diagnose runtime readiness; changes nothing
  host        show what runs and waits on this host, or change the order
  standing    show, --stop or --resume the integrations a coordinator runs by itself
  guard       check, --install, --reset or --uninstall the PreToolUse hook
  checkout    make a clean tree of a project at a commit on its main, for a build
  scratch     list the registered scratches, or delete a task's
  hook        decide one PreToolUse hook call (the command the hook entry runs)

--root DIR    the workspace directory to act on, before or after the command
              (shared/conformance/CLI.md § Root resolution)
Workflow: docs/WORKFLOW.md. Exit codes, output and --json: shared/conformance/CLI.md.
Run `atc <command> --help` for one command.
"""

from __future__ import annotations

import contextlib
import errno
import io
import json
import os
import stat
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent / "scripts"
COMMANDS = {
    "task": "task_command",
    "test": "task_tests",
    "run": "run_command",
    "policy": "policy_render",
    "integrate": "git_integrate",
    "push": "push",
    "init": "bootstrap",
    "add": "bootstrap",
    "remove": "bootstrap",
    "sync": "sync_project",
    "doctor": "doctor",
    "host": "host_command",
    "standing": "standing",
    "guard": "guard",
    "checkout": "build_checkout",
    "scratch": "scratch_command",
}
HOOK = "hook"
HOOK_USAGE = """usage: atc hook [--harness {claude,codex}] (--workspace MAP --home DIR --atc-home DIR | --table FILE)
                [--payload FILE]

Decide one PreToolUse hook call: read the payload on stdin, or from --payload, and print a deny decision or
nothing. With --workspace it uses the table composed from MAP and each repository's main, cached under
--atc-home; with --table, the static table in FILE; both, or neither, is a deny. It runs before root
resolution and the checkout guard.

Exit: 0 decided (a deny decision on stdout, or nothing); 2 the decision could not be written
See: docs/ENFORCEMENT.md § PreToolUse hook"""
GUARD_EXEMPT = ("doctor",)
# Commands that act on the working directory when no workspace is found: `init` creates one there, `doctor`
# reports that it is missing.
ROOTLESS = ("init", "doctor")
GROUPED = ("task", "policy", "scratch")
# The checkout the guard reads; None guards the resolved root. Tests name one.
GUARDED_CHECKOUT: Path | None = None


class WorkspaceNotFound(LookupError):
    """No `--root`, no `ATC_ROOT` and no parent of the working directory holding `workspace.yaml`."""


def resolve_root(explicit: str | None, environ: dict[str, str], cwd: Path) -> Path:
    """The workspace directory a command acts on: `--root`, else `ATC_ROOT`, else the nearest parent of ``cwd``
    holding `workspace.yaml` (shared/conformance/CLI.md § Root resolution); WorkspaceNotFound otherwise."""
    if explicit:
        return Path(explicit).resolve()
    if environ.get("ATC_ROOT"):
        return Path(environ["ATC_ROOT"]).resolve()
    for candidate in (cwd.resolve(), *cwd.resolve().parents):
        if (candidate / "workspace.yaml").is_file():
            return candidate
    raise WorkspaceNotFound(str(cwd.resolve()))


def usage() -> str:
    return __doc__.strip()


def usage_error(message: str) -> int:
    print(f"usage: atc [--root DIR] <command> [<args>]\natc: error: {message}", file=sys.stderr)
    return 2


def reinstall_command() -> str:
    """How the Owner reinstalls this `atc` (`release_pin.reinstall_command`)."""
    scripts_on_path()
    import release_pin
    return release_pin.reinstall_command()


def escape_unencodable_output() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")


class _PipeOutput(io.FileIO):
    """An output pipe of this process whose reader may close it (`atc task list | head`). From the first write that
    finds it closed, the descriptor is the null device: the command finishes and exits with its own code, and the
    children that inherit the descriptor write there too."""

    def write(self, data) -> int | None:
        try:
            return super().write(data)
        except OSError as error:
            # Windows names a closed pipe EINVAL as well as EPIPE; a pipe has no other cause for it.
            if error.errno not in (errno.EPIPE, errno.EINVAL):
                raise
            null = os.open(os.devnull, os.O_WRONLY)
            os.dup2(null, self.fileno())
            os.close(null)
            return super().write(data)


def _end_quietly_when_a_reader_closes() -> None:
    """Put stdout and stderr, where they are pipes, on `_PipeOutput`, buffered as they were."""
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name)
        try:
            descriptor = stream.fileno()
            if not stat.S_ISFIFO(os.fstat(descriptor).st_mode):
                continue
        except (AttributeError, OSError, ValueError):
            continue
        stream.flush()
        raw = _PipeOutput(descriptor, "w", closefd=False)
        buffer = raw if isinstance(stream.buffer, io.RawIOBase) else io.BufferedWriter(raw)
        setattr(sys, name, io.TextIOWrapper(buffer, encoding=stream.encoding, errors=stream.errors,
                                            line_buffering=stream.line_buffering, write_through=stream.write_through))


def _child_encoding() -> None:
    """Every child `atc` starts writes UTF-8 to its pipes (docs/TESTKIT.md § Isolated environment); tests pass `argv`."""
    from atc_testkit.isolation import CHILD_ENCODING
    os.environ[CHILD_ENCODING[0]] = CHILD_ENCODING[1]


def scripts_on_path() -> None:
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))


def standalone(command: str, rest: list[str]) -> bool:
    """Whether the call needs neither a workspace nor a checkout on `main`: `atc guard --uninstall`, which removes the
    hook from the settings files whatever state the workspace is in. The parser refuses another action beside it."""
    return command == "guard" and "--uninstall" in rest


def _guard(command: str, rest: list[str], checkout: Path) -> int | None:
    """STOP when the canonical checkout `atc` acts on is off `main`; warn when it is dirty. Applies only when that
    workspace directory is itself the governance checkout: `governance_checkout: .`, or a Git top level holding
    `atc-manifest.yaml` whether or not `workspace.yaml` says so."""
    if command in GUARD_EXEMPT or standalone(command, rest) or wants_help(rest):
        return None
    scripts_on_path()
    import checkout_guard
    import content
    if not (content.is_workspace_checkout(checkout) or content.holds_governance(checkout)):
        return None
    current = checkout_guard.state(checkout)
    if current.unreadable:
        return refused(command, rest, "CHECKOUT_UNREADABLE",
                       f"{checkout} holds workspace.yaml but its Git state cannot be read ({current.unreadable})",
                       "repair the checkout's Git state; atc cannot confirm it is on main", 2)
    if current.off_main:
        return refused(command, rest, "CHECKOUT_NOT_ON_MAIN", checkout_guard.describe(checkout, current),
                       "switch it back to main; topics live in task worktrees (root AGENTS.md § Changing this repo)", 1)
    if current.dirty:
        print(f"WARNING CHECKOUT_DIRTY {checkout} has tracked modifications; atc and sessions read them", file=sys.stderr)
    return None


def _release_pin(command: str, rest: list[str], root: Path) -> int | None:
    """STOP when the installed release acts on a project pinned to another release (`release_pin`)."""
    scripts_on_path()
    import release_pin
    if not release_pin.guarded(command, rest):
        # An install from the package index reads its release in the content repository: only for a guarded call.
        return None
    environ = dict(os.environ)
    refusal = release_pin.check(command, rest, root, release_pin.installed(repo=lambda: release_pin.history(root)),
                                os.getcwd(), environ)
    return None if refusal is None else refused(command, rest, refusal.token, refusal.detail, refusal.hint, refusal.code)


def package_version() -> str:
    """This atc's version, from its installed distribution, else `unknown` (`cli_conventions.package_version`)."""
    scripts_on_path()
    import cli_conventions
    return cli_conventions.package_version()


def version() -> str:
    from atc_testkit import __version__ as testkit
    return f"atc {package_version()} (atc-testkit {testkit})"


def hook(rest: list[str], *, own_process: bool = False) -> int:
    """`atc hook`: the PreToolUse engine alone, importing nothing but its standard-library modules. A decision it
    cannot write exits 2, so only the help of ``own_process`` ends quietly when its reader closes the pipe."""
    if any(arg in ("-h", "--help") for arg in rest):
        if own_process:
            _end_quietly_when_a_reader_closes()
        escape_unencodable_output()
        print(HOOK_USAGE)
        return 0
    scripts_on_path()
    import pretooluse_hook
    return pretooluse_hook.main(rest)


def take_root(args: list[str]) -> tuple[str | None, list[str], str | None]:
    """Remove every `--root DIR` / `--root=DIR` before a `--`; the last one wins. Returns (root, rest, error)."""
    explicit, rest, index = None, [], 0
    while index < len(args):
        arg = args[index]
        if arg == "--":
            rest.extend(args[index:])
            break
        if arg == "--root":
            if index + 1 >= len(args):
                return None, args, "--root needs a directory"
            explicit, index = args[index + 1], index + 2
            continue
        if arg.startswith("--root="):
            explicit = arg.split("=", 1)[1]
        else:
            rest.append(arg)
        index += 1
    return explicit, rest, None


def command_name(prefix: str, command: str, rest: list[str], grouped: tuple[str, ...]) -> str:
    if command in grouped and rest and not rest[0].startswith("-"):
        return f"{prefix} {command} {rest[0]}"
    return f"{prefix} {command}"


def _own_words(rest: list[str]) -> list[str]:
    """The words of a command that are its own: those behind `--` belong to the command it starts."""
    return rest[:rest.index("--")] if "--" in rest else rest


def wants_help(rest: list[str]) -> bool:
    return any(arg in ("-h", "--help") for arg in _own_words(rest))


def wants_json(rest: list[str]) -> bool:
    return "--json" in _own_words(rest) and not wants_help(rest)


def main(argv: list[str] | None = None, checkout: Path | None = None) -> int:
    """``checkout`` is the checkout the guard reads, by default the resolved root; tests name one."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == [HOOK]:
        return hook(args[1:], own_process=argv is None)
    if argv is None:
        _end_quietly_when_a_reader_closes()
        _child_encoding()
    escape_unencodable_output()
    if args[:1] in (["--version"], ["-V"]):
        print(version())
        return 0
    explicit_root, args, error = take_root(args)
    if error:
        return usage_error(error)
    if not args or args[0] in ("-h", "--help", "help"):
        print(usage())
        return 0
    command, rest = args[0], args[1:]
    if command not in COMMANDS:
        usage_error(f"unknown command: {command}")
        scripts_on_path()
        import cli_conventions
        hint = cli_conventions.usage_hint("atc", args, [*COMMANDS, HOOK])
        if hint:
            print(f"hint: {hint}", file=sys.stderr)
        return 2
    try:
        root = resolve_root(explicit_root, dict(os.environ), Path.cwd())
    except WorkspaceNotFound as missing:
        if command not in ROOTLESS and not standalone(command, rest) and not wants_help(rest):
            scripts_on_path()
            import cli_conventions
            return refused(command, rest, "WORKSPACE_NOT_FOUND", f"no workspace.yaml in {missing} or any parent",
                           cli_conventions.NO_WORKSPACE_HINT, 1)
        root = Path.cwd().resolve()
    code = _guard(command, rest, checkout or GUARDED_CHECKOUT or root)
    if code is None:
        code = _release_pin(command, rest, root)
    if code is not None:
        return code
    program = sys.argv[0]
    sys.argv[0] = f"atc {command}"
    try:
        if wants_json(rest):
            return enveloped(command_name("atc", command, rest, GROUPED),
                             lambda: _dispatch(command, rest, root))
        return _dispatch(command, rest, root)
    except ModuleNotFoundError as error:
        return refused(command, rest, "MISSING_DEPENDENCY",
                       f"atc {command} needs the module {error.name!r}, which this installation lacks",
                       reinstall_command(), 2)
    finally:
        sys.argv[0] = program


def refused(command: str, rest: list[str], token: str, detail: str, hint: str, code: int) -> int:
    """Print a refusal the dispatcher makes before the command runs, under `--json` in the envelope too."""
    scripts_on_path()
    import cli_conventions
    refusal = cli_conventions.Refusal(token, detail, hint, code)
    if not wants_json(rest):
        return cli_conventions.refuse(refusal)
    return enveloped(command_name("atc", command, rest, GROUPED), lambda: cli_conventions.refuse(refusal, True))


def enveloped(name: str, run) -> int:
    """Run one `--json` command and print its result inside the common envelope (shared/conformance/CLI.md § Output)."""
    scripts_on_path()
    import cli_conventions
    buffer = io.StringIO()
    try:
        with contextlib.redirect_stdout(buffer):
            code = run()
    except SystemExit as stop:
        code = stop.code if isinstance(stop.code, int) else (0 if stop.code is None else 2)
    text = buffer.getvalue()
    if not text.strip():
        return code
    try:
        payload = json.loads(text)
    except ValueError:
        sys.stdout.write(text)
        return code
    print(json.dumps(cli_conventions.envelope(name, code, payload), indent=2))
    return code


def _dispatch(command: str, rest: list[str], root: Path) -> int:
    """Run one command on the workspace directory ``root``; ``sys.argv[0]`` is ``atc <command>``, the program name
    argparse shows."""
    scripts_on_path()
    module = __import__(COMMANDS[command])
    if command in ("init", "add", "remove"):
        return module.main([command, *rest], root=root)
    return module.main(rest, root=root)
