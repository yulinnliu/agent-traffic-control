#!/usr/bin/env python3
"""Task records and the operations of `atc task create|update|list|resume` (docs/TASKS.md); `task_command.py` is their
command line.

`create` makes the worktree, the branch, the record and its commit in one step; every later command takes the
task ID and finds the task's worktree from its record's `branch`. `check` is `atc-maintain task check`.
"""

from __future__ import annotations

import argparse
import json
import os
import posixpath
import re
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator

import cli_conventions
from cli_conventions import Refusal
import git_preflight as gp
import managed_worktree as hw
import task_section
import workspace_files

ROOT = Path(__file__).resolve().parents[5]
SCHEMA = Path(__file__).resolve().parents[1] / "schemas" / "task.schema.json"  # packaged copy of shared/policies/schemas
TASKS_DIR = ".atc/tasks"
DESIGN_DIR = "docs/design"
MAIN = "main"
TESTS = ("none", "standard", "strict")
STATUSES = ("open", "integrated", "closed", "abandoned", "bound", "unknown")
FINISHED = ("closed", "abandoned")
TITLE_WIDTH = 60
REMOTE_URL = re.compile(r"^(?:[a-z][a-z0-9+.-]*://[^/]+/|[^/@:]+@[^/:]+:)(?:.*/)?([^/]+/[^/]+?)(?:\.git)?/?$")
REPOSITORY_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY")
RECORD_ID = re.compile(r"^(?P<prefix>[A-Z][A-Z0-9]{1,7})-[0-9]{4}$")
NO_TESTKIT_DECISION = "tests: none, the repository declares no [tool.atc-testkit]"
TESTKIT_TABLE = re.compile(r"^\s*\[tool\.atc-testkit[\].]", re.MULTILINE)
TEST_DIR_DEPTH = 2


def _env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in REPOSITORY_ENV}
    env["GIT_OPTIONAL_LOCKS"] = "0"
    return env


def git(repo: Path, *args: str, check: bool = True, env: dict[str, str] | None = None,
        input: str | None = None) -> subprocess.CompletedProcess:
    full_env = {**_env(), **(env or {})}
    run = gp.run_git(repo, args, full_env, lambda: subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, input=input, encoding="utf-8",
        errors="replace", env=full_env, check=False), flavor="task_records", input=input)
    if check and run.returncode != 0:
        raise Refusal("GIT_FAILED", f"git {' '.join(args)} in {repo}: {(run.stderr or '').strip()}",
                      "fix what Git's message names, then run it again", cli_conventions.ERROR)
    return run


# check

def validator() -> Draft202012Validator:
    """The record schema, itself checked against Draft 2020-12 so a broken schema fails every check."""
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def record_problems(name: str, text: str, prefix: str | None, schema: Draft202012Validator) -> list[str]:
    """Problems of one record file ``name`` holding ``text``; ``prefix`` is the declared one, if valid."""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        return [f"invalid-yaml: {name}: {str(exc).splitlines()[0]}"]
    problems = []
    for error in sorted(schema.iter_errors(data), key=lambda e: [str(p) for p in e.absolute_path]):
        where = "/".join(str(p) for p in error.absolute_path) or "<root>"
        problems.append(f"schema-violation: {name}: {where}: {error.message}")
    task_id = data.get("task_id") if isinstance(data, dict) else None
    if isinstance(task_id, str):
        if task_id != name.removesuffix(".yaml"):
            problems.append(f"id-mismatch: {name}: task_id {task_id} differs from the file name")
        if prefix and not task_id.startswith(f"{prefix}-"):
            problems.append(f"id-mismatch: {name}: task_id {task_id} lacks the declared prefix {prefix}")
    if isinstance(data, dict) and data.get("tests") == "none" and not data.get("decisions"):
        problems.append(f"tests-none-undecided: {name}: tests is none but the record has no decision line; "
                        "tests none needs the Owner's decision")
    return problems


def declared_prefix(repo: Path) -> str | None:
    """The prefix `AGENTS.md` in ``repo`` declares; ``""`` for a section without a prefix line."""
    agents = repo / "AGENTS.md"
    return task_section.prefix(agents.read_text(encoding="utf-8")) if agents.is_file() else None


def main_prefix(repo: Path, main: str = MAIN) -> str | None:
    """The prefix `AGENTS.md` on ``main`` of ``repo`` declares, if any."""
    shown = git(repo, "show", f"refs/heads/{main}:AGENTS.md", check=False)
    return task_section.prefix(shown.stdout) or None if shown.returncode == 0 else None


def main_removes_closed(repo: Path, main: str = MAIN) -> bool:
    """Whether `AGENTS.md` on ``main`` of ``repo`` declares `Closed records: removed` (docs/TASKS.md § Closed records)."""
    shown = git(repo, "show", f"refs/heads/{main}:AGENTS.md", check=False)
    return shown.returncode == 0 and task_section.removes_closed(shown.stdout)


def declaring(ws, prefix: str) -> tuple[list, list[Refusal]]:
    """The repositories whose `AGENTS.md` on ``main`` declares ``prefix``, and the problem of each one that cannot be
    read (`managed_worktree.repositories`)."""
    listed = hw.repositories(ws)
    return ([p for p, problem in listed if problem is None and main_prefix(Path(p.repo)) == prefix],
            [problem for _, problem in listed if problem is not None])


def prefix_problem(declared: str | None) -> str | None:
    if declared == "":
        return f"no-prefix-line: AGENTS.md '{task_section.HEADING}' has no 'Task prefix: <PREFIX>' line"
    if declared is not None and not task_section.PREFIX_FORM.match(declared):
        return (f"invalid-prefix: AGENTS.md declares task prefix {declared!r}; a prefix is an uppercase letter "
                "followed by 1 to 7 uppercase letters or digits")
    return None


def problems(repo: Path) -> list[str]:
    """Problems of the declaration and the records in the working tree of ``repo``."""
    directory = repo / TASKS_DIR
    files = sorted(directory.glob("*.yaml")) if directory.is_dir() else []
    return _problems(declared_prefix(repo), [(path.name, path.read_bytes()) for path in files])


def tree_problems(repo: Path, tree: str) -> list[str]:
    """Problems of the declaration and the records in ``tree`` of ``repo``, the check `problems` makes of a
    checkout of it."""
    agents = git(repo, "cat-file", "-p", f"{tree}:AGENTS.md", check=False)
    declared = task_section.prefix(agents.stdout) if agents.returncode == 0 else None
    listed = git(repo, "ls-tree", "-z", tree, "--", f"{TASKS_DIR}/").stdout
    entries = []
    for line in filter(None, listed.split("\0")):
        meta, _, path = line.partition("\t")
        name = path.rsplit("/", 1)[-1]
        if meta.split()[1] == "blob" and name.endswith(".yaml"):
            entries.append((name, meta.split()[2]))
    entries.sort()
    blobs = read_blob_bytes(repo, [sha for _, sha in entries])
    return _problems(declared, [(name, blobs.get(sha, b"")) for name, sha in entries])


def _problems(declared: str | None, files: list[tuple[str, bytes]]) -> list[str]:
    """Problems of the declared prefix ``declared`` and the record ``files`` as (name, content) pairs."""
    found = [p for p in (prefix_problem(declared),) if p]
    if files and declared is None:
        found.append(f"no-declaration: {TASKS_DIR}/ holds {len(files)} record(s) but AGENTS.md has no "
                     f"'{task_section.HEADING}' section")
    valid_prefix = None if prefix_problem(declared) else declared
    schema = validator()
    for name, content in files:
        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError as exc:
            found.append(f"invalid-yaml: {name}: not UTF-8 ({exc.reason})")
            continue
        found.extend(record_problems(name, text, valid_prefix, schema))
    return found


# places

def toplevel(directory: Path) -> Path | None:
    run = git(directory, "rev-parse", "--show-toplevel", check=False)
    return Path(run.stdout.strip()) if run.returncode == 0 and run.stdout.strip() else None


def project_of(ws, cwd: str, project: str | None):
    """The project ``project`` names, else the one holding ``cwd``; the root for the rest of the root checkout."""
    if project is not None:
        return hw.project(ws, project)
    found = hw.infer_project(ws, cwd)
    if found is None and hw.within(cwd, ws.root):
        found = hw.root_project(ws)
    if found is None:
        raise Refusal("UNKNOWN_PROJECT", f"{cwd} is in no registered project; registered: "
                      f"{', '.join(hw.registered(ws))}", "pass --project NAME (root for the workspace root)", cli_conventions.ERROR)
    return hw.usable(ws, found)


def project_to_open(ws, cwd: str, project: str | None):
    """The project `atc task create` opens a task in: the one ``project`` names, else the one holding ``cwd``. The
    root is no fallback here, because its repository is ATC's own in a clone, not the user's."""
    found = hw.infer_project(ws, cwd) if project is None else hw.project(ws, project)
    if found is None:
        raise Refusal("UNKNOWN_PROJECT", f"{cwd} is in no registered project; registered: "
                      f"{', '.join(hw.registered(ws))}", "pass --project NAME; root is the workspace root's own "
                      "repository", cli_conventions.ERROR)
    return hw.usable(ws, found)


def require_id(task_id: str) -> str:
    """``task_id`` when it has the form of a task ID, else TASK_INVALID."""
    if not RECORD_ID.fullmatch(task_id):
        example = task_id.upper() if RECORD_ID.fullmatch(task_id.upper()) else "TRIP-0001"
        raise Refusal("TASK_INVALID", f"{task_id!r} is not a task ID such as ATC-0008",
                      f"task IDs are upper case, a prefix and a number: {example}", cli_conventions.ERROR)
    return task_id


def project_of_task(ws, task_id: str, project: str | None = None):
    """The one repository whose `AGENTS.md` on main declares the prefix of ``task_id``; a ``project`` named beside
    the ID that is another one is refused. When none declares it and one cannot be read, that one's refusal."""
    require_id(task_id)
    found, unread = declaring(ws, RECORD_ID.fullmatch(task_id)["prefix"])
    if len(found) > 1:
        raise Refusal("UNKNOWN_TASK", f"{' and '.join(p.name for p in found)} both declare the prefix of {task_id} "
                      f"on {MAIN}", PREFIX_HINT, cli_conventions.ERROR)
    if not found and unread:
        raise Refusal(unread[0].token, f"no repository that can be read declares the prefix of {task_id}; "
                      f"{'; '.join(problem.detail for problem in unread)}", unread[0].hint, unread[0].code)
    if not found:
        raise Refusal("UNKNOWN_TASK", f"no repository declares the prefix of {task_id} on {MAIN}",
                      UNKNOWN_TASK_HINT, cli_conventions.ERROR)
    if project is not None and project != found[0].name:
        raise Refusal("PROJECT_MISMATCH", f"{task_id} is a task of {found[0].name}, not of {project}",
                      f"the ID names the project: {found[0].name}", cli_conventions.ERROR)
    return found[0]


UNKNOWN_TASK_HINT = "check the ID; every task: atc task list --all"
PREFIX_HINT = "a prefix belongs to one repository: change it in AGENTS.md of the others"


def status_hint(task_id: str) -> str:
    return f"the task's status: atc task list {task_id}"


def unknown_task(repo: Path | str, task_id: str) -> Refusal:
    return Refusal("UNKNOWN_TASK", f"no branch or tag of {repo} holds {TASKS_DIR}/{task_id}.yaml", UNKNOWN_TASK_HINT,
                   cli_conventions.ERROR)


def task_record(repo: Path, task_id: str) -> tuple[str | None, dict]:
    """The record of ``task_id`` as (branch, record): the copy on the branch it binds, else main's, else an
    archive tag's. With no copy that can be read, RECORD_INVALID names one that cannot, else UNKNOWN_TASK."""
    invalid: list[str] = []
    copies = ref_copies(repo, local_branches(repo), invalid, tags=True)
    found = copies.get(task_id)
    if not found:
        unread = [place for place in invalid if place.endswith(f":{TASKS_DIR}/{task_id}.yaml")]
        if unread:
            raise Refusal("RECORD_INVALID", f"{unread[0]} is not a YAML mapping", record_hint(task_id),
                          cli_conventions.ERROR)
        raise unknown_task(repo, task_id)
    own = next((record for ref, record in found.items() if record.get("branch") == ref), None)
    record = own or found.get(MAIN) or next(iter(found.values()))
    branch = record.get("branch")
    return (branch if isinstance(branch, str) else None), record


def worktree_of(ws, project, task_id: str) -> Path:
    """The folder of the worktree that has the branch of ``task_id``'s record checked out; NO_WORKTREE without one."""
    branch, _ = task_record(Path(project.repo), task_id)
    try:
        return Path(hw.checked_out(hw.Context(ws, project, []), branch))
    except hw.Stop as stop:
        raise hw.refusal(stop.result, task_id) from None


def test_directory(tree: Path) -> Path | None:
    """The shallowest directory of ``tree``, at most two levels down, whose `pyproject.toml` has a
    `[tool.atc-testkit]` table: where the task's tests run."""
    levels = [[tree]]
    for _ in range(TEST_DIR_DEPTH):
        levels.append([child for parent in levels[-1] if parent.is_dir() for child in sorted(parent.iterdir())
                       if child.is_dir() and not child.name.startswith((".", "_")) and child.name != "node_modules"])
    for level in levels:
        found = [d for d in level if _declares_testkit(d / "pyproject.toml")]
        if found:
            return found[0]
    return None


def _declares_testkit(path: Path) -> bool:
    try:
        return bool(TESTKIT_TABLE.search(path.read_text(encoding="utf-8")))
    except (OSError, UnicodeDecodeError):
        return False


# create

def taken_numbers(repo: Path, prefix: str) -> set[int]:
    """Numbers ``prefix`` already uses: records and names on every local and remote-tracking branch and tag,
    every record path in main's history, the task worktrees, and the integration records."""
    pattern = re.compile(rf"(?<![A-Z0-9]){re.escape(prefix)}-(\d{{4}})(?!\d)")
    stems: list[str] = []
    refs = git(repo, "for-each-ref", "--format=%(refname)", "refs/heads", "refs/remotes", "refs/tags").stdout.split()
    for ref in refs:
        stems.append(ref)
        if ref.startswith(("refs/heads/", "refs/remotes/", "refs/tags/archive/")):
            listing = git(repo, "ls-tree", "--name-only", ref, f"{TASKS_DIR}/", check=False).stdout
            stems += [Path(line).name.removesuffix(".yaml") for line in listing.splitlines() if line.endswith(".yaml")]
    history = git(repo, "log", "--format=", "--name-only", f"refs/heads/{MAIN}", "--", f"{TASKS_DIR}/", check=False)
    stems += [Path(line).name.removesuffix(".yaml") for line in history.stdout.splitlines() if line.endswith(".yaml")]
    stems += worktree_names(repo)
    stems += [r["task"] for r in gp.read_integrations(repo) if isinstance(r.get("task"), str)]
    return {int(m.group(1)) for stem in stems for m in pattern.finditer(stem)}


def worktree_names(repo: Path) -> list[str]:
    """The branch of every worktree and the directory name of every linked one; a path's parent directories,
    such as a test's temporary root named after a task, are never read."""
    names: list[str] = []
    for entry in git(repo, "worktree", "list", "--porcelain").stdout.split("\n\n")[1:]:
        for line in entry.splitlines():
            if line.startswith("worktree "):
                names.append(Path(line.removeprefix("worktree ")).name)
            elif line.startswith("branch "):
                names.append(line.removeprefix("branch "))
    return names


def repository_identity(repo: Path) -> dict[str, str]:
    url = git(repo, "remote", "get-url", "origin", check=False).stdout.strip()
    if not url:
        return {"repository": repo.name, "repository_identity_status": "no origin remote; local repository name"}
    match = REMOTE_URL.match(url)
    if match:
        return {"repository": match.group(1)}
    return {"repository": repo.name, "repository_identity_status": f"origin {url} names no <owner>/<repo>; local repository name"}


def bound_governance(name: str, root: Path, worktree: Path) -> tuple[str, str]:
    """The governance (source, revision) a new task of ``name`` binds: the root's `main`, or a project's lock."""
    if name == "root":
        return workspace_files.governance_source(root), git(root, "rev-parse", f"refs/heads/{MAIN}").stdout.strip()
    lock_path = worktree / workspace_files.ATC_LOCK
    try:
        lock = workspace_files.read_lock(worktree)
    except (OSError, ValueError) as exc:
        raise Refusal("NO_GOVERNANCE_BINDING", f"{lock_path}: {exc}", "atc sync") from None
    if lock is None:
        raise Refusal("NO_GOVERNANCE_BINDING", f"{lock_path} is missing", "atc sync")
    return lock["source"], lock["revision"]


def record_hint(task_id: str) -> str:
    return f"correct the record on its branch: atc task update {task_id}, or edit the file and commit"


FILE_HINT = "give --file a UTF-8 Markdown file: # title, ## Scope, ## Decisions, ## Tests"


def dump(record: dict, prefix: str | None) -> str:
    """``record`` as YAML, refused unless it passes the record check."""
    text = yaml.safe_dump(record, sort_keys=False, allow_unicode=True, width=1000)
    if found := record_problems(f"{record['task_id']}.yaml", text, prefix, validator()):
        raise Refusal("RECORD_INVALID", "; ".join(found), record_hint(record["task_id"]), cli_conventions.ERROR)
    return text


def read_task_file(path: Path) -> dict:
    """The fields a Markdown task file gives: `# title`, `## Scope` text, `## Decisions` list items and
    `## Tests` level."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise Refusal("FILE_UNREADABLE", f"{path}: {exc}", FILE_HINT, cli_conventions.ERROR) from None
    fields: dict = {}
    section, body = None, {"scope": [], "decisions": [], "tests": []}
    for line in text.splitlines():
        if line.startswith("# ") and "title" not in fields:
            fields["title"] = line[2:].strip()
            section = None
        elif line.startswith("## "):
            heading = line[3:].strip().lower()
            section = heading if heading in body else None
        elif section == "decisions":
            item = re.match(r"^\s*(?:[-*]|\d+[.)])\s+(.*)$", line)
            if item:
                body["decisions"].append(item.group(1).strip())
            elif line.strip() and body["decisions"]:
                body["decisions"][-1] += " " + line.strip()
        elif section is not None:
            body[section].append(line)
    scope = " ".join(" ".join(body["scope"]).split())
    tests = " ".join(body["tests"]).split()
    if scope:
        fields["scope"] = scope
    if body["decisions"]:
        fields["decisions"] = body["decisions"]
    if tests:
        if tests[0] not in TESTS:
            raise Refusal("FILE_INVALID", f"{path}: ## Tests is {tests[0]!r}, not one of {', '.join(TESTS)}",
                          FILE_HINT, cli_conventions.ERROR)
        fields["tests"] = tests[0]
    return fields


def check_tests_level(level: str, decisions: list, testkit: bool, task: str | None = None,
                      brief: Path | None = None) -> None:
    """A project with the testkit takes every level, `none` only with a decision line; one without takes none.
    ``task`` is the one updated, None for one not created yet; ``brief`` is the `--file` whose `## Tests` gave
    ``level``."""
    if not testkit and level != "none":
        source = f"; the brief's ## Tests names {level} ({brief})" if brief is not None else ""
        raise Refusal("TESTS_UNAVAILABLE", f"the project has no [tool.atc-testkit]; its tasks take tests: none{source}",
                      "remove the brief's ## Tests section or set it to none" if brief is not None
                      else "pass --tests none")
    if testkit and level == "none" and not decisions:
        raise Refusal("TESTS_NONE_UNDECIDED", "tests: none needs the Owner's decision line in the record",
                      f"add it: atc task update {task} --tests none --decision \"<the Owner's words>\"" if task else
                      "put the Owner's words under ## Decisions in a file and pass it with --file")


def create(root: Path, environ: dict[str, str], cwd: str, title: str | None, scope: str | None,
           tests: str | None, file: Path | None, project: str | None, fields: dict) -> tuple[str, Path]:
    """The ID and worktree of a new task; ``fields`` is what ``file`` gives (`read_task_file`), and it or ``title``
    holds the title."""
    title = title or fields["title"]
    scope = scope or fields.get("scope") or title
    decisions = fields.get("decisions", [])
    ws = hw.workspace(root)
    target = project_to_open(ws, cwd, project)
    repo = Path(target.repo)
    harness = hw.detect_harness(environ)
    if harness is None:
        signs = hw.harness_signs(environ)
        if signs:
            named = ", ".join(f"{names[0]} ({name})" for name, names in signs.items())
            raise Refusal("HARNESS_UNKNOWN", f"the environment names several harnesses: {named}",
                          "a session started inside another tool's session carries both; start it from your own "
                          "terminal")
        raise Refusal("HARNESS_UNKNOWN", "the environment names no harness: none of CLAUDECODE, CODEX_*, DSH_* is set",
                      "run it from the Claude Code, Codex or dsh session that works on the task")
    prefix = main_prefix(repo)
    if prefix is None:
        raise Refusal("NO_DECLARATION", f"AGENTS.md on {MAIN} of {target.name} declares no task prefix",
                      f"add a '{task_section.HEADING}' section with 'Task prefix: <PREFIX>'")
    if problem := prefix_problem(prefix):
        raise Refusal("NO_DECLARATION", problem, f"declare a valid prefix in AGENTS.md on {MAIN} of {target.name}")
    if others := [p.name for p in declaring(ws, prefix)[0] if p.name != target.name]:
        raise Refusal("NO_DECLARATION", f"{' and '.join(others)} declares {prefix} too", PREFIX_HINT)
    testkit = test_directory(repo) is not None
    level = tests or fields.get("tests") or ("standard" if testkit else "none")
    check_tests_level(level, decisions, testkit, brief=file if not tests and "tests" in fields else None)
    if not testkit and not decisions:
        decisions = [NO_TESTKIT_DECISION]
    numbers = taken_numbers(repo, prefix)
    number = max(numbers, default=0) + 1
    if number > 9999:
        raise Refusal("TASK_IDS_EXHAUSTED", f"{prefix} has used every four-digit number",
                      f"declare a new task prefix in AGENTS.md on {MAIN}")
    task_id = f"{prefix}-{number:04d}"
    try:
        ctx = hw.Context(ws, target, hw.external_roots(ws, environ, os.path.expanduser("~")))
        made = hw.create(ctx, harness, task_id)
    except hw.Stop as stop:
        made = stop.result
    if made.code != "OK":
        raise hw.refusal(made, task_id)
    worktree = Path(made.target)
    try:
        removed = finished_on_main(repo) if main_removes_closed(repo) else []
        message = f"chore(tasks): open {task_id}, {title}"
        if removed:
            message += f"\n\nRemoves the records of closed tasks: {', '.join(removed)}"
        source, revision = bound_governance(target.name, root, worktree)
        record = {"task_id": task_id, "title": title, **repository_identity(repo), "base_sha": made.evidence["base"],
                  "scope": scope, "tests": level, "governance_source": source, "governance_revision": revision,
                  "branch": made.evidence["branch"],
                  "authority": {"edit": True, "commit": True, "push_topic": False, "integrate_main": False,
                                "push_main": False, "deploy": False}}
        if decisions:
            record["decisions"] = decisions
        commit_record(worktree, task_id, dump(record, prefix), message, closed_paths(repo, removed))
    except Refusal:
        discard(repo, worktree, made.evidence["branch"])
        raise
    return task_id, worktree


def discard(repo: Path, worktree: Path, branch: str) -> None:
    """Undo a worktree `create` made this run, when writing its record failed."""
    git(repo, "worktree", "unlock", str(worktree), check=False)
    git(repo, "worktree", "remove", "--force", str(worktree), check=False)
    git(repo, "branch", "-D", branch, check=False)


def task_files(task_id: str) -> tuple[str, str]:
    """The paths of a task's record and design, which leave the tree together (docs/TASKS.md § Closed records)."""
    return f"{TASKS_DIR}/{task_id}.yaml", f"{DESIGN_DIR}/{task_id}.md"


def task_of_file(path: str) -> str | None:
    """The ID of the task whose record or design ``path`` is by its name, or None."""
    task_id = posixpath.splitext(posixpath.basename(path))[0]
    return task_id if RECORD_ID.fullmatch(task_id) and path in task_files(task_id) else None


def closed_paths(repo: Path, task_ids: list[str]) -> list[str]:
    """The record and, where main tracks it, the design of each of ``task_ids``."""
    if not task_ids:
        return []
    designs = set(git(repo, "ls-tree", "--name-only", f"refs/heads/{MAIN}", f"{DESIGN_DIR}/").stdout.splitlines())
    paths = []
    for task_id in task_ids:
        record, design = task_files(task_id)
        paths.append(record)
        if design in designs:
            paths.append(design)
    return paths


def commit_record(worktree: Path, task_id: str, text: str, message: str, remove: list[str] | tuple = ()) -> None:
    path = worktree / TASKS_DIR / f"{task_id}.yaml"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        relative = f"{TASKS_DIR}/{task_id}.yaml"
        git(worktree, "add", "--", relative)
        if remove:
            git(worktree, "rm", "--quiet", "--", *remove)
        git(worktree, "commit", "--quiet", "-m", message, "--", relative, *remove)
    except OSError as exc:
        raise Refusal("WRITE_FAILED", f"{path}: {exc}", "make the path the line names writable, then run it again", cli_conventions.ERROR) from None


# update

def update_words(changed: list[str], added: int) -> str:
    """The changed fields as the text line and the commit subject name them: `title, decisions +1`."""
    return ", ".join(f"decisions +{added}" if name == "decisions" else name for name in changed)


def update(root: Path, environ: dict[str, str], task_id: str, title: str | None, scope: str | None,
           tests: str | None, decisions: list[str], file: Path | None) -> tuple[list[str], int]:
    """Apply the changes to the record in the task's worktree in one commit; the changed field names, and how many
    decisions it added."""
    fields = read_task_file(file) if file is not None else {}
    ws = hw.workspace(root)
    target = project_of_task(ws, task_id)
    repo = Path(target.repo)
    worktree = worktree_of(ws, target, task_id)
    path = worktree / TASKS_DIR / f"{task_id}.yaml"
    relative = f"{TASKS_DIR}/{task_id}.yaml"
    if git(worktree, "status", "--porcelain", "--", relative).stdout.strip():
        raise Refusal("RECORD_DIRTY", f"{relative} has uncommitted changes in the task's worktree",
                      "commit or discard them, then run it again")
    record = yaml.safe_load(path.read_text(encoding="utf-8"))
    changed: list[str] = []
    new_title = title or fields.get("title")
    if new_title and new_title != record.get("title"):
        record["title"], changed = new_title, [*changed, "title"]
    added = [*fields.get("decisions", []), *decisions]
    new_scope = scope or fields.get("scope")
    if new_scope and new_scope != record.get("scope"):
        added.insert(0, f"Scope before this update: {record.get('scope')}")
        record["scope"], changed = new_scope, [*changed, "scope"]
    if added:
        record["decisions"] = [*record.get("decisions", []), *added]
        changed.append("decisions")
    new_tests = tests or fields.get("tests")
    if new_tests and new_tests != record.get("tests"):
        record["tests"], changed = new_tests, [*changed, "tests"]
    if new_tests:
        check_tests_level(new_tests, record.get("decisions", []), test_directory(worktree) is not None,
                          task_id, brief=file if not tests and "tests" in fields else None)
    if not changed:
        raise Refusal("NOTHING_TO_UPDATE", f"the options change nothing in the record of {task_id}",
                      "pass --title, --scope, --tests, --decision or --file")
    record = {**{k: record[k] for k in ("task_id", "title") if k in record}, **record}
    try:
        commit_record(worktree, task_id, dump(record, main_prefix(repo)),
                      f"chore(tasks): update {task_id}, {update_words(changed, len(added))}")
    except Refusal as refusal:
        # The record held no uncommitted edit (RECORD_DIRTY above), so HEAD's copy is the state before the run.
        if git(worktree, "restore", "--source=HEAD", "--staged", "--worktree", "--", relative,
               check=False).returncode:
            refusal.detail += "; the changed record is left in the worktree"
        raise
    return changed, len(added)


# list

def local_branches(repo: Path) -> list[str]:
    return git(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads").stdout.split()


def read_blobs(repo: Path, shas: list[str]) -> dict[str, str]:
    """Blob contents by SHA through one `git cat-file --batch`."""
    return {sha: data.decode("utf-8", "replace") for sha, data in read_blob_bytes(repo, shas).items()}


def read_blob_bytes(repo: Path, shas: list[str]) -> dict[str, bytes]:
    """Raw blob contents by SHA through one `git cat-file --batch`."""
    if not shas:
        return {}
    run = subprocess.run(["git", "-C", str(repo), "cat-file", "--batch"], input="".join(f"{s}\n" for s in shas).encode(),
                         capture_output=True, env=_env(), check=False)
    data, position, blobs = run.stdout, 0, {}
    for sha in shas:
        end = data.find(b"\n", position)
        if end < 0:
            break
        header = data[position:end].decode("ascii", "replace").split()
        if len(header) < 3:
            position = end + 1
            continue
        size = int(header[2])
        blobs[sha] = data[end + 1:end + 1 + size]
        position = end + 1 + size + 1
    return blobs


def ref_copies(repo: Path, branches: list[str], invalid: list[str] | None = None,
               tags: bool = False) -> dict[str, dict[str, dict]]:
    """``{task_id: {ref: record}}`` for every record file on ``branches`` (and, with ``tags``, on the archive
    tags, keyed `archive/<ID>`); unparsable files are skipped and reported."""
    refs = [(branch, f"refs/heads/{branch}") for branch in branches]
    if tags:
        refs += [(name.removeprefix("refs/tags/"), name) for name in
                 git(repo, "for-each-ref", "--format=%(refname)", "refs/tags/archive").stdout.split()]
    entries = []
    for label, ref in refs:
        listing = git(repo, "ls-tree", ref, f"{TASKS_DIR}/", check=False).stdout
        for line in listing.splitlines():
            meta, _, path = line.partition("\t")
            parts = meta.split()
            if len(parts) == 3 and parts[1] == "blob" and path.endswith(".yaml"):
                entries.append((label, Path(path).stem, parts[2], path))
    blobs = read_blobs(repo, sorted({sha for _, _, sha, _ in entries}))
    copies: dict[str, dict[str, dict]] = {}
    for label, stem, sha, path in entries:
        try:
            data = yaml.safe_load(blobs.get(sha, ""))
        except yaml.YAMLError:
            data = None
        if not isinstance(data, dict):
            if invalid is not None:
                invalid.append(f"{label}:{path}")
            continue
        copies.setdefault(stem, {})[label] = data
    return copies


def ahead(repo: Path, branch: str) -> bool:
    run = git(repo, "rev-list", "--count", f"refs/heads/{MAIN}..refs/heads/{branch}", check=False)
    return run.returncode == 0 and run.stdout.strip() not in ("", "0")


def on_main(repo: Path, sha: str) -> bool:
    return git(repo, "merge-base", "--is-ancestor", sha, f"refs/heads/{MAIN}", check=False).returncode == 0


def status(repo: Path, task_id: str, main_copy: dict | None, branch: str | None, branches: set[str],
           archived: bool, integrations: list[dict]) -> str:
    """`docs/TASKS.md` § Status, rows tried in order."""
    present = branch in branches
    if present and ahead(repo, branch):
        return "open"
    own = [r for r in integrations if r.get("task") == task_id]
    if any(not r.get("records_only") and on_main(repo, r["candidate_sha"]) for r in own):
        return "integrated" if present else "closed"
    if main_copy is not None and own and all(r.get("records_only") for r in own):
        return "bound"
    if archived and not present:
        return "abandoned"
    return "unknown"


def finished_on_main(repo: Path, only: str | None = None) -> list[str]:
    """The sorted IDs whose record is on main and whose status is `closed` or `abandoned` (docs/TASKS.md § Closed
    records); with ``only``, that one ID or none."""
    branches = local_branches(repo)
    integrations = gp.read_integrations(repo)
    found = []
    for task_id, copies in sorted(ref_copies(repo, branches, tags=True).items()):
        main_copy = copies.get(MAIN)
        if main_copy is None or (only is not None and task_id != only):
            continue
        own = next((record for ref, record in copies.items() if record.get("branch") == ref), None)
        branch = (own or main_copy).get("branch")
        branch = branch if isinstance(branch, str) else None
        if status(repo, task_id, main_copy, branch, set(branches), f"archive/{task_id}" in copies,
                  integrations) in FINISHED:
            found.append(task_id)
    return found


def is_finished(repo: Path, task_id: str) -> bool:
    """Whether ``task_id``'s record is on main and its status is `closed` or `abandoned`."""
    return bool(finished_on_main(repo, task_id))


def tasks(name: str, repo: Path) -> list[dict]:
    branches = local_branches(repo)
    integrations = gp.read_integrations(repo)
    invalid: list[str] = []
    rows = []
    for task_id, copies in sorted(ref_copies(repo, branches, invalid, tags=True).items()):
        main_copy = copies.get(MAIN)
        own = next((record for ref, record in copies.items() if record.get("branch") == ref), None)
        detail = own or main_copy or next(iter(copies.values()))
        branch = detail.get("branch") if isinstance(detail.get("branch"), str) else None
        bound = {c["branch"] for c in copies.values() if isinstance(c.get("branch"), str)}
        title = detail.get("title") or detail.get("scope")
        rows.append({
            "project": name,
            "task_id": task_id,
            "status": status(repo, task_id, main_copy, branch, set(branches), f"archive/{task_id}" in copies,
                             integrations),
            "branch": branch,
            "title": title if isinstance(title, str) else "",
            "tests": detail.get("tests") if detail.get("tests") in TESTS else None,
            "conflict": len(bound) > 1,
        })
    if invalid:
        print(f"WARNING RECORD_INVALID {name}: {len(invalid)} record(s) are not a YAML mapping", file=sys.stderr)
    return rows


OVERLAP_SHOWN = 5
# The ledger is each clone's own, so a fresh clone has no integration of a task whose record is still on `main`.
UNKNOWN_MEANS = ("unknown: this clone records no integration of that task that is on main, "
                 "such as one run on another machine")


def changed_files(repo: Path, branch: str) -> set[str]:
    """The paths ``branch`` changes since its merge base with main, task records and designs left out."""
    run = git(repo, "diff", "--name-only", f"refs/heads/{MAIN}...refs/heads/{branch}", check=False)
    return {path for path in run.stdout.splitlines()
            if path and not path.startswith((f"{TASKS_DIR}/", f"{DESIGN_DIR}/"))}


def overlaps(repos: dict[str, Path], rows: list[dict]) -> list[dict]:
    """The files each pair of open tasks of one repository both change."""
    found = []
    for name, repo in repos.items():
        open_rows = sorted((row for row in rows if row["project"] == name and row["status"] == "open" and row["branch"]),
                           key=lambda row: row["task_id"])
        files = {row["task_id"]: changed_files(repo, row["branch"]) for row in open_rows}
        for index, left in enumerate(open_rows):
            for right in open_rows[index + 1:]:
                shared = sorted(files[left["task_id"]] & files[right["task_id"]])
                if shared:
                    found.append({"project": name, "task_ids": [left["task_id"], right["task_id"]], "files": shared})
    return found


def render(rows: list[dict], with_project: bool, found: list[dict]) -> list[str]:
    lines = []
    for row in rows:
        title = " ".join(row["title"].split())
        cells = [row["project"]] if with_project else []
        cells += [row["task_id"], row["status"], row["branch"] or "-", title[:TITLE_WIDTH]]
        lines.append("  ".join(cells) + ("  CONFLICT" if row["conflict"] else ""))
        lines += [f"    {detail}" for detail in row.get("worktree", [])]
    if any(row["status"] == "unknown" for row in rows):
        lines.append(UNKNOWN_MEANS)
    for entry in found:
        files = entry["files"]
        more = f" (+{len(files) - OVERLAP_SHOWN})" if len(files) > OVERLAP_SHOWN else ""
        lines.append(f"OVERLAP {' '.join(entry['task_ids'])}: {len(files)} files: {', '.join(files[:OVERLAP_SHOWN])}{more}")
    return lines or ["no tasks"]


# resume

def resume(root: Path, environ: dict[str, str], task_id: str) -> tuple[Path, int]:
    """The absolute path of the task's worktree, and how many commits `main` is ahead of its branch."""
    ws = hw.workspace(root)
    target = project_of_task(ws, task_id)
    branch, _ = task_record(Path(target.repo), task_id)
    try:
        result = hw.resume(hw.context(root, environ, target.name), branch)
    except hw.Stop as stop:
        result = stop.result
    if result.code != "OK":
        raise hw.refusal(replace(result, target=hw.display_target(result.target, ws)), task_id)
    return Path(result.target), result.evidence["behind_main"]


# check (atc-maintain task check)

def check_main(argv: list[str] | None = None, cwd: str | None = None) -> int:
    parser = argparse.ArgumentParser(prog="atc-maintain task check", allow_abbrev=False, **cli_conventions.form(
        "Check the records and the task declaration in a working tree, one problem per line.",
        exit="0 no problem; 1 problems found; 2 ERROR", see="docs/TASKS.md § Record"))
    parser.add_argument("directory", nargs="?", type=Path, metavar="DIR",
                        help="the working tree (default: the one holding the working directory)")
    cli_conventions.add_json(parser)
    args = parser.parse_args(argv)
    cwd = cwd or os.getcwd()
    directory = args.directory or toplevel(Path(cwd)) or Path(cwd)
    found = problems(directory)
    if args.json:
        print(json.dumps({"verdict": "PROBLEMS" if found else "OK", "directory": str(directory), "problems": found},
                         indent=2))
    elif found:
        print(f"PROBLEMS {len(found)} in {directory}", *found, sep="\n")
    else:
        print(f"OK {directory}")
    return cli_conventions.STOP if found else cli_conventions.OK
