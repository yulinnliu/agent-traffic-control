#!/usr/bin/env python3
"""PreToolUse hook for Claude Code and Codex: deny a tool call the composed hard-deny table forbids.

Reads the hook payload on stdin (or --payload) and the table: with --workspace, the one it composes from the
map and each repository's `main` and caches (`hook_state`); with --table, that file as it is. Then prints one
deny decision or nothing. Command rules match every simple command of a Bash or PowerShell call after
normalisation; file rules, the write roots and the hook's own files bind the paths a call writes, and a write
target the call's text does not resolve is refused; file rules denying `read` bind the path a Read, Grep or Glob
call names; a `cd` into a worktrees root that stays with the session is refused (Claude Code only). The payload is
read as UTF-8 bytes. An error of the hook itself denies the call.
Standard library only: docs/ENFORCEMENT.md § PreToolUse hook.
"""

from __future__ import annotations

import json
import ntpath
import os
import re
import shlex
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TextIO

STARTED = time.monotonic()

try:  # a helper that cannot load makes main deny every call
    import globs
    import hook_state
    import session_brief
    import shell_words as g
    import write_targets as w
except Exception as exc:
    IMPORT_ERROR: Exception | None = exc
else:
    IMPORT_ERROR = None

TABLE_VERSION = 1
REPAIR = "atc doctor"
WRONG_ENTRY = "USAGE"  # the deny of a hook entry whose arguments are wrong
# Interpreter start-up before STARTED counts against the harness's timeout too.
STARTUP_ALLOWANCE = 0.3
FILE_TOOLS = {"Edit", "Write", "NotebookEdit"}
READ_TOOLS = {"Read", "Grep", "Glob"}
WRITE_MODES = {"edit", "write"}
READ_MODES = {"read"}
# With it Claude Code returns the main session to its own directory after every shell call.
MAINTAIN = "CLAUDE_BASH_MAINTAIN_PROJECT_WORKING_DIR"
ESCAPED = re.compile(r"""\\["'&;|()]""")
GLOB_MAGIC = re.compile(r"[*?\[{]")

GIT_VALUE = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env", "--exec-path", "--super-prefix"}
PUSH_VALUE = {"--repo", "-o", "--push-option", "--receive-pack", "--exec"}
NOWHERE = os.path.join(Path.home().anchor, "a directory the call does not tell")  # it is no repository
PUSH_EVERYTHING = {"--all", "--mirror", "--branches"}


class TableError(Exception):
    pass


class PayloadError(Exception):
    pass


def load_table(path: Path) -> dict:
    try:
        table = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise TableError(f"the hook table {path} cannot be read ({exc.strerror or exc})") from exc
    except ValueError as exc:
        raise TableError(f"the hook table {path} is not valid JSON ({exc})") from exc
    if not isinstance(table, dict) or table.get("version") != TABLE_VERSION:
        raise TableError(f"the hook table {path} is not version {TABLE_VERSION}")
    for key in ("commands", "filesystem", "worktrees", "write_roots", "protected"):
        if not isinstance(table.get(key), list):
            raise TableError(f"the hook table {path} lacks the list {key!r}")
    return table


# Commands


def start_process(words: list[str]) -> list[str]:
    """The argv a PowerShell `Start-Process` launches: -FilePath (or the first positional) and -ArgumentList."""
    file, arguments = None, []
    rest = iter(words[1:])
    for word in rest:
        lower = word.lower()
        if lower in ("-filepath", "-file", "-path"):
            file = next(rest, None)
        elif lower in ("-argumentlist", "-args", "-arguments"):
            value = next(rest, "")
            arguments += [part for part in re.split(r"[\s,]+", value) if part]
        elif lower.startswith("-"):
            if lower in ("-workingdirectory", "-verb", "-windowstyle", "-redirectstandardoutput",
                         "-redirectstandarderror", "-redirectstandardinput", "-credential"):
                next(rest, None)
        elif file is None:
            file = word
        else:
            arguments += [part for part in re.split(r"[\s,]+", word) if part]
    return [file, *arguments] if file else []


def normalise(words: list[str], cwd: str, nested: bool = False) -> list[tuple[list[str], str, bool]]:
    """The argvs a simple command runs, each with its directory and whether code the command evaluates runs it in the
    background; argv[0] by `shell_words.program`."""
    words = g.operands(words)
    words = [word.replace(g.QUOTED, "").replace(g.EXPAND, "$").replace(g.COMMA, ",") for word in words]
    words = w.unwrap_bash(words)
    if not words:
        return []
    head = g.program(words[0])
    if words[0] in ("&", ".") or head == "xargs":  # PowerShell's call operators; xargs, whose input adds operands
        return normalise(w.xargs_command(words) if head == "xargs" else words[1:], cwd, nested)
    behind = g.launched(words)
    if behind is not None:
        return normalise(behind, cwd, nested)
    if head == "uv":
        words = ["uv", *g.skip_options(words[1:], g.UV_GLOBAL_VALUE)]
    behind = g.carried_command(words)
    if behind is not None:
        return [([head, *words[1:]], cwd, False), *normalise(behind, cwd, nested)]
    line = w.cmd_script(words) if head == "cmd" else None
    if line is not None:
        return [hit for segment in w.cmd_segments(line) for hit in normalise(segment, cwd, nested)]
    if head == "eval":
        return evaluated(bash_calls(g.eval_script(words)), cwd, nested)
    if head in w.PWSH_EVAL:
        return evaluated(pwsh_calls(g.iex_script(words)), cwd, nested)
    if head == "start-process":
        launched = start_process(words)
        return normalise(launched, cwd, nested) if launched else []
    script = None if nested else g.shell_script(words)
    if script is not None:
        dialect, text = script
        return evaluated((bash_calls if dialect == "bash" else pwsh_calls)(text or ""), cwd, True)
    if head == "git":
        directory, j = cwd, 1
        while j < len(words) and words[j].startswith("-"):
            option = words[j]
            if option == "-C" and j + 1 < len(words):
                directory = ntpath.join(directory, words[j + 1]) if os.name == "nt" else os.path.join(directory, words[j + 1])
            j += 2 if option in GIT_VALUE else 1
        return [(["git", *words[j:]], directory, False)]
    return [([head, *words[1:]], cwd, False)]


def evaluated(calls: list[tuple[list[str], bool]], cwd: str, nested: bool) -> list[tuple[list[str], str, bool]]:
    """`normalise` of the commands of code a call evaluates, each with its own background."""
    return [(argv, directory, inner or background) for words, background in calls
            for argv, directory, inner in normalise(words, cwd, nested)]


def has_arg(args: list[str], names: list[str]) -> bool:
    return any(arg == name or arg.startswith(name + "=") for arg in args for name in names)


def git_dir(directory: str) -> Path | None:
    path = Path(g.native(directory, directory) if os.name == "nt" else g.on_disk(directory))
    for candidate in (path, *path.parents):
        dot = candidate / ".git"
        if dot.is_dir():
            return dot
        if dot.is_file():
            text = dot.read_text(encoding="utf-8").strip()
            if text.startswith("gitdir:"):
                target = Path(text[7:].strip())
                return target if target.is_absolute() else candidate / target
            return None
    return None


def current_branch(directory: str) -> str | None:
    """The checked-out branch of `directory`'s repository, "" when detached, None when it cannot be told."""
    try:
        found = git_dir(directory)
        if found is None:
            return None
        head = (found / "HEAD").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return head[len("ref: refs/heads/"):] if head.startswith("ref: refs/heads/") else ""


def may_hit(rule: dict, argv: list[str], directory: str, background: bool) -> bool:
    """`command_rule_hit` with each word `shell_words.held_open` standing for whatever the rule names."""
    prefix = rule["argv_prefix"]
    argv = g.skip_atc_globals(g.may_be_atc(argv))
    if not any(map(g.held_open, argv)):
        return command_rule_hit(rule, argv, directory, background)
    filled = [name if g.held_open(word) else word for word, name in zip(argv, [g.program(prefix[0]), *prefix[1:]])]
    rest = argv[len(prefix):]
    if any(map(g.held_open, rest)):
        rule = {key: value for key, value in rule.items() if key not in ("with_args", "push_targets")}
    return command_rule_hit(rule, filled + rest, directory, background)


def pushes_to(args: list[str], branches: list[str], directory: str) -> bool:
    """Whether `git push <args>` run in `directory` may update one of `branches`."""
    operands: list[str] = []
    rest = iter(args)
    for arg in rest:
        if arg == "--":
            operands += list(rest)
            break
        if arg.startswith("-"):
            if arg in PUSH_EVERYTHING:
                return True
            if arg in PUSH_VALUE:
                next(rest, None)
            continue
        operands.append(arg)
    specs = operands[1:]

    def checked_out() -> bool:
        branch = current_branch(directory)
        return branch is None or branch in branches

    if not specs:
        return checked_out()
    for spec in specs:
        if "*" in spec:
            return True
        source, colon, destination = spec.lstrip("+").partition(":")
        target = destination if colon and destination else source
        if target == "HEAD" or target.startswith("HEAD~") or target.startswith("HEAD^") or g.GROUP in target:
            if checked_out():
                return True
            continue
        if target.removeprefix("refs/heads/") in branches:
            return True
    return False


def command_rule_hit(rule: dict, argv: list[str], directory: str, background: bool) -> bool:
    prefix = rule["argv_prefix"]
    argv = g.skip_atc_globals(argv)
    if len(argv) < len(prefix) or argv[0] != g.program(prefix[0]) or argv[1:len(prefix)] != prefix[1:]:
        return False
    rest = argv[len(prefix):]
    if rule.get("with_args") and not has_arg(rest, rule["with_args"]):
        return False
    if rule.get("unless_args") and has_arg(rest, rule["unless_args"]):
        return False
    if rule.get("background") and not background:
        return False
    if rule.get("push_targets") and not pushes_to(rest, rule["push_targets"], directory):
        return False
    return True


def bash_calls(text: str) -> list[tuple[list[str], bool]]:
    """(words, backgrounded) per simple command of Bash source."""
    return [(words, background) for _, words, background in g.bash_simple_commands(text)]


def pwsh_calls(text: str, adjacent: bool = False) -> list[tuple[list[str], bool]]:
    """(words, backgrounded) per command of PowerShell source, an assigned one without what it is assigned to;
    ``adjacent``: a lone `&` takes no more than the command it stands behind."""
    commands = [(g.full_start(called), command.adjacent if adjacent else command.background)
                for command in g.pwsh_parse(text).commands if (called := g.pwsh_called(command.words))]
    job = any(g.program(words[0].replace(g.QUOTED, "")) in g.PWSH_JOBS for words, _ in commands)
    return [(words, background or job or g.detached(words)) for words, background in commands]


def simple_commands(tool: str, text: str, harness: str) -> list[tuple[list[str], bool]]:
    """(words, backgrounded) per simple command; a Codex shell call is read both as Bash and as PowerShell."""
    if harness != "codex":
        return bash_calls(text) if tool == "Bash" else pwsh_calls(text)
    # An escape of Bash hides a quote or an operator from Bash alone: `grep a\&b`, `"say \"(x) &\""`.
    escaped = ESCAPED.search(text) is not None and ("$'" in text or not g.bash_parse(text).foreign)
    return bash_calls(text) + pwsh_calls(text, adjacent=escaped)


def rule_hit(table: dict, words: list[str], cwd: str, background: bool, hit: Callable[..., bool] = command_rule_hit
             ) -> str | None:
    """Why a command rule refuses the simple command ``words`` run in ``cwd``, or None."""
    for argv, directory, inner in normalise(words, cwd):
        for rule in table["commands"]:
            if hit(rule, argv, directory, inner or background):
                return (f"Refused: `{' '.join(g.plain(word) for word in argv)}` matches hard-deny rule `{rule['id']}` "
                        f"({rule.get('source', 'policy')}). {rule.get('reason', '')}".rstrip())
    return None


def command_denial(table: dict, tool: str, text: str, harness: str, cwd: str, background: bool) -> str | None:
    for words, backgrounded in simple_commands(tool, text, harness):
        reason = rule_hit(table, words, cwd, backgrounded or background)
        if reason:
            return reason
    return None


def for_caller(table: dict, payload: dict, text: str) -> dict:
    """``table`` as it binds the Claude Code session that sent ``payload``: a lead session's call meets no
    ``lead_session`` rule. The transcript is read only when ``text`` may meet one."""
    rules = [rule for rule in table["commands"] if rule.get("lead_session")]
    if (not any(not rule.get("with_args") or any(arg in text for arg in rule["with_args"]) for rule in rules)
            or not session_brief.lead_session(payload)):
        return table
    return {**table, "commands": [rule for rule in table["commands"] if not rule.get("lead_session")]}


# Paths


def _rule_regex(glob: str) -> re.Pattern[str]:
    """A rule glob as a regex; `<dir>/**` also matches `<dir>` itself, which a recursive delete removes."""
    pattern = globs.path_regex(glob.lower()).pattern
    if glob.endswith("/**"):
        pattern = globs.path_regex(glob[:-3].lower()).pattern[:-1] + "(?:/.*)?$"
    return re.compile(pattern, re.IGNORECASE)


def rule_denial(table: dict, target: str, path: str, modes: set[str]) -> str | None:
    """Why `path` (long, absolute, in the hook's form) is refused by a filesystem rule denying one of ``modes``, or None."""
    path = g.lowered(path)  # as the glob; lower case can change a name's length
    slash = path.replace("\\", "/")
    for rule in table["filesystem"]:
        if not modes & set(rule.get("modes", [])):
            continue
        regex = _rule_regex(rule["glob"])
        scopes = rule.get("scope")
        if scopes is None:
            hit = regex.match(slash) is not None
        else:
            hit = False
            for scope in scopes:
                base = g.lowered(scope["base"])
                if path != base and g.within(path, base):
                    parts = path[len(base.rstrip("\\")) + 1:].split("\\")[scope.get("depth", 0):]
                    if parts and regex.match("/".join(parts)):
                        hit = True
                        break
        if hit:
            return (f"Refused: {target} matches hard-deny rule `{rule['id']}` ({rule.get('source', 'policy')}). "
                    f"{rule.get('reason', '')}".rstrip())
    return None


def shown_roots(table: dict) -> str:
    return ", ".join(map(g.on_disk, g.write_roots(table)))


def path_denial(table: dict, target: str, path: str) -> str | None:
    """Why writing `path` (long, absolute, in the hook's form) is refused, or None."""
    for protected in table["protected"]:
        if g.within(path, protected):
            return (f"Refused: {target} is part of the PreToolUse hook (its state, its engine, its harness "
                    f"entries or an input the table is composed from, such as the workspace map) or of the "
                    f"installed atc; the Owner changes it from their own terminal (`atc guard --install`/`--reset`/`--uninstall`, `uv tool install`).")
    reason = rule_denial(table, target, path, WRITE_MODES)
    if reason:
        return reason
    if not any(g.inside(path, root) for root in g.write_roots(table)):
        return (f"Refused: {target} is outside the directories an agent may write to "
                f"({shown_roots(table)}). Put scratch copies, basetemps and test output under "
                f"one of them. Any other location is the Owner's decision: stop and ask. The Owner adds a "
                f"folder under agent_write_roots in workspace.yaml, then runs atc guard --reset; a folder that file "
                f"already covers, such as the temporary directory after an upgrade, needs only the reset, which takes "
                f"the temporary directory of the terminal it runs in.")
    return None


def write_denial(table: dict, targets: list[str], cwd: str) -> str | None:
    for target in targets:
        try:
            path = w.resolve(target, cwd)
        except w.Unresolved:
            return (f"Refused: the write target `{g.plain(target)}` holds a variable, expression, command output "
                    f"or pipeline input that the hook cannot resolve from the call's text, so it cannot tell "
                    f"whether the write stays inside the directories an agent may write to "
                    f"({shown_roots(table)}). Name the path literally, or assign it earlier in the "
                    f"same call from a literal, an environment variable or `Join-Path` of those.")
        if path is not None:
            reason = path_denial(table, g.plain(target), path)
            if reason:
                return reason
    return None


def read_targets(tool: str, tool_input: dict) -> list[str]:
    """The paths a Read, Grep or Glob call names: `file_path`, `path`, and the literal directory an absolute or
    `path`-relative Glob `pattern` starts with."""
    if tool == "Read":
        found = tool_input.get("file_path")
        return [found] if isinstance(found, str) and found else []
    targets: list[str] = []
    path = tool_input.get("path")
    if isinstance(path, str) and path:
        targets.append(path)
    pattern = tool_input.get("pattern")
    if tool == "Glob" and isinstance(pattern, str) and pattern:
        magic = GLOB_MAGIC.search(pattern)
        literal = pattern[:magic.start()] if magic else pattern
        literal = literal[:max(literal.replace("\\", "/").rfind("/"), 0)] if magic else literal
        if literal and (ntpath.isabs(literal) or literal.startswith("/")):
            targets.append(literal)
        elif literal and isinstance(path, str) and path:
            targets.append(ntpath.join(path, literal))
    return targets


def read_denial(table: dict, targets: list[str], cwd: str) -> str | None:
    """Why reading one of ``targets`` is refused; a target the hook cannot resolve is let through."""
    for target in targets:
        try:
            path = w.resolve(target, cwd)
        except w.Unresolved:
            continue
        if path is not None:
            reason = rule_denial(table, g.plain(target), path, READ_MODES)
            if reason:
                return reason
    return None


def returns(value: str) -> bool:
    """Whether a value of `MAINTAIN` makes Claude Code return to the session's directory after every call."""
    return value.strip().lower() in ("1", "true", "yes", "on")


def carries_over(payload: dict, environ: Mapping[str, str]) -> bool:
    """Whether a location change of this call stays for the session's later calls."""
    agent = payload.get("agent_id")
    if isinstance(agent, str) and agent:
        return False
    return not returns(environ.get(MAINTAIN, ""))


def worktree_targets(table: dict, tool: str, text: str, cwd: str) -> list[tuple[str, str, str]]:
    """Each location change into a worktrees root: as written, as an absolute path, and that root. A relative one is
    held against every directory the call may be in."""
    found = []
    directories, settled = [g.native(cwd, cwd)], True
    for target, certain in g.bash_targets(text) if tool == "Bash" else g.pwsh_targets(text):
        paths = list(dict.fromkeys(g.native(target, directory) for directory in directories))
        settled = settled and certain and all(map(w.steady, paths))
        found += [(target, path, root) for path in paths for root in table["worktrees"] if g.within(path, root)]
        directories = paths if settled else list(dict.fromkeys([*directories, *paths]))[:w.MAX_DIRECTORIES]
    return found


def tree_of(path: str, root: str) -> str | None:
    """The worktree under ``root`` that holds ``path``: the first directory below the root with a `.git` entry."""
    path = w.long_form(os.path.realpath(g.on_disk(path)))
    if not g.inside(path, root):
        return None
    tree = root.rstrip("\\")
    for part in path.split("\\")[tree.count("\\") + 1:] or [""]:  # by parts: names that differ in case can differ in length
        tree = f"{tree}\\{part}"
        if os.path.exists(g.on_disk(f"{tree}\\.git")):
            return tree
    return None


def cd_denial(tool: str, targets: list[tuple[str, str, str]], cwd: str) -> str | None:
    """Why a location change that stays with the session is refused: it enters a worktree the session is not in."""
    for target, path, root in targets:
        tree = tree_of(path, root) if "$" not in target else None
        if tree is None or not g.inside(tree_of(cwd, root) or "", tree):
            return g.cd_reason(tool, target)
    return None


def decide(payload: dict, table: dict, harness: str) -> str | None:
    """The reason the call is refused, or None to let it through."""
    tool = payload.get("tool_name", "")
    tool_input = payload.get("tool_input") or {}
    cwd = payload.get("cwd") or os.getcwd()
    if tool in FILE_TOOLS:
        target = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
        return write_denial(table, [target], cwd) if target else None
    if tool in READ_TOOLS:
        return read_denial(table, read_targets(tool, tool_input), cwd)
    if tool == "apply_patch":
        patch = tool_input.get("command") or tool_input.get("patch") or tool_input.get("input") or ""
        return write_denial(table, w.patch_writes(patch if isinstance(patch, str) else "\n".join(patch)), cwd)
    if tool not in ("Bash", "PowerShell"):
        return None
    text = tool_input.get("command", "")
    if isinstance(text, list):  # an argv list keeps each word's boundary through POSIX quoting
        text = shlex.join(str(word) for word in text)
    if harness == "claude":
        table = for_caller(table, payload, text)
    background = bool(tool_input.get("run_in_background"))
    changes = worktree_targets(table, tool, text, cwd) if harness == "claude" else []
    stays = cd_denial(tool, changes, cwd) if carries_over(payload, os.environ) else None
    directories = [cwd]  # where the call's commands may run, for the rules that read a repository's branch
    if stays is None:
        directories += [place for _, path, _ in changes for place in (path, os.path.realpath(g.on_disk(path)))]
    directories = list(dict.fromkeys(directories))
    for directory in directories:
        reason = command_denial(table, tool, text, harness, directory, background)
        if reason:
            return reason
    if stays:
        return stays
    targets: list[str] = []
    named: list[w.Named] = []
    if tool == "Bash" or harness == "codex":
        targets += w.bash_writes(text, cwd, named=named)
    if tool == "PowerShell" or harness == "codex":
        targets += w.pwsh_writes(text, str(Path.home()), cwd, named=named)
    for command in named:
        places = [NOWHERE if place is None else place for place in command.directories]
        for directory in dict.fromkeys(directories + places):
            reason = rule_hit(table, command.words, directory, command.background or background, may_hit)
            if reason:
                return reason
    return write_denial(table, targets, cwd)


# Entry point


def deny(reason: str) -> str:
    return json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}})


class UsageError(ValueError):
    pass


def parse(argv: list[str]) -> dict[str, str]:
    options = {"--harness": "claude", "--table": "", "--payload": "", "--workspace": "", "--home": "",
               "--atc-home": ""}
    rest = iter(argv)
    for arg in rest:
        name, sep, value = arg.partition("=")
        if name not in options:
            raise UsageError(f"unknown argument {arg!r}")
        options[name] = value if sep else next(rest, "")
    if options["--harness"] not in ("claude", "codex"):
        raise UsageError(f"--harness must be claude or codex, got {options['--harness']!r}")
    if options["--workspace"] and options["--table"]:
        raise UsageError("--workspace and --table exclude each other")
    if not options["--workspace"] and not options["--table"]:
        raise UsageError("give --workspace or --table")
    if options["--workspace"] and not (options["--home"] and options["--atc-home"]):
        raise UsageError("--workspace needs --home and --atc-home")
    return options


def table_of(options: dict[str, str]) -> dict:
    """The table the call is decided by: composed for --workspace (hook_state.Failure when it cannot be), else
    the --table file."""
    if not options["--workspace"]:
        return load_table(Path(options["--table"]))
    until = STARTED + hook_state.DEADLINE - STARTUP_ALLOWANCE
    return hook_state.table_for(Path(options["--workspace"]), Path(options["--home"]),
                                Path(options["--atc-home"]), until)


def read_payload(source: str) -> dict:
    """The tool call's payload: UTF-8 JSON bytes from `source` or stdin, whatever the console code page."""
    raw = Path(source).read_bytes() if source else sys.stdin.buffer.read()
    try:
        payload = json.loads(raw.decode("utf-8-sig"))
    except UnicodeDecodeError as exc:
        raise PayloadError(f"is not UTF-8 ({exc})") from exc
    except ValueError as exc:
        raise PayloadError(f"is not valid JSON ({exc})") from exc
    if not isinstance(payload, dict):
        raise PayloadError("is not a JSON object")
    return payload


def discard(stream: TextIO | None) -> None:
    """Point `stream`, whose reader is gone, at the null device: the interpreter flushes what it still holds at exit,
    and a flush that fails there replaces the exit code with 120."""
    try:
        os.dup2(os.open(os.devnull, os.O_WRONLY), stream.fileno())
    except Exception:  # a stream that is closed or no file holds nothing to flush
        pass


def main(argv: list[str] | None = None) -> int:
    try:
        if IMPORT_ERROR is not None:
            raise IMPORT_ERROR
        options = parse(sys.argv[1:] if argv is None else argv)
        payload = read_payload(options["--payload"])
        reason = decide(payload, table_of(options), options["--harness"])
    except PayloadError as exc:
        reason = (f"Refused: the tool call's payload {exc}, so the PreToolUse hook could not decide. "
                  f"Retry the call; if it recurs, the Owner runs `{REPAIR}` from their own terminal for the cause.")
    except UsageError as exc:
        reason = (f"Refused: the PreToolUse hook entry is malformed ({WRONG_ENTRY}: {exc}). The Owner runs `{REPAIR}` "
                  f"from their own terminal for the cause.")
    except Exception as exc:  # the hook fails closed: its own error refuses the call
        if IMPORT_ERROR is None and isinstance(exc, hook_state.Failure):
            reason = hook_state.deny_reason(exc)
        else:
            reason = (f"Refused: the PreToolUse hook could not decide ({type(exc).__name__}: {exc}). "
                      f"The Owner runs `{REPAIR}` from their own terminal for the cause.")
    if reason is None:
        return 0
    try:
        sys.stdout.write(deny(reason))
        sys.stdout.flush()
    except Exception:  # Codex runs the call unless the exit code is 2
        discard(sys.stdout)
        try:
            sys.stderr.write(reason)
            sys.stderr.flush()
        except Exception:
            discard(sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
