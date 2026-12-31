"""Shell lexers shared by the PreToolUse hook: Bash and PowerShell source split into simple commands.

Heredocs, quotes, subshells, `$(...)`, backticks, PowerShell here-strings and comments are handled;
a `$` that expands is marked EXPAND, a PowerShell quoted string opens with QUOTED, a redirection is a word
of its own that holds REDIR or INPUT, and a command substitution or PowerShell `(...)` group stands in its command's word as the
placeholder GROUP<n>GROUP while its own commands are listed separately. Standard library only.
"""

from __future__ import annotations

import base64
import binascii
import ntpath
import os
import re
import sys
from pathlib import Path
from typing import NamedTuple

WINDOWS = os.name == "nt"
CASELESS = sys.platform == "darwin"  # file names ignore case unless set otherwise; on Windows `folded` settles it

BASH_CD = {"cd", "pushd"}
BASH_PREFIX = {"then", "do", "else", "elif", "if", "while", "until", "!", "{", "time", "builtin", "command"}
PWSH_CD = {"cd", "chdir", "sl", "set-location", "push-location", "pushd"}
PWSH_PATH_PARAMS = {"-path", "-literalpath", "-lp", "-pspath"}
PWSH_VALUE_PARAMS = {
    "-erroraction", "-ea", "-warningaction", "-wa", "-informationaction", "-infa",
    "-errorvariable", "-ev", "-warningvariable", "-wv", "-informationvariable", "-iv",
    "-outvariable", "-ov", "-outbuffer", "-ob", "-pipelinevariable", "-pv", "-stackname",
}
BASH_OPENS = {"{", "if", "while", "until", "for", "select", "case"}
BASH_CLOSES = {"}", "fi", "done", "esac"}
BASH_TAKES_GROUP = {"for", "case", "select", "time"}  # behind these a `(` may follow another word
LIST_OPERATORS = {"&&", "||", "|", "|&"}  # behind one of them a new line ends no statement
# The words that start a PowerShell statement with a block: a `&` behind that block calls the next command.
PWSH_STATEMENTS = {"if", "elseif", "else", "foreach", "for", "while", "until", "do", "switch", "try", "catch", "finally",
                   "function", "filter", "trap", "class", "enum"}
BASH_DECLARE = {"export", "declare", "typeset", "local", "readonly"}

# Lexer marks: EXPAND stands for a `$` that expands, QUOTED opens a PowerShell quoted string, GROUP
# brackets the number of a substitution or group, REDIR is an unquoted `>` or Bash `<>`, INPUT any other unquoted Bash
# `<`, COMMA an unquoted PowerShell `,`. NAMED brackets the text a substitution stands for when only its kind is known.
EXPAND = "\0"
QUOTED = "\1"
GROUP = "\2"
REDIR = "\3"
COMMA = "\4"
INPUT = "\5"
NAMED = "\6"
NAMED_TEXT = re.compile(NAMED + f"([^{NAMED}]*)" + NAMED)
PLACEHOLDER = re.compile(GROUP + r"(\d+)" + GROUP)


def placeholder(number: int) -> str:
    return f"{GROUP}{number}{GROUP}"


def plain(word: str) -> str:
    """A marked word as the user wrote it, a group shown as `(...)`."""
    word = NAMED_TEXT.sub("$(...)", PLACEHOLDER.sub("(...)", word.replace(QUOTED, "")))
    return word.replace(EXPAND, "$").replace(REDIR, ">").replace(INPUT, "<").replace(COMMA, ",")


class Split(str):
    """A Bash word the shell works on after reading it: ``splits`` for an expansion outside quotes, which may give several
    words, ``matches`` for a glob, a brace or a backslash outside quotes, which make it another word than its text,
    ``home`` for a `~` at its start outside quotes, which is the home directory."""

    splits = False
    matches = False
    home = False


class Command(NamedTuple):
    """A simple command: its words, whether a lone `&` that ends its statement runs it in the background, and what
    stands around it."""

    words: list[str]
    background: bool
    # The operator that ends the command before it in its scope, and the one that ends it: "", ";", "&&", "||", "|",
    # "|&" or "&". A new line reads ";", but after an operator nothing.
    before: str
    after: str
    scope: tuple[int, ...] = ()  # Bash: the numbers of the subshells and substitutions holding it, outermost first
    group: int | None = None  # PowerShell: the number of the `(...)` group holding it
    blocks: tuple[int, ...] = ()  # PowerShell: the numbers of the `{...}` blocks holding it, outermost first
    adjacent: bool = False  # the lone `&` stands directly behind it


class Level:
    """The top level of a text, or an open group or block, for what a lone `&` there takes to the background: every
    command of the statement it ends, those of its groups, substitutions and blocks included."""

    def __init__(self, index: int, job: bool = False) -> None:
        self.opened = self.start = self.begin = index  # the first command of the level, of its statement, of its open command
        self.job = job  # PowerShell: the block of a job cmdlet
        self.keyword = ""  # PowerShell: "head" from the keyword of an `if`, a loop or a definition to its block, then "body"
        self.members = False  # PowerShell: the block of a class, which holds `Name() {...}`
        self.plain = False  # a `(...)` that is no array or substitution; in PowerShell it holds one statement
        self.body = False  # a function's body: of Bash a subshell, of PowerShell a block
        self.grouped = False  # Bash: a subshell is the last thing read
        # Bash: per open `{`, `if`, loop or `case` the start of the statement holding it, its own start where it is a
        # function's body, else -1, and its word.
        self.compounds: list[tuple[int, int, str]] = []

    def next(self, index: int) -> None:
        """A new statement starts at ``index``."""
        self.start, self.keyword = index, ""


def backgrounded(commands: list[Command], ranges: list[tuple[int, int, bool]]) -> list[Command]:
    """``commands`` with those a `&` takes in the background. ``ranges``: each its first index, the one behind its last and
    whether it is a function's body, which runs nothing where it stands, instead of what a `&` takes; one that holds
    another comes after it."""
    order = sorted(range(len(ranges)), key=lambda k: (ranges[k][0], -k))
    found, opened, at = [], [(len(commands), False)], 0  # per open range its end and whether its commands are in the background
    for index, command in enumerate(commands):
        while opened[-1][0] <= index:
            opened.pop()
        while at < len(order) and ranges[order[at]][0] == index:
            _, end, body = ranges[order[at]]
            at += 1
            if end > index:
                opened.append((end, not body))
        found.append(command._replace(background=True) if opened[-1][1] else command)
    return found


class Parsed(NamedTuple):
    commands: list[Command]
    backgrounds: bool  # a lone `&` ends a command, a group or a block somewhere in the text
    substitutions: dict[int, int]  # Bash: the placeholder number of each scope that is a substitution
    functions: tuple[int, ...] = ()  # Bash: the index of the command that starts the body of each `name() ...`
    # The text shows that this shell rejects it, so another one runs it: a `&` in it then takes no more than the command
    # it stands behind. A harness that names no shell has a call read by both lexers.
    foreign: bool = False


def cd_reason(tool: str, target: str) -> str:
    where = "at the top level of a Bash call" if tool == "Bash" else "in a PowerShell call"
    subshell = (
        ", or wrap the commands that need it in a subshell: `( cd <path> && ... )`"
        if tool == "Bash"
        else "; for commands that must run inside the tree, use the Bash tool with a subshell `( cd <path> && ... )`"
    )
    return (
        f"Refused: changing directory to {target} {where} makes the worktree the session's "
        f"working directory for every later call, which keeps it busy and makes "
        f"`atc task close` stop halfway. Run Git as `git -C <path> ...` and pass absolute "
        f"paths{subshell}. To prove tests import the worktree's code, set `PYTHONPATH` to its "
        f"`packages/*/src` directories instead of entering it."
    )


# A heredoc and its delimiter. A digit first is read as a shift, wherever it stands.
HEREDOC = re.compile(r"""<<-?[ \t]*(?!\d)((?:\\.|'[^'\n]*'|"[^"\n]*"|[^\s;&|<>()'"\\])++)""")
# What the search for a closing bracket steps over whole: an escape, a quoted string.
BRACKETS = {opening: re.compile(r"""\\.|'[^']*'|"(?:\\.|[^"\\])*+"|[%s%s]""" % (re.escape(opening), re.escape(closing)), re.DOTALL)
            for opening, closing in ("()", "[]", "{}")}
SUBSCRIPTED = re.compile(r"[A-Za-z_]\w*")
# The words an assignment may follow in its command: another assignment and what stands before a command.
BEFORE_ASSIGNMENT = re.compile(r"[A-Za-z_]\w*(?:\[.*\])?\+?=.*|then|do|else|elif|if|while|until|!|\{|time|coproc", re.DOTALL)
# Bash redirection operators, each with its mark, and the file descriptor that may stand before one.
REDIRECTION = re.compile(r"&>>?|<<<|<<-?|<>|<&|>>|>\||>&|[<>]")
REDIRECTION_MARKS = {"&>": "&" + REDIR, "&>>": "&" + REDIR * 2, ">": REDIR, ">>": REDIR * 2, ">|": REDIR + "|",
                     ">&": REDIR + "&", "<>": REDIR, "<": INPUT, "<&": INPUT + "&", "<<<": INPUT * 3,
                     "<<": INPUT * 2, "<<-": INPUT * 2}
DESCRIPTOR = re.compile(r"\d*|\{[A-Za-z_]\w*\}")
QUOTE_IN_BRACES = re.compile(r"""\$\{[^{}"]*\"""")
PWSH_GROUP_MARKS = re.compile(r"\$\(|[()']")
PWSH_HERE_STRING = re.compile(r"""@['"][ \t]*[\r\n]""")
GLUED = {"<", ">", "=", "!", "?", "*", "+"}  # before a `(` of Bash that is no subshell: a process, an array, a pattern
PWSH_STREAM = re.compile(r"[1-6*]?")
ASSIGNMENT = re.compile(r"^([A-Za-z_]\w*)(\+?)=")
VARIABLE = re.compile(r"\0(?:\{([A-Za-z_]\w*)\}|([A-Za-z_]\w*))")
# What a PowerShell assignment writes: `$name` with its types, members and indexes, or a static property; then the
# operator. The lexer splits `${name} = ...` at its braces, so that one starts with the operator.
PWSH_MEMBERS = (r"(?:\.\x01(?>[^=\x01]*?(?=\.\x01|\[|\x04| ?(?:\?\?|[-+*/%])?=))|\.[^\s=.\[\x01\x04]+"
                r"|\[(?:[^\[\]]|\[[^\[\]]*\])*\])*")
PWSH_ASSIGNED = rf"(?:\[[^\0]*\] ?)?\0([\w:?^]+)({PWSH_MEMBERS})"
PWSH_ASSIGNMENT = re.compile(rf"(?:{PWSH_ASSIGNED}(?: ?\x04 ?{PWSH_ASSIGNED})*|(?:\[[^\0]*\]::\w+|\x02\d+\x02){PWSH_MEMBERS})?"
                             r" ?(?P<operator>\?\?|[-+*/%])?= ?")
PWSH_ASSIGNED_NAME = re.compile(PWSH_ASSIGNED)


def operands(words: list[str]) -> list[str]:
    """The words of a command other than its redirections and their targets."""
    kept, skip = [], False
    for word in words:
        if skip:
            skip = False
        elif REDIR in word or INPUT in word:
            skip = not re.split(f"[{REDIR}{INPUT}]", word)[-1].lstrip("|&")
        else:
            kept.append(word)
    return kept


def closing(text: str, start: int, known: dict[int, int]) -> int:
    """The index of the bracket that closes the one at ``start``, outside quotes; -1 when none does.

    ``known`` keeps the pairs found on the way, so a text of unclosed brackets is read once, not once for each.
    """
    if start in known:
        return known[start]
    opened: list[int] = []
    for match in BRACKETS[text[start]].finditer(text, start):
        if match.group() == text[start]:
            opened.append(match.start())
        elif len(match.group()) == 1:
            known[opened.pop()] = match.start()
            if not opened:
                break
    known.update(dict.fromkeys(opened, -1))
    return known[start]


def groupable(words: list[str], before: str, double: bool) -> bool:
    """Whether Bash takes a `(`, or ``double`` a `((`, behind the ``words`` of the open command and the character
    ``before``."""
    while words and (words[0] in BASH_OPENS | BASH_PREFIX | {"function", "coproc"}) and words[0] not in BASH_TAKES_GROUP:
        words = words[2 if words[0] == "function" else 1:]
    return before in GLUED or not words or words[0] in BASH_TAKES_GROUP and (double or words[0] != "for") or "[[" in words


def bash_simple_commands(text: str) -> list[tuple[int, list[str], bool]]:
    """Split Bash source into simple commands: subshell depth, words, and whether a single `&` backgrounds it."""
    return [(len(command.scope), command.words, command.background) for command in bash_parse(text).commands]


def bash_parse(text: str) -> Parsed:
    """Bash simple commands.

    A command's scope tuple names each enclosing `(...)`, `$(...)` or backtick pair, outermost first, so two
    sibling subshells have different scopes.
    """
    commands: list[Command] = []
    substitutions: dict[int, int] = {}
    backgrounds = False
    functions: list[int] = []
    preceding = [""]  # the last operator, at the top level and per entry of `scope`
    levels = [Level(0)]  # as `preceding`
    bodies: set[tuple[int, int]] = set()  # as `functions`, also of `function name`, each behind the depth of its scope
    foreign = False
    continued = 0  # the end of the last line continuation
    # A `{` was an argument, as in `% { & foo $_ }`, a block of PowerShell whose `}` Bash does not pair; or a `"` stands
    # inside `${...}`, as in `"${x:-"a & b"}"`, whose text this lexer then reads as code.
    braced = QUOTE_IN_BRACES.search(text) is not None
    ranges: list[tuple[int, int, bool]] = []  # as `backgrounded` takes them
    words: list[str] = []
    word: list[str] = []
    in_word = False
    quoted = False  # the open word holds a quoted or escaped character
    splits = matches = home = False  # what makes the open word a Split
    dquote = False  # inside double quotes, where `$(...)` and backticks still run commands
    backticks: list[int] = []  # the depth of `stack` inside each open backtick
    heredocs: list[str] = []
    # One entry per open `(`: None for a subshell, else the substituting command's words, word, dquote, splits, matches
    # and home.
    stack: list[tuple[list[str], list[str], bool, bool, bool, bool] | None] = []
    scope: list[int] = []
    # Where a `<` or `>` stops being an operator of an arithmetic expression, at the top level and per entry of `scope`: the
    # end of the text inside `((...))` and its parentheses, the closing bracket inside `${...}`, `$[...]` or `name[...]=`.
    shifts = [0]
    brackets: dict[int, int] = {}
    parenthesis = -1  # the index of the last `(` that opened a group
    groups = 0
    scopes = 0
    i, n = 0, len(text)

    def end_word() -> None:
        nonlocal in_word, quoted, splits, matches, home
        if in_word:
            text_of = "".join(word)
            if splits or matches or home:
                text_of = Split(text_of)
                text_of.splits, text_of.matches, text_of.home = splits, matches, home
            words.append(text_of)
            word.clear()
            in_word = False
        quoted = splits = matches = home = False

    def descriptor() -> bool:
        """Whether the open word is the file descriptor of the redirection that follows it."""
        return not quoted and DESCRIPTOR.fullmatch("".join(word)) is not None

    def compound() -> None:
        """Follow the compound commands the first words of the open command start and end."""
        nonlocal braced
        level = levels[-1]
        within = level.compounds[-1][2] if level.compounds else ""
        defines = False
        rest = iter(words)
        for word in rest:
            if word == "function":
                defines = next(rest, None) is not None
            elif word in BASH_OPENS:
                bare = word == "{" and level.grouped and within == "for"  # `for ((...)) { ...; }`, which no `done` ends
                body = defines or (len(scope), level.begin) in bodies
                level.compounds.append((level.start, level.begin if body else -1, "for {" if bare else word))
                bodies.discard((len(scope), level.begin))
                defines = level.grouped = False
                level.start = level.begin
            elif word in BASH_CLOSES and level.compounds:
                level.start, body, opening = level.compounds.pop()
                if body >= 0:
                    ranges.append((body, len(commands) + 1, True))
                if opening == "for {":
                    level.start = level.compounds.pop()[0]
            elif word not in BASH_PREFIX | BASH_CLOSES and word != "coproc":
                break
            if word in ("for", "select", "case"):
                break
        braced = braced or "{" in rest
        if defines:
            bodies.add((len(scope), len(commands) + 1))

    def end_command(operator: str = "", background: bool = False, whole: bool = True) -> None:
        """``whole``: a `&` takes the whole statement, not only the open command."""
        end_word()
        line = operator == "\n"
        ends = background or operator == ";" or line and (bool(words) or preceding[-1] not in LIST_OPERATORS)
        if words:
            operator = ";" if line else operator
            compound()
            commands.append(Command(words.copy(), background, preceding[-1], operator, tuple(scope), adjacent=background))
            words.clear()
        levels[-1].grouped = False
        if background and whole:
            ranges.append((levels[-1].start, len(commands), False))
        if ends and not (line and (len(scope), len(commands)) in bodies):  # a function's body may stand on a later line
            levels[-1].next(len(commands))
        levels[-1].begin = len(commands)
        if operator != "\n":
            preceding[-1] = operator

    def assignable() -> bool:
        """Whether the open word stands where Bash reads `name[...]=` as an assignment, its subscript whole."""
        kept = operands(words)
        return words[len(words) - len(kept):] == kept and all(map(BEFORE_ASSIGNMENT.fullmatch, kept))

    def open_scope(shifts_until: int = 0) -> None:
        nonlocal scopes
        scopes += 1
        scope.append(scopes)
        shifts.append(shifts_until)
        preceding.append("")
        levels.append(Level(len(commands)))

    def open_substitution() -> None:
        nonlocal in_word, quoted, dquote, splits, matches, home
        stack.append((words.copy(), word.copy(), dquote, splits or not dquote, matches, home))
        words.clear()
        word.clear()
        in_word = quoted = dquote = splits = matches = home = False
        open_scope()

    def close_group() -> None:
        nonlocal in_word, dquote, groups, splits, matches, home, foreign
        end_command()
        closed = scope.pop() if scope else 0
        if closed:
            shifts.pop()
            preceding.pop()
            level = levels.pop()
            foreign = foreign or bool(level.compounds)  # also where the `)` of a `case` pattern closed the group
            if level.body:
                ranges.append((level.opened, len(commands), True))
            if level.plain:
                levels[-1].grouped = level.opened < len(commands)  # `f()` holds nothing
        saved = stack.pop() if stack else None
        while backticks and backticks[-1] > len(stack):
            backticks.pop()
        if saved is not None:
            words[:], word[:], dquote, splits, matches, home = saved
            groups += 1
            substitutions[closed] = groups
            word.append(placeholder(groups))
            in_word = True

    while i < n:
        c = text[i]
        if c == "`":  # it closes the open backtick, even from inside a quote its command left open
            if backticks and backticks[-1] == len(stack):
                close_group()
            else:
                open_substitution()
                backticks.append(len(stack))
            i += 1
            continue
        if text.startswith("$(", i):
            open_substitution()
            parenthesis = i + 1
            i += 2
            continue
        if text.startswith("\\\n", i):  # a line continuation is no character at all: it joins what stands around it
            i += 2
            continued = i
            continue
        if dquote:
            if c == "\\" and i + 1 < n and text[i + 1] in '$`"\\':
                i += 1
                word.append(text[i])
            elif c == '"':
                dquote = False
            else:
                word.append(EXPAND if c == "$" else c)
            i += 1
            continue
        if c == "\n":
            end_command("\n")
            i += 1
            for delimiter in heredocs:
                while i < n:
                    eol = text.find("\n", i)
                    line = text[i:] if eol < 0 else text[i:eol]
                    i = n if eol < 0 else eol + 1
                    if line.strip() == delimiter:
                        break
            heredocs.clear()
            continue
        if c == "'":
            end = text.find("'", i + 1)
            foreign = foreign or end < 0 or PWSH_HERE_STRING.match(text, i - 1) is not None
            end = n if end < 0 else end
            word.append(text[i + 1:end])
            in_word = quoted = True
            i = end + 1
            continue
        if c == '"':
            foreign = foreign or PWSH_HERE_STRING.match(text, i - 1) is not None
            in_word = quoted = dquote = True
            i += 1
            continue
        if c == "\\" and i + 1 < n:
            # A backslash before an ordinary character stays literal so a
            # Windows path survives; before a space, quote or operator it escapes.
            nxt = text[i + 1]
            kept = nxt not in " \t'\"\\;&|()<>$`"
            matches = matches or kept
            word.append(c + nxt if kept else nxt)
            in_word = quoted = True
            i += 2
            continue
        if c == "<" and text.startswith("<<", i) and not text.startswith("<<<", i) and i >= shifts[-1]:
            match = HEREDOC.match(text, i)
            if match:
                if descriptor():
                    word.clear()
                    in_word = False
                end_word()
                heredocs.append(re.sub(r"['\"\\]", "", match.group(1)))
                i = match.end()
                continue
        if c == "#" and not in_word:
            eol = text.find("\n", i)
            i = n if eol < 0 else eol
            continue
        if i >= shifts[-1] and (text.startswith(("${", "$["), i) or (
                c == "[" and not quoted and SUBSCRIPTED.fullmatch("".join(word)) and assignable())):
            end = closing(text, i + (c == "$"), brackets)
            if end > 0 and (c == "$" or text.startswith(("=", "+="), end + 1)):
                shifts[-1] = end
        if c == "(":
            # `((` is arithmetic when the parenthesis closing its second one is followed by another.
            arithmetic = i < shifts[-1]
            if not arithmetic and 0 <= parenthesis == i - 1:
                end = closing(text, i, brackets)
                arithmetic = end > 0 and text.startswith(")", end + 1)
            defines = bool(words or in_word) and not "".join(word).endswith("=") and text[i + 1:].lstrip().startswith(")")
            held = [*words, "".join(word)] if in_word else words
            body = not held and (len(scope), len(commands)) in bodies or held[:1] == ["function"] and len(held) == 2
            foreign = foreign or not (defines or body or arithmetic or groupable(held, text[i - 1:i], text.startswith("((", i)))
            end_command()
            bodies.discard((len(scope), len(commands)))
            if defines:
                functions.append(len(commands))
                bodies.add((len(scope), len(commands)))
            stack.append(None)
            open_scope(n if arithmetic else 0)
            levels[-1].body = body and not defines
            levels[-1].plain = not held or text[i - 1:i] not in GLUED
            parenthesis = i
            i += 1
            continue
        if c == ")":
            close_group()
            i += 1
            continue
        # `<(` is a process substitution; the `&` of `&&>` ends a command; arithmetic compares and shifts with `<` and `>`.
        redirection = REDIRECTION.match(text, i) if i >= shifts[-1] and not text.startswith("<(", i) and (
            c != "&" or i == 0 or text[i - 1] not in "&|") else None
        if redirection:
            if c == "&" or not descriptor():
                end_word()
            word.append(REDIRECTION_MARKS[redirection.group()])
            in_word = True
            i = redirection.end()
            foreign = foreign or text[i:i + 1] == "#"  # `<#` opens a comment of PowerShell; Bash lacks a file here
            continue
        if c in ";&|":
            # A lone `&` backgrounds what stands before it; `&&` and `|&` do not.
            operator = next(op for op in ("&&", "||", "|&", c) if text.startswith(op, i))
            lone = operator == "&" and (i == 0 or text[i - 1] not in "&|")
            backgrounds = backgrounds or lone
            end_word()
            level = levels[-1]
            if lone and i >= shifts[-1] and text[i - 1:i] != ";" and level.begin == len(commands) and not words:
                foreign = True  # nothing stands before it, as before PowerShell's call operator
            # `foo --% a & b` are words to Bash too, and so is a line that starts with `&` behind a `\`.
            another = "--%" in words or (
                not text[continued:i].strip(" \t") and re.compile(r" *[^ \n]").match(text, i + 1) is not None)
            end_command(operator, lone, i >= shifts[-1] and not another)
            i += len(operator)
            continue
        if c in " \t\r" and not i < shifts[-1] < n:  # a space inside `${...}`, `$[...]` or a subscript ends no word
            end_word()
            i += 1
            continue
        splits = splits or c == "$"
        home = home or c == "~" and not in_word
        matches = matches or c in "*?[" or c == "{" and text[i - 1:i] != "$"
        word.append(EXPAND if c == "$" else c)
        in_word = True
        i += 1
    foreign = foreign or dquote or bool(stack)
    while stack:  # an unclosed group still ends its command's words
        close_group()
    end_command()
    foreign = foreign or bool(levels[0].compounds)
    marked = commands if foreign or braced else backgrounded(commands, ranges)
    return Parsed(marked, backgrounds, substitutions, tuple(functions), foreign)


def whole(word: str, value: str) -> bool:
    """Whether the shell takes ``word``, whose variables give ``value``, as that one word."""
    return not isinstance(word, Split) or not word.matches and not (word.splits and re.search(r"[\s*?\[]", value))


# Names a plain assignment may not give: they change where a later `cd` goes or how its word splits.
MOVES_CD = {"cdpath", "ifs", "home", "psdefaultparametervalues", "whatifpreference"}
PWSH_PLAIN_NAME = re.compile(r"(?:(?:script|global|local|private|env):)?(\w+)", re.IGNORECASE)
PWSH_STATIC = re.compile(r"\[[\w.]+\]::\w+ ?= ?")  # `[Console]::OutputEncoding = ...`


def plain_assignment(words: list[str], pwsh: bool = False) -> bool:
    """Whether a command only gives variables a value, running nothing for it and writing nothing."""
    if any(mark in word for word in words for mark in (GROUP, REDIR, INPUT, "`", EXPAND + "(")):
        return False
    if not pwsh:
        return all((match := ASSIGNMENT.match(word)) and match.group(1).lower() not in MOVES_CD for word in words)
    names, _, value = pwsh_assignment(words) or ([], False, [])
    if value and not pwsh_called(words) and PWSH_STATIC.match(" ".join(words)):
        return True
    return bool(names and value) and all((match := PWSH_PLAIN_NAME.fullmatch(name)) and match.group(1).lower() not in MOVES_CD
                                         for name in names) and (not pwsh_called(words) or
                                                                 len(value) == 1 and value[0].isdecimal())


def certain_change(command: Command, earlier: bool, backgrounds: bool, pwsh: bool = False) -> bool:
    """Whether the location change ``command`` is certain to move the call when its directory exists.

    ``earlier``: only plain assignments and other certain changes stand before it. ``backgrounds`` is the text's own: a
    `&` at the end of a list runs the whole list in the background, the change included.
    """
    if not earlier or command.scope or command.group is not None or command.blocks:
        return False
    if command.before not in ("", ";") or command.after not in (("", ";") if backgrounds else ("", ";", "&&", "||")):
        return False
    verb, *rest = command.words
    if rest[:1] and (rest[0].lower() in ("-path", "-literalpath") if pwsh else rest[0] in ("-L", "-P")):
        rest = rest[1:]
    if (verb.lower() not in PWSH_CD if pwsh else verb not in BASH_CD or bool(os.environ.get("CDPATH"))) or len(rest) != 1:
        return False
    operand = rest[0].replace(QUOTED, "")
    if operand.startswith("~") and not (operand[1:2] in ("", "/", "\\") and (pwsh or getattr(rest[0], "home", False))):
        return False
    return not re.search(rf"^[-+@]|[{REDIR}{INPUT}{COMMA}*?\[]", operand) and not getattr(rest[0], "matches", False)


def entered(target: str, pwsh: bool) -> bool:
    """Whether a location change goes where ``target`` reads: no `..` behind a name, which needs that name to exist, and
    no path from the root of a drive or a mount the text does not name. Outside Windows `/x` names its place, and a
    backslash is part of a name in Bash."""
    parts = re.split(r"[\\/]+", target)
    climbs = [k for k, part in enumerate(parts) if part == ".."]
    if WINDOWS:
        rooted = re.match(r"[\\/]", target) and (pwsh or not re.match(r"/[A-Za-z](/|$)", target))
    else:
        rooted = re.match(r"\\|//", target) or not pwsh and "\\" in target
    return bool(target) and climbs == list(range(len(climbs))) and not rooted


def expand(word: str, variables: dict[str, str], fold: bool = False) -> str:
    """Substitute a leading known variable, then restore every other `$`."""
    match = VARIABLE.match(word)
    if match:
        name = match.group(1) or match.group(2)
        value = variables.get(name.lower() if fold else name)
        if value is not None:
            word = value + word[match.end():]
    return word.replace(EXPAND, "$")


def bash_assign(variables: dict[str, str], words: list[str]) -> None:
    """Record each `NAME=literal` or `NAME+=literal` onto a known NAME; any other assignment forgets NAME."""
    for word in words:
        match = ASSIGNMENT.match(word)
        if not match:
            continue
        name, append, value = match.group(1), match.group(2), word[match.end():]
        if EXPAND in value or GROUP in value or "`" in value or (append and name not in variables):
            variables.pop(name, None)
        else:
            variables[name] = variables[name] + value if append else value


def bash_targets(text: str) -> list[tuple[str, bool]]:
    """Directories a top-level Bash `cd`/`pushd` moves to, each with whether it is certain to when they exist."""
    targets = []
    variables: dict[str, str] = {}
    parsed = bash_parse(text)
    earlier = True
    for command in parsed.commands:
        certain = certain_change(command, earlier, parsed.backgrounds)
        earlier = certain or earlier and plain_assignment(command.words)
        if command.scope:
            continue
        words = operands(command.words)
        rest = words
        while rest and rest[0] in BASH_PREFIX:
            rest = rest[1:]
        if rest and rest[0] in BASH_DECLARE:
            bash_assign(variables, rest[1:])
            continue
        if all(ASSIGNMENT.match(w) for w in rest):
            bash_assign(variables, rest)
            continue
        while words and (words[0] in BASH_PREFIX or ASSIGNMENT.match(words[0])):
            words = words[1:]
        if not words or words[0] not in BASH_CD:
            continue
        args = [w for w in words[1:] if not (w.startswith("-") and w != "-")]
        if args and args[0] != "-":
            target = expand(args[0], variables)
            earlier = certain = certain and whole(args[0], target) and entered(target, pwsh=False)
            targets.append((target, certain))
    return targets


def cut_short(string: str) -> bool:
    """Whether a `$(` inside a PowerShell string is still open where the string seems to end."""
    depth, quoted = 0, False
    for mark in PWSH_GROUP_MARKS.findall(string):
        if mark == "'":
            quoted = depth > 0 and not quoted
        elif not quoted and (depth or mark == "$("):
            depth += -1 if mark == ")" else 1
    return depth > 0


def pwsh_parse(text: str) -> Parsed:
    """PowerShell commands, those of a `(...)` group before the one holding it.

    A `(...)`, `$(...)` or `@(...)` group stands in its command's word as `placeholder(<number>)`; an
    unquoted `>` is REDIR.
    """
    commands: list[Command] = []
    backgrounds = False
    preceding = ""  # the last operator of the open group or block
    ended = False  # a `}` is the last thing read, so a `&` behind it runs its statement as a job
    words: list[str] = []
    word: list[str] = []
    in_word = False
    stack: list[tuple[list[str], list[str], str, int]] = []
    groups = 0
    blocks: list[int] = []
    opened = 0
    levels = [Level(0)]  # the top level and each open group and block
    foreign = QUOTE_IN_BRACES.search(text) is not None  # no name of a variable holds a `"`
    ranges: list[tuple[int, int, bool]] = []  # as `backgrounded` takes them
    i, n = 0, len(text)

    def end_word() -> None:
        nonlocal in_word
        if in_word:
            words.append("".join(word))
            word.clear()
            in_word = False

    def end_command(operator: str = "", background: bool = False) -> None:
        nonlocal preceding, foreign
        end_word()
        level = levels[-1]
        line = operator == "\n"
        ends = operator == ";" or line and (bool(words) or preceding not in LIST_OPERATORS)
        if words:
            operator = ";" if line else operator
            starts = preceding not in LIST_OPERATORS and pwsh_keyword(words)
            if preceding in LIST_OPERATORS:  # there PowerShell takes these for names of commands; Bash starts a compound
                foreign = foreign or words[0] == "function" or words[0] in ("if", "while", "until") and not (
                    PLACEHOLDER.match(words[1] if words[1:] else ""))
            if starts or level.keyword:  # behind the block of an `if` the next statement needs no separator
                level.next(level.begin)
                level.keyword = "head" if starts else ""
            commands.append(Command(words.copy(), background, preceding, operator, (), stack[-1][3] if stack else None,
                                    tuple(blocks), background))
            words.clear()
        if ends and not (line and level.keyword == "head"):  # the block may stand on a later line
            level.next(len(commands))
        level.begin = len(commands)
        if operator != "\n":
            preceding = operator

    def close_level() -> Level:
        return levels.pop() if len(levels) > 1 else levels[0]

    def close_group() -> None:
        nonlocal in_word, preceding
        end_command()
        saved_words, saved_word, preceding, number = stack.pop()
        close_level()
        words[:], word[:] = saved_words, saved_word
        word.append(placeholder(number))
        in_word = True

    while i < n:
        c = text[i]
        after_block, ended = ended, ended and c in " \t\r"
        if c == "@" and text[i + 1:i + 2] in ("'", '"') and text[i + 2:i + 3] in ("\n", "\r"):
            close = "\n" + text[i + 1] + "@"
            end = text.find(close, i)
            i = n if end < 0 else end + len(close)
            continue
        if c == "<" and text.startswith("<#", i):
            end = text.find("#>", i)
            i = n if end < 0 else end + 2
            continue
        if c == "#" and not in_word:
            eol = text.find("\n", i)
            i = n if eol < 0 else eol
            continue
        if c == "'":
            word.append(QUOTED)
            i += 1
            while i < n:
                if text[i] == "'":
                    if text[i + 1:i + 2] == "'":
                        word.append("'")
                        i += 2
                        continue
                    break
                word.append(text[i])
                i += 1
            in_word = True
            i += 1
            continue
        if c == '"':
            word.append(QUOTED)
            i += 1
            opening = i
            while i < n and text[i] != '"':
                if text[i] == "`" and i + 1 < n:
                    i += 1
                    word.append(text[i])
                else:
                    word.append(EXPAND if text[i] == "$" else text[i])
                i += 1
            # The string of `"$(foo "a & b")"` goes on behind the quote that ends it here, so what follows is misread.
            foreign = foreign or i >= n or cut_short(text[opening:i])
            in_word = True
            i += 1
            continue
        if c == "`" and text[i + 1:i + 2] in ("\n", "\r"):  # a line continuation separates words
            end_word()
            i += 3 if text[i + 1:i + 3] == "\r\n" else 2
            continue
        if c == "`" and i + 1 < n:
            word.append(text[i + 1])
            in_word = True
            i += 2
            continue
        if c == "&" and i and text[i - 1] == ">":  # `2>&1`, `*>&1`: a redirection, not a job
            word.append(c)
            i += 1
            continue
        if c == "(":
            single = True
            if word and word[-1] in (EXPAND, "@") and text[i - 1] in "$@":
                word.pop()
                in_word = bool(word)
                single = False
            held = [*words, "".join(word)] if in_word else words
            if (in_word or len(words) == 1) and re.fullmatch(r"[\w-]+", held[-1]) and not levels[-1].members and (
                    held[0].lower() not in ("function", "filter", "param")):
                foreign = foreign or re.compile(r"\s*\)").match(text, i + 1) is not None  # `name() ...`, a function of Bash
            if not held and levels[-1].keyword == "head" and commands[-1].words[0].lower() == "function":
                foreign = True  # `function name (...)`, its body in parentheses, is Bash too
            groups += 1
            stack.append((words.copy(), word.copy(), preceding, groups))
            levels.append(Level(len(commands)))
            levels[-1].plain = single
            words.clear()
            word.clear()
            in_word = False
            preceding = ""
            i += 1
            continue
        if c == ")" and stack:
            close_group()
            i += 1
            continue
        if c == "<" and not in_word:  # PowerShell reads no input from a file
            foreign = True
        if c == ">":
            if text[i - 1:i] != ">" and not PWSH_STREAM.fullmatch("".join(word)):
                end_word()
            word.append(REDIR)
            in_word = True
            i += 1
            continue
        if c in ";|&(){}\n":
            # `&` after a command's words or a block starts it as a job; before a command, also one whose output an
            # assignment takes, it is the call operator.
            end_word()
            operator = next(op for op in ("&&", "||", c) if text.startswith(op, i))
            job = operator == "&" and bool(words)
            ends = operator == "&" and after_block or (
                job and (pwsh_assignment(words) or ([], False, words))[2] != [])
            backgrounds = backgrounds or ends
            calls = operator == "&" and not job and not after_block
            named = bool(words)
            foreign = foreign or c == ")"  # the pattern of a Bash `case`
            # A `(...)` holds one statement; `&>` is a redirection of Bash; behind `--%` a `&` is text.
            if ends and levels[-1].plain and re.compile(r"\s*\)").match(text, i + 1) is None:
                foreign = True
            called_off = text[i + 1:i + 2] == ">" or "--%" in words
            called = pwsh_called(words) if c == "{" else []
            detaches = called[:1] == ["."] and program("".join(called[1:2]).replace(QUOTED, "")) in PWSH_JOBS
            end_command("\n" if calls else "" if c in "(){}" else operator, background=job)
            level = levels[-1]
            if ends:
                if not level.keyword and not called_off:
                    ranges.append((level.start, len(commands), False))
                level.next(len(commands))
            elif calls:
                level.keyword = ""
            if c == "{":
                if level.keyword == "body" and not named:
                    level.next(level.begin)
                opened += 1
                blocks.append(opened)
                head = commands[-1].words[0].lower() if level.keyword == "head" else ""
                levels.append(Level(len(commands), detaches))
                levels[-1].members = head == "class"
                levels[-1].body = head in ("function", "filter")
            elif c == "}":
                blocks = blocks[:-1]
                ended = True
                closed = close_level()
                if closed.job:
                    ranges.append((closed.opened, len(commands), False))
                if closed.body:
                    ranges.append((closed.opened, len(commands), True))
                level = levels[-1]
                level.keyword = level.keyword and "body"
                level.begin = len(commands)
            i += len(operator)
            continue
        if c in " \t\r":
            end_word()
            i += 1
            continue
        word.append(EXPAND if c == "$" else COMMA if c == "," else c)
        in_word = True
        i += 1
    while stack:  # an unclosed group still ends its command's words
        close_group()
    end_command()
    return Parsed(commands if foreign else backgrounded(commands, ranges), backgrounds, {}, foreign=foreign)


def pwsh_masked(word: str) -> str:
    """A word with the text of its quoted string blotted out, up to a `]` that ends the word, in the same length: a
    space, `=` or bracket inside the quotes is then no part of an assignment."""
    head, mark, tail = word.partition(QUOTED)
    kept = tail.endswith("]")
    return head + mark + re.sub(r"[^\x01\x04]", "_", tail[:len(tail) - kept]) + "]" * kept


def pwsh_assignment(words: list[str]) -> tuple[list[str], bool, list[str]] | None:
    """An assignment's variables, whether each takes the value itself, and the value's words; None for any other command.

    `$a = $b = ...` gives both names. A member or an index (`$a.b`, `$a[0]`) names no variable; a compound
    operator or a list (`$a, $b = ...`) gives no name the value itself. The names of a list in parentheses are in
    its group.
    """
    names: list[str] = []
    plainly, found = True, False
    while match := (PWSH_ASSIGNMENT.match(" ".join(map(pwsh_masked, words))) or PWSH_ASSIGNMENT.match(" ".join(words))):
        found = True
        assigned = list(PWSH_ASSIGNED_NAME.finditer(match.group()))
        names += [target.group(1) for target in assigned if not target.group(2)]
        plainly = plainly and len(assigned) == 1 and match.group("operator") is None
        start = match.end()
        while words and start >= len(words[0]):
            start -= len(words[0]) + 1
            words = words[1:]
        if start > 0:
            words = [words[0][start:], *words[1:]]
    return (names, plainly, words) if found else None


def pwsh_keyword(words: list[str]) -> bool:
    """Whether a command starts a statement of PWSH_STATEMENTS, also behind a label or as an assignment's value."""
    if not any(PLACEHOLDER.sub("", word).lower() in PWSH_STATEMENTS for word in words):
        return False
    value = (pwsh_assignment(words) or ([], False, words))[2]
    first = "".join(value[1:2] if value and value[0].startswith(":") else value[:1])
    return PLACEHOLDER.sub("", first).lower() in PWSH_STATEMENTS


def pwsh_called(words: list[str]) -> list[str]:
    """The command an assignment takes the output of, `words` itself when it assigns nothing; [] when its value is an
    expression: a string, a variable, a group or a type."""
    assignment = pwsh_assignment(words)
    if assignment is None:
        return words
    value = assignment[2]
    return [] if not value or value[0][:1] in (QUOTED, EXPAND, GROUP, COMMA, "[") else value


def pwsh_assign(variables: dict[str, str], words: list[str]) -> None:
    """Record each `$name = 'literal'` or `"literal"`; any other assignment forgets the name."""
    names, plainly, value = pwsh_assignment(words) or ([], False, [])
    literal = len(value) == 1 and value[0].startswith(QUOTED) and value[0].count(QUOTED) == 1 and EXPAND not in value[0]
    for name in names:
        if plainly and literal:
            variables[name.lower()] = value[0][1:]
        else:
            variables.pop(name.lower(), None)


def pwsh_targets(text: str) -> list[tuple[str, bool]]:
    """Directories a PowerShell location change moves to, each with whether it is certain to when they exist."""
    targets = []
    variables: dict[str, str] = {}
    parsed = pwsh_parse(text)
    earlier = True

    def add(path: str) -> None:
        nonlocal earlier
        target = expand(path, variables, fold=True)
        earlier = certain and entered(target, pwsh=True)
        targets.append((target, earlier))

    for command in parsed.commands:
        certain = certain_change(command, earlier, parsed.backgrounds, pwsh=True)
        earlier = certain or earlier and plain_assignment(command.words, pwsh=True)
        words = operands(command.words)
        pwsh_assign(variables, words)
        words = pwsh_called(words)
        if not words:
            continue
        words = [w.replace(QUOTED, "") for w in words]
        if words[0].lower() not in PWSH_CD:
            continue
        args = iter(words[1:])
        for arg in args:
            lower = arg.lower()
            name, sep, value = lower.partition(":")
            if name in PWSH_PATH_PARAMS:
                path = arg[len(name) + 1:] if sep else next(args, None)
                if path:
                    add(path)
                break
            if lower in PWSH_VALUE_PARAMS:
                next(args, None)
                continue
            if arg.startswith("-"):
                continue
            add(arg)
            break
    return targets


PWSH_JOBS = {"start-job", "sajb", "start-threadjob"}


PWSH_START_ALIASES = {"saps", "start"}
PWSH_WAITS = {name + value for name in ("-wai", "-wait") for value in ("", f":{EXPAND}true")}


def full_start(words: list[str]) -> list[str]:
    """A PowerShell `Start-Process`, also by an alias and behind `&` or `.`, with its full name first; any other command
    as it is."""
    called = words
    while len(called) > 1 and called[0] in ("&", "."):
        called = called[1:]
    name = called[0].replace(QUOTED, "")
    return ["start-process", *called[1:]] if name.lower() in PWSH_START_ALIASES or program(name) == "start-process" else words


def detached(words: list[str]) -> bool:
    """Whether a PowerShell command, as `full_start` gives it, starts a program without waiting for it."""
    return program(words[0].replace(QUOTED, "")) == "start-process" and not any(word.lower() in PWSH_WAITS for word in words)


def held_open(word: str) -> bool:
    """Whether a normalised word holds a variable or a command's output, so that it may be any one word."""
    return "$" in word or GROUP in word


def may_be_atc(argv: list[str]) -> list[str]:
    """`argv` as `atc` when Python runs, or for the words that are `held_open` may run, a module of MODULE_COMMANDS."""
    if program(argv[0]) == "python" and len(argv) > 2 and (argv[1] == "-m" or held_open(argv[1])) and (
            argv[2] in MODULE_COMMANDS or held_open(argv[2])):
        return ["atc", *argv[3:]]
    return argv


SHELLS_BASH = {"bash", "sh", "zsh", "dash"}
SHELLS_PWSH = {"pwsh", "powershell"}


def program(word: str) -> str:
    """A command word by basename, case-folded, without `.exe`."""
    base = word.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return base[:-4] if base.endswith(".exe") else base


BASH_OPTION_VALUES = {"-o", "+o", "-O", "+O", "--rcfile", "--init-file"}
PWSH_OPTION_VALUES = ("-executionpolicy", "-ep", "-ex", "-workingdirectory", "-wd", "-outputformat", "-of",
                      "-inputformat", "-if", "-settingsfile", "-configurationname", "-config", "-custompipename",
                      "-version", "-v", "-psconsolefile", "-windowstyle", "-w")


def shell_script(words: list[str]) -> tuple[str, str | None] | None:
    """("bash" or "pwsh", script) of a shell argv of plain words, without its redirections, that runs code given in the call itself.

    `bash -c`, `pwsh -Command`, `-EncodedCommand` and Windows PowerShell's positional command give their
    script; a shell reading its script from stdin (`| bash`, `bash <<< ...`, `bash -s`, `pwsh -Command -`)
    or an encoded command that does not decode gives None as the script. A shell running a script file
    gives None as a whole: that is a program's own writing.
    """
    head = program(words[0]) if words else ""
    if len(words) == 2 and words[1].lower() in ("--version", "--help", "-version", "-v", "-help", "-?", "/?"):
        return None
    if head in SHELLS_BASH:
        files, rest = [], iter(words[1:])
        for word in rest:
            if re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", word):
                return "bash", next(rest, None)
            if word in BASH_OPTION_VALUES:
                next(rest, None)
            elif word == "-s":
                return "bash", None
            elif not word.startswith(("-", "+")):
                files.append(word)
        return None if files else ("bash", None)
    if head in SHELLS_PWSH:
        rest = iter(words[1:])
        for word in rest:
            lower = "-" + word[1:].lower() if word.startswith("/") else word.lower()
            name = lower.partition(":")[0]
            if name == "-c" or (len(name) >= 3 and ("-command".startswith(name) or "-commandwithargs".startswith(name))) \
                    or name == "-cwa":
                text = " ".join(rest)
                return "pwsh", None if text in ("", "-") else text
            if name in ("-e", "-ec") or (len(name) >= 3 and "-encodedcommand".startswith(name)):
                try:
                    return "pwsh", base64.b64decode(next(rest), validate=True).decode("utf-16-le")
                except (StopIteration, binascii.Error, UnicodeDecodeError, ValueError):
                    return "pwsh", None
            if name in ("-f", "-file") or (len(name) >= 3 and "-file".startswith(name)):
                value = next(rest, "-")
                return ("pwsh", None) if value == "-" else None
            if lower.startswith("-"):
                if any(name == full or (len(name) >= 3 and full.startswith(name)) for full in PWSH_OPTION_VALUES):
                    next(rest, None)
                continue
            # A positional is the command in Windows PowerShell and the script file in pwsh.
            if head == "powershell":
                text = " ".join([word, *rest])
                return "pwsh", None if text == "-" else text
            return ("pwsh", None) if word == "-" else None
        return "pwsh", None
    return None


def eval_script(words: list[str]) -> str:
    """The Bash code the plain words of an `eval` give: its arguments joined by spaces, without a leading `--`."""
    return " ".join(words[2:] if words[1:2] == ["--"] else words[1:])


def iex_script(words: list[str]) -> str:
    """The PowerShell code the plain words of an `Invoke-Expression` give: -Command or the first positional; "" for none."""
    rest = iter(words[1:])
    for word in rest:
        name, colon, value = word.partition(":")
        name = name.lower()
        if not word.startswith("-"):
            return word
        if len(name) > 1 and "-command".startswith(name):
            return value if colon else next(rest, "")
        if name in PWSH_VALUE_PARAMS and not colon:
            next(rest, None)
    return ""


def windows(path: str) -> str:
    """Rewrite a Bash `/c/...` or `~` path in Windows form."""
    path = path.replace("/", "\\")
    if path.startswith("~"):
        path = str(Path.home()) + path[1:]
    drive = re.match(r"^\\([A-Za-z])(\\|$)", path)
    if drive:
        path = f"{drive.group(1)}:\\{path[3:]}"
    return path


def folded(path: str) -> str:
    """The hook's form of an absolute path: its separators `\\`, and its case folded where its system ignores it for
    certain, on Windows and for a path with a drive."""
    if WINDOWS or ntpath.splitdrive(path)[0]:
        return ntpath.normcase(path)
    return path.replace("/", "\\")


def on_disk(path: str) -> str:
    """A path in the hook's form as its system writes it, to open or to show it."""
    return path if WINDOWS or ntpath.splitdrive(path)[0] else path.replace("\\", "/")


def native(path: str, cwd: str) -> str:
    """Normalise a path, relative ones against `cwd`, to the hook's form (`folded`)."""
    path = windows(path)
    if not ntpath.isabs(path):
        path = ntpath.join(windows(cwd), path)
    return folded(ntpath.normpath(path))


def _below(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("\\") + "\\")


def lowered(path: str) -> str:
    """A path or a glob in the hook's form without its case, for what refuses. On Windows as it is: `folded` took the
    case there, and Python's lower case would join names that Windows keeps apart."""
    return path if WINDOWS else path.lower()


def within(path: str, root: str) -> bool:
    """Whether ``path`` lies in ``root``, in any case: for what refuses."""
    return _below(lowered(path), lowered(root))


def inside(path: str, root: str) -> bool:
    """Whether ``path`` lies in ``root`` as the system tells names apart: for what allows."""
    return within(path, root) if CASELESS else _below(path, root)


def write_roots(table: dict) -> list[str]:
    """Every directory a table lets an agent write to, the temporary ones included."""
    return list(dict.fromkeys([*table["write_roots"], *(root for roots in table.get("temporary", {}).values()
                                                        for root in roots)]))


# Commands that start another one

UV_VALUE = {
    "--project", "--directory", "--with", "--with-editable", "--with-requirements", "--python", "-p", "--package",
    "--extra", "--group", "--only-group", "--no-group", "--env-file", "--index", "--default-index", "--index-url",
    "--extra-index-url", "-w", "--from", "--cache-dir", "--config-file", "--color", "--script",
}
PYTHON_VALUE = {"-X", "-W", "-c"}
PYTHONS = {"python", "python3", "py", "pythonw"}
MODULE_COMMANDS = {"atc_cli": "atc"}
# uv's global options that take a value, dropped with it before the subcommand.
UV_GLOBAL_VALUE = {"--directory", "--project", "--cache-dir", "--config-file", "--color", "--python", "-p",
                   "--allow-insecure-host", "--python-preference", "--index-url", "--extra-index-url",
                   "--default-index", "--index", "--keyring-provider", "--find-links", "-f"}


def skip_options(words: list[str], valued: set[str]) -> list[str]:
    """Drop leading options, and the value of each option in `valued` written without `=`."""
    i = 0
    while i < len(words) and words[i].startswith("-"):
        i += 2 if words[i] in valued else 1
    return words[i:]


def skip_atc_globals(argv: list[str]) -> list[str]:
    """argv of `atc` as its command sees it: every `--root DIR` / `--root=DIR` before a `--` removed, wherever it
    stands, as `take_root` in atc_cli removes them (so `--root --check` is a directory, never a `--check`)."""
    if argv[:1] != ["atc"]:
        return argv
    kept, index = [argv[0]], 1
    while index < len(argv):
        arg = argv[index]
        if arg == "--":
            kept.extend(argv[index:])
            break
        if arg == "--root":
            index += 2
            continue
        if not arg.startswith("--root="):
            kept.append(arg)
        index += 1
    return kept


def launched(words: list[str]) -> list[str] | None:
    """The command one `uv run`, `uvx` or `python -m <module>` starts, its words with their marks; None for any other
    command."""
    head = program(plain(words[0])) if words else ""
    text = [plain(word) for word in words]
    if head == "uv":
        rest = skip_options(text[1:], UV_GLOBAL_VALUE)
        if rest[:1] != ["run"]:
            return None
        rest = skip_options(rest[1:], UV_VALUE)
        return words[len(words) - len(rest):]
    if head == "uvx":
        rest = skip_options(text[1:], UV_VALUE)
        return words[len(words) - len(rest):]
    if head in PYTHONS:
        j = 1
        while j < len(text) and text[j].startswith("-") and text[j] != "-m":
            j += 2 if text[j] in PYTHON_VALUE else 1
        if text[j:j + 1] == ["-m"] and j + 1 < len(text):
            return [MODULE_COMMANDS.get(text[j + 1], text[j + 1]), *words[j + 2:]]
    return None


def carried_command(words: list[str]) -> list[str] | None:
    """The command `atc test --private --` or `atc run ID ... --` runs, also when `launched` steps start that `atc`:
    the words after the first `--`, with their marks; None for any other command."""
    while (behind := launched(words)) is not None:
        words = behind
    text = [plain(word) for word in words]
    if not text or program(text[0]) != "atc" or "--" not in text:
        return None
    end = text.index("--")
    head = skip_atc_globals(["atc", *text[1:end]])
    carries = head[1:2] == ["run"] or head[1:2] == ["test"] and "--private" in head
    return words[end + 1:] if carries else None
