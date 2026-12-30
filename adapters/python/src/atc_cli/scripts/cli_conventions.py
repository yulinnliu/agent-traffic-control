"""Exit codes, the output rule, the `--json` envelope and the shared options of every `atc` command
(shared/conformance/CLI.md)."""

from __future__ import annotations

import argparse
from collections.abc import Iterable, Sequence
from contextlib import contextmanager
from datetime import datetime
import difflib
import json
import os
from pathlib import Path
import re
import sys
import time

OK = 0
STOP = 1
ERROR = 2
PARTIAL = 3
EXIT_NAMES = {OK: "OK", STOP: "STOP", ERROR: "ERROR", PARTIAL: "PARTIAL", 8: "GUARD", 9: "REFUSED",
              124: "TIMEOUT", 130: "INTERRUPTED"}

PROJECT_HELP = "registered project name from workspace.yaml; root names the workspace root"
JSON_HELP = "print the result as one JSON object (shared/conformance/CLI.md § Output)"
VERBOSE_HELP = "add detail lines after the verdict"


class Refusal(Exception):
    """A STOP or ERROR with its reason, detail and the concrete fix (CLI.md § Output); ``extra`` holds the lines
    after the hint."""

    def __init__(self, token: str, detail: str, hint: str, code: int = STOP) -> None:
        super().__init__(f"{token} {detail}")
        self.token, self.detail, self.hint, self.code = token, detail, hint, code
        self.extra: list[str] = []

    def lines(self) -> list[str]:
        head = f"ERROR {self.token} {self.detail}" if self.code == ERROR else f"STOP {self.token}: {self.detail}"
        return [head, f"hint: {self.hint}", *self.extra]

    def as_dict(self) -> dict:
        return {"verdict": EXIT_NAMES.get(self.code, str(self.code)), "reason": self.token, "detail": self.detail,
                "hint": self.hint}


def after_change(refusal: Refusal, changed: Sequence[str]) -> Refusal:
    """``refusal`` as it is when nothing changed; else with exit code 3 and what changed added to its detail."""
    if changed:
        refusal.code = PARTIAL
        refusal.detail = f"{refusal.detail}; changed: {', '.join(changed)}"
    return refusal


NO_MAIN_HINT = "create main in that repository, or fix its path in workspace.yaml"
NO_WORKSPACE_HINT = ("run atc inside a workspace directory, pass --root DIR or set ATC_ROOT; to create one: "
                     "atc init")
GOVERNANCE_CHECKOUT_HINT = ("point governance_checkout in workspace.yaml at the top of a Git checkout, or do what Git's "
                            "message says")


def commit_sha(value: str, flag: str, shortest: int = 7, hint: str = "name the commit's SHA") -> str:
    """``value`` lowered when it has the form of a commit SHA of at least ``shortest`` characters, else SHA_INVALID;
    whether it names a commit is the caller's to check."""
    lowered = value.strip().lower()
    if not re.fullmatch(rf"[0-9a-f]{{{shortest},40}}", lowered):
        raise Refusal("SHA_INVALID", f"{flag} {value} is not {shortest} to 40 hex characters", hint, ERROR)
    return lowered


UTC_TIME = re.compile(r"\d{4}-\d{2}-\d{2}(?:T\d{2}(?::\d{2}(?::\d{2})?)?)?Z?")


def utc_date(value: str) -> str:
    """The argparse type of a `DATE` (CLI.md § Help), without its `Z`: the stored times then compare with it as text."""
    try:
        if not UTC_TIME.fullmatch(value):
            raise ValueError(value)
        datetime.fromisoformat(value.removesuffix("Z"))
    except ValueError:
        raise argparse.ArgumentTypeError(
            "expects a UTC date or time such as 2026-11-17 or 2026-11-17T08:00") from None
    return value.removesuffix("Z")


GIB_SIZE = re.compile(r"[0-9]{1,6}(?:\.[0-9])?")
CLOCK_TIME = re.compile(r"([01]\d|2[0-3]):([0-5]\d)")


def gib(value: str) -> int:
    """The argparse type of a `GIB` (CLI.md § Help), in bytes."""
    if not GIB_SIZE.fullmatch(value) or not float(value):
        raise argparse.ArgumentTypeError("expects a size in GiB above 0, such as 11 or 4.5")
    return int(float(value) * 1024 ** 3)


def whole_number(value: str) -> int:
    """The argparse type of an `N` (CLI.md § Help)."""
    if not re.fullmatch(r"[0-9]{1,6}", value) or not int(value):
        raise argparse.ArgumentTypeError("expects a whole number from 1")
    return int(value)


def port(value: str) -> int:
    """The argparse type of a `PORT` (CLI.md § Help)."""
    if not re.fullmatch(r"[0-9]{1,5}", value) or not 1 <= int(value) <= 65535:
        raise argparse.ArgumentTypeError("expects a TCP port from 1 to 65535")
    return int(value)


def clock_time(value: str) -> tuple[int, int]:
    """The argparse type of an `HH:MM` (CLI.md § Help)."""
    found = CLOCK_TIME.fullmatch(value)
    if found is None:
        raise argparse.ArgumentTypeError("expects a local time of day such as 09:00")
    return int(found[1]), int(found[2])


# The hints of the tokens `atc_testkit` refuses with, which it prints without one.
TESTKIT_HINTS = {
    "HOST_NESTED": "run it on its own; it waits for the host by itself",
    "HOST_SERVER_NOT_FOUND": "start the server first; leave --server out when the command starts it",
    "HOST_TOO_LATE": "run it with a later --finish-by, or without one",
    "HOST_WAIT_TIMEOUT": "run it again later; what runs and waits: atc host; to take the whole host: "
                         "atc host --pace full",
    "ATC_TMP_UNSUITABLE": "set ATC_TMP as the line above says",
    "TREE_NOT_FOUND": "the task's worktree is gone; pass --sha to test a commit",
    "SCRATCH_TREE_EXISTS": "to delete the task's scratches: atc scratch clean ID",
    "SHA_NOT_FOUND": "name a commit of the task's repository",
    "MUTANTS_RUNNING": "wait for that run to end; one --mutants run uses a scratch at a time",
    "TREE_NOT_PRISTINE": "atc scratch clean ID, then run again to export the tree anew",
    "VENV_MISSING": "atc scratch clean ID, then run again to rebuild the scratch",
}


def from_testkit(error, hint: str | None = None, code: int | None = None) -> Refusal:
    """The refusal ``error`` of `atc_testkit.locations.Refusal` as this package's, with ``hint`` and ``code`` in place
    of the token's own hint and the error's own exit code when given."""
    own = TESTKIT_HINTS.get(error.token, f"docs/TESTKIT.md and docs/ATC_HOME.md say what {error.token} asks for")
    return Refusal(error.token, error.detail, hint or own, error.code if code is None else code)


class Steps:
    """A command's progress on stderr: a line `STEP <step> <name> <seconds>s <result>` as a step starts
    (`0.0s START`, for a step whose own output follows) or ends, timed from its `begin`. Stderr keeps stdout for the
    verdict lines and the `--json` object (`atc push`, `atc integrate`)."""

    TOKEN = "STEP"

    def __init__(self, name: str) -> None:
        self.name = name
        self.started = time.monotonic()

    def begin(self, step: str | None = None, what: str = "") -> None:
        self.started = time.monotonic()
        if step is not None:
            self.done(step, f"START {what}".rstrip())

    def done(self, step: str, result: str) -> None:
        print(f"{self.TOKEN} {step} {self.name} {time.monotonic() - self.started:.1f}s {result}", file=sys.stderr,
              flush=True)


def step_done(steps: Steps | None, step: str, result: str) -> None:
    if steps is not None:
        steps.done(step, result)


class _Outcome:
    """The result a step's line reports when the step ends without a refusal."""

    def __init__(self, value: str = "OK") -> None:
        self.value = value


@contextmanager
def timed_step(steps: Steps | None, name: str, start: str | None = None):
    """Time one step on ``steps`` (none for `--check`): its `STEP` line when it ends, with the outcome's value or the
    token of the refusal that ended it; with ``start``, a `START` line first (docs/WORKFLOW.md § 5. The Owner
    integrates)."""
    outcome = _Outcome()
    if steps is None:
        yield outcome
        return
    steps.begin(name if start is not None else None, start or "")
    try:
        yield outcome
    except Exception as exc:
        steps.done(name, getattr(exc, "token", None) or type(exc).__name__)
        raise
    steps.done(name, outcome.value)


DISTRIBUTION = "agent-traffic-control"


def package_version() -> str:
    """This atc's version, from its installed distribution, else `unknown`. Read from the distribution's metadata,
    not the `atc_cli` package, so the scripts that need it import no `atc_cli` module."""
    from importlib import metadata
    try:
        return metadata.version(DISTRIBUTION)
    except metadata.PackageNotFoundError:
        return "unknown"


def testkit_inputs(project: str, tasks: list[str]) -> dict[str, str]:
    """The optional inputs a testkit run's stage-time records carry: the project, this atc's version and the tasks
    (docs/TESTKIT.md § Stage times)."""
    from atc_testkit import elapsed
    return {elapsed.PROJECT_VARIABLE: project, elapsed.VERSION_VARIABLE: package_version(),
            elapsed.TASK_VARIABLE: elapsed.tasks_value(tasks)}


def form(summary: str, detail: str | None = None, *, exit: str, see: str) -> dict:
    """The keyword arguments of one help page: summary, optional detail, then `Exit:` and `See:` lines (CLI.md § Help)."""
    return {"description": summary + (f"\n\n{detail}" if detail else ""), "epilog": f"Exit: {exit}\nSee: {see}",
            "formatter_class": argparse.RawDescriptionHelpFormatter}


# What a word that is no command of ``atc`` or ``atc task`` was meant for; `{id}` is the task ID of the call.
MAINTAIN_HINT = "in an ATC worktree only: atc-maintain {}"
HINTS: dict[str, dict[str, str]] = {
    "atc": {**{name: MAINTAIN_HINT.format(name) for name in ("validate", "policies", "release")},
            "tmp": "the registered scratches: atc scratch list"},
    "atc task": {
        "show": "the task: atc task list {id}; its record is .atc/tasks/{id}.yaml on its branch",
        "check": "the record on the branch: atc integrate {id} --check; every record, in an ATC worktree: "
                 "atc-maintain task check",
        "start": "to open a task: atc task create; to find its worktree: atc task resume {id}",
    },
}
TASK_ID = re.compile(r"[A-Z][A-Z0-9]*-[0-9]+")


CLOSE = 0.7  # how alike a mistyped word and a command are: `crate` finds `create`, `remove` does not find `resume`


def usage_hint(program: str, argv: Sequence[str], commands: Iterable[str]) -> str | None:
    """The hint for the first word of ``argv``, a word ``program`` refused: what ``HINTS`` says of it, with ``{id}`` as
    the first task ID of ``argv``, else the letters ID; else the closest of ``commands``, when one is close enough."""
    word = next((arg for arg in argv if not arg.startswith("-")), "")
    hint = HINTS.get(program, {}).get(word)
    if hint is None:
        close = difflib.get_close_matches(word, commands, 1, CLOSE)
        return f"the closest command: {program} {close[0]}" if close else None
    named = next((arg for arg in argv if TASK_ID.fullmatch(arg)), "ID")
    return hint.replace("{id}", named)


class Parser(argparse.ArgumentParser):
    """An argument parser that adds the `hint:` line of a refused subcommand (`usage_hint`, CLI.md § Help)."""

    argv: Sequence[str] = ()

    def parse_known_args(self, args=None, namespace=None):
        self.argv = sys.argv[1:] if args is None else list(args)
        return super().parse_known_args(args, namespace)

    def error(self, message: str):
        self.print_usage(sys.stderr)
        print(f"{self.prog}: error: {message}", file=sys.stderr)
        commands = [name for action in self._actions if isinstance(action, argparse._SubParsersAction)
                    for name in action.choices]
        hint = usage_hint(self.prog, self.argv, commands) if commands and "invalid choice" in message else None
        if hint:
            print(f"hint: {hint}", file=sys.stderr)
        self.exit(ERROR)


def add_project(parser, extra: str = "", help: str | None = None, **kwargs) -> argparse.Action:
    return parser.add_argument("--project", metavar="NAME", help=(help or PROJECT_HELP) + extra, **kwargs)


def add_json(parser: argparse.ArgumentParser) -> argparse.Action:
    return parser.add_argument("--json", action="store_true", help=JSON_HELP)


def add_verbose(parser: argparse.ArgumentParser) -> argparse.Action:
    return parser.add_argument("-v", "--verbose", action="store_true", help=VERBOSE_HELP)


def refuse(refusal: Refusal, as_json: bool = False, **fields) -> int:
    """Print a refusal: its reason line and `hint:` on stderr, and under ``as_json`` the result object on stdout."""
    print("\n".join(refusal.lines()), file=sys.stderr)
    if as_json:
        print(json.dumps({"verdict": EXIT_NAMES.get(refusal.code, str(refusal.code)), "hint": refusal.hint,
                          **fields, "refusal": refusal.as_dict()}, indent=2))
    return refusal.code


def envelope(command: str, exit_code: int, payload: object, list_key: str = "items") -> dict:
    """The `--json` object: `command`, `verdict`, `exit_code`, `hint`, then the command's own fields. Beside a
    `refusal` the verdict is the refusal's (shared/conformance/CLI.md § Output)."""
    fields = dict(payload) if isinstance(payload, dict) else {list_key: payload}
    refusal = fields.get("refusal") if isinstance(fields.get("refusal"), dict) else {}
    own = fields.get("verdict") if isinstance(fields.get("verdict"), str) else None
    verdict = refusal.get("verdict") or own
    hint = fields.get("hint") if isinstance(fields.get("hint"), str) else refusal.get("hint")
    for key in ("command", "verdict", "exit_code", "hint"):
        fields.pop(key, None)
    return {"command": command, "verdict": verdict or EXIT_NAMES.get(exit_code, str(exit_code)),
            "exit_code": exit_code, "hint": hint, **fields}


def relative(path: str | os.PathLike[str], base: str | os.PathLike[str]) -> str:
    """``path`` relative to ``base`` with forward slashes when it lies under it, else as given."""
    try:
        return Path(os.path.realpath(path)).relative_to(os.path.realpath(base)).as_posix() or "."
    except ValueError:
        return str(path)
