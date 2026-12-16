#!/usr/bin/env python3
"""`atc init`, `atc add` and `atc remove`: set up this checkout as a workspace root and bring projects under it.

`init` writes `workspace.yaml` with this checkout as `workspace_root`, creates `projects/`, `worktrees/` and
`state/`, and prints how to put the `atc` command on PATH. `add` registers one project: clones `--url` into
`projects/NAME` or expects a checkout there, appends the entry to `workspace.yaml`, creates its worktree and
state directories, installs the requested opt-in skills into the harness directories its `skill_harnesses`
selects, runs sync's apply step and validates. `remove` drops a project's entry and its `skill_harnesses`
setting and an empty `worktrees/NAME/`, and deletes nothing else. Project-owned files are never rewritten.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import yaml

import cli_conventions
import validate_workspace
import sync_project
import workspace_files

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


def init(root: Path, governance_source: str | None, force: bool, environ: dict[str, str] | None = None) -> int:
    environ = os.environ if environ is None else environ
    target = root / "workspace.yaml"
    if target.exists() and not force:
        return _stop("WORKSPACE_EXISTS", f"{target} exists", "pass --force to rewrite it")
    source = governance_source or origin_slug(root)
    if not source:
        return _error("GOVERNANCE_SOURCE_UNKNOWN", "cannot infer governance_source from the origin remote",
                      "pass --governance-source OWNER/REPO")
    if not GOVERNANCE_SOURCE.fullmatch(source):
        return _error("GOVERNANCE_SOURCE_INVALID", f"{source!r} is not OWNER/REPO",
                      "pass a GitHub owner and repository name")
    # A workspace directory that is itself a checkout of the governance repository reads content from its own
    # Git objects (docs/LAYOUT.md § The manifest).
    checkout = "\ngovernance_checkout: .\n" if is_governance_checkout(root) else ""
    text = (f"{MAP_HEADER}\nversion: 1\n\ngovernance_source: {source}\n{checkout}\n"
            f"workspace_root: {root.as_posix()}\n\nprojects: {{}}\n")
    target.write_text(text, encoding="utf-8", newline="\n")
    for name in ("projects", "worktrees", "state"):
        (root / name).mkdir(exist_ok=True)
    print(f"INITIALIZED workspace.yaml (governance_source {source})")
    if not shutil.which("atc"):
        import release_pin
        print(f"  put atc on PATH, from the Owner's terminal: "
              f"{release_pin.install_command(root.resolve().as_uri(), latest_tag(root))}")
    return 0


def latest_tag(root: Path) -> str:
    """The latest release tag on the checkout's main, the release a first install takes; TAG when there is none."""
    import sync_project
    tags = sync_project.merged_release_tags(root, "refs/heads/main")
    return tags[0][0] if tags else "TAG"


def _stop(token: str, detail: str, hint: str | None = None) -> int:
    """A refusal by the state found, before anything changed (shared/conformance/CLI.md § Exit codes)."""
    return cli_conventions.refuse(cli_conventions.Refusal(token, detail, hint))


def _error(token: str, detail: str, hint: str | None = None) -> int:
    """Invalid input or a failed step (shared/conformance/CLI.md § Exit codes)."""
    return cli_conventions.refuse(cli_conventions.Refusal(token, detail, hint, cli_conventions.ERROR))


def registration(root: Path, name: str) -> tuple[dict, str | None]:
    """The map entry of ``name`` and the map's text with it added, or None when it is registered already."""
    path = root / "workspace.yaml"
    if not path.is_file():
        raise SystemExit(_stop("WORKSPACE_MISSING", f"{path} is missing", "atc init"))
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    projects = data.get("projects") or {}
    entry = {"repo": f"projects/{name}", "worktrees": f"worktrees/{name}", "state": f"state/{name}-data"}
    if name in projects:
        return projects[name], None
    text = path.read_text(encoding="utf-8")
    block = f"  {name}:\n    repo:      {entry['repo']}\n    worktrees: {entry['worktrees']}\n    state:     {entry['state']}\n"
    if re.search(r"^projects:\s*\{\}\s*$", text, re.MULTILINE):
        text = re.sub(r"^projects:\s*\{\}\s*$", "projects:\n" + block.rstrip("\n"), text, flags=re.MULTILINE)
    elif re.search(r"^projects:\s*$", text, re.MULTILINE):
        text = text.rstrip("\n") + "\n" + block
    else:
        text = text.rstrip("\n") + "\nprojects:\n" + block
    return entry, text


def hook_refusal(root: Path, text: str) -> cli_conventions.Refusal | None:
    """The failure of the PreToolUse table composed from the map ``text`` before it is written, if any
    (docs/ENFORCEMENT.md § PreToolUse hook, Table)."""
    import generate_enforcement as ge
    home = ge.default_home()
    result = ge.compose_result(root / "workspace.yaml", home, ge.default_atc_home(home),
                               map_bytes=text.encode("utf-8"))
    if "failure" not in result:
        return None
    failure = result["failure"]
    return cli_conventions.Refusal(failure["token"], "with this project the hook table does not compose: "
                                                     f"{failure['detail']}",
                                   "fix the project's policies on its main, then run atc add again; "
                                   "workspace.yaml is unchanged")


def register(root: Path, name: str, text: str | None = None) -> dict:
    """Write the map with ``name`` registered; ``text`` is the map `registration` returned, when the caller has it."""
    entry, composed = registration(root, name)
    text = composed if text is None else text
    if text is not None:
        path = root / "workspace.yaml"
        path.write_text(text, encoding="utf-8", newline="\n")
        print(f"registered {name} in {path}")
    return entry


def install_opt_in(root: Path, project: Path, skills: list[str],
                   tool_dirs: tuple[str, ...] = validate_workspace.TOOL_DIRS) -> None:
    """Render the opt-in ``skills`` from the canonical skills of the tree ``root`` (the sync target's)."""
    for skill in skills:
        if not (validate_workspace.skills_dir(root) / skill / "SKILL.md").is_file():
            raise SystemExit(_error("SKILL_UNKNOWN", skill, "name a skill under shared/skills/"))
        for tool_dir in tool_dirs:
            target = project / tool_dir / "skills" / skill / "SKILL.md"
            if target.exists():
                continue
            if sync_project.holds_files(target.parent):
                raise SystemExit(_stop("COLLISION", f"{target.relative_to(project).as_posix()}: "
                                                    f"{sync_project.UNOWNED_DIRECTORY}",
                                       "move the directory aside, then run it again"))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(sync_project.validator.render_adapter(root, skill, tool_dir), encoding="utf-8", newline="\n")
            sync_project.apply_plan(sync_project.supporting_plan(root, skill, target.parent), "sync")


def add(root: Path, name: str, url: str | None, skills: list[str], verbose: bool = False) -> int:
    if not NAME.match(name):
        return _error("PROJECT_NAME_INVALID", name, "use a lowercase hyphenated name")
    reserved = workspace_files.reserved_root_problem(name, f"worktrees/{name}")
    if reserved:
        return _error("PROJECT_NAME_RESERVED", f"{name}: {reserved}", "choose another name")
    if url and not URL.match(url):
        return _error("URL_INVALID", f"--url {url} is not a URL",
                      f"place an existing checkout at projects/{name} and run it without --url")
    try:  # the content repository first: a workspace that cannot sync gets no clone and no registration
        sync_project.content_repository(root)
    except sync_project.SyncStop as stop:
        return _stop(stop.code, stop.detail, sync_project.STOP_HINTS.get(stop.code))
    project = root / "projects" / name
    if url:
        if project.exists():
            return _stop("PROJECT_EXISTS", f"{project} exists", "drop --url to register it as it is")
        cloned = subprocess.run(["git", "clone", "--quiet", url, str(project)], capture_output=True, text=True)
        if cloned.returncode != 0:
            return _error("CLONE_FAILED", f"git clone {url}: {cloned.stderr.strip()}", "check the URL and access")
    if not (project / ".git").exists():
        return _stop("PROJECT_NOT_A_REPOSITORY", f"projects/{name} is not a git repository",
                     "clone it there, or pass --url")
    _, text = registration(root, name)
    if text is not None:
        refusal = hook_refusal(root, text)
        if refusal is not None:
            return cli_conventions.refuse(refusal)
    entry = register(root, name, text)
    for key in ("worktrees", "state"):
        (root / entry[key]).mkdir(parents=True, exist_ok=True)
    try:
        with sync_project.exported_target(root, None) as target:
            return _add_files(root, name, project, skills, target, verbose)
    except sync_project.SyncStop as stop:
        return _stop(stop.code, stop.detail, sync_project.STOP_HINTS.get(stop.code))


def _add_files(root: Path, name: str, project: Path, skills: list[str], target, verbose: bool) -> int:
    """The opt-in skills, sync's apply step and the checks of `atc add`, all from the sync ``target``'s tree."""
    install_opt_in(target.tree, project, skills,
                   validate_workspace.load_skill_harnesses(root / "workspace.yaml").get(name, validate_workspace.TOOL_DIRS))
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        applied = sync_project.apply(name, root=root, target=target)
    if verbose or applied:
        sys.stdout.write(buffer.getvalue())
    if applied:
        return applied
    problems = validate_workspace.project_problems(root, [name], target.tree, target.repo)
    if problems:
        print(*(f"PROBLEM {p}" for p in problems), sep="\n")
        return _stop("PROJECT_PROBLEMS", f"{len(problems)} found in {name}",
                     "each PROBLEM line names the file and the fix")
    print(f"ADDED {name} projects/{name}")
    return cli_conventions.OK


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


def remove(root: Path, name: str, check: bool, answer=input) -> int:
    path = root / "workspace.yaml"
    if not path.is_file():
        return _stop("WORKSPACE_MISSING", f"{path} is missing", "atc init")
    projects = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("projects") or {}
    if name not in projects:
        return _error("PROJECT_UNKNOWN", f"{name} is not registered in workspace.yaml",
                      f"registered: {', '.join(sorted(projects)) or 'none'}")
    entry = projects[name]
    worktrees = root / entry.get("worktrees", f"worktrees/{name}")
    held = sorted(child.name for child in worktrees.iterdir()) if worktrees.is_dir() else []
    if held:
        return _stop("WORKTREES_PRESENT", f"{worktrees.relative_to(root).as_posix()}/ holds {', '.join(held)}",
                     f"close each task first: atc task close ID (atc task list --project {name} -v)")
    text = path.read_text(encoding="utf-8")
    harnesses = validate_workspace.SKILL_HARNESSES
    changed = without_entry(without_entry(text, "projects", name), harnesses, name)
    lines = [f"  drop projects.{name} from workspace.yaml",
             *([f"  drop {harnesses}.{name}"] if without_entry(text, harnesses, name) != text else []),
             *([f"  remove the empty {worktrees.relative_to(root).as_posix()}/"] if worktrees.is_dir() else []),
             *(f"  keep {entry[key]}" for key in ("repo", "state") if entry.get(key)),
             "  keep the project's ATC-managed files and .atc/tasks"]
    if check:
        print(f"CHECK remove {name}", *lines, sep="\n")
        return cli_conventions.OK
    print(*lines, sep="\n")
    try:
        reply = answer(f"remove {name}? [y/N] ")
    except EOFError:
        reply = ""
    if reply.strip().lower() not in ("y", "yes"):
        return _stop("DECLINED", f"{name} was not removed", f"run atc remove {name} again and answer y")
    path.write_text(changed, encoding="utf-8", newline="\n")
    if worktrees.is_dir():
        worktrees.rmdir()
    print(f"REMOVED {name}")
    return cli_conventions.OK


def build_parser(command: str) -> argparse.ArgumentParser:
    see = "README.md § Installation"
    if command == "init":
        parser = argparse.ArgumentParser(prog="atc init", allow_abbrev=False, **cli_conventions.form(
            "Write workspace.yaml with this checkout as workspace_root and create projects/, worktrees/ and state/.",
            exit="0 written; 1 workspace.yaml exists (without --force); 2 ERROR", see=see))
        parser.add_argument("--governance-source", metavar="OWNER/REPO",
                            help="the repository governance is read from (default: this checkout's origin)")
        parser.add_argument("--force", action="store_true", help="overwrite an existing workspace.yaml")
        return parser
    if command == "add":
        parser = argparse.ArgumentParser(prog="atc add", allow_abbrev=False, **cli_conventions.form(
            "Register one project, create the files ATC owns in it and validate the result.",
            exit="0 registered and its files created; 1 STOP from sync or validation; 2 ERROR (invalid name or URL, "
                 "a failed clone)", see=see))
        parser.add_argument("name", metavar="NAME", help="the project's name in workspace.yaml and under projects/")
        parser.add_argument("--url", metavar="URL", help="git URL to clone into projects/NAME")
        parser.add_argument("--skills", default="", metavar="NAME,...", help="comma-separated opt-in skills to install")
        cli_conventions.add_verbose(parser)
        return parser
    parser = argparse.ArgumentParser(prog="atc remove", allow_abbrev=False, **cli_conventions.form(
        "Unregister a project after a y/N question: drop its workspace.yaml entry and skill_harnesses setting and "
        "an empty worktrees/NAME/.",
        "Never deletes projects/NAME/, its state directory, the project's ATC-managed files or its task records.",
        exit="0 removed, or under --check listed; 1 STOP (worktrees present, declined); 2 ERROR", see=see))
    parser.add_argument("name", metavar="NAME", help="the registered project")
    parser.add_argument("--check", action="store_true", help="list what the run would change; change nothing")
    return parser


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    command = argv[0] if argv else ""
    if command not in ("init", "add", "remove"):
        print("usage: atc init | add | remove ...", file=sys.stderr)
        return cli_conventions.ERROR
    args = build_parser(command).parse_args(argv[1:])
    if command == "init":
        return init(root, args.governance_source, args.force)
    if command == "add":
        return add(root, args.name, args.url, [s for s in args.skills.split(",") if s], args.verbose)
    return remove(root, args.name, args.check)


if __name__ == "__main__":
    sys.exit(main())
