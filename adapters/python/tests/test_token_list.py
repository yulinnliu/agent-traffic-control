"""shared/conformance/CLI.md § Tokens lists every token of `atc`, and no other word: read from the table and from the
strings of the package, both ways."""
from __future__ import annotations

import ast
from pathlib import Path
import re

import atc_testkit
import pytest

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[3]
PACKAGE = ROOT / "adapters/python/src/atc_cli"
TESTKIT_PACKAGE = Path(atc_testkit.__file__).parent
MAINTAINERS = {"maintain", "release_check", "validate_workspace", "policies"}  # `atc-maintain` serves them

WORDS = {
    # environment and platform names
    "ATC_CANDIDATE_DIR", "ATC_EXPECTED_MAIN_SHA", "ATC_INTEGRATION_SHA", "ATC_REVIEWED_SOURCE_SHA", "ATC_ROOT", "ATC_TMP",
    "ATC_VERIFICATION_REPORT", "CDPATH", "CI", "CLAUDECODE", "CLAUDE_BASH_MAINTAIN_PROJECT_WORKING_DIR",
    "CLAUDE_CODE_SESSION_ID", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "COMSPEC", "CREATE_NO_WINDOW", "HOME", "LANG", "LC_ALL",
    "O_BINARY",
    "PATH", "PATHEXT", "PWD", "SIGPIPE", "SYSTEMDRIVE", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR", "USERPROFILE", "UV_CACHE_DIR",
    "WINDIR",
    # Git's names
    "GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT", "GIT_COMMON_DIR", "GIT_CONFIG_NOSYSTEM", "GIT_DIR", "GIT_INDEX_FILE",
    "GIT_NO_LAZY_FETCH", "GIT_OBJECT_DIRECTORY", "GIT_OPTIONAL_LOCKS", "GIT_TERMINAL_PROMPT", "GIT_WORK_TREE", "HEAD",
    # metavars
    "COMMAND", "DATE", "DIR", "FILE", "GIB", "ID", "NAME", "PORT", "SHA", "TAG", "TEXT", "TITLE", "URL",
    # words of a sentence, of a shell and of a format
    "AN", "ATC", "GENERATED", "JSON", "NO", "NOT", "RC", "YET",
    # verdict words of a review file, and evidence nobody prints
    "CONDITIONAL", "CONDITIONAL_PASS", "DOCUMENTED", "PROBLEMS", "UNOBSERVABLE", "UNVERIFIED",
}
# Tokens of `atc-testkit` that `atc` names; they follow its version (CLI.md § Tokens).
TESTKIT = {"ANOMALY", "ATC_TMP_UNSUITABLE", "LINT_FAILED", "MUTANTS_RUNNING", "NOT_COVERED", "SCRATCH_TREE_EXISTS", "TREE_NOT_FOUND",
           "TREE_NOT_PRISTINE", "VENV_MISSING"}

# First words of lines `atc` prints through modules of `atc_testkit`: they are in the list, and only there in the code.
TESTKIT_LINES = {"host.py": {"WAIT"}, "pace.py": {"PACE"}}

WHOLE = re.compile(r"[A-Z][A-Z0-9]+(?:_[A-Z0-9]+)*")
INSIDE = re.compile(r"(?<![\w.%$/{-])[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+(?![\w./=}-])")
FIRST = re.compile(r"([A-Z]{3,}(?:_[A-Z]+)*)(?=[ :]|$)")
COMPOSED = re.compile(r"[A-Z]_$")

# The callables whose argument is a token, and that argument's place.
MAKERS = {"Refusal": 0, "Refused": 0, "SyncStop": 0, "Failure": 0, "Result": 0, "stop": 0, "_stop": 0, "_error": 0,
          "_refuse": 0, "refused": 0}
PLACES = {("__init__", "refused"): 2}
# (module, the expression a maker takes in place of a literal): the modules where the token was made.
RELAYS = {
    ("__init__", "refusal.token"): {"release_pin"},
    ("__init__", "token"): {"__init__", "release_pin"},
    ("bootstrap", "token"): {"bootstrap"},
    ("cli_conventions", "error.token"): {"atc_testkit"},
    ("generate_enforcement", "problem.token"): {"managed_worktree", "content"},
    ("generate_enforcement", "result['failure']['token']"): {"generate_enforcement", "hook_state"},
    ("git_integrate", "report.reason"): {"git_preflight"},
    ("guard", "ENTRY_TOKENS[state]"): {"hook_report"},
    ("guard", "refusals[0][0]"): {"guard", "git_preflight"},
    ("guard", "token"): {"guard"},
    ("hook_report", "ENTRY_TOKENS[state]"): {"hook_report"},
    ("hook_report", "found['baseline']['status']"): {"hook_state"},
    ("hook_report", "token"): {"generate_enforcement", "hook_state"},
    ("hook_state", "str(failure.get('token'))"): {"generate_enforcement"},
    ("hook_state", "str(found.get('token'))"): {"generate_enforcement"},
    ("integration_candidate", "host_workers.WAIT_TIMEOUT"): {"atc_testkit"},
    ("integration_candidate", "locations.UNSUITABLE"): {"atc_testkit"},
    ("integration_stop", "token"): {"integration_stop", "integration_target", "integration_candidate", "git_integrate"},
    ("integration_target", "exc.token"): {"task_authority"},
    ("managed_worktree", "code"): {"managed_worktree", "git_preflight"},
    ("managed_worktree", "result.code"): {"managed_worktree"},
    ("push", "report.reason"): {"git_preflight"},
    ("sync_project", "*behind"): {"git_preflight"},
    ("sync_project", "exc.token"): {"content", "manifest"},
    ("sync_project", "stop.token"): {"sync_project"},
    ("sync_project", "token"): {"sync_project"},
    ("task_records", "unread[0].token"): {"managed_worktree", "content"},
    ("verification_start", "host.TURN_TIMEOUT"): {"atc_testkit"},
}


def modules() -> dict[str, str]:
    return {path.stem: path.read_text(encoding="utf-8") for path in sorted(PACKAGE.rglob("*.py"))
            if path.stem not in MAINTAINERS}


def docstrings(tree: ast.AST) -> set[int]:
    return {id(node.body[0].value) for node in ast.walk(tree)
            if isinstance(node, (ast.Module, ast.FunctionDef, ast.ClassDef)) and node.body
            and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant)}


def scanned(source: str) -> set[str]:
    """The words of ``source`` that may be tokens: a string that is one, one with an underscore inside a string, one
    that starts a string. The constant parts of an f-string are strings here; a docstring is none."""
    tree = ast.parse(source)
    skipped, words = docstrings(tree), set()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Constant) and isinstance(node.value, str)) or id(node) in skipped:
            continue
        if WHOLE.fullmatch(node.value):
            words.add(node.value)
            continue
        words.update(INSIDE.findall(node.value))
        if first := FIRST.match(node.value):
            words.add(first[1])
    return words


def composed(source: str) -> list[int]:
    """The lines of ``source`` that build a token in an f-string, whose name no reader and no scan finds."""
    return [node.lineno for node in ast.walk(ast.parse(source)) if isinstance(node, ast.JoinedStr)
            for part, following in zip(node.values, node.values[1:])
            if isinstance(part, ast.Constant) and COMPOSED.search(part.value) and isinstance(following, ast.FormattedValue)]


def relayed(module: str, source: str) -> set[tuple[str, str]]:
    def literal(node: ast.expr) -> bool:
        if isinstance(node, ast.IfExp):
            return literal(node.body) and literal(node.orelse)
        return isinstance(node, ast.Constant)
    found = set()
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
        place = PLACES.get((module, name), MAKERS.get(name))
        if place is not None and len(node.args) > place and not literal(node.args[place]):
            found.add((module, ast.unparse(node.args[place])))
    return found


def listed() -> list[str]:
    section = (ROOT / "shared/conformance/CLI.md").read_text(encoding="utf-8").split("\n## Tokens\n")[1].split("\n## ")[0]
    rows = [line for line in section.splitlines() if line.startswith("| ")][2:]
    return [token for row in rows for token in re.findall(r"`([A-Z_]+)`", row.split(" | ", 1)[1])]


def test_the_list_and_the_code_hold_the_same_tokens() -> None:
    tokens = listed()
    assert len(tokens) > 200 and len(set(tokens)) == len(tokens), "a token twice, or a table that was not read"
    words = set().union(*map(scanned, modules().values()))
    for name, lines in TESTKIT_LINES.items():
        assert lines <= scanned((TESTKIT_PACKAGE / name).read_text(encoding="utf-8")) - words
        words |= lines
    assert words - set(tokens) - WORDS - TESTKIT == set(), "in the code, not in CLI.md § Tokens"
    assert set(tokens) - words == set(), "in CLI.md § Tokens, not in the code"
    assert (WORDS | TESTKIT) - words == set(), "a word that left the code"
    assert not (set(tokens) & WORDS or set(tokens) & TESTKIT or WORDS & TESTKIT)


def test_no_token_is_composed() -> None:
    assert {name: lines for name, source in modules().items() if (lines := composed(source))} == {}


def test_every_relayed_token_has_a_known_source() -> None:
    found = set().union(*(relayed(name, source) for name, source in modules().items()))
    assert found - set(RELAYS) == set(), "name in RELAYS the module that makes the token"
    assert set(RELAYS) - found == set(), "a relay that left the code"
    assert set().union(*RELAYS.values()) <= set(modules()) | {"atc_testkit"}


def test_the_testkits_tokens_are_the_testkits() -> None:
    words = set().union(*(scanned(path.read_text(encoding="utf-8")) for path in TESTKIT_PACKAGE.rglob("*.py")))
    assert TESTKIT <= words


def test_the_scan_sees_each_form() -> None:
    source = '"""DOC_STRING"""\nA = "WHOLE"\nB = f"text {A} with_an INNER_ONE, {A}"\nC = "FIRST: text and LATER"\nD = "Go"\n'
    assert scanned(source) == {"WHOLE", "INNER_ONE", "FIRST"}
    assert composed('a = f"ENTRY_{state}"\nb = f"{state} ENTRY_ONE {state}"\n') == [1]
    made = 'Refusal("A_B", x)\nstop(exc.token)\nRefused("A" if x else "B")\nRefused(t if x else "B")\nother(name)\n'
    assert relayed("m", made) == {("m", "exc.token"), ("m", "t if x else 'B'")}
