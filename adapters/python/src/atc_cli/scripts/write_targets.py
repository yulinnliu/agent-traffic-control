"""The paths a tool call writes to, as far as its text names them.

Edit/Write/NotebookEdit name one path; Codex `apply_patch` names its files in the patch headers. A Bash or
PowerShell call is read command by command with a model of the shell: the variables it assigns (per
subshell in Bash), the directories it may be in after `cd`/`Set-Location` (every directory a relative
target could land in), aliases it defines, and code it evaluates from a literal string (`eval`, `iex`,
`bash -c`, `pwsh -Command`, `cmd /c`). A loop over values the text spells out is read once per value. Where the
model cannot follow the call (a variable bound by a command, by another loop or by an indirect rebinding, a
computed command name, code read from stdin or a variable, pipeline input, a location it cannot tell), the target keeps a lexer mark and `resolve` raises
`Unresolved`, so the hook refuses it. Writes a program makes on its own are not visible.
docs/ENFORCEMENT.md § PreToolUse hook lists what is read. Standard library only.
"""

from __future__ import annotations

import ntpath
import os
import re
import tempfile
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

import shell_words as g

BASH_ALL = {"mkdir", "rm", "rmdir", "touch", "tee", "truncate", "unlink", "shred"}
BASH_LAST = {"cp", "ln", "install", "rsync", "scp"}
BASH_CD = {"cd", "pushd"}
BASH_POP = {"popd"}
BASH_FORGET = {"read", "unset", "mapfile", "readarray"}
BASH_SOURCE = {"source", "."}
# Wrappers that run the command after them: name -> options taking a value as a word of its own, by each one's manual.
BASH_WRAPPERS = {
    "env": {"-u", "--unset", "-C", "--chdir", "-S", "--split-string", "-a", "--argv0", "--env0-from",
            "-P", "-L", "-U"},
    "sudo": {"-a", "--auth-type", "-c", "--login-class", "-C", "--close-from", "-D", "--chdir", "-g", "--group", "-h",
             "--host", "-p", "--prompt", "-R", "--chroot", "-r", "--role", "-t", "--type", "-T", "--command-timeout",
             "-U", "--other-user", "-u", "--user"},
    "doas": {"-a", "-C", "-u"},
    "nice": {"-n", "--adjustment"},
    "ionice": {"-c", "-n", "-p", "-P", "-u", "--class", "--classdata", "--pid", "--pgid", "--uid"},
    "timeout": {"-s", "--signal", "-k", "--kill-after"},
    "stdbuf": {"-i", "-o", "-e", "--input", "--output", "--error"},
    "nohup": set(), "time": {"-f", "--format", "-o", "--output"}, "command": set(), "exec": {"-a"}, "builtin": set(), "setsid": set(),
    "chrt": {"-T", "--sched-runtime", "-P", "--sched-period", "-D", "--sched-deadline",
             "-U", "--clamp-min", "-X", "--clamp-max"},
    "taskset": set(),
    "flock": {"-w", "--timeout", "--wait", "-E", "--conflict-exit-code", "--start", "--length", "--fd"},
}
# Short options taking a value, per verb, so bundles such as `cp -rt dir` and `curl -o/path` split correctly.
BASH_SHORT_VALUED = {
    **{verb: {"-t", "-S", "-m", "-o", "-g"} for verb in ("cp", "mv", "ln", "install")},
    "curl": {"-o", "-D", "-c", "-d", "-H", "-u", "-X", "-A", "-e", "-T", "-F", "-x", "-m", "-w", "-K", "-b", "-r",
             "-E", "-C", "-U", "-Q", "-Y", "-y", "-z"},
    "wget": {"-O", "-P", "-o", "-a", "-e", "-t", "-T", "-w", "-U", "-i", "-B", "-l", "-A", "-R", "-D", "-I", "-X"},
    "tar": {"-C", "-f", "-T", "-X", "-b", "-g", "-H", "-K", "-L", "-N", "-V"},
    "unzip": {"-d"},
}
CMD_ALL ={"rmdir", "rd", "del", "erase", "mkdir", "md"}
CMD_LAST = {"copy", "move"}
XCOPY_FLAG = re.compile(r"^//?(?:[A-Za-z?]|-Y|[A-Za-z]+:\S*)$", re.IGNORECASE)
PWSH_ALL = {"new-item", "ni", "md", "mkdir", "remove-item", "ri", "rm", "del", "erase", "rd", "rmdir",
            "clear-content", "clc"}
PWSH_FIRST = {"set-content", "sc", "add-content", "ac", "out-file", "rename-item", "rni", "ren", "tee-object",
              "tee", "export-csv", "epcsv", "export-clixml", "start-transcript"}
PWSH_DEST = {"copy-item", "cpi", "copy", "cp", "move-item", "mi", "move", "mv", "expand-archive", "compress-archive"}
PWSH_MOVE = {"move-item", "mi", "move", "mv"}
PWSH_CD_FUNCTIONS = {"cd..": "..", "cd\\": "\\", "cd~": "~"}  # functions of PowerShell's own, each with where it leads
PWSH_CD = {"cd", "chdir", "sl", "set-location", "push-location", "pushd"}
PWSH_POP = {"pop-location", "popd"}
PWSH_EVAL = {"invoke-expression", "iex"}
PWSH_SET_VARIABLE = {"set-variable", "sv", "new-variable", "nv", "clear-variable", "clv", "remove-variable", "rv"}
PWSH_ALIAS = {"set-alias", "sal", "new-alias", "nal"}
PWSH_INDIRECT = re.compile(r"\[ref\]|psvariable|executioncontext|\[scriptblock\]::create", re.IGNORECASE)
PWSH_SETS_ENVIRONMENT = re.compile(r"setenvironmentvariable", re.IGNORECASE)
PWSH_REMOVE = {"remove-item", "ri", "rm", "del", "erase", "rd", "rmdir"}
# Cmdlets that write an item and name no file: read for the `env:` and `variable:` drives alone.
PWSH_ITEM = {"set-item", "si", "clear-item", "cli", "set-itemproperty", "sp", "clear-itemproperty", "clp"}
PWSH_PATH_PARAMS = ("-path", "-literalpath", "-pspath", "-filepath")
PWSH_DEST_PARAMS = ("-destination", "-destinationpath")
PWSH_ANY_PARAMS = ("-outfile", "-redirectstandardoutput", "-redirectstandarderror")
PWSH_VARIABLE_PARAMS = ("-outvariable", "-ov", "-pipelinevariable", "-pv", "-errorvariable", "-ev",
                        "-warningvariable", "-wv", "-informationvariable", "-iv", "-variable")
PWSH_OTHER_VALUE_PARAMS = (
    "-itemtype", "-type", "-target", "-value", "-name", "-newname", "-encoding", "-filter", "-include",
    "-exclude", "-credential", "-stream", "-delimiter", "-width", "-inputobject", "-compressionlevel",
    "-typename", "-argumentlist", "-childpath", "-additionalchildpath", "-stackname", "-command",
    "-scope", "-option", "-description", "-workingdirectory",
)
# Providers whose paths are not files; `Temp:` is the temporary directory.
NON_FILE_DRIVES = {"env", "variable", "function", "alias", "cert", "hkcu", "hklm", "wsman", "registry"}
# .NET writes: [System.IO.File]::<method>(...) and friends, by the argument positions they write.
DOTNET_STATIC = re.compile(r"(?:^|[.\[])(File|Directory|FileStream|StreamWriter)\]::(\w+)" + g.PLACEHOLDER.pattern,
                           re.IGNORECASE)
DOTNET_INSTANCE = re.compile(r"\.(Save|CopyTo|MoveTo|Delete)" + g.PLACEHOLDER.pattern + "$", re.IGNORECASE)
DOTNET_FILE_METHODS = {
    "copy": (1,), "move": (0, 1), "replace": (0, 1, 2),
    **{m: (0,) for m in ("delete", "writealltext", "writealllines", "writeallbytes", "appendalltext",
                         "appendalllines", "appendtext", "create", "createtext", "openwrite", "open",
                         "setattributes", "encrypt", "decrypt")},
}
DOTNET_DIRECTORY_METHODS = {"createdirectory": (0,), "delete": (0,), "move": (0, 1)}
DOTNET_STREAMS = ("streamwriter", "filestream")
PATCH_FILE = re.compile(r"^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+?)\s*$", re.MULTILINE)
BASH_VARIABLE = re.compile(g.EXPAND + r"(?:\{([A-Za-z_]\w*)\}|([A-Za-z_]\w*))")
PWSH_VARIABLE = re.compile(g.EXPAND + r"(?:\{([^}]+)\}|((?:[A-Za-z_]\w*:)?[A-Za-z_]\w*))")
PWSH_OPERATORS = {f"-{c}{op}" for op in ("eq", "ne", "gt", "ge", "lt", "le", "like", "notlike", "match", "notmatch",
                                          "contains", "notcontains", "in", "notin", "replace", "split")
                  for c in ("", "c", "i")} | {
    "-join", "-is", "-isnot", "-as", "-and", "-or", "-xor", "-not", "-band", "-bor", "-bxor", "-shl", "-shr", "-f",
    "in", "+", "-", "*", "/", "%", "..", "=", "+=", "-=", "*=", "/=", "%=", "??", "??=", "?"}
PWSH_SCOPES = ("script:", "global:", "local:", "private:", "using:")
MAX_DIRECTORIES = 32
MAX_LOOP_READS = 4096  # commands a call may have read again for the values of its loops

Lookup = Callable[[str], "str | None"]


class Named(NamedTuple):
    """A command whose name a variable or a group gives, for the command rules, which hold no variables."""

    words: list[str]  # its name and every known variable substituted
    background: bool
    directories: list[str | None]  # where it may run


class Unresolved(Exception):
    """A write target the call's text does not determine."""


def unresolved(what: str) -> str:
    """A target standing for something the text does not tell, shown as `$(what)`."""
    return g.EXPAND + f"({what})"


PIPELINE = g.EXPAND + "_"  # the target of a writing cmdlet fed only by the pipeline


def long_form(path: str) -> str:
    """Expand 8.3 short names in the longest existing prefix of an absolute path, in the hook's form."""
    head, tail = path, []
    while not os.path.exists(head):
        head, part = ntpath.split(head)
        if not part:
            return g.folded(path)
        tail.append(part)
    if os.name == "nt":
        import ctypes
        buffer = ctypes.create_unicode_buffer(32768)
        if ctypes.windll.kernel32.GetLongPathNameW(head, buffer, len(buffer)):
            head = buffer.value
    return g.folded(ntpath.join(head, *reversed(tail)))


SEVERAL = unresolved("a value that may split")


def marked(word: str) -> bool:
    return g.EXPAND in word or g.GROUP in word or g.NAMED in word


def steady(path: str) -> bool:
    """Whether an absolute path names a directory that exists, that no link leads to and, outside Windows, that a `cd`
    may enter."""
    place = g.on_disk(path)
    return os.path.isdir(place) and (g.WINDOWS or os.access(place, os.X_OK)) and g.folded(os.path.realpath(place)) == long_form(path)


def unquote(word: str) -> str:
    return word.replace(g.QUOTED, "")


def code(word: str) -> str:
    """A Bash word as code that is read again: a substitution stays one, so what it gives stays unresolved there."""
    return g.plain(g.PLACEHOLDER.sub(g.EXPAND + "(...)", word))


# The shell model


class Shell:
    """What a call has done so far: variables per scope, possible directories per scope, aliases, taint.

    A Bash scope is the tuple of subshells holding a command, a PowerShell scope the tuple of `{...}` blocks;
    PowerShell keeps one location for all of them. A relative target is checked against every directory the call may
    be in, None standing for one the text does not tell: a location change adds one, and only a certain one replaces
    them.
    """

    def __init__(self, cwd: str, home: str, pwsh: bool, shadowed: frozenset[str] = frozenset(),
                 tainted: bool = False, cwds: list[str | None] | None = None, environment_tainted: bool = False,
                 settled: bool = True, reads: list[int] | None = None, named: list[Named] | None = None,
                 background: bool = False, opaque: bool = False, sets_git: bool = False,
                 replaced: list[str | None] | None = None, bare: bool = False):
        self.home = home
        self.pwsh = pwsh
        self.variables: dict[tuple[int, ...], dict[str, str | None]] = {(): {}}
        self.directories: dict[tuple[int, ...], list[str | None]] = {(): cwds or [g.native(cwd, cwd) if cwd else None]}
        self.started = list(self.directories[()])  # where .NET resolves a relative path
        # Names the calling shell assigned, whose value a nested shell cannot tell; `env:<name>` in lower case for the
        # environment variables among them.
        self.shadowed = shadowed
        self.tainted = tainted  # an indirect rebinding happened: no variable is known any more
        self.environment_tainted = environment_tainted  # a write to the environment that names no one variable
        self.bare = bare  # a wrapper started the shell with another environment than the hook's
        self.spellings: dict[str, set[str]] = {}  # PowerShell's `env:` names the call gave a value, as it wrote them
        self.programs: dict[tuple[int, ...], dict[str, str]] = {}  # variables that hold a program's path: its name
        # Bash variables, each with the scope that holds it: given by a loop or a substitution, and not sure to hold
        # the value read last.
        self.fresh: set[tuple[tuple[int, ...], str]] = set()
        self.unsure: set[tuple[tuple[int, ...], str]] = set()
        # Scopes whose location depends on such a variable or on a loop; in PowerShell, where every block has one
        # location, the outermost.
        self.adrift: set[tuple[int, ...]] = set()
        # PowerShell variables assigned where the text's order does not tell when: they are unknown.
        self.never: set[str] = set()
        # The call redefines commands or rebinds variables in a way the text's order does not tell: a loop, a
        # substitution, a block, a named program, a reading Git subcommand and a certain location change give nothing.
        self.opaque = opaque
        self.sets_git = sets_git  # the call may set a `GIT_*` variable, which may name a program
        self.replaced: list[str | None] = replaced or []  # the directories certain location changes took out
        self.settled = settled  # only plain assignments and certain location changes stand before the command read
        self.reads = [MAX_LOOP_READS] if reads is None else reads
        self.named = [] if named is None else named
        self.background = background
        self.aliases: dict[str, str | None] = {}
        self.unknown_alias = False
        self.pushes: list[list[str | None] | None] = []  # per push the directories before it, None when it added one
        self.scopes = 0

    def chain(self, scope: tuple[int, ...]) -> list[tuple[int, ...]]:
        return [scope[:k] for k in range(len(scope), -1, -1)]

    def get(self, scope: tuple[int, ...], name: str) -> str | None:
        key = name.lower() if self.pwsh else name
        if self.tainted or self.pwsh and key in self.never:  # tainted: any variable, before or after the rebinding
            return None
        if self.pwsh and self.environment_tainted and key.startswith("env:"):
            return None
        for level in self.chain(scope):
            values = self.variables.get(level, {})
            if key in values:
                value = values[key]
                if self.pwsh and level and (self.opaque or self.adrift and not (value and rooted(value))):
                    return None
                if not g.WINDOWS and self.spellings.get(key, set()) - {name[4:]}:  # another variable there
                    return None
                return value
        directories = self.cwds(scope)
        if key in ("pwd", "PWD"):
            return directories[0] if len(directories) == 1 and directories[0] else None
        if self.pwsh and key == "home":
            return self.home
        environment = key.lower() if self.pwsh else "env:" + key.lower()
        if self.environment_tainted or self.bare or key in self.shadowed or environment in self.shadowed:
            return None
        if self.pwsh:
            return os.environ.get(name[4:]) if key.startswith("env:") and name[4:] else None
        if not g.WINDOWS:  # the shell puts nothing in place of an unset variable, so the text does not tell the path
            return os.environ.get(name)
        if name == "HOME":
            return os.environ.get("HOME") or self.home
        if name in ("TMPDIR", "TMP", "TEMP"):  # Git Bash maps /tmp and $TMPDIR to the Windows temporary directory
            return os.environ.get(name) or os.environ.get("TEMP") or os.environ.get("TMP") or tempfile.gettempdir()
        return os.environ.get(name)

    def set(self, scope: tuple[int, ...], name: str, value: str | None, program: str | None = None) -> None:
        key = name.lower() if self.pwsh else name
        if self.pwsh:  # a `{...}` block may not run, or runs in a child scope: outside it the name is unknown
            for level in self.chain(scope)[1:]:
                self.variables.setdefault(level, {})[key] = None
                self.programs.get(level, {}).pop(key, None)
        if self.pwsh and key.startswith("env:"):
            self.spellings.setdefault(key, set()).add(name[4:])
        self.variables.setdefault(scope, {})[key] = value
        self.programs.get(scope, {}).pop(key, None)
        if program is not None:
            self.programs.setdefault(scope, {})[key] = program

    def program(self, scope: tuple[int, ...], name: str) -> str | None:
        """The program whose path the variable ``name`` holds."""
        if self.tainted or name.lower() in self.never:
            return None
        for level in self.chain(scope):
            if name.lower() in self.variables.get(level, {}):
                return self.programs.get(level, {}).get(name.lower())
        return None

    def holder(self, scope: tuple[int, ...], name: str) -> tuple[tuple[int, ...], str] | None:
        """The scope that holds a Bash variable, with its name; None for one the call has given no value."""
        return next(((level, name) for level in self.chain(scope)
                     if name in self.variables.get(level, {})), None)

    def given(self, scope: tuple[int, ...], words: list[str]) -> bool:
        """Whether a Bash word holds a value of a loop or a substitution."""
        return any(g.GROUP in word or any(self.holder(scope, name) in self.fresh for name in named_in(word)) for word in words)

    def sure(self, scope: tuple[int, ...], words: list[str]) -> bool:
        """Whether plain statements gave every Bash variable of ``words`` its value."""
        for name in {name for word in words for name in named_in(word)}:
            for level in self.chain(scope):
                if (level, name) in self.unsure:
                    return False
                if name in self.variables.get(level, {}):
                    break
        return True

    def drifts(self, scope: tuple[int, ...]) -> bool:
        return any(level in self.adrift for level in self.chain(scope))

    def leave(self, scope: tuple[int, ...], itself: bool = False) -> None:
        """Forget what the scopes inside ``scope`` hold, which start anew when they are read again."""
        for held in (self.variables, self.directories, self.programs):
            for level in [k for k in held if k[:len(scope)] == scope and (itself or k != scope)]:
                del held[level]

    def numbered(self, parsed: g.Parsed) -> tuple[list[g.Command], dict[int, int]]:
        """The commands and substitutions of a text read in this shell, their scopes numbered apart from every other
        text's."""
        def own(scope: tuple[int, ...]) -> tuple[int, ...]:
            return tuple(number + first for number in scope)

        first = self.scopes
        commands = [c._replace(scope=own(c.scope), blocks=own(c.blocks)) for c in parsed.commands]
        self.scopes = max([first, *(n for c in commands for n in c.scope + c.blocks)])
        return commands, {scope + first: number for scope, number in parsed.substitutions.items()}

    def assigned(self) -> frozenset[str]:
        names = {k for level in self.variables.values() for k in level}
        changed = {k for k in names if k.startswith("env:")} if self.pwsh else {"env:" + k.lower() for k in names}
        return frozenset(names | changed) | self.shadowed

    def cwds(self, scope: tuple[int, ...]) -> list[str | None]:
        for level in self.chain(scope):
            if level in self.directories:
                return self.directories[level]
        return [None]

    def change_directory(self, scope: tuple[int, ...], target: str | None, certain: bool = False) -> bool:
        """Add where `cd <target>` may lead from each possible directory; None when the text does not tell. A
        ``certain`` change into directories that exist leaves no other; whether it did so."""
        current = list(self.cwds(scope))
        added: list[str | None] = []
        if target is None or marked(target):
            added = [None]
        else:
            for base in current:
                if base is None and not absolute(target):
                    added.append(None)
                else:
                    added.append(g.native(target, base or ""))
        if certain and all(path is not None and steady(path) for path in added):
            self.replaced += current
            self.directories[scope] = list(dict.fromkeys(added))
            self.settled = True
            return True
        for path in added:
            if path not in current:
                current.append(path)
        if len(current) > MAX_DIRECTORIES:
            current.append(None)
        self.directories[scope] = current
        return False

    def restore(self, scope: tuple[int, ...]) -> None:
        """Take back the directories that certain changes took out: a loop may reach a target again from elsewhere."""
        if self.replaced:
            self.directories[scope] = list(dict.fromkeys([*self.replaced, *self.cwds(scope)]))

    def push_location(self, scope: tuple[int, ...], target: str | None, certain: bool) -> None:
        before = list(self.cwds(scope))
        self.pushes.append(before if self.change_directory(scope, target, certain) else None)

    def pop_location(self, scope: tuple[int, ...]) -> None:
        """`popd`, `Pop-Location`: undo one push of this call, else the directory is one the text does not tell."""
        if not self.pushes:
            self.change_directory(scope, None)
        elif (before := self.pushes.pop()) is not None:
            self.directories[scope] = list(dict.fromkeys([*before, *self.cwds(scope)]))
        else:  # that push may not have happened, and this undoes a certain one before it
            self.restore(scope)

    def lookup(self, scope: tuple[int, ...]) -> Lookup:
        def find(name: str) -> str | None:
            lower = name.lower()
            for prefix in PWSH_SCOPES if self.pwsh else ():
                if lower.startswith(prefix):
                    name = name[len(prefix):]
                    break
            return self.get(scope, name)
        return find


def rooted(value: str) -> bool:
    """Whether a PowerShell value is a path that names the same file from every directory."""
    return re.match(r"[A-Za-z]:[\\/]|\\\\", value) is not None


def absolute(target: str) -> bool:
    target = unquote(target)
    if target.startswith("~") or "::" in target or re.match(r"^[A-Za-z][\w.-]*:", target):
        return True
    return ntpath.isabs(g.windows(target))


def device(target: str) -> bool:
    lower = unquote(target).strip().lower()
    return (lower in ("nul", "nul:", g.EXPAND + "null") or lower.startswith("/dev/") or lower.startswith("\\\\.\\")
            or "://" in lower)


def readings(target: str) -> list[str]:
    """A target that holds a name of unknown text, with such a name and with nothing in its place, since a command that
    fails prints nothing; as it is, unresolved, when nothing leaves a part of the path empty, `.` or `..`."""
    if g.NAMED not in target:
        return [target]
    for part in re.split(r"[\\/]", target):
        if g.NAMED in part and not g.NAMED_TEXT.sub("", part).strip(" ."):
            return [target]
    return [g.NAMED_TEXT.sub(r"\1", target), g.NAMED_TEXT.sub("", target)]


def anchor(targets: list[str], directories: list[str | None]) -> list[str]:
    """Each target as written, a relative one once per directory the call may be in."""
    found = []
    for target in [reading for target in targets for reading in readings(target)]:
        target = re.sub(r"%(\w+)%", lambda m: os.environ.get(m.group(1), m.group(0)), target)
        if marked(target) and unquote(target).strip().lower() != g.EXPAND + "null":
            found.append(target)
        elif device(target) or absolute(target):
            found.append(target)
        else:
            for base in directories:
                found.append(unresolved("relative path after a directory change") if base is None
                             else g.native(unquote(target), base))
    return found


def substitute(word: str, lookup: Lookup, pattern: re.Pattern[str] = BASH_VARIABLE,
               groups: dict[int, str] | None = None) -> str:
    """Replace each variable `lookup` knows and each group in `groups`; anything else keeps its marks."""
    def variable(match: re.Match[str]) -> str:
        value = lookup(match.group(1) or match.group(2))
        return match.group(0) if value is None else value

    word = pattern.sub(variable, word)
    if groups:
        word = g.PLACEHOLDER.sub(lambda m: groups.get(int(m.group(1)), m.group(0)), word)
    return word


# Redirections and shared options


def redirects(words: list[str]) -> list[str]:
    """Files a redirection writes to: `>`, `>>`, `>|`, `>&file`, `&>`, `<>`; `>&2` and `2>&1` duplicate a stream."""
    targets = []
    for i, word in enumerate(words):
        if g.REDIR not in word:
            continue
        target = word[word.rfind(g.REDIR) + 1:].removeprefix("|")
        duplicate = target.startswith("&")
        target = target[1:] if duplicate else target
        if not target and i + 1 < len(words):
            target = words[i + 1]
        if duplicate and re.fullmatch(r"\d*-?", target):
            continue
        if target.startswith("#"):
            targets.append(unresolved("redirection target " + target))
        elif target:
            targets.append(target)
        else:
            targets.append(unresolved("redirection without a target"))
    return targets


def basetemp(words: list[str]) -> list[str]:
    targets = []
    for i, word in enumerate(words):
        if word == "--basetemp" and i + 1 < len(words):
            targets.append(words[i + 1])
        elif word.startswith("--basetemp="):
            targets.append(word.split("=", 1)[1])
    return targets


def option_values(words: list[str], names: set[str]) -> list[str]:
    """Values of the options `names`, written `-o v`, `--long v` or `--long=v`."""
    values = []
    for i, word in enumerate(words):
        if word in names and i + 1 < len(words):
            values.append(words[i + 1])
        elif word.startswith("--") and word.partition("=")[0] in names and "=" in word:
            values.append(word.partition("=")[2])
    return values


# cmd, robocopy, xcopy


def cmd_script(words: list[str]) -> str | None:
    """The command line of `cmd [/switches] /c|/k <line>`, None when cmd reads its commands from stdin. The quotes
    around a whole line, which cmd drops, are left out."""
    for j, word in enumerate(words[1:], 1):
        lower = word.lower()
        if lower in ("/c", "//c", "/k", "//k", "/r", "//r"):
            rest = words[j + 1:]
            line = rest[0] if len(rest) == 1 else " ".join(f'"{w}"' if " " in w else w for w in rest)
            if line.startswith('""') or re.fullmatch(r'"[^"]*"', line):
                line = "".join(line[1:].rsplit('"', 1))
            return line
        if not word.startswith("/"):
            break
    return None


def cmd_line_writes(words: list[str]) -> list[str]:
    """Targets of a `cmd` argv: the writes of its `/c` line, or an unresolved target when cmd reads stdin."""
    script = cmd_script(words)
    return [unresolved("cmd reading its commands from stdin")] if script is None else cmd_writes(script)


# A redirection of cmd with its stream, `&&`, `||`, `&`, `|`, or a word with its quoted parts.
CMD_REDIRECTION = re.compile(r"\d?(?:>>|[<>])&?")
CMD_TOKEN = re.compile(CMD_REDIRECTION.pattern + r"""|&&|\|\||[&|]|(?:[^\s"&|<>]|"[^"]*"?)+""")


def cmd_segments(text: str) -> list[list[str]]:
    """The commands of a `cmd /c` line, split at `&`, `&&`, `|` and `||`, their redirections marked."""
    segments: list[list[str]] = [[]]
    for token in CMD_TOKEN.findall(text):
        if token in ("&", "&&", "|", "||"):
            segments.append([])
        else:
            segments[-1].append(token.replace('"', "") if not CMD_REDIRECTION.fullmatch(token) else
                                token.replace(">", g.REDIR).replace("<", g.INPUT))
    return segments


def cmd_writes(text: str) -> list[str]:
    """Targets of a `cmd /c` command line: redirections and the writing verbs of each of its commands."""
    return [target for segment in cmd_segments(text) for target in cmd_segment_writes(segment)]


def cmd_segment_writes(words: list[str]) -> list[str]:
    if not words:
        return []
    targets = redirects(words)
    words = g.operands(words)
    while (behind := g.carried_command(words)) is not None:
        words = behind
    if not words:
        return targets
    verb = g.program(words[0])
    if verb == "cmd":
        return targets + cmd_line_writes(words)
    args = [w for w in words[1:] if not re.match(r"^//?[A-Za-z?]", w) or re.match(r"^/[A-Za-z]/", w)]
    if verb in CMD_ALL:
        targets += args
    elif verb in CMD_LAST:
        targets += args[1:] if len(args) > 1 else ["."]
    else:
        targets += copy_tool_writes(words)
    if verb == "mklink":  # the link and what it points to
        targets += args[:2]
    return targets


def copy_tool_writes(words: list[str]) -> list[str]:
    """The destination of a native robocopy or xcopy; its sources and flags follow it."""
    verb = g.program(words[0])
    args = words[1:]
    if verb == "robocopy":
        return args[1:2] or ["."]
    if verb == "xcopy":
        positional = [w for w in args if not XCOPY_FLAG.match(w)]
        return positional[1:2] or ["."]
    return []


# Bash


def skip_options(words: list[str], valued: set[str], glued: frozenset[str] = frozenset()) -> list[str]:
    """Drop leading options, and the next word where a long option or the last letter of a bundle (`-Eu root`) takes it
    as its value; the value of an option in `glued` is the rest of its own word."""
    while words and words[0].startswith("-"):
        word, words = words[0], words[1:]
        taken = word in valued
        for k, letter in enumerate(word[1:] if not word.startswith("--") else "", 2):
            if "-" + letter in valued | glued:
                taken = "-" + letter in valued and k == len(word)
                break
        if taken:
            words = words[1:]
        if word == "--":
            break
    return words


def unwrap_bash(words: list[str], passed: list[list[str]] | None = None) -> list[str]:
    """The command a chain of wrappers (env, sudo, nice, timeout, nohup, ...) and leading assignments runs; the command
    rules and the write targets both read it here. ``passed`` takes each wrapper with its options and each assignment."""
    passed = [] if passed is None else passed
    while words:
        head = g.program(words[0])
        if (head in g.BASH_PREFIX and head != "time") or g.ASSIGNMENT.match(words[0]):  # `time` takes options
            passed.append(words[:1])
            words = words[1:]
            continue
        if head not in BASH_WRAPPERS:
            return words
        rest = skip_options(words[1:], BASH_WRAPPERS[head])
        if head == "timeout" and rest:
            rest = rest[1:]  # the duration
        if head in ("taskset", "flock") and rest or head == "chrt" and rest and re.fullmatch(r"\d+", rest[0]):
            rest = rest[1:]  # the CPU mask or list, the lock file, the priority, which some policies leave out
        passed.append(words[:len(words) - len(rest)])
        words = rest
    return words


def innermost(words: list[str], passed: list[list[str]] | None = None) -> list[str]:
    """The command behind every wrapper and every `atc test --private --` and `atc run ... --`; ``passed``: as for
    `unwrap_bash`."""
    words = unwrap_bash(words, passed)
    while (behind := g.carried_command(words)) is not None:
        words = unwrap_bash(behind, passed)
    return words


ENV_VALUED = {"-u", "-C", "-S", "-a", "-P", "-L", "-U"}  # the short options of `env` that take a value
# Options of `env` that change no variable: those that take the next word, and the others.
ENV_NEXT = {"-C", "--chdir", "-a", "--argv0"}
ENV_PLAIN = {"-v", "--debug", "-0", "--null", "--", "--chdir", "--argv0", "--block-signal", "--default-signal",
             "--ignore-signal", "--list-signal-handling"}


def withheld(passed: list[list[str]]) -> set[str] | None:
    """The variables of the hook's own environment that wrappers and assignments keep from the command behind them or
    give another value; None for every one: behind `env -i`, `exec -c`, `sudo`, `doas` and an option of `env` that is
    not known to leave them alone."""
    names: set[str] = set()
    for head, *options in passed:
        program = g.program(head)
        if program in ("sudo", "doas") or program == "exec" and "-c" in expand_short([head, *options], {"-a"}):
            return None
        names |= set(prefixed([head]))
        words = iter(expand_short([head, *options], ENV_VALUED)[1:] if program == "env" else ())
        for word in words:
            option, _, value = word.partition("=")
            if word in ENV_NEXT:
                next(words, None)
            elif option == "--unset" or word == "-u":
                name = value if "=" in word else next(words, "")
                if not re.fullmatch(r"\w+", name):
                    return None
                names.add(name)
            elif option not in ENV_PLAIN:
                return None
    return names


def carried_writes(words: list[str], parent: Shell, scope: tuple[int, ...], plainly: bool,
                   passed: list[list[str]] | None = None) -> list[str] | None:
    """Anchored write targets of the command behind `atc test --private --` or `atc run ... --`; None for any other
    call. Both start a program, so its words are read as Bash's in both shells, and its `cd` moves no later command.
    ``plainly``: as for `nested_writes`; ``passed``: the wrappers and assignments before the `atc`."""
    if g.carried_command(unwrap_bash(words)) is None:
        return None
    passed = list(passed or [])
    words = innermost(words, passed)
    script = g.shell_script([code(w) for w in words])
    if script is not None:
        return nested_writes(script, parent, scope, plainly, passed=passed)
    return anchor(bash_command_writes(words, not plainly or parent.opaque or parent.sets_git or parent.tainted), parent.cwds(scope))


def expand_short(words: list[str], valued: set[str]) -> list[str]:
    """Split bundled short options (`-rt dir`, `-t/dir`, `-o/file`) so a valued one stands before its value."""
    expanded = [words[0]] if words else []
    for word in words[1:]:
        if not re.fullmatch(r"-[A-Za-z][^\s]*", word) or word.startswith("--"):
            expanded.append(word)
            continue
        for k, letter in enumerate(word[1:], 1):
            if not letter.isalpha():
                expanded.append(word)  # not an option bundle after all, such as `-1` or `-x=y`
                break
            expanded.append("-" + letter)
            if "-" + letter in valued:
                if word[k + 1:]:
                    expanded.append(word[k + 1:])
                break
    return expanded


# Git subcommands that only read; any other one writes in the repository it runs in.
GIT_READS = {"status", "log", "diff", "show", "rev-parse", "ls-files", "ls-tree", "cat-file", "describe", "blame",
             "grep", "shortlog", "rev-list", "for-each-ref", "show-ref", "merge-base", "name-rev", "version", "help",
             "whatchanged", "reflog", "var", "check-ignore", "check-attr", "count-objects", "verify-commit"}


# The forms of other subcommands that only read. For `branch` and `tag` the options that make operands patterns, then
# the others; for the rest the options.
GIT_PATTERNS = {
    "branch": ({"--list", "-l", "--show-current", "--contains", "--no-contains", "--merged", "--no-merged", "--points-at"},
               {"-a", "--all", "-r", "--remotes", "-v", "-vv", "--verbose", "--format", "--sort", "--color",
                "--no-color", "--column", "--no-column", "-i", "--ignore-case", "--abbrev", "--no-abbrev"}),
    "tag": ({"-l", "--list", "--contains", "--no-contains", "--merged", "--no-merged", "--points-at"},
            {"--format", "--sort", "--color", "--column", "--no-column", "-i", "--ignore-case"}),
}
GIT_CONFIG_READS = {"--get", "--get-all", "--get-regexp", "--list", "-l"}
GIT_CONFIG_OPTIONS = GIT_CONFIG_READS | {
    "--local", "--global", "--system", "--worktree", "--show-origin", "--show-scope", "--show-names", "--name-only", "-z",
    "--null", "--type", "--bool", "--int", "--path", "--includes", "--default"}
GIT_LISTS = {
    ("remote", "get-url"): {"--push", "--all"}, ("remote", "show"): {"-n"},
    ("worktree", "list"): {"--porcelain", "-z", "-v", "--verbose"},
}
GIT_LS_REMOTE = {"-h", "--heads", "-b", "--branches", "-t", "--tags", "--refs", "-q", "--quiet", "--exit-code", "--get-url",
                 "--sort", "--symref"}
GIT_COMPARES = {"range-diff", "cherry", "diff-tree", "diff-index", "diff-files"}


def git_reads(rest: list[str], configured: bool) -> bool:
    """Whether a Git subcommand outside GIT_READS, with its arguments, only reads (docs/ENFORCEMENT.md § Paths, the
    table). ``configured``: the call gives Git a setting, which may name a program, or what it calls is not sure."""
    command, args = rest[0], [unquote(word) for word in rest[1:]]
    if configured or any(marked(arg) and (arg[0] in (g.EXPAND, g.GROUP, g.NAMED) or SEVERAL in arg or arg.startswith("-")
                                          and marked(arg.partition("=")[0])) for arg in args):
        return False  # what stays unresolved may be an option, and one argument may be several
    names = {arg.partition("=")[0] for arg in args if arg.startswith("-")}
    operands = [arg for arg in args if not arg.startswith("-")]
    if command in GIT_PATTERNS:
        first, others = GIT_PATTERNS[command]
        if command == "tag":
            names = {name for name in names if not re.fullmatch(r"-n\d*", name)}
        return names <= first | others and (not operands or bool(names & first))
    if command == "config":
        if args[:1] in (["get"], ["list"]):
            return names <= GIT_CONFIG_OPTIONS | {"--all", "--regexp"}
        return names <= GIT_CONFIG_OPTIONS and (bool(names & GIT_CONFIG_READS) or len(operands) == 1)
    if command == "symbolic-ref":
        return names <= {"-q", "--quiet", "--short", "--no-recurse", "--recurse"} and len(operands) == 1
    if command == "remote" and not operands:
        return names <= {"-v", "--verbose"}
    remote = not any("::" in arg or marked(arg) for arg in args)  # `<helper>::<address>` starts a program
    if (command, *args[:1]) in GIT_LISTS:
        return names <= GIT_LISTS[command, args[0]] and remote and (command == "remote" or len(operands) == 1)
    if command == "ls-remote":
        return names <= GIT_LS_REMOTE and remote
    if command in GIT_COMPARES or command == "stash" and args[:1] in (["list"], ["show"]):
        return not any(name.startswith("--ou") or name == "--o" for name in names)  # --output writes a file
    return False


def git_writes(words: list[str], configured: bool = False) -> list[str]:
    directory, i, trees = "", 1, []
    while i < len(words) and words[i].startswith("-"):
        word = words[i]
        if word.partition("=")[0] in ("--work-tree", "--git-dir"):
            trees.append(word.partition("=")[2] if "=" in word else words[i + 1] if i + 1 < len(words) else "")
        configured = configured or word.partition("=")[0] in ("-c", "--config-env", "--exec-path")
        value = word[2:] if word.startswith("-C") and len(word) > 2 else None
        if word == "-C" and i + 1 < len(words):
            value = words[i + 1]
        if value is not None:
            directory = value if absolute(value) or not directory else f"{directory}/{value}"
        i += 2 if word in ("-C", "-c", "--git-dir", "--work-tree", "--namespace") else 1
    configured = configured or any(SEVERAL in word for word in words[:i])
    rest = words[i:]
    command = rest[0] if rest else ""
    targets: list[str] = []
    if command == "clone":
        args = [w for w in rest[1:] if not w.startswith("-")]
        targets = args[-1:] if len(args) > 1 else []
    elif command == "init":
        args = [w for w in rest[1:] if not w.startswith("-")]
        targets = args[:1] or ["."]
    elif rest[:2] == ["worktree", "add"]:
        args, k = [], 2
        while k < len(rest):
            if rest[k] in ("-b", "-B", "--reason", "--orphan") and k + 1 < len(rest):
                k += 2
                continue
            if not rest[k].startswith("-"):
                args.append(rest[k])
            k += 1
        targets = args[:1]
    elif (directory or trees) and command and command not in GIT_READS and not git_reads(rest, configured):
        targets = ["."] + [t for t in trees if t]  # a writing subcommand changes the repository it is pointed at
    return [t if not directory or absolute(t) else f"{directory}/{t}" for t in targets]


def find_writes(words: list[str], configured: bool = False) -> list[str]:
    """`find` deletes, -fprint files, and the writes of its -exec commands, `{}` standing under a start path."""
    starts, i = [], 1
    while i < len(words) and not words[i].startswith(("-", "(", "!")):
        starts.append(words[i])
        i += 1
    starts = starts or ["."]
    targets: list[str] = []
    while i < len(words):
        word = words[i]
        if word == "-delete":
            targets += starts
        elif word in ("-fprint", "-fprint0", "-fprintf", "-fls") and i + 1 < len(words):
            targets.append(words[i + 1])
        elif word in ("-exec", "-execdir", "-ok", "-okdir"):
            end = next((k for k in range(i + 1, len(words)) if words[k] in (";", "+", "\\;")), len(words))
            inner = words[i + 1:end]
            several = "{}" in " ".join(inner) and g.program((innermost(inner) or [""])[0]) == "git"
            for start in starts:
                targets += bash_command_writes([w.replace("{}", f"{start}/found") for w in inner] + [SEVERAL] * several,
                                               configured)
            i = end
        i += 1
    return targets


def bash_command_writes(words: list[str], configured: bool = False) -> list[str]:
    """Targets a single Bash command writes to, from its words (wrappers already removed); ``configured``: as in
    `git_reads`."""
    targets = basetemp(words)
    words = innermost(g.operands(words))
    if not words:
        return targets
    verb = g.program(words[0])
    if verb == "cmd":
        return targets + cmd_line_writes(words)
    if verb in ("robocopy", "xcopy"):
        return targets + copy_tool_writes(words)
    if verb in BASH_SHORT_VALUED:
        words = expand_short(words, BASH_SHORT_VALUED[verb])
    args = [w for w in words[1:] if not w.startswith("-")]
    if verb == "ln":  # a link pointing outside the roots opens them for every later write
        targets += args
    if verb in BASH_ALL:
        targets += args
    elif verb == "install" and "-d" in words:
        targets += args
    elif verb in BASH_LAST or verb == "mv":
        directory = option_values(words, {"-t", "--target-directory"})
        if verb == "mv":  # the sources leave their directory too
            targets += [a for a in args if a not in directory]
        targets += directory or args[-1:]
    elif verb in ("sed", "perl") and any(re.match(r"-[^-]*i|--in-place", w) for w in words[1:]):
        files, script_given, rest = [], verb == "perl", iter(words[1:])
        for word in rest:
            if word in ("-e", "-f", "--expression", "--file"):
                script_given = True
                next(rest, None)
            elif word.startswith(("--expression=", "--file=")):
                script_given = True
            elif not word.startswith("-"):
                files.append(word)
        targets += files if script_given else files[1:]
    elif verb == "curl":
        targets += option_values(words, {"-o", "--output", "--output-dir", "-D", "--dump-header", "-c",
                                         "--cookie-jar"})
        targets += [words[i + 1] for i, w in enumerate(words[:-1]) if re.fullmatch(r"-[a-zA-Z]+o", w)]
    elif verb == "wget":
        targets += option_values(words, {"-O", "--output-document", "-P", "--directory-prefix", "-o",
                                         "--output-file"})
    elif verb == "tar":
        targets += option_values(words, {"-C", "--directory"})
    elif verb == "unzip":
        targets += option_values(words, {"-d"})
    elif verb == "dd":
        targets += [w[3:] for w in words if w.startswith("of=")]
    elif verb == "git":
        targets += git_writes(words, configured)
    elif verb == "find":
        targets += find_writes(words, configured)
    elif verb == "xargs":
        rest = innermost(xargs_command(words))
        if rest and g.program(rest[0]) == "git":  # the input adds arguments
            rest = [*rest, SEVERAL]
        if rest and (bash_command_writes(rest) or g.program(rest[0]) in BASH_ALL | BASH_LAST | {"mv", "cmd"}):
            targets.append(unresolved("xargs input"))
    return targets


def xargs_command(words: list[str]) -> list[str]:
    """The command `xargs` runs. The value of `-e`, `-i`, `-l`, `--eof`, `--replace` and `--max-lines` is optional and
    glued to them, so the word after one of these is the command."""
    valued = {"-a", "--arg-file", "-d", "--delimiter", "-E", "-I", "-L", "-n", "--max-args", "-P", "--max-procs", "-s",
              "--max-chars", "--process-slot-var", "-J", "-R", "-S"}
    return skip_options(words[1:], valued, frozenset({"-e", "-i", "-l"}))


MAY_SPLIT = re.compile(r"[\s*?\[]")


def named_in(word: str) -> list[str]:
    """The Bash variables ``word`` holds."""
    return [a or b for a, b in BASH_VARIABLE.findall(word)]


def loosely(words: list[str], lookup: Lookup, groups: dict[int, str]) -> bool:
    """Whether Bash may split or match a word outside quotes, by the values it holds."""
    return any(getattr(word, "splits", False) and (
        any(MAY_SPLIT.search(lookup(name) or "") for name in named_in(word))
        or any(MAY_SPLIT.search(groups.get(int(n), "")) for n in g.PLACEHOLDER.findall(word))) for word in words)


def filled(word: str, groups: dict[int, str]) -> str:
    """``word`` with each substitution whose output the text tells."""
    if g.GROUP not in word:
        return word
    found = g.Split(g.PLACEHOLDER.sub(lambda m: groups.get(int(m.group(1)), m.group(0)), word))
    for kind in ("splits", "matches", "home"):
        setattr(found, kind, getattr(word, kind, False))
    return found


def bash_assign(shell: Shell, scope: tuple[int, ...], words: list[str], lookup: Lookup, plainly: bool) -> None:
    """Record each `NAME=value` whose value resolves; any other assignment makes NAME unknown. ``plainly``: the
    assignment is a plain statement."""
    for word in words:
        match = g.ASSIGNMENT.match(word)
        if not match:
            continue
        name, append = match.group(1), match.group(2)
        value = substitute(word[match.end():], lookup)
        old = lookup(name)
        source = [word[match.end():]] + [g.EXPAND + name] * bool(append)
        given, sure = g.NAMED in value or shell.given(scope, source), shell.sure(scope, source)
        if marked(g.NAMED_TEXT.sub("", value)) or "`" in value or (append and old is None):
            shell.set(scope, name, None)
        else:
            shell.set(scope, name, old + value if append else value)
        (shell.fresh.add if given else shell.fresh.discard)((scope, name))
        (shell.unsure.discard if plainly and sure else shell.unsure.add)((scope, name))


CYGPATH_OPTION = re.compile(r"-[wmual]+|--(?:windows|mixed|unix|absolute|long-name)")
REVISION = re.compile(r"HEAD(?:[~^]\d*)*|[0-9a-fA-F]{7,40}")
DATE_FORMAT = re.compile(r"\+(?:%[YmdHMSsj]|[A-Za-z0-9_.-])+")
DATE_FIELDS = {"Y": "0000", "s": "0000000000", "j": "000"}
# Windows reads the name of an environment variable in any case.
SETS_GIT = re.compile(r"\bGIT_[A-Z]|(?i:\bgit_(?:alternate|askpass|attr|common|config|dir|editor|exec|external|index|namespace"
                      r"|object|pager|proxy|sequence|ssh|template|trace|work)(?:_\w*)?\b(?!\.))")
# Bash's builtins (`compgen -b`). Those that are not plain run code at another time, name commands anew, or give a
# variable in a way this reader does not follow.
BASH_BUILTINS = set(""". : [ alias bg bind break builtin caller cd command compgen complete compopt continue declare dirs disown echo
    enable eval exec exit export false fc fg getopts hash help history jobs kill let local logout mapfile popd printf pushd pwd
    read readarray readonly return set shift shopt source suspend test times trap true type typeset ulimit umask unalias
    unset wait""".split())
BASH_PLAIN = set(""": [ bg break builtin cd command continue declare dirs disown echo exec exit export false fg help jobs kill local
    logout mapfile popd printf pushd pwd read readarray return shift test times true type typeset ulimit umask unset""".split())
BASH_UNPLAIN = BASH_BUILTINS - BASH_PLAIN - {"set", "wait"}  # those two by their options
BASH_PLAIN_SET = re.compile(r"[-+][efhuvx]*o?|pipefail|errexit|nounset|noglob|xtrace|verbose")  # the words of a plain `set`
BASH_ENTERS = {"env", "sudo", "doas", "exec"}  # wrappers with options that change the directory or the environment
BASH_PLAIN_DECLARE = re.compile(r"-[gxp]+")
BASH_GIVES = re.compile(g.EXPAND + r"\{!?\w+(?:\[[^\]]*\])?:?=|^\{\w+\}" + g.REDIR)
BASH_ARITHMETIC = re.compile(r"(?:.*[\s,(])?[A-Za-z_]\w*\s*(?:[-+*/%&|^]|<<|>>)?=(?!=)", re.DOTALL)
BASH_SUBSCRIPT = re.compile(r"[A-Za-z_]\w*\[.*\]\+?=", re.DOTALL)
# Variables the shell itself sets or keeps, or that say what a word or a `cd` means.
BASH_OWN = re.compile(r"(?:CDPATH|HOME|IFS|ENV|PWD|OLDPWD|E?UID|PPID|SHELLOPTS|S?RANDOM|SECONDS|EPOCH\w+|LINENO|BASH\w*|COMP_\w+"
                      r"|COPROC|DIRSTACK|FUNCNAME|GROUPS|HISTCMD|MAPFILE|OPT(?:ARG|IND)|PIPESTATUS|READLINE_\w+|REPLY|SHLVL|_)(?!\w)")
SEVERAL_VALUES = re.compile(g.EXPAND + r"(?:[@*]|\{[^}]*[@*][^}]*\})")  # `$@`, `"${a[@]}"`: many words, also in quotes


def sets_git(text: str, commands: list[g.Command]) -> bool:
    """Whether a text names a `GIT_*` variable, also with quotes inside the name."""
    return any(SETS_GIT.search(part) for part in [text, *(word for command in commands for word in command.words)])


def opaque(text: str, parsed: g.Parsed) -> bool:
    """Whether a Bash text changes what its commands mean, when they run, or a variable no statement names."""
    if parsed.functions or os.environ.get("CDPATH"):
        return True
    for command in parsed.commands:
        words = g.operands(command.words)
        if "((" in text and len(command.scope) > 1 and BASH_ARITHMETIC.match(" ".join(words)):  # `((D = 1))`
            return True
        if "coproc" in words[:2] or words[:1] == ["function"]:
            return True
        while words and words[0] in g.BASH_PREFIX:
            words = words[1:]
        rest = unwrap_bash(words)
        head = rest[0] if rest else ""
        before = words[:len(words) - len(rest)]
        if head in BASH_UNPLAIN or any(BASH_SUBSCRIPT.match(word) for word in words[:1]) or (
                head == "set" and not all(BASH_PLAIN_SET.fullmatch(word) for word in rest[1:])) or (
                head == "wait" and any(word.startswith("-") for word in rest[1:])):
            return True
        if "\\" in head and not re.search("[/:]", head) or any(BASH_GIVES.search(word) for word in command.words):
            return True  # `\cd`, `${D:=x}`, `exec {D}>x`
        # `env -C`, `sudo -D`: another directory. `env -u NAME` changes only what a nested shell reads.
        starts = [k for k, word in enumerate(before) if g.program(word) in BASH_ENTERS]
        if starts and any(word[:1] == "-" and word != "-u" for word in before[starts[0]:]):
            return True
        if words and words[0] in g.BASH_DECLARE or not rest:
            given = words
            if words and words[0] in g.BASH_DECLARE and any(
                    word[0] in "-+" and not BASH_PLAIN_DECLARE.fullmatch(word) for word in words[1:]):
                return True
        elif head in ("for", "select"):
            given = rest[1:2]
        else:
            given = rest[1:] if head in BASH_FORGET else printf_names(rest)
        if any(marked(word.partition("=")[0]) or BASH_OWN.match(word) for word in given):
            return True
    return False


def printf_names(words: list[str]) -> list[str]:
    """The variable `printf -v NAME` or `printf -vNAME` gives."""
    if g.program(words[0]) != "printf" or not words[1:] or not words[1].startswith("-v"):
        return []
    return [words[1][2:]] if words[1] != "-v" else words[2:3]


def several(word: str, value: str) -> bool:
    """Whether a Bash word whose variables give ``value`` may be more than one argument, or none."""
    return not g.whole(word, value) and not (getattr(word, "matches", False) and not re.search(r"[\s*?\[]|\{(?!\})", value)) or (
        SEVERAL_VALUES.search(word) is not None or getattr(word, "splits", False) and marked(value))


def bash_conditions(commands: list[g.Command], backgrounds: bool) -> list[bool]:
    """Per command whether it may be left out where the commands after it in its loop's body or its text run: in a
    compound command other than a loop, behind `&&` or `||`, in a pipeline or in the background."""
    held: dict[tuple[int, ...], list[str]] = {}
    found = []
    for command in commands:
        around = held.setdefault(command.scope, [])
        for word in g.operands(command.words):
            if word in ("if", "while", "until", "for", "select", "case", "{"):
                around.append(word)
            elif word in ("fi", "done", "esac", "}") and around:
                around.pop()
            elif word not in g.BASH_PREFIX:
                break
            if word in ("for", "select", "case"):
                break
        inside = around[max((k + 1 for k, word in enumerate(around) if word in BASH_LOOPS), default=0):]
        found.append(bool(inside) or command.before not in ("", ";") or command.after not in (
            ("", ";") if backgrounds else ("", ";", "&&", "||")))
    return found


def printed(words: list[str], lookup: Lookup) -> str | None:
    """What a substitution holding only the command ``words`` prints: the path `cygpath` rewrites, or for `git rev-parse`
    of a commit and `date` a name of unknown text between NAMED marks; None for anything else."""
    if any(g.REDIR in word or g.INPUT in word for word in words):
        return None
    values = [substitute(word, lookup) for word in words]
    if not all(g.whole(word, value) for word, value in zip(words, values)):
        return None
    verb, rest = values[0], values[1:]
    if verb == "git" and rest[:1] == ["-C"] and len(rest) > 1:  # the directory changes which commit it is, not that it is one
        rest = rest[2:] if not (marked(rest[1]) and getattr(words[2], "splits", False)) else []
    if any(map(marked, rest)):
        return None
    if verb == "cygpath":
        operands = [(word, value) for word, value in zip(words[1:], rest) if not CYGPATH_OPTION.fullmatch(value)]
        if len(operands) != 1:
            return None
        word, value = operands[0]
        home = value.startswith("~/") and (word[0] == g.EXPAND or getattr(word, "home", False))
        return value if home or re.match(r"[A-Za-z]:[\\/]|/", value) else None
    if verb == "git" and rest[:1] == ["rev-parse"]:
        operands = [word for word in rest[1:] if not re.fullmatch(r"--short(=\d+)?|--verify|-q", word)]
        return f"{g.NAMED}0000000{g.NAMED}" if len(operands) == 1 and REVISION.fullmatch(operands[0]) else None
    if verb == "date":
        operands = rest[1:] if rest[:1] == ["-u"] else rest
        if len(operands) == 1 and DATE_FORMAT.fullmatch(operands[0]):
            text = re.sub(r"%(\w)", lambda m: DATE_FIELDS.get(m.group(1), "00"), operands[0][1:])
            return f"{g.NAMED}{text}{g.NAMED}"
    return None


# Builtins whose effect on the call a computed command name hides.
BASH_COMPUTED = BASH_CD | BASH_POP | BASH_SOURCE | BASH_FORGET | BASH_UNPLAIN | set(g.BASH_DECLARE) | {"printf"}
BASH_LOOPS = {"for", "while", "until", "select"}


def loop_head(words: list[str]) -> list[str]:
    """The words of a command from the loop it opens; [] for any other command."""
    words = g.operands(words)
    while words and words[0] in g.BASH_PREFIX and words[0] not in BASH_LOOPS:
        words = words[1:]
    return words if words[:1] and words[0] in BASH_LOOPS else []


def loop_end(commands: list[g.Command], start: int, end: int) -> int | None:
    """The index of the `done` that closes the loop `commands[start]` opens."""
    depth = 0
    for k in range(start, end):
        if commands[k].scope != commands[start].scope:
            continue
        head = loop_head(commands[k].words)
        while head:
            depth += 1
            head = loop_head(head[1:]) if head[0] in ("while", "until") else []
        if commands[k].words[0] == "done":
            depth -= 1
            if not depth:
                return k
    return None


def loop_values(head: list[str], lookup: Lookup) -> list[str] | None:
    """The values a `for NAME in WORD...` takes; None when the text does not spell every one out."""
    if head[0] != "for" or head[2:3] != ["in"] or len(head) < 4:
        return None
    values = [substitute(word, lookup) for word in head[3:]]
    spelled = all(not marked(value) and "`" not in value and g.whole(word, value) for word, value in zip(head[3:], values))
    return values if spelled else None


def moves(words: list[str]) -> bool:
    """Whether a Bash command may change the directory."""
    words = g.operands(words)
    while words and words[0] in g.BASH_PREFIX:
        words = words[1:]
    return bool(words := unwrap_bash(words)) and words[0] in BASH_CD | BASH_POP | BASH_SOURCE | {"eval"}


def bash_rebinds(commands: list[g.Command]) -> set[str] | None:
    """The names ``commands`` give a new value; None when it may be any name."""
    names: set[str] = set()
    for command in commands:
        words = g.operands(command.words)
        while words and words[0] in g.BASH_PREFIX:
            words = words[1:]
        rest = unwrap_bash(words)
        verb = g.program(rest[0]) if rest else ""
        if verb == "eval" or verb in BASH_SOURCE:
            return None
        if words and words[0] in g.BASH_DECLARE:
            if any(re.fullmatch(r"-\w*n\w*", word) for word in words[1:]):
                return None
            rest = words[1:]
        elif not rest:
            rest = words
        elif verb in ("for", "select"):
            rest = rest[1:2]
        elif verb == "printf":
            rest = printf_names(rest)
        elif verb not in BASH_FORGET:
            continue
        names |= {match.group() for word in rest if (match := re.match(r"[A-Za-z_]\w*", word))}
    return names


def bash_writes(text: str, cwd: str = "", home: str = "", shell: Shell | None = None,
                base: tuple[int, ...] = (), named: list[Named] | None = None) -> list[str]:
    """Write targets of a Bash call; an unresolved one keeps its marks. ``named`` takes the commands of its PowerShell
    strings that a variable names."""
    shell = shell or Shell(cwd, home or str(Path.home()), pwsh=False, named=named)
    parsed = g.bash_parse(text)
    commands, substitutions = shell.numbered(parsed)
    held = Counter(number for command in commands for number in command.scope)
    readable = {scope: number for scope, number in substitutions.items() if held[scope] == 1}
    shell.opaque = shell.opaque or opaque(text, parsed) or shell.environment_tainted or "env:cdpath" in shell.shadowed
    shell.sets_git = shell.sets_git or sets_git(text, commands)
    conditions = bash_conditions(commands, parsed.backgrounds)
    groups: dict[int, str] = {}  # what the substitutions read so far print, by placeholder number
    targets: list[str] = []

    def reading(scope: tuple[int, ...], words: list[str]) -> tuple[list[str], Lookup]:
        """The words of a command and the lookup of their variables. The values of loops and substitutions stand in
        them only when plain statements gave every variable and the location the command depends on; otherwise, and
        when Bash may split a word, none does."""
        lookup = shell.lookup(scope)
        if not shell.given(scope, words):
            return words, lookup
        if not shell.opaque and not shell.drifts(scope) and shell.sure(scope, words) and not loosely(words, lookup, groups):
            return [filled(word, groups) for word in words], lookup
        return words, lambda name: None if shell.holder(scope, name) in shell.fresh else lookup(name)

    def unsettle(scope: tuple[int, ...], start: int, end: int) -> None:
        """A loop starts from what its last round left, and may leave its body anywhere."""
        names = bash_rebinds([c for c in commands[start:end] if base + c.scope == scope])
        if names is None:
            shell.opaque = True
        shell.unsure |= {(scope, name) for name in names or ()}

    def loop(k: int, end: int, scope: tuple[int, ...]) -> int:
        """Read the loop `commands[k]` opens, once per value when the text spells its values out; the index of its
        `done`, or ``k`` when it is no loop."""
        head = loop_head(commands[k].words)
        done = loop_end(commands, k, end) if head else None
        if done is None:
            return k
        values = None if shell.opaque or not shell.sure(scope, head) else loop_values(*reading(scope, head))
        cost = (done - k) * len(values or [])
        unsettle(scope, k, done)
        if any(moves(c.words) for c in commands[k:done] if base + c.scope == scope):
            shell.adrift.add(scope)
            shell.restore(scope)
        if values is None or cost > shell.reads[0]:
            command(commands[k], conditions[k])
            read(k + 1, done)
        else:
            shell.reads[0] -= cost
            shell.settled = False
            inside = {substitutions[n] for c in commands[k + 1:done] for n in c.scope if n in substitutions}
            for value in values:
                shell.leave(scope)
                for number in inside:
                    groups.pop(number, None)
                shell.set(scope, head[1], value)
                shell.fresh.add((scope, head[1]))
                shell.unsure.discard((scope, head[1]))
                read(k + 1, done)
        unsettle(scope, k, done)
        return done

    def read(start: int, end: int) -> None:
        k = start
        while k < end:
            done = loop(k, end, base + commands[k].scope)
            if done == k:
                command(commands[k], conditions[k])
                k += 1
            else:
                k = done

    def command(item: g.Command, conditional: bool) -> None:
        nonlocal targets
        scope = base + item.scope
        settled, shell.settled = shell.settled, shell.settled and g.plain_assignment(item.words)
        whole, lookup = reading(scope, item.words)
        if item.scope and item.scope[-1] in readable and not shell.tainted and not shell.opaque and shell.sure(scope, whole):
            shown = printed(whole, lookup)
            if shown is not None:
                groups[readable[item.scope[-1]]] = shown
        targets += anchor([substitute(t, lookup) for t in redirects(whole)], shell.cwds(scope))
        words = g.operands(whole)
        rest = words
        while rest and rest[0] in g.BASH_PREFIX:
            rest = rest[1:]
        if rest and rest[0] in g.BASH_DECLARE:
            if any(re.fullmatch(r"-\w*n\w*", w) for w in rest[1:]):  # a nameref rebinds another name
                shell.tainted = True
            bash_assign(shell, scope, rest[1:], lookup, not conditional)
            return
        if rest and all(g.ASSIGNMENT.match(w) for w in rest):
            bash_assign(shell, scope, rest, lookup, not conditional)
            return
        passed: list[list[str]] = []
        rest = unwrap_bash(words, passed)
        if not rest:
            return
        before = words[:len(words) - len(rest)]
        resolved = [substitute(w, lookup) for w in rest]
        plain = [code(w) for w in resolved]
        verb = g.program(rest[0])
        if marked(rest[0]) and g.program(resolved[0].split()[0] if resolved[0].split() else "") in BASH_COMPUTED:
            targets.append(unresolved("computed command name"))
            return
        if verb in ("for", "select") and len(rest) > 1:
            shell.set(scope, rest[1], None)
        elif verb in BASH_FORGET:
            for name in rest[1:]:
                if re.fullmatch(r"[A-Za-z_]\w*", name):
                    shell.set(scope, name, None)
        elif verb == "printf":
            for name in printf_names(rest):
                shell.set(scope, name, None)
        elif verb in BASH_SOURCE and len(rest) > 1:
            shell.tainted = True  # a sourced file may assign anything and change directory
            shell.change_directory(scope, None)
        elif verb in BASH_CD:
            arguments = [w for w in resolved[1:] if not re.fullmatch(r"-[LPe@]+", w)]
            target = arguments[0] if arguments else shell.get(scope, "HOME")
            target = None if target in (None, "-") or target.startswith(("+", "-")) else target
            certain = (target is not None and not base and not shell.opaque
                       and g.certain_change(item, settled, parsed.backgrounds)
                       and g.whole(item.words[-1], target) and g.entered(target, pwsh=False))
            if not shell.sure(scope, item.words):
                shell.adrift.add(scope)
            if verb == "pushd":
                shell.push_location(scope, target, certain)
            else:
                shell.change_directory(scope, target, certain)
        elif verb in BASH_POP:
            shell.pop_location(scope)
        elif verb == "eval":
            if any(marked(w) for w in resolved[1:]):
                targets.append(unresolved("eval of a string the call does not spell out"))
            else:
                targets += bash_writes(g.eval_script(plain), shell=shell, base=scope)
            return
        plainly = plainly_started(innermost(g.operands(item.words))) and not any(
            BASH_OWN.match(word) or word == "-u" for word in before)
        carried = carried_writes(resolved, shell, scope, plainly, passed)
        if carried is not None:
            targets += carried
            return
        script = g.shell_script(plain)
        if script is not None:
            shell.settled = settled and not any(w.startswith("CDPATH=") for w in before)
            targets += nested_writes(script, shell, scope, plainly, item.background or parsed.backgrounds, prefixed(before), passed)
            shell.settled = False
            return
        # Which directory a quoted `-C` value names does not change that it is one word and what the arguments do.
        asked = [k for k, word in enumerate(rest) if k and not (rest[k - 1] == "-C" and not getattr(word, "splits", False))]
        configured = (shell.opaque or shell.sets_git or shell.tainted or not shell.sure(scope, [rest[k] for k in asked])
                      or any(several(rest[k], resolved[k]) for k in range(1, len(rest))))
        found = [substitute(t, lookup) for t in bash_command_writes(rest, configured)]
        targets += anchor(found, shell.cwds(scope))

    read(0, len(commands))
    return targets


def prefixed(words: list[str]) -> list[str]:
    """The variables that assignments before a command, also behind `env`, give it."""
    return [match.group(1) for word in words if (match := g.ASSIGNMENT.match(word))]


def plainly_started(words: list[str]) -> bool:
    """Whether a program's words, as the call writes them, hold nothing the calling shell expands and, for a shell, only
    options that leave its directory and its variables alone."""
    if any(g.EXPAND in word or g.GROUP in word for word in words):
        return False
    head = g.program(words[0]) if words else ""
    for word in words[1:] if head in g.SHELLS_BASH else ():
        if re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", word):
            break
        if word[0] in "-+" and not re.fullmatch(r"-[efhiluvx]*o?|--(?:norc|noprofile|login|posix)", word):
            return False
    for word in words[1:] if head in g.SHELLS_PWSH else ():
        option = re.sub("^/", "-", word.lower()).partition(":")[0]
        if option in ("-c", "-e", "-ec") or len(option) > 2 and any(
                full.startswith(option) for full in ("-command", "-encodedcommand")):
            break
        if option[:1] == "-" and option not in PWSH_PLAIN_SHORT and not (
                len(option) > 3 and any(full.startswith(option) for full in PWSH_PLAIN_OPTIONS)):
            return False
    return True


def nested_writes(script: tuple[str, str | None], parent: Shell, scope: tuple[int, ...], plainly: bool,
                  background: bool = False, given: list[str] | None = None,
                  passed: list[list[str]] | None = None) -> list[str]:
    """The targets of a shell's code; ``given``: the variables assigned before the shell's own command; ``passed``: the
    wrappers and assignments before it, which count outside Windows; ``plainly``: whether the shell is
    `plainly_started`. Else its loops and substitutions give no value."""
    dialect, text = script
    if text is None:
        return [unresolved("script read from stdin or not decodable")]
    if marked(text):
        return [unresolved("script holding values the call does not spell out")]
    kept_out = set() if g.WINDOWS else withheld(passed or [])
    given = [*(given or ()), *(kept_out or ())]
    child = Shell("", parent.home, pwsh=dialect == "pwsh", tainted=parent.tainted,
                  shadowed=parent.assigned() | {key for name in given for key in (name, "env:" + name.lower())},
                  cwds=list(parent.cwds(scope)), environment_tainted=parent.environment_tainted, settled=parent.settled,
                  reads=parent.reads, named=parent.named, background=parent.background or background,
                  opaque=not plainly or parent.opaque or parent.drifts(scope), sets_git=parent.sets_git, replaced=list(parent.replaced),
                  bare=parent.bare or kept_out is None)
    if dialect == "bash":
        return bash_writes(text, shell=child)
    known = g.WINDOWS or not (child.bare or child.tainted or child.environment_tainted or "env:tmpdir" in child.shadowed)
    return [target if known or not target.lower().startswith("temp:") else unresolved("Temp: of another environment")
            for target in pwsh_writes(text, parent.home, shell=child)]


# PowerShell


def pwsh_param(word: str) -> str | None:
    """'path', 'dest', 'any' (writes on every command), 'variable', 'value' or 'switch' for a `-Name` word.

    PowerShell binds any unambiguous prefix of a parameter name; a prefix of three characters or more
    (the dash included) counts here, path parameters first. None for a word that is not a parameter.
    """
    name = word.lower().partition(":")[0]
    if not name.startswith("-") or len(name) < 2 or re.fullmatch(r"-[\d.]+", name):
        return None
    if name == "-lp":
        return "path"
    for kind, names in (("path", PWSH_PATH_PARAMS), ("dest", PWSH_DEST_PARAMS), ("any", PWSH_ANY_PARAMS),
                        ("variable", PWSH_VARIABLE_PARAMS),
                        ("value", PWSH_OTHER_VALUE_PARAMS + tuple(sorted(g.PWSH_VALUE_PARAMS)))):
        if any(full == name or (len(name) >= 3 and full.startswith(name)) for full in names):
            return kind
    return "switch"


def elements(words: list[str]) -> list[str]:
    """The items of a comma list spread over `words`."""
    return [item for word in words for item in word.split(g.COMMA) if item]


def pwsh_arguments(words: list[str]) -> list[tuple[str, str, list[str]]]:
    """(kind, parameter, items) per argument of a command; a positional argument has kind 'positional'.

    An argument continues over the next word while a comma joins them, so `-Path "a", "b"` is one argument.
    """
    found: list[tuple[str, str, list[str]]] = []
    i = 1
    while i < len(words):
        word = words[i]
        kind = pwsh_param(word)
        if kind is None:
            taken, i = [word], i + 1
        elif kind == "switch":
            found.append(("switch", word.lower(), []))
            i += 1
            continue
        elif ":" in word:
            taken, i = [word.partition(":")[2]], i + 1
        elif i + 1 < len(words) and pwsh_param(words[i + 1]) is None:
            taken, i = [words[i + 1]], i + 2
        else:
            found.append((kind, word.lower(), []))
            i += 1
            continue
        while i < len(words) and (taken[-1].endswith(g.COMMA) or words[i].startswith(g.COMMA)):
            taken.append(words[i])
            i += 1
        found.append((kind or "positional", word.lower().partition(":")[0] if kind else "", elements(taken)))
    return found


def pwsh_command_writes(words: list[str], configured: bool = False) -> list[str]:
    """Targets a single PowerShell command writes to, from its words (call operators already removed); ``configured``:
    as in `git_reads`."""
    targets = basetemp([unquote(w) for w in words])
    words = g.operands(words)
    if not words:
        return targets
    verb = g.program(unquote(words[0]))
    if verb == "cmd":
        return targets + cmd_line_writes([unquote(w) for w in words])
    if verb in ("robocopy", "xcopy"):
        return targets + copy_tool_writes([unquote(w) for w in words])
    if verb == "git":
        return targets + git_writes([unquote(w) for w in words], configured)
    arguments = pwsh_arguments(words)
    paths, dests, names, newnames, positional = [], [], [], [], []
    for kind, parameter, items in arguments:
        if kind == "any":
            targets += items
        elif kind == "path":
            paths += items
        elif kind == "dest":
            dests += items
        elif kind == "value" and len(parameter) >= 3 and "-name".startswith(parameter):
            names += items
        elif kind == "value" and len(parameter) >= 4 and "-newname".startswith(parameter):
            newnames += items
        elif kind == "positional":
            positional.append(items)
    if verb in ("new-item", "ni"):  # a link pointing outside the roots opens them for every later write
        item_type = [unquote(i).lower() for k, p, items in arguments if k == "value" and len(p) >= 3
                     and ("-itemtype".startswith(p) or "-type".startswith(p)) for i in items]
        if any(t in ("symboliclink", "junction", "hardlink") for t in item_type):
            targets += [i for k, p, items in arguments if k == "value" and len(p) >= 3
                        and ("-target".startswith(p) or "-value".startswith(p)) for i in items]
    if verb not in PWSH_ALL and verb not in PWSH_FIRST and verb not in PWSH_DEST:
        return targets
    if any(re.match(r"@\w", unquote(w)) for w in words[1:]):  # splatted parameters: any of them may name a path
        return targets + [unresolved("splatted parameters")]
    if verb in PWSH_ALL:
        found = paths + [item for items in positional for item in items]
        if verb in ("new-item", "ni") and names:
            found = [f"{p.rstrip(chr(92) + '/')}\\{n}" for p in found for n in names] or names
        return targets + (found or [PIPELINE])
    if verb in PWSH_FIRST:
        found = paths or (positional[0] if positional else [])
        if not found:
            variable = any(kind == "variable" for kind, _, _ in arguments)
            return targets if verb in ("tee-object", "tee") and variable else targets + [PIPELINE]
        return targets + found + [n for n in newnames if re.search(r"[\\/]", unquote(n))]
    # Without -Destination, the destination is the first positional after -Path, else the second, else cwd.
    found = dests or (positional[0] if paths and positional else positional[1] if len(positional) > 1 else ["."])
    if verb in PWSH_MOVE:  # the source leaves its directory too
        found = found + (paths or (positional[0] if positional else [PIPELINE]))
    return targets + found


def split_arguments(words: list[str]) -> list[str]:
    """A method call's comma-separated arguments; an argument of several words is an unresolved expression."""
    arguments: list[list[str]] = [[]]
    for word in words:
        for k, piece in enumerate(word.split(g.COMMA)):
            if k:
                arguments.append([])
            if piece:
                arguments[-1].append(piece)
    found = []
    for parts in arguments:
        if len(parts) == 1:
            found.append(parts[0])
        elif parts:
            found.append(unresolved(" ".join(g.plain(p) for p in parts)))
    return found


def dotnet_writes(words: list[str], groups: dict[int, list[str]]) -> list[str]:
    """Targets of .NET file writes in a command: static File/Directory methods, streams, `.Save()` and kin."""
    targets = []
    for word in words:
        bare = unquote(word)
        for match in DOTNET_STATIC.finditer(bare):
            kind, method, number = match.group(1).lower(), match.group(2).lower(), int(match.group(3))
            arguments = split_arguments(groups.get(number, []))
            if kind == "file":
                positions = DOTNET_FILE_METHODS.get(method, ())
            elif kind == "directory":
                positions = DOTNET_DIRECTORY_METHODS.get(method, ())
            else:
                positions = (0,) if method == "new" else ()
            targets += [arguments[p] if p < len(arguments) else PIPELINE for p in positions]
        match = DOTNET_INSTANCE.search(bare)
        if match:
            arguments = split_arguments(groups.get(int(match.group(2)), []))
            if match.group(1).lower() == "delete":  # the object's own path, which the text does not tell
                targets.append(unresolved("object).Delete("))
            else:
                targets += arguments[:1]
    if words and unquote(words[0]).lower() == "new-object":
        rest = [unquote(w) for w in words[1:]]
        for i, word in enumerate(rest):
            if not g.PLACEHOLDER.sub("", word).lower().rstrip(g.COMMA).endswith(DOTNET_STREAMS):
                continue
            values = [w for w in rest[i + 1:] if not w.startswith("-")]
            group = g.PLACEHOLDER.search(word) or (g.PLACEHOLDER.fullmatch(values[0]) if values else None)
            arguments = split_arguments(groups.get(int(group.group(1)), [])) if group else split_arguments(values)
            targets += arguments[:1] or [PIPELINE]
            break
    return targets


def join_path(words: list[str], resolve_word: Callable[[str], str | None]) -> str | None:
    """`Join-Path <parent> <child>...` when every part resolves."""
    parts: list[str] = []
    for word in words:
        if word.startswith("-"):
            continue
        value = resolve_word(word)
        if value is None:
            return None
        parts.append(value)
    if len(parts) < 2:
        return None
    return "\\".join([parts[0].rstrip("\\/")] + [p.strip("\\/") for p in parts[1:]])


def pwsh_value(words: list[str], resolve_word: Callable[[str], str | None]) -> str | None:
    """The path a PowerShell assignment's value names: a string, a variable or `Join-Path` of those."""
    if len(words) == 1 and (words[0].startswith(g.QUOTED) or words[0].startswith(g.EXPAND)
                            or g.PLACEHOLDER.fullmatch(words[0])):
        return resolve_word(words[0])
    if words and words[0].lower() == "join-path":
        return join_path(words[1:], resolve_word)
    return None


def strip_scope(name: str) -> str:
    lower = name.lower()
    for prefix in PWSH_SCOPES:
        if lower.startswith(prefix):
            return name[len(prefix):]
    return name


def program_of(words: list[str], group: list[list[str]] | None) -> str | None:
    """The name of the program whose path a PowerShell assignment's value gives: `uv python find ...`, also in a group,
    and `(Get-Command NAME).Source` or `.Path`. ``group``: the commands of the group the value starts with."""
    member = re.fullmatch(r"\x02\d+\x02(\.(?:source|path))?", words[0], re.IGNORECASE) if len(words) == 1 else None
    if member and (group is None or len(group) != 1):
        return None
    text = [unquote(word) for word in (group[0] if member and group else words)]
    if not (member and member.group(1)):
        return "python" if [g.program(text[0]), *text[1:3]] == ["uv", "python", "find"] else None
    if len(text) == 2 and text[0].lower() in ("get-command", "gcm") and re.fullmatch(r"\w[\w.-]*", text[1]):
        return g.program(text[1])
    return None


# A line of `cmd` in one string: its switches, the last of which runs the rest.
CMD_STRING = re.compile(r"\s*((?:/\S+\s+)*?/[ckr])\s+(.*)", re.IGNORECASE | re.DOTALL)
# A line `cmd_segments` does not read as `cmd` runs it: a variable, an escape, a group, a command behind another one.
CMD_UNREAD = re.compile(r"[%^!()@\r\n]|(?:^|[&|])\s*(?:[;,=]|(?:if|for|call|start|set)\b)", re.IGNORECASE)
# Built-in commands take their first argument also without a space: `del/q`, `del,x`.
CMD_GLUED = re.compile(r"(?:del|erase|rd|rmdir|md|mkdir|copy|move|ren|rename|mklink|cd|chdir|pushd)[^\w-].*", re.IGNORECASE)
CMD_HIDES = g.SHELLS_BASH | g.SHELLS_PWSH | {"cmd", "ren", "rename", "subst", "forfiles"}  # commands it does not read
CMD_MOVES = re.compile(r"(?<![\w.-])(?:cd|chdir|pushd|popd)(?![\w-])|(?:^|[&|(])\s*@?[a-z]:\s*(?:[&|)]|$)", re.IGNORECASE)


def cmd_string_writes(text: str, words: list[str], directories: list[str | None]) -> list[str]:
    """Anchored targets of a `Start-Process cmd` whose arguments are the one string ``text``."""
    split = CMD_STRING.fullmatch(text)
    segments = [held for segment in cmd_segments(split.group(2)) if (held := g.operands(segment))] if split else []
    if split is None or marked(text) or CMD_UNREAD.search(split.group(2)) or any(
            CMD_GLUED.fullmatch(segment[0]) or g.program(segment[0]) in CMD_HIDES for segment in segments):
        return [unresolved("cmd line the call does not spell out")]
    parameters = [word.lower() for word in words[1:]]
    if CMD_MOVES.search(split.group(2)) or any(
            word.startswith(("-wo", "@")) or word.startswith("-verb") and word != "-verbose" for word in parameters):
        directories = [None]
    found = cmd_line_writes(["cmd", *split.group(1).split(), split.group(2)])
    return anchor(found + [target for segment in segments for target in bash_command_writes(segment)], directories)


PWSH_ONCE = {"", "if", "elseif", "else", "try", "catch", "finally"}  # what stands before a block that runs at most once
# Variables PowerShell sets itself, or that keep their value.
PWSH_OWN = set("""? ^ $ _ args consolefilename enabledexperimentalfeatures error event eventargs eventsubscriber executioncontext
    false foreach home host input iscoreclr islinux ismacos iswindows lastexitcode matches myinvocation nestedpromptlevel
    pid psboundparameters pscmdlet pscommandpath psculture psdebugcontext psedition pshome psitem psscriptroot
    pssenderinfo psstyle psuiculture psversiontable pwd sender shellid stacktrace switch this true""".split())
PWSH_LATER = re.compile(r"(?:function|filter|workflow|configuration|class|data|dynamicparam|trap|using)\b", re.IGNORECASE)
PWSH_KEEPS = re.compile(r"currentdirectory|(?<!\w)(?:function|alias):", re.IGNORECASE)
PWSH_GIVES = re.compile(r"-\w+variable|-sv", re.IGNORECASE)
PWSH_CAST = re.compile(r"(\[[^" + g.EXPAND + r"]*\])\s*" + g.EXPAND)
# A name of a cmdlet's form is plain by its verb or as a whole. Any other may load a module, define a command or enter
# another session.
PWSH_CMDLET = re.compile(r"([a-z]+)-[a-z]\w*")
PWSH_PLAIN_VERBS = set("""compare convert convertfrom convertto foreach format get group join measure out read resolve select sort split
    stop test wait where write""".split())
PWSH_PLAIN = set("""add-content add-type clear-content clear-history clear-host clear-item clear-itemproperty clear-variable compress-archive copy-item
    expand-archive export-clixml export-csv import-clixml import-csv invoke-command invoke-expression invoke-item
    invoke-restmethod invoke-webrequest move-item new-guid new-item new-itemproperty new-object new-temporaryfile
    new-timespan new-variable nvidia-smi pop-location push-location receive-job remove-item remove-itemproperty remove-job
    remove-variable remove-wmiobject rename-item set-clipboard set-content set-item set-itemproperty set-location set-strictmode
    set-variable set-wmiinstance start-job start-process start-service start-sleep start-threadjob start-transcript tee-object unblock-file""".split())
PWSH_OTHER_ALIASES = set("""asnp cnsn cpp dbp dnsn ebp epal epsn etsn exsn ihy ipal ipmo ipsn iwmi mount mp nal ndr nmo npssc nsn r rbp
    rcsn rdr rmo rnp rsn rsnp rujb sal sbp shcm sujb trcm""".split())  # aliases of cmdlets that are not plain
PWSH_PLAIN_SHORT = {"-nop", "-noni", "-nol", "-ep", "-ex", "-of", "-o", "-if", "-w", "-v", "-sta", "-mta"}
PWSH_PLAIN_OPTIONS = ("-noprofile", "-noninteractive", "-nologo", "-executionpolicy", "-outputformat", "-inputformat",
                      "-windowstyle", "-version")
PWSH_PLAIN_START = ("-filepath", "-argumentlist", "-wait", "-nonewwindow", "-passthru", "-windowstyle",
                    "-redirectstandardoutput", "-redirectstandarderror", "-redirectstandardinput", "-erroraction")
PWSH_LOOP_HEAD = re.compile(r"foreach(\x02\d+\x02)?", re.IGNORECASE)
PWSH_PARAMETERS = re.compile(r"(param|function|filter)\b", re.IGNORECASE)
WHOLE_NUMBER = re.compile(r"\d{1,9}")


class Block(NamedTuple):
    """What a `{...}` block does to names wherever it stands in it."""

    names: set[str]  # the names it rebinds
    every: bool  # it may rebind any name
    environment: bool  # it may rebind any environment variable
    again: bool  # it may run more than once
    moves: bool = False  # it may run more than once and change the location


class Order(NamedTuple):
    """What a PowerShell text does at a time its order does not tell."""

    opaque: bool  # it defines a function, an alias or a stored block, or reads a file into the call
    never: set[str]  # the names assigned in a group
    moves: bool  # a group, such as the condition of a loop, changes the location, or a variable may name what does


def pwsh_order(commands: list[g.Command]) -> Order:
    opaque, never, moves = False, set(), False
    later: dict[tuple[int, ...], bool] = {(): False}  # per block whether a function, a stored block or an event runs it
    before: dict[tuple[int, ...], g.Command] = {}
    for command in commands:
        words = g.operands(command.words)
        for depth in range(1, len(command.blocks) + 1):
            block = command.blocks[:depth]
            if block not in later:
                opener = before.get(block[:-1])
                head = g.operands(opener.words) if opener else []
                called = g.pwsh_called(head) if head else []
                own = bool(head) and (head[-1].endswith("=") or not called or bool(PWSH_LATER.match(unquote(called[0]))))
                later[block] = later[block[:-1]] or own
                opaque = opaque or own
        if not words:
            continue
        before[command.blocks] = command
        called = g.pwsh_called(words)
        verb = g.program(unquote(called[0])) if called else ""
        shape = PWSH_CMDLET.fullmatch(verb)
        opaque = opaque or verb in PWSH_OTHER_ALIASES or (
            shape is not None and shape.group(1) not in PWSH_PLAIN_VERBS and verb not in PWSH_PLAIN) or (
            len(called) > 1 and called[0] == ".") or PWSH_LATER.match(words[0]) is not None or any(
            PWSH_KEEPS.search(word) or PWSH_GIVES.fullmatch(word) and word.lower() not in PWSH_VARIABLE_PARAMS for word in words)
        given = {strip_scope(name).lower() for name in (g.pwsh_assignment(words) or ([],))[0]}
        # A variable that keeps its value or takes only some, so that a later assignment may fail.
        opaque = opaque or bool(given & PWSH_OWN) or bool(given) and any(
            cast.lower() != "[string]" for cast in PWSH_CAST.findall(" ".join(words).partition("=")[0])) or (
            verb in PWSH_SET_VARIABLE and any(word.lower().startswith("-o") and not word.lower().startswith("-outv")
                                              for word in called[1:]))
        if command.group is not None:
            never |= given
        moving = PWSH_CD | PWSH_POP
        held = {unquote(part).lower() for word in words for part in re.split(f"[={g.COMMA}]", word)
                if not (called and word is called[0])}
        moves = moves or command.group is not None and verb in moving | PWSH_EVAL or not moving.isdisjoint(held)
    return Order(opaque, never, moves)


def pwsh_blocks(commands: list[g.Command]) -> dict[tuple[int, ...], Block]:
    """Per block of a text, by its scope, what the block and those inside it rebind."""
    found: dict[tuple[int, ...], Block] = {}
    before: dict[tuple[int, ...], str] = {}  # the name of the last command read, by the blocks holding it
    again: dict[tuple[int, ...], bool] = {}
    listed: dict[int, set[str]] = {}
    for command in commands:
        words = g.operands(command.words)
        variables = {strip_scope(a or b).lower() for word in words for a, b in PWSH_VARIABLE.findall(word)}
        if command.group is not None:
            listed.setdefault(command.group, set()).update(variables)
        for depth in range(1, len(command.blocks) + 1):
            again.setdefault(command.blocks[:depth], before.get(command.blocks[:depth - 1], "") not in PWSH_ONCE)
        if words:
            called = g.pwsh_called(words)
            before[command.blocks] = g.program(g.PLACEHOLDER.sub("", unquote(called[0]))) if called else ""
        if not command.blocks or not words:
            continue
        joined = " ".join(words)
        assignment = g.pwsh_assignment(words)
        names = {strip_scope(name).lower() for name in (assignment[0] if assignment else [])}
        if assignment and (group := g.PLACEHOLDER.match(words[0])):  # `($a, $b) = ...`
            names |= listed.get(int(group.group(1)), set())
        called = g.pwsh_called(words)
        verb = g.program(unquote(called[0])) if called else ""
        every = bool(PWSH_INDIRECT.search(joined)) or verb in (".", "get-variable", "gv") or verb in PWSH_EVAL \
            or "variable:" in joined.lower() or bool(assignment and braced(words))
        if verb.startswith("foreach") and called and (head := PWSH_LOOP_HEAD.fullmatch(called[0])):
            group = g.PLACEHOLDER.fullmatch(head.group(1) or (called[1] if len(called) > 1 else ""))
            names |= listed.get(int(group.group(1)), set()) if group else set()
        items = [item for kind, _, items in pwsh_arguments(called or words) if kind == "variable" for item in items]
        if verb in PWSH_SET_VARIABLE:
            items += [item for kind, p, items_ in pwsh_arguments(called) if kind == "positional" or p.startswith("-n")
                      for item in items_]
        every = every or any(marked(item) for item in items)
        names |= {strip_scope(unquote(item).lstrip("+")).lower() for item in items}
        written = {unquote(word).lower() for word in called[1:] if unquote(word).lower().startswith("env:")}
        environment = bool(PWSH_SETS_ENVIRONMENT.search(joined)) or bool(written) and verb not in PWSH_REMOVE
        names |= written
        moves = verb in PWSH_CD | PWSH_POP | PWSH_EVAL | {"."}
        for depth in range(1, len(command.blocks) + 1):
            block = found.setdefault(command.blocks[:depth], Block(set(), False, False, again[command.blocks[:depth]]))
            found[command.blocks[:depth]] = Block(
                block.names | names, block.every or every, block.environment or environment, block.again,
                block.moves or moves and block.again)
    return found


def spelled_cd(words: list[str]) -> list[str]:
    """``words`` with `cd..`, `cd\\`, `cd~` and a drive alone as `cd` and their operand."""
    called = g.pwsh_called(words)
    name = unquote(called[0]).lower() if called else ""
    where = name if re.fullmatch("[a-z]:", name) else PWSH_CD_FUNCTIONS.get(name)
    return words if where is None else [*words[:len(words) - len(called)], "cd", where, *called[1:]]


def braced(words: list[str]) -> bool:
    """Whether an assignment writes `${name}`, which the lexer splits at its braces: only the operator is left."""
    return re.match(r"(?:\?\?|[-+*/%])?=", words[0]) is not None


def pwsh_writes(text: str, home: str, cwd: str = "", shell: Shell | None = None, named: list[Named] | None = None,
                base: tuple[int, ...] = ()) -> list[str]:
    """Write targets of a PowerShell call; an unresolved one keeps its marks. ``named`` takes the commands that a
    variable or a group names, as the call stands where each runs."""
    shell = shell or Shell(cwd, home, pwsh=True, named=named)
    top: tuple[int, ...] = ()  # the location, and what a nested shell sees of it, is one for every block
    scope = base  # the blocks holding the command being read
    parsed = g.pwsh_parse(text)
    commands, _ = shell.numbered(parsed)
    commands = [command._replace(words=spelled_cd(command.words)) for command in commands]
    blocks = pwsh_blocks(commands)
    order = pwsh_order(commands)
    shell.opaque = shell.opaque or order.opaque or any(block.every for block in blocks.values())
    shell.never |= order.never
    if order.moves:
        shell.adrift.add(top)
    shell.sets_git = shell.sets_git or sets_git(text, commands)
    entered: set[tuple[int, ...]] = set()
    counted: set[tuple[int, ...]] = set()  # the blocks read once per value, which follows each change of location
    jobs = any(g.program(unquote(called[0])) in g.PWSH_JOBS for c in commands if (called := g.pwsh_called(c.words)))
    targets: list[str] = []
    members: dict[int, list[list[str]]] = {}  # the commands of each group read so far
    values: dict[int, str] = {}
    lists: set[str] = set()  # the variables given a list
    looped: set[str] = set()  # the variables a loop by value gives, and those given one of them

    def lookup(name: str) -> str | None:
        return shell.lookup(scope)(name)

    def member_words(number: int) -> list[str]:
        return [word for words in members.get(number, []) for word in words]

    def expanded(word: str) -> str:
        return substitute(word, lookup, PWSH_VARIABLE, values)

    def resolve_word(word: str) -> str | None:
        value = expanded(word)
        if word.count(g.QUOTED) > 1 or marked(value) or g.COMMA in value:
            return None
        return unquote(value)

    def several(word: str) -> bool:
        """Whether a program takes ``word`` as more than one argument: a list or `@name`."""
        return (g.COMMA in word or re.match(r"@\w", unquote(word)) is not None
                or word[:1] != g.QUOTED and any(name in lists for name in variables_in([word])))

    def variables_in(words: list[str]) -> set[str]:
        """The variables ``words`` hold, those of a group in them included."""
        held = [*words, *(word for number in g.PLACEHOLDER.findall(" ".join(words)) for word in member_words(int(number)))]
        return {strip_scope(a or b).lower() for word in held for a, b in PWSH_VARIABLE.findall(word)}

    def drives(found: list[str], removes: bool = False) -> None:
        """Forget what a write to the `env:` and `variable:` drives changes; ``removes``: `Remove-Item`, which changes
        the variable it names and no other."""
        for target in found:
            lower = target.lower()
            provider = lower.split("::")[0] if "::" in lower else ""
            if lower.startswith("variable:") or provider.endswith("variable"):
                shell.tainted = True
            elif removes and re.fullmatch(r"env:\\?\w+", lower):
                shell.set(scope, "env:" + lower[4:].lstrip("\\"), None)
            elif lower.startswith("env:") or provider.endswith("environment"):
                shell.environment_tainted = True
                shell.sets_git = shell.sets_git or not removes

    def add(found: list[str], verb: str = "", directories: list[str | None] | None = None) -> None:
        resolved = [unquote(expanded(t)) for t in found]
        drives(resolved, verb in PWSH_REMOVE)
        targets.extend(anchor(resolved, shell.cwds(top) if directories is None else directories))

    def plainly(words: list[str]) -> bool:
        return plainly_started(innermost([part for word in words for part in unquote(word).split(g.COMMA) if part]))

    def add_dotnet(words: list[str]) -> None:
        """.NET resolves a relative path in the directory the shell started in, whatever its location."""
        held = {number: member_words(number) for number in members}
        add(dotnet_writes(words, held), directories=list(dict.fromkeys([*shell.cwds(top), *shell.started])))

    def started(words: list[str], background: bool) -> list[str] | None:
        """The targets of the command behind an `atc` that carries one or of a shell string; None for any other
        call."""
        carried = carried_writes([item for w in words for item in unquote(expanded(w)).split(g.COMMA) if item],
                                 shell, top, plainly(words))
        if carried is not None:
            return carried
        script = g.shell_script([g.plain(expanded(w)) for w in words])
        return None if script is None else nested_writes(script, shell, top, plainly(words), background or jobs)

    def run(words: list[str], item: g.Command, settled: bool) -> None:
        """Read one command, itself or as the value of an assignment: what it writes and what it changes in the call."""
        nonlocal targets
        if g.program(unquote(words[0])) in ("get-variable", "gv"):
            shell.tainted = True
        if len(words) > 1 and words[0] == ".":  # it may give any name of the blocks holding it another value
            for level in shell.chain(scope)[:-1]:
                shell.variables[level] = dict.fromkeys(shell.variables.get(level, {}))
        while len(words) > 1 and words[0] in (".", "&"):  # dot-source and call operators
            words = words[1:]
        head, spelled = expanded(words[0]), words[:1]
        variable = PWSH_VARIABLE.fullmatch(unquote(head))
        program = shell.program(scope, strip_scope(variable.group(1) or variable.group(2))) if variable else None
        called_by_name = given = False
        # A command name held in a group or a variable runs through `&`, which the lexer has already dropped.
        # `$a -gt 1` and `$f in ...` are expressions, not calls.
        rest = g.operands(words)[1:]
        calls = not rest or unquote(rest[0]).lower() not in PWSH_OPERATORS
        if program is not None and calls:
            head = program
        computed = g.PLACEHOLDER.fullmatch(head) or PWSH_VARIABLE.fullmatch(head)
        if computed and rest and calls:
            targets.append(unresolved("computed command name"))
            return
        if marked(words[0]) and not marked(head) and calls:
            words = [head, *words[1:]]
            called_by_name, given = True, program is not None or bool(variables_in(spelled) & looped)
        verb = g.program(unquote(head))
        if verb in shell.aliases:
            if shell.aliases[verb] is None:
                targets.append(unresolved(f"alias {verb}"))
                return
            verb = shell.aliases[verb] or verb
            words = [verb, *words[1:]]
        elif shell.unknown_alias and verb not in PWSH_ALL | PWSH_FIRST | PWSH_DEST:
            targets.append(unresolved(f"command {verb} after an alias the call does not spell out"))
        if called_by_name:
            called = g.full_start([expanded(word) for word in words])
            shell.named.append(Named(called, item.background or jobs or shell.background or g.detached(called),
                                     list(shell.cwds(top))))
            # A list, such as the arguments of a method, is no call.
            if given and g.COMMA not in "".join([*spelled, *(word[0] for word in rest[:1])]) and any(map(several, words[1:])):
                targets.append(unresolved("arguments of a computed command name"))
        arguments = pwsh_arguments(words)
        positional = [items for kind, _, items in arguments if kind == "positional"]
        if verb in PWSH_ALIAS:
            name = next((items for kind, p, items in arguments if p.startswith("-n") and kind != "switch"),
                        positional[0] if positional else [])
            value = next((items for kind, p, items in arguments if p.startswith("-va")),
                         positional[1] if len(positional) > 1 else positional[0][1:] if positional else [])
            literal = [resolve_word(w) for w in name + value]
            if len(name) == 1 and len(value) == 1 and None not in literal:
                shell.aliases[literal[0].lower()] = g.program(literal[1])
            else:
                shell.unknown_alias = True
            return
        if verb in PWSH_SET_VARIABLE:
            name = next((items for kind, p, items in arguments if p.startswith("-n") and kind != "switch"),
                        positional[0] if positional else [])
            literal = [resolve_word(w) for w in name]
            if name and None not in literal:
                for each in literal:
                    shell.set(scope, strip_scope(each), None)
            else:
                shell.tainted = True
        if verb in PWSH_ITEM:
            drives([unquote(expanded(w)) for _, _, items in arguments for w in items])
        if verb in PWSH_CD:
            path = next((items for kind, _, items in arguments if kind == "path"), positional[0] if positional else [])
            if len(path) == 1 and unquote(path[0]) not in ("-", "+"):
                value = expanded(path[0])
                target = None if marked(value) else unquote(value)
            else:
                target = home if not path else None
            if target and re.fullmatch("[A-Za-z]:", target):  # where the drive was left: here, in a call on that drive
                places = shell.directories[top] + shell.started + shell.replaced
                target = "." if all(place and place[:2].lower() == target.lower() for place in places) else None
            certain = (target is not None and not base and not shell.opaque and not order.moves
                       and g.certain_change(item, settled, parsed.backgrounds, pwsh=True)
                       and g.entered(target, pwsh=True))
            if verb in ("push-location", "pushd"):
                shell.push_location(top, target, certain)
            else:
                shell.change_directory(top, target, certain)
            return
        if verb in PWSH_POP:
            shell.pop_location(top)
            return
        if verb in PWSH_EVAL:
            code = next((items for kind, p, items in arguments if p.startswith("-c")),
                        positional[0] if positional else [])
            literal = resolve_word(code[0]) if len(code) == 1 and code[0].startswith(g.QUOTED) else None
            if literal is None:
                targets.append(unresolved("Invoke-Expression of a string the call does not spell out"))
            else:
                held, shell.background = shell.background, shell.background or item.background or jobs
                targets += pwsh_writes(literal, home, shell=shell, base=scope)
                shell.background = held
            return
        if verb == "start-process":
            file = next((items for kind, _, items in arguments if kind == "path"), positional[0] if positional else [])
            argument_list = next((items for kind, p, items in arguments if p.startswith("-arg")), [])
            launched = [g.plain(expanded(w)) for w in file + argument_list]
            script = g.shell_script(launched) if file else None
            carried = carried_writes([part for w in file + argument_list for part in unquote(expanded(w)).split()],
                                     shell, top, False) if file else None
            if carried is not None:
                targets += carried
            elif script is not None:
                own = [p for kind, p, _ in arguments if p and kind != "positional"]
                targets += nested_writes(script, shell, top, plainly(file + argument_list) and all(
                    any(full.startswith(p) for full in PWSH_PLAIN_START) for p in own),
                                         g.detached(words) or jobs or item.background)
            elif launched and g.program(launched[0]) == "cmd":
                if len(argument_list) == 1 and CMD_STRING.fullmatch(launched[1]):
                    targets += cmd_string_writes(unquote(expanded(argument_list[0])), words, shell.cwds(top))
                else:
                    targets += anchor(cmd_line_writes(launched), shell.cwds(top))
        shell.settled = settled
        found = started(words, item.background)
        shell.settled = False
        if found is not None:
            targets += found
            return
        written = [verb, *words[1:]] if verb != g.program(unquote(words[0])) else words
        if verb == "git":
            written = [written[0], *(SEVERAL + word if several(word) or '"' in unquote(expanded(word)) else word
                                     for word in written[1:])]  # Windows PowerShell passes a quote on unescaped
        add(pwsh_command_writes(written, shell.opaque or shell.sets_git), verb)
        add_dotnet(words)

    def loop_head(words: list[str]) -> tuple[str, list[str]] | None:
        """The variable of a `foreach ($x in LIST)` statement and the words of its list; None for any other command."""
        match = PWSH_LOOP_HEAD.fullmatch(words[0]) if words else None
        group = g.PLACEHOLDER.fullmatch(match.group(1) or (words[1] if len(words) > 1 else "")) if match else None
        held = members.get(int(group.group(1)), []) if group else []
        name = PWSH_VARIABLE.fullmatch(held[0][0]) if held else None
        if name is None:
            return None
        spelled = len(held) == 1 and [w.lower() for w in held[0][1:2]] == ["in"]
        return strip_scope(name.group(1) or name.group(2)), held[0][2:] if spelled else []

    def listed(words: list[str]) -> list[str] | None:
        """The values a list spells out: strings, variables, whole numbers, a range of them, or `@(...)` of those."""
        group = g.PLACEHOLDER.fullmatch(words[0]) if len(words) == 1 else None
        if group:
            held = members.get(int(group.group(1)), [])
            return listed(held[0]) if len(held) == 1 else None
        ends = re.fullmatch(r"(\d{1,6})\.\.(\d{1,6})", words[0]) if len(words) == 1 else None
        if ends:
            low, high = int(ends.group(1)), int(ends.group(2))
            if abs(high - low) >= MAX_LOOP_READS:
                return None
            return [str(n) for n in (range(low, high + 1) if low <= high else range(low, high - 1, -1))]
        items = elements(words)
        if not items or sum(word.count(g.COMMA) for word in words) != len(items) - 1:
            return None
        found = [item if WHOLE_NUMBER.fullmatch(item) else
                 resolve_word(item) if item[0] == g.QUOTED or PWSH_VARIABLE.fullmatch(item) else None for item in items]
        return None if None in found else [value for value in found if value is not None]

    def enter(held: tuple[int, ...]) -> None:
        """Start a block: what it rebinds is unknown there when it may run again."""
        for depth in range(1, len(held) + 1):
            block = held[:depth]
            if block in entered:
                continue
            entered.add(block)
            changed = blocks.get(block, Block(set(), False, False, True))
            shell.environment_tainted = shell.environment_tainted or changed.environment
            shell.sets_git = shell.sets_git or changed.environment
            if changed.moves:
                shell.restore(top)
                if block not in counted:
                    shell.adrift.add(top)
            for name in changed.names if changed.again else ():
                shell.set(base + block, name, None)

    def parameters(words: list[str], body: tuple[int, ...]) -> None:
        """A function's or script block's parameters are unknown in its ``body``."""
        group = g.PLACEHOLDER.search(" ".join(words[:3])) if PWSH_PARAMETERS.match(words[0]) else None
        for held in members.get(int(group.group(1)), []) if group else []:
            assignment = g.pwsh_assignment(held)
            for word in held:
                for variable in PWSH_VARIABLE.finditer(word):
                    name = strip_scope(variable.group(1) or variable.group(2)).lower()
                    if assignment:  # its default was read as an assignment where the function stands
                        shell.set(scope, name, None)
                    shell.variables.setdefault(body, {})[name] = None
                    shell.programs.get(body, {}).pop(name, None)

    def read(start: int, end: int) -> None:
        nonlocal scope
        k = start
        while k < end:
            item = commands[k]
            enter(item.blocks)
            scope = base + item.blocks
            k += 1
            param = bool(item.words) and item.words[0].lower().startswith("param")
            if param:  # a command may stand behind it: `param($o) npm ci > $o`
                parameters(item.words, scope)
            words = command(item)
            if not words:
                continue
            deeper = commands[k].blocks if k < end else ()
            block = deeper[:len(item.blocks) + 1] if deeper[:len(item.blocks)] == item.blocks else ()
            block = block if len(block) > len(item.blocks) else ()
            if not param:
                parameters(words, base + block if block else scope)
            assignment = g.pwsh_assignment(words)
            head = loop_head(assignment[2] if assignment else words)
            if head is None:
                continue
            shell.set(scope, head[0], None)
            body = k
            while block and body < end and commands[body].blocks[:len(block)] == block:
                body += 1
            looped.add(head[0].lower())
            values_of = listed(head[1]) if block and not shell.opaque and head[0].lower() not in PWSH_OWN else None
            if values_of is None or (body - k) * len(values_of) > shell.reads[0]:
                continue
            shell.reads[0] -= (body - k) * len(values_of)
            outer, groups = scope, {c.group for c in commands[k:body]} - {None}
            counted.add(block)
            for value in values_of:
                shell.leave(base + block, itself=True)
                entered.difference_update([held for held in entered if held[:len(block)] == block])
                for number in groups:
                    members.pop(number, None)
                    values.pop(number, None)
                enter(block)
                shell.set(base + block, head[0], value)
                read(k, body)
            scope, k = outer, body

    def command(item: g.Command) -> list[str]:
        """Read one command; its words without redirections."""
        settled, shell.settled = shell.settled, shell.settled and g.plain_assignment(item.words, pwsh=True)
        add(redirects(item.words))
        words = g.operands(item.words)
        if not words:
            return words
        if item.group is not None:
            members.setdefault(item.group, []).append(words)
            if words[0].lower() == "join-path":
                value = join_path(words[1:], resolve_word)
                if value is not None:
                    values[item.group] = value
        joined = " ".join(words)
        if PWSH_INDIRECT.search(joined):
            shell.tainted = True
        if PWSH_SETS_ENVIRONMENT.search(joined):
            shell.environment_tainted = shell.sets_git = True
        # -OutVariable and kin rebind the variable they name.
        for kind, _parameter, items in pwsh_arguments(words):
            if kind == "variable":
                for each in items:
                    shell.set(scope, strip_scope(unquote(each).lstrip("+")), None)
        assignment = g.pwsh_assignment(words)
        if assignment is None:
            run(words, item, settled)
            return words
        names, plainly, value_words = assignment
        called = g.pwsh_called(words)
        if called:
            run(called, item, settled)
        else:
            add_dotnet(value_words)
        if braced(words):
            shell.tainted = True
        listed_in = g.PLACEHOLDER.match(words[0])  # `($a, $b) = ...`
        for word in member_words(int(listed_in.group(1))) if listed_in else []:
            names += [variable.group(1) or variable.group(2) for variable in PWSH_VARIABLE.finditer(word)]
        # Else the value is what the pipeline gives; the one of a whole `&&` chain is read as such only inside a block.
        given = plainly and item.after not in (("|", "&", "&&", "||") if scope else ("|", "&"))
        if scope and shell.adrift and "pwd" in variables_in(value_words):
            given = False
        value = pwsh_value(value_words, resolve_word) if given else None
        group = g.PLACEHOLDER.match(value_words[0]) if value_words else None
        program = program_of(value_words, members.get(int(group.group(1))) if group else None) \
            if given and value is None and value_words and not shell.opaque else None
        listing = value is None and program is None and not (len(value_words) == 1 and value_words[0][0] == g.QUOTED
                                                                  and g.COMMA not in value_words[0])
        for name in names:
            if listing or not plainly:
                lists.add(strip_scope(name).lower())
            if variables_in(value_words) & looped:
                looped.add(strip_scope(name).lower())
            shell.set(scope, strip_scope(name), value, program)
        return words

    read(0, len(commands))
    return targets


def patch_writes(patch: str) -> list[str]:
    """Files a Codex `apply_patch` adds, updates, deletes or moves to."""
    return PATCH_FILE.findall(patch)


LITERAL_DRIVE = re.compile(r"^([A-Za-z][\w.-]+):(?!:)")
LITERAL_PROVIDER = re.compile(r"^((?:[\w.]+\\)?[A-Za-z]\w*)::")


def no_files(target: str) -> bool:
    """Whether ``target`` starts with a literal PowerShell drive (`env:`, `HKCU:`) or provider (`Registry::`) that
    holds no files, so nothing after it, resolved or not, lands in the file system."""
    drive = LITERAL_DRIVE.match(target)
    if drive:
        return drive.group(1).lower() in NON_FILE_DRIVES
    provider = LITERAL_PROVIDER.match(target)
    return provider is not None and not provider.group(1).lower().rsplit("\\", 1)[-1].endswith("filesystem")


def resolve(target: str, cwd: str) -> str | None:
    """The long absolute path, in the hook's form, a target names, or None for a device or a provider that holds no files.

    Raises Unresolved for a target that still holds a variable, an expression or a command's output.
    """
    target = unquote(target).strip()
    if target.lower() == g.EXPAND + "null":
        return None
    if no_files(target):  # `env:$name`, `HKCU:\$k`: what follows a literal drive or provider holding no files
        return None
    if marked(target):
        raise Unresolved(target)
    target = re.sub(r"%(\w+)%", lambda m: os.environ.get(m.group(1), m.group(0)), target)
    if "::" in target:  # a provider-qualified path: FileSystem::C:\x
        provider, _, rest = target.partition("::")
        if not provider.lower().rsplit("\\", 1)[-1].endswith("filesystem"):
            return None
        target = rest
    drive = re.match(r"^([A-Za-z][\w.-]+):", target)
    if drive:  # a PowerShell drive longer than one letter
        name = drive.group(1).lower()
        if name in NON_FILE_DRIVES:
            return None
        if name != "temp":
            raise Unresolved(target)
        temporary = tempfile.gettempdir() if g.WINDOWS else os.environ.get("TMPDIR") or "/tmp"  # as .NET reads it
        target = temporary + "\\" + target[drive.end():].lstrip("\\/")
    lower = target.lower()
    if not target or lower.startswith("/dev/") or lower in ("nul", "nul:"):
        return None
    if lower.startswith("\\\\?\\unc\\"):
        target = "\\\\" + target[8:]
    elif target.startswith("\\\\?\\"):
        target = target[4:]
    if target.startswith("\\\\.\\") or "://" in target:
        return None
    return long_form(g.native(target, cwd))
