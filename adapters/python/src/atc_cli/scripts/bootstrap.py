#!/usr/bin/env python3
"""`atc init`, `atc add` and `atc remove`: set up this checkout as a workspace root and bring projects under it.

`init` writes `workspace.yaml` with this checkout as `workspace_root`, creates `projects/`, `worktrees/` and
`state/`, and prints how to put the `atc` command on PATH. `add` registers one project: clones `--url` into
`projects/NAME`, or takes the checkout there, commits what sync renders with the requested opt-in skills on its
`main` (`sync_project.run`), validates it, appends the entry to `workspace.yaml` and creates its worktree and
state directories. Every stop leaves the map as it was, and the same command continues. `remove` drops a
project's entry and its `skill_harnesses` setting and an empty `worktrees/NAME/`, and deletes nothing else.
Project-owned files are never rewritten.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import cli_conventions
import managed_worktree as hw
import validate_workspace
import sync_project
import workspace_files
from cli_conventions import Refusal

ROOT = Path(__file__).resolve().parents[5]
SCRIPTS = Path(__file__).resolve().parent
NAME = re.compile(r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$")
URL = re.compile(r"^(https?://|git@|ssh://)")
GOVERNANCE_SOURCE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+")

MAP_HEADER = """# Machine-specific root map for this checkout. Absolute paths live here and
# nowhere else; never committed. Sub-paths under `projects:` are relative to
# `workspace_root`. Repository, disposable worktrees and persistent state have
# independent lifecycles; `repo` and `state` are never nested in one another.
"""

# The block of `workspace.yaml.example`: without it the hook refuses an agent's report under `~/.atc/reports/`.
WRITE_ROOTS = """# Directories outside workspace_root an agent may write to; %VAR%, $VAR and ~
# expand when the PreToolUse hook composes its table (docs/ENFORCEMENT.md).
# Optional; workspace_root is always one.
agent_write_roots:
  - "%TEMP%"  # the temporary directory on every system
  - ~/.claude
  - ~/.atc
"""


def origin_slug(root: Path) -> str | None:
    try:
        top = subprocess.check_output(["git", "-C", str(root), "rev-parse", "--show-toplevel"], text=True, stderr=subprocess.DEVNULL).strip()
        if Path(top).resolve() != root.resolve():
            return None
        url = subprocess.check_output(["git", "-C", str(root), "remote", "get-url", "origin"], text=True, stderr=subprocess.DEVNULL).strip()
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None
    match = re.search(r"[:/]([^/:]+/[^/]+?)(\.git)?$", url)
    return match.group(1) if match else None


def is_governance_checkout(root: Path) -> bool:
    """Whether ``root`` is the top of a Git checkout carrying `atc-manifest.yaml`: the governance repository."""
    import content
    return content.holds_governance(root)


def init(root: Path, governance_source: str | None, force: bool, as_json: bool = False) -> int:
    return _printed(as_json, lambda: _init(root, governance_source, force))


def _init(root: Path, governance_source: str | None, force: bool) -> dict:
    target = root / "workspace.yaml"
    if target.exists():
        if not force:
            raise _stop("WORKSPACE_EXISTS", f"{target} exists", "this directory is a workspace already, nothing to do; "
                        "--force rewrites workspace.yaml while no project is registered")
        try:
            registered = sorted(map(str, workspace_files.read_map(target).get("projects", {})))
        except Refusal as unreadable:
            unreadable.hint = "fix workspace.yaml, or move it away and run atc init"
            raise
        if registered:
            raise _stop("PROJECTS_REGISTERED", f"{target} registers {', '.join(registered)}; --force would drop them",
                        "for each, run: atc remove NAME; or move workspace.yaml away; then run atc init again")
    source = governance_source or origin_slug(root)
    if not source:
        raise _error("GOVERNANCE_SOURCE_UNKNOWN", "cannot infer governance_source from the origin remote",
                      "pass --governance-source OWNER/REPO")
    if not GOVERNANCE_SOURCE.fullmatch(source):
        raise _error("GOVERNANCE_SOURCE_INVALID", f"{source!r} is not OWNER/REPO",
                      "pass a GitHub owner and repository name")
    # A workspace directory that is itself a checkout of the governance repository reads content from its own
    # Git objects (docs/LAYOUT.md § The manifest).
    checkout = "\ngovernance_checkout: .\n" if is_governance_checkout(root) else ""
    text = (f"{MAP_HEADER}\nversion: 1\n\ngovernance_source: {source}\n{checkout}\n"
            f"workspace_root: {root.as_posix()}\n\n{WRITE_ROOTS}\nprojects: {{}}\n")
    target.write_text(text, encoding="utf-8", newline="\n")
    for name in ("projects", "worktrees", "state"):
        (root / name).mkdir(exist_ok=True)
    print(f"INITIALIZED workspace.yaml (governance_source {source})")
    install = None
    if not shutil.which("atc"):
        import release_pin
        install = release_pin.install_command(root.resolve().as_uri(), latest_tag(root))
        print(f"  put atc on PATH, from the Owner's terminal: {install}")
    return {"verdict": "INITIALIZED", "workspace": str(root.resolve()), "governance_source": source, "install": install}


def latest_tag(root: Path) -> str:
    """The latest release tag on the checkout's main, the release a first install takes; TAG when there is none."""
    import sync_project
    tags = sync_project.merged_release_tags(root, "refs/heads/main")
    return tags[0][0] if tags else "TAG"


class ProblemsFound(Refusal):
    """The validation's refusal, with the text of each `PROBLEM` line for `--json`."""

    def __init__(self, token: str, detail: str, hint: str, problems: list[str]) -> None:
        super().__init__(token, detail, hint)
        self.problems = problems


def _stop(token: str, detail: str, hint: str) -> Refusal:
    """A refusal by the state found (shared/conformance/CLI.md § Exit codes)."""
    return Refusal(token, detail, hint)


def _error(token: str, detail: str, hint: str) -> Refusal:
    """Invalid input or a failed step (shared/conformance/CLI.md § Exit codes)."""
    return Refusal(token, detail, hint, cli_conventions.ERROR)


def _printed(as_json: bool, body: Callable[[], dict]) -> int:
    """Run one command: its human lines on stdout, or on stderr under ``as_json``, where stdout takes the result
    ``body`` returns or the refusal it raises."""
    try:
        with contextlib.redirect_stdout(sys.stderr) if as_json else contextlib.nullcontext():
            result = body()
    except Refusal as refusal:
        found = {"problems": refusal.problems} if isinstance(refusal, ProblemsFound) else {}
        return cli_conventions.refuse(refusal, as_json, **found)
    if as_json:
        print(json.dumps(result, indent=2))
    return cli_conventions.OK


def registration(root: Path, name: str) -> tuple[dict, str | None]:
    """The map entry of ``name`` and the map's text with it added, or None when it is registered already."""
    path = root / "workspace.yaml"
    projects = workspace_files.read_map(path).get("projects", {})
    entry = {"repo": f"projects/{name}", "worktrees": f"worktrees/{name}", "state": f"state/{name}-data"}
    if name in projects:
        return projects[name], None
    text = path.read_text(encoding="utf-8")
    block = f"  {name}:\n    repo:      {entry['repo']}\n    worktrees: {entry['worktrees']}\n    state:     {entry['state']}\n"
    if re.search(r"^projects:\s*\{\}\s*$", text, re.MULTILINE):
        text = re.sub(r"^projects:\s*\{\}\s*$", "projects:\n" + block.rstrip("\n"), text, flags=re.MULTILINE)
    elif re.search(r"^projects:\s*$", text, re.MULTILINE):
        lines = text.rstrip("\n").split("\n")
        top = next(i for i, line in enumerate(lines) if re.match(r"^projects:\s*$", line))
        end = _block_end(lines, top)
        text = "\n".join([*lines[:end], *block.rstrip("\n").split("\n"), *lines[end:]]) + "\n"
    else:
        text = text.rstrip("\n") + "\nprojects:\n" + block
    return entry, text


def hook_refusal(root: Path, text: str) -> Refusal | None:
    """The failure of the PreToolUse table composed from the map ``text`` before it is written, if any
    (docs/ENFORCEMENT.md § PreToolUse hook, Table)."""
    import generate_enforcement as ge
    import hook_report
    home = ge.default_home()
    result = ge.compose_result(root / "workspace.yaml", home, ge.default_atc_home(home),
                               map_bytes=text.encode("utf-8"))
    if "failure" not in result:
        return None
    failure = result["failure"]
    return hook_report.table_refusal(failure["token"], "with this project the hook table does not compose: "
                                                       f"{failure['detail']}",
                                     "fix what the line names, then run the same atc add again; workspace.yaml is "
                                     "unchanged")


def register(root: Path, name: str) -> dict:
    """Write the map, as it stands now, with ``name`` registered."""
    entry, text = registration(root, name)
    if text is not None:
        path = root / "workspace.yaml"
        path.write_text(text, encoding="utf-8", newline="\n")
        print(f"registered {name} in {path}")
    return entry


def _origin(project: Path) -> str | None:
    """The URL of the checkout's `origin`, as its configuration writes it."""
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    found = subprocess.run(["git", "-C", str(project), "config", "--get", "remote.origin.url"], capture_output=True,
                           text=True, encoding="utf-8", env=env)
    return found.stdout.strip() if found.returncode == 0 else None


def add(root: Path, name: str, url: str | None, skills: list[str], verbose: bool = False, as_json: bool = False) -> int:
    return _printed(as_json, lambda: _add(root, name, url, skills, verbose))


def _add(root: Path, name: str, url: str | None, skills: list[str], verbose: bool) -> dict:
    """A refusal after this run's clone or sync commit is PARTIAL (shared/conformance/CLI.md § Exit codes)."""
    cloned: list[str] = []
    sync_project.CHANGED.clear()
    try:
        return _added(root, name, url, skills, verbose, cloned)
    except Refusal as stopped:
        refusal = stopped
    except OSError as exc:
        refusal = _error("RUNTIME", f"{name}: {exc}", "fix what the error names, then run the same atc add again")
    raise cli_conventions.after_change(refusal, [*cloned, *sync_project.CHANGED])


def _added(root: Path, name: str, url: str | None, skills: list[str], verbose: bool, cloned: list[str]) -> dict:
    if not NAME.match(name):
        raise _error("PROJECT_NAME_INVALID", name, "use a lowercase hyphenated name")
    reserved = workspace_files.reserved_root_problem(name, f"worktrees/{name}")
    if reserved:
        raise _error("PROJECT_NAME_RESERVED", f"{name}: {reserved}", "choose another name")
    if url and not URL.match(url):
        raise _error("URL_INVALID", f"--url {url} is not a URL",
                      f"place an existing checkout at projects/{name} and run it without --url")
    # The map and the content repository first: a workspace that cannot sync gets no clone and no registration.
    _, text = registration(root, name)
    sync_project.content_repository(root)
    project = root / "projects" / name if text is not None else Path(hw.workspace(root).projects[name].repo)
    if url:
        if not project.exists():
            run = subprocess.run(["git", "clone", "--quiet", url, str(project)], capture_output=True, text=True)
            if run.returncode != 0:
                raise _error("CLONE_FAILED", f"git clone {url}: {run.stderr.strip()}", "check the URL and access")
            cloned.append("clone")
        elif not (project / ".git").exists() or _origin(project) != url:
            raise _stop("PROJECT_EXISTS", f"{project} exists", "drop --url to register it as it is")
    if text is not None and not project.exists():
        raise _stop("NOT_A_REPOSITORY", f"projects/{name} is not a git repository",
                     "clone it there, or pass --url")
    if (problem := hw.repository_problem(name, str(project))) is not None:
        raise problem
    if text is not None:
        refusal = hook_refusal(root, text)
        if refusal is not None:
            raise refusal
    try:
        with sync_project.exported_target(root, None) as target:
            return _add_from(root, name, project, skills, target, text, verbose)
    except ValueError as exc:
        raise _error("RUNTIME", f"{name}: {exc}", "the project's AGENTS.md, CLAUDE.md and .atc/ files must be UTF-8 text, "
                      "and the canonical skills valid; workspace.yaml is unchanged; then run the same atc add again")


def _add_from(root: Path, name: str, project: Path, skills: list[str], target, text: str | None, verbose: bool) -> dict:
    """Commit and validate ``project`` from the sync ``target``, then register it; ``text`` is the map with it,
    None when it is registered already."""
    for skill in skills:
        if not (validate_workspace.skills_dir(target.tree) / skill / "SKILL.md").is_file():
            raise _error("SKILL_UNKNOWN", skill, "name a skill under shared/skills/")
    folder = cli_conventions.relative(project, root)
    unchanged = f"workspace.yaml is unchanged and {folder} is kept"
    again = (f"fix what the lines above name; commit and push any change you make in {folder}, then run the same "
             "atc add again")
    tools = validate_workspace.load_skill_harnesses(root / "workspace.yaml", text)
    if code := sync_project.run("sync", [(name, project)], root, commit=True, verbose=verbose, target=target,
                                tools=tools, adopt=skills):
        raise Refusal("NOT_ADDED", f"{name}: sync stopped; {unchanged}", again, code)
    problems = validate_workspace.project_problems(root, [name], target.tree, target.repo, map_text=text)
    if problems:
        print(*(f"PROBLEM {p}" for p in problems), sep="\n")
        raise ProblemsFound("PROJECT_PROBLEMS", f"{len(problems)} found in {name}; {unchanged}", again, problems)
    entry = register(root, name)
    for key in ("worktrees", "state"):
        (root / entry[key]).mkdir(parents=True, exist_ok=True)
    print(f"ADDED {name} {folder}")
    return {"verdict": "ADDED", "project": name,
            **{key: str((root / entry[key]).resolve())
               for key in ("repo", "worktrees", "state")}}


def _block_end(lines: list[str], start: int) -> int:
    """The index after the indented block that starts at ``start``."""
    indent = len(lines[start]) - len(lines[start].lstrip())
    end = start + 1
    while end < len(lines) and (not lines[end].strip() or len(lines[end]) - len(lines[end].lstrip()) > indent):
        end += 1
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    return end


def without_entry(text: str, section: str, name: str) -> str:
    """``text`` with the entry ``name`` of the top-level mapping ``section`` removed; an emptied section reads
    `{}`."""
    lines = text.split("\n")
    top = next((i for i, line in enumerate(lines) if re.match(rf"^{re.escape(section)}:\s*$", line)), None)
    if top is None:
        return text
    end = _block_end(lines, top)
    children = [line for line in lines[top + 1:end] if line.strip() and not line.lstrip().startswith("#")]
    if not children:
        return text
    indent = children[0][:len(children[0]) - len(children[0].lstrip())]
    # Only a direct child of the section: a nested key such as a project's own `repo:` is never the entry.
    entry = next((i for i in range(top + 1, end) if re.match(rf"^{indent}{re.escape(name)}:(\s|$)", lines[i])), None)
    if entry is None:
        return text
    del lines[entry:_block_end(lines, entry)]
    if not any(line.strip() and not line.lstrip().startswith("#") for line in lines[top + 1:_block_end(lines, top)]):
        lines[top] = f"{section}: {{}}"
    return "\n".join(lines)


def remove(root: Path, name: str, check: bool, answer=input, as_json: bool = False, yes: bool = False) -> int:
    """Under ``as_json`` the list and the question go to stderr; the answer is read as without it."""
    return _printed(as_json, lambda: _remove(root, name, check, (lambda _prompt: "y") if yes else answer))


def _remove(root: Path, name: str, check: bool, answer) -> dict:
    path = root / "workspace.yaml"
    projects = workspace_files.read_map(path).get("projects", {})
    if name not in projects:
        raise workspace_files.unknown_project(name, sorted(projects))
    entry = projects[name] if isinstance(projects[name], dict) else {}
    worktrees = root / entry.get("worktrees", f"worktrees/{name}")
    held = sorted(child.name for child in worktrees.iterdir()) if worktrees.is_dir() else []
    if held:
        raise _stop("WORKTREES_PRESENT", f"{worktrees.relative_to(root).as_posix()}/ holds {', '.join(held)}",
                     f"close each task first: atc task close ID (atc task list --project {name} -v)")
    text = path.read_text(encoding="utf-8")
    harnesses = validate_workspace.SKILL_HARNESSES
    changed = without_entry(without_entry(text, "projects", name), harnesses, name)
    selected = without_entry(text, harnesses, name) != text
    result = {"project": name, "drops": [f"projects.{name}", *([f"{harnesses}.{name}"] if selected else [])],
              "removes": [str(worktrees.resolve())] if worktrees.is_dir() else [],
              "keeps": [str((root / entry[key]).resolve()) for key in ("repo", "state") if entry.get(key)]}
    lines = [f"  drop projects.{name} from workspace.yaml",
             *([f"  drop {harnesses}.{name}"] if selected else []),
             *([f"  remove the empty {worktrees.relative_to(root).as_posix()}/"] if worktrees.is_dir() else []),
             *(f"  keep {entry[key]}" for key in ("repo", "state") if entry.get(key)),
             "  keep the project's ATC-managed files and .atc/tasks"]
    if check:
        print(f"CHECK remove {name}", *lines, sep="\n")
        return {"verdict": "CHECK", **result}
    print(*lines, sep="\n")
    try:
        reply = answer(f"remove {name}? [y/N] ")
    except EOFError:
        reply = ""
    if reply.strip().lower() not in ("y", "yes"):
        raise _stop("DECLINED", f"{name} was not removed", f"run atc remove {name} again and answer y")
    path.write_text(changed, encoding="utf-8", newline="\n")
    if worktrees.is_dir():
        worktrees.rmdir()
    print(f"REMOVED {name}")
    return {"verdict": "REMOVED", **result}


def build_parser(command: str) -> argparse.ArgumentParser:
    see = "README.md § Installation"
    if command == "init":
        parser = argparse.ArgumentParser(prog="atc init", allow_abbrev=False, **cli_conventions.form(
            "Write workspace.yaml with this checkout as workspace_root and create projects/, worktrees/ and state/.",
            exit="0 written; 1 workspace.yaml exists (without --force) or registers a project; 2 ERROR", see=see))
        parser.add_argument("--governance-source", metavar="OWNER/REPO",
                            help="the repository governance is read from (default: this checkout's origin)")
        parser.add_argument("--force", action="store_true", help="rewrite an existing workspace.yaml while no "
                            "project is registered")
        cli_conventions.add_json(parser)
        return parser
    if command == "add":
        parser = argparse.ArgumentParser(prog="atc add", allow_abbrev=False, **cli_conventions.form(
            "Clone or take one project, commit the files ATC owns on its main, validate it and register it.",
            exit="0 registered and its files committed; 1 STOP from sync or validation, nothing registered (run the "
                 "same command again); 2 ERROR (invalid name or URL, an unknown skill, a failed clone, a file sync "
                 "cannot read); 3 PARTIAL, stopped after the clone or the sync commit, nothing registered", see=see))
        parser.add_argument("name", metavar="NAME", help="the project's name in workspace.yaml and under projects/")
        parser.add_argument("--url", metavar="URL", help="git URL to clone into projects/NAME")
        parser.add_argument("--skills", default="", metavar="NAME,...", help="comma-separated opt-in skills to install")
        cli_conventions.add_verbose(parser)
        cli_conventions.add_json(parser)
        return parser
    parser = argparse.ArgumentParser(prog="atc remove", allow_abbrev=False, **cli_conventions.form(
        "Unregister a project after a y/N question: drop its workspace.yaml entry and skill_harnesses setting and "
        "an empty worktrees/NAME/.",
        "The Owner's command; an agent runs only --check. Never deletes projects/NAME/, its state directory, the "
        "project's ATC-managed files or its task records.",
        exit="0 removed, or under --check listed; 1 STOP (worktrees present, declined); 2 ERROR", see=see))
    parser.add_argument("name", metavar="NAME", help="the registered project")
    parser.add_argument("--check", action="store_true", help="list what the run would change; change nothing")
    parser.add_argument("--yes", action="store_true", help="remove it without asking")
    cli_conventions.add_json(parser)
    return parser


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    command = argv[0] if argv else ""
    if command not in ("init", "add", "remove"):
        print("usage: atc init | add | remove ...", file=sys.stderr)
        return cli_conventions.ERROR
    parser = build_parser(command)
    args = parser.parse_args(argv[1:])
    if command == "init":
        return init(root, args.governance_source, args.force, as_json=args.json)
    if command == "add":
        return add(root, args.name, args.url, [s for s in args.skills.split(",") if s], args.verbose, args.json)
    if args.yes and args.check:
        parser.error("--yes does not go with --check")
    return remove(root, args.name, args.check, as_json=args.json, yes=args.yes)


if __name__ == "__main__":
    sys.exit(main())
