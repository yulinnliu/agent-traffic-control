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
import re
from pathlib import Path

BASH_CD = {"cd", "pushd"}
BASH_PREFIX = {"then", "do", "else", "elif", "if", "while", "until", "!", "{", "time", "builtin", "command"}
PWSH_CD = {"cd", "chdir", "sl", "set-location", "push-location", "pushd"}
PWSH_PATH_PARAMS = {"-path", "-literalpath", "-lp", "-pspath"}
PWSH_VALUE_PARAMS = {
    "-erroraction", "-ea", "-warningaction", "-wa", "-informationaction", "-infa",
    "-errorvariable", "-ev", "-warningvariable", "-wv", "-informationvariable", "-iv",
    "-outvariable", "-ov", "-outbuffer", "-ob", "-pipelinevariable", "-pv", "-stackname",
}
BASH_DECLARE = {"export", "declare", "typeset", "local", "readonly"}

# Lexer marks: EXPAND stands for a `$` that expands, QUOTED opens a PowerShell quoted string, GROUP
# brackets the number of a substitution or group, REDIR is an unquoted `>` or Bash `<>`, INPUT any other unquoted Bash
# `<`, COMMA an unquoted PowerShell `,`.
EXPAND = "\0"
QUOTED = "\1"
GROUP = "\2"
REDIR = "\3"
COMMA = "\4"
INPUT = "\5"
PLACEHOLDER = re.compile(GROUP + r"(\d+)" + GROUP)


def placeholder(number: int) -> str:
    return f"{GROUP}{number}{GROUP}"


def plain(word: str) -> str:
    """A marked word as the user wrote it, a group shown as `(...)`."""
    word = PLACEHOLDER.sub("(...)", word.replace(QUOTED, ""))
    return word.replace(EXPAND, "$").replace(REDIR, ">").replace(INPUT, "<").replace(COMMA, ",")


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


def bash_commands(text: str) -> list[tuple[int, list[str]]]:
    """Split Bash source into simple commands, each with its subshell depth."""
    return [(len(scope), words) for scope, words, _ in bash_parse(text)]


def bash_simple_commands(text: str) -> list[tuple[int, list[str], bool]]:
    """Split Bash source into simple commands: subshell depth, words, and whether a single `&` backgrounds it."""
    return [(len(scope), words, background) for scope, words, background in bash_parse(text)]


def bash_parse(text: str) -> list[tuple[tuple[int, ...], list[str], bool]]:
    """Bash simple commands: the numbers of the subshells and substitutions holding each, words, backgrounded.

    A command's scope tuple names each enclosing `(...)`, `$(...)` or backtick pair, outermost first, so two
    sibling subshells have different scopes.
    """
    commands: list[tuple[tuple[int, ...], list[str], bool]] = []
    words: list[str] = []
    word: list[str] = []
    in_word = False
    quoted = False  # the open word holds a quoted or escaped character
    dquote = False  # inside double quotes, where `$(...)` and backticks still run commands
    backticks: list[int] = []  # the depth of `stack` inside each open backtick
    heredocs: list[str] = []
    # One entry per open `(`: None for a subshell, else the substituting command's words, word and dquote.
    stack: list[tuple[list[str], list[str], bool] | None] = []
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
        nonlocal in_word, quoted
        if in_word:
            words.append("".join(word))
            word.clear()
            in_word = False
        quoted = False

    def descriptor() -> bool:
        """Whether the open word is the file descriptor of the redirection that follows it."""
        return not quoted and DESCRIPTOR.fullmatch("".join(word)) is not None

    def end_command(background: bool = False) -> None:
        end_word()
        if words:
            commands.append((tuple(scope), words.copy(), background))
            words.clear()

    def assignable() -> bool:
        """Whether the open word stands where Bash reads `name[...]=` as an assignment, its subscript whole."""
        kept = operands(words)
        return words[len(words) - len(kept):] == kept and all(map(BEFORE_ASSIGNMENT.fullmatch, kept))

    def open_scope(shifts_until: int = 0) -> None:
        nonlocal scopes
        scopes += 1
        scope.append(scopes)
        shifts.append(shifts_until)

    def open_substitution() -> None:
        nonlocal in_word, quoted, dquote
        stack.append((words.copy(), word.copy(), dquote))
        words.clear()
        word.clear()
        in_word = quoted = dquote = False
        open_scope()

    def close_group() -> None:
        nonlocal in_word, dquote, groups
        end_command()
        if scope:
            scope.pop()
            shifts.pop()
        saved = stack.pop() if stack else None
        while backticks and backticks[-1] > len(stack):
            backticks.pop()
        if saved is not None:
            words[:], word[:], dquote = saved
            groups += 1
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
            end_command()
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
            end = n if end < 0 else end
            word.append(text[i + 1:end])
            in_word = quoted = True
            i = end + 1
            continue
        if c == '"':
            in_word = quoted = dquote = True
            i += 1
            continue
        if c == "\\" and i + 1 < n:
            # A backslash before an ordinary character stays literal so a
            # Windows path survives; before a space, quote or operator it escapes.
            nxt = text[i + 1]
            word.append(nxt if nxt in " \t'\"\\;&|()<>$`" else c + nxt)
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
            end_command()
            stack.append(None)
            open_scope(n if arithmetic else 0)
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
            continue
        if c in ";&|":
            # A lone `&` backgrounds the command before it; `&&` and `|&` do not.
            lone = c == "&" and text[i + 1:i + 2] != "&" and (i == 0 or text[i - 1] not in "&|")
            end_command(background=lone)
            i += 1
            continue
        if c in " \t\r" and not i < shifts[-1] < n:  # a space inside `${...}`, `$[...]` or a subscript ends no word
            end_word()
            i += 1
            continue
        word.append(EXPAND if c == "$" else c)
        in_word = True
        i += 1
    while stack:  # an unclosed group still ends its command's words
        close_group()
    end_command()
    return commands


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


def bash_targets(text: str) -> list[str]:
    """Directories a top-level Bash `cd`/`pushd` moves to."""
    targets = []
    variables: dict[str, str] = {}
    for depth, words in bash_commands(text):
        if depth:
            continue
        words = operands(words)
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
            targets.append(expand(args[0], variables))
    return targets


def pwsh_commands(text: str) -> list[list[str]]:
    """Split PowerShell source into commands; any `cd` persists, so nesting is ignored."""
    return [words for words, _ in pwsh_simple_commands(text)]


def pwsh_simple_commands(text: str) -> list[tuple[list[str], bool]]:
    """Split PowerShell source into commands, each with whether a trailing `&` runs it as a background job."""
    return [(words, background) for words, background, _, _ in pwsh_parse(text)]


def pwsh_parse(text: str) -> list[tuple[list[str], bool, int | None, int]]:
    """PowerShell commands, inner ones first: words, backgrounded, the number of the `(...)` group holding it,
    and how many `{...}` blocks hold it.

    A `(...)`, `$(...)` or `@(...)` group stands in its command's word as `placeholder(<number>)`; an
    unquoted `>` is REDIR.
    """
    commands: list[tuple[list[str], bool, int | None, int]] = []
    words: list[str] = []
    word: list[str] = []
    in_word = False
    stack: list[tuple[list[str], list[str], bool, int]] = []
    groups = 0
    blocks = 0
    i, n = 0, len(text)

    def end_word() -> None:
        nonlocal in_word
        if in_word:
            words.append("".join(word))
            word.clear()
            in_word = False

    def end_command(background: bool = False) -> None:
        end_word()
        if words:
            commands.append((words.copy(), background, stack[-1][3] if stack else None, blocks))
            words.clear()

    def close_group() -> None:
        nonlocal in_word
        end_command()
        saved_words, saved_word, _, number = stack.pop()
        words[:], word[:] = saved_words, saved_word
        word.append(placeholder(number))
        in_word = True

    while i < n:
        c = text[i]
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
            while i < n and text[i] != '"':
                if text[i] == "`" and i + 1 < n:
                    i += 1
                    word.append(text[i])
                else:
                    word.append(EXPAND if text[i] == "$" else text[i])
                i += 1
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
            if word and word[-1] in (EXPAND, "@") and text[i - 1] in "$@":
                word.pop()
                in_word = bool(word)
            groups += 1
            stack.append((words.copy(), word.copy(), in_word, groups))
            words.clear()
            word.clear()
            in_word = False
            i += 1
            continue
        if c == ")" and stack:
            close_group()
            i += 1
            continue
        if c == ">":
            if text[i - 1:i] != ">" and not PWSH_STREAM.fullmatch("".join(word)):
                end_word()
            word.append(REDIR)
            in_word = True
            i += 1
            continue
        if c in ";|&(){}\n":
            # `&` after a command's words starts it as a job; before them it is the call operator.
            end_word()
            end_command(background=c == "&" and bool(words) and text[i + 1:i + 2] != "&")
            blocks = blocks + 1 if c == "{" else max(blocks - 1, 0) if c == "}" else blocks
            i += 1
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
    return commands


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


def pwsh_targets(text: str) -> list[str]:
    """Directories a PowerShell location change moves to."""
    targets = []
    variables: dict[str, str] = {}
    for words in pwsh_commands(text):
        words = operands(words)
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
                    targets.append(expand(path, variables, fold=True))
                break
            if lower in PWSH_VALUE_PARAMS:
                next(args, None)
                continue
            if arg.startswith("-"):
                continue
            targets.append(expand(arg, variables, fold=True))
            break
    return targets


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


def native(path: str, cwd: str) -> str:
    """Normalise a path, relative ones against `cwd`, to a case-folded absolute Windows path."""
    path = windows(path)
    if not ntpath.isabs(path):
        path = ntpath.join(windows(cwd), path)
    return ntpath.normcase(ntpath.normpath(path))


def within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("\\") + "\\")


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


def private_command(words: list[str]) -> list[str] | None:
    """The command `atc test --private --` runs, also when `launched` steps start that `atc`: the words after the
    first `--`, with their marks; None for any other command."""
    while (behind := launched(words)) is not None:
        words = behind
    text = [plain(word) for word in words]
    if not text or program(text[0]) != "atc" or "--" not in text:
        return None
    end = text.index("--")
    head = skip_atc_globals(["atc", *text[1:end]])
    return words[end + 1:] if head[1:2] == ["test"] and "--private" in head else None
