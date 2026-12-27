"""The two files a workspace is read from: `workspace.yaml` and a project's `.atc/atc.lock` (docs/LAYOUT.md)."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path
import posixpath
import re
import subprocess

import yaml

import cli_conventions

FAILURES: list[str] = []
ROOT_TOPICS_NAME = "root"
ROOT_WORKTREES = f"worktrees/{ROOT_TOPICS_NAME}"
ATC_DIR = Path(".atc")
ATC_LOCK = ATC_DIR / "atc.lock"
LOCK_VERSION = 1
TOOL_DIRS = (".claude", ".agents", ".dsh")
# Tool directory -> the overlay name a canonical skill may ship under adapters/.
TOOL_KEYS = {".claude": "claude", ".agents": "codex", ".dsh": "dsh"}
# workspace.yaml's top-level map: project name -> the tools (TOOL_KEYS values) or `all` (docs/LAYOUT.md).
SKILL_HARNESSES = "skill_harnesses"
ALL_TOOLS = "all"
MAP_HINT = "fix or restore workspace.yaml in that directory, or name another workspace with --root"


def map_invalid(detail: str, hint: str = MAP_HINT) -> cli_conventions.Refusal:
    return cli_conventions.Refusal("MAP_INVALID", detail, hint, cli_conventions.ERROR)


def read_map(path: Path, text: str | None = None) -> dict:
    """The `workspace.yaml` at ``path``, or ``text``, its content before it is written there, as a mapping whose
    `projects`, when present, is one too: MAP_INVALID otherwise. An empty file is `{}`, and a bare `projects:` line
    registers no project. The entries' own shape is `load_and_check_workspace_yaml`'s to check."""
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8") if text is None else text)
    except FileNotFoundError:
        raise map_invalid(f"{path}: missing") from None
    except OSError as exc:
        raise map_invalid(f"{path}: cannot be read ({exc.strerror or exc})") from None
    except UnicodeError as exc:
        raise map_invalid(f"{path}: not UTF-8 ({exc})") from None
    except yaml.YAMLError as exc:
        raise map_invalid(f"{path}: not valid YAML ({' '.join(str(exc).split())})") from None
    if doc is None:
        return {}
    if not isinstance(doc, dict):
        raise map_invalid(f"{path}: top level must be a mapping")
    if "projects" in doc:
        doc["projects"] = {} if doc["projects"] is None else doc["projects"]
        if not isinstance(doc["projects"], dict):
            raise map_invalid(f"{path}: 'projects' must be a mapping")
    return doc


def map_or_empty(path: Path, text: str | None = None) -> dict:
    """`read_map` for a setting that has a default: `{}` for a map that cannot be used."""
    try:
        return read_map(path, text)
    except cli_conventions.Refusal:
        return {}


def unknown_project(name: str, registered: Iterable[str]) -> cli_conventions.Refusal:
    """The refusal of a project name `workspace.yaml` does not hold; ``registered`` are the names the command takes."""
    return cli_conventions.Refusal(
        "UNKNOWN_PROJECT", f"{name} is not registered in workspace.yaml",
        f"registered: {', '.join(registered) or 'none'}; to register one: atc add NAME", cli_conventions.ERROR)


def tool_dirs_for(value: object) -> tuple[str, ...]:
    """The tool directories one ``skill_harnesses`` value selects, in TOOL_DIRS order; absent or `all` is every one."""
    if value is None or value == ALL_TOOLS or not isinstance(value, list):
        return TOOL_DIRS
    return tuple(tool_dir for tool_dir in TOOL_DIRS if TOOL_KEYS[tool_dir] in value)


def skill_harnesses_problems(value: object, projects: object) -> list[str]:
    """Shape problems of workspace.yaml's ``skill_harnesses``: a mapping from a registered project to `all` or a
    non-empty list of distinct harness names."""
    if not isinstance(value, dict):
        return [f"'{SKILL_HARNESSES}' must be a mapping of project name to a list of harnesses or '{ALL_TOOLS}'"]
    names = ", ".join(TOOL_KEYS.values())
    problems = []
    for name, tools in value.items():
        if not isinstance(projects, dict) or name not in projects:
            problems.append(f"{SKILL_HARNESSES}.{name}: not a registered project")
        if tools == ALL_TOOLS:
            continue
        if not isinstance(tools, list) or not tools:
            problems.append(f"{SKILL_HARNESSES}.{name} must be '{ALL_TOOLS}' or a non-empty list of {names}")
            continue
        unknown = [tool for tool in tools if tool not in TOOL_KEYS.values()]
        if unknown:
            problems.append(f"{SKILL_HARNESSES}.{name}: unknown harness {', '.join(map(repr, unknown))}; one of {names}")
        elif len(set(tools)) != len(tools):
            problems.append(f"{SKILL_HARNESSES}.{name} lists a harness twice")
    return problems


def load_skill_harnesses(path: Path, text: str | None = None) -> dict[str, tuple[str, ...]]:
    """{project: tool directories} for every project ``skill_harnesses`` in ``path`` names, or in ``text``, the
    map's content before it is written there; an unlisted project gets every tool directory. Shape problems are
    load_and_check_workspace_yaml's to report."""
    value = map_or_empty(path, text).get(SKILL_HARNESSES)
    if not isinstance(value, dict):
        return {}
    return {name: tool_dirs_for(tools) for name, tools in value.items()}


def render_lock(source: str, revision: str) -> str:
    """`.atc/atc.lock`: three LF-terminated lines in this key order (docs/LAYOUT.md)."""
    return f'version = {LOCK_VERSION}\nsource = "{source}"\nrevision = "{revision}"\n'


def parse_lock(text: str) -> dict:
    """The lock's fields; ValueError says what is wrong."""
    import tomllib
    try:
        doc = tomllib.loads(normalise(text))
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"not valid TOML ({exc})") from None
    version = doc.get("version")
    if isinstance(version, bool) or version != LOCK_VERSION:
        raise ValueError(f"version {version!r} is not {LOCK_VERSION}")
    for key in ("source", "revision"):
        if not isinstance(doc.get(key), str) or not doc[key].strip():
            raise ValueError(f"missing '{key}'")
    return doc


def read_lock(project_path: Path) -> dict | None:
    """The project's lock, ``None`` when it has none; ValueError for a lock that does not parse."""
    path = project_path / ATC_LOCK
    if not path.is_file():
        return None
    return parse_lock(path.read_text(encoding="utf-8"))


def fail(msg: str) -> None:
    FAILURES.append(msg)


def normalise(text: str) -> str:
    return text.replace("\r\n", "\n")


def looks_absolute(path_str: str) -> bool:
    """Cross-platform "is this an absolute path" check for a path *string*
    from a config file — Path.is_absolute() depends on the OS the validator
    happens to run on (e.g. it's False for POSIX-style '/foo' on Windows),
    but the string may be written for either convention.
    """
    return bool(
        re.match(r"^(/|\\\\|[A-Za-z]:[\\/])", path_str)
    )


def load_and_check_workspace_yaml(path: Path, text: str | None = None) -> tuple[str | None, dict[str, dict]]:
    """Parse and shape-check a workspace.yaml-style file (used for both
    workspace.yaml.example and the real local workspace.yaml), or ``text``,
    its content before it is written to ``path``.

    Never raises — every shape problem is recorded via fail(), and a
    malformed project entry is simply dropped rather than returned. Returns
    (workspace_root value or None, {name: entry} for every project entry
    that passed all shape checks).
    """
    try:
        doc = read_map(path, text)
    except cli_conventions.Refusal as refusal:
        fail(refusal.detail)
        return None, {}

    if doc.get("version") != 1:
        fail(f"{path}: 'version' must be exactly 1, got {doc.get('version')!r}")
    root_val = doc.get("workspace_root")
    if not isinstance(root_val, str) or not root_val.strip():
        fail(f"{path}: 'workspace_root' must be a non-empty string")
        root_val = None
    elif not looks_absolute(root_val):
        fail(f"{path}: 'workspace_root' must be an absolute path, got {root_val!r}")
        root_val = None
    checkout = doc.get("governance_checkout")
    if checkout is not None and (not isinstance(checkout, str) or not checkout.strip() or looks_absolute(checkout)):
        fail(f"{path}: 'governance_checkout' must be a path relative to the workspace directory, got {checkout!r}")

    if "projects" not in doc:
        fail(f"{path}: missing top-level key 'projects'")
        return root_val, {}
    projects = doc["projects"]

    safe_projects: dict[str, dict] = {}
    for name, entry in projects.items():
        if not isinstance(entry, dict):
            fail(f"{path}: projects.{name} must be a mapping")
            continue
        entry_ok = True
        for field in ("repo", "worktrees", "state"):
            if field not in entry:
                fail(f"{path}: projects.{name} missing '{field}'")
                entry_ok = False
            elif not isinstance(entry[field], str):
                fail(f"{path}: projects.{name}.{field} must be a string path")
                entry_ok = False
        if entry_ok:
            reserved = reserved_root_problem(name, entry["worktrees"], root_val)
            if reserved:
                fail(f"{path}: projects.{name}: {reserved}")
                continue
            safe_projects[name] = entry
    if SKILL_HARNESSES in doc:
        for problem in skill_harnesses_problems(doc[SKILL_HARNESSES], projects):
            fail(f"{path}: {problem}")
    return root_val, safe_projects


def reserved_root_problem(name: str, worktrees: str, workspace_root: str | None = None) -> str | None:
    """The workspace root's own worktrees live under `worktrees/root`, so a project may neither take
    the name nor a worktrees root that contains it or lies inside it."""
    if name.lower() == ROOT_TOPICS_NAME:
        return f"the name '{ROOT_TOPICS_NAME}' is reserved for the workspace root's worktrees"
    spelled = worktrees.replace("\\", "/")
    if looks_absolute(spelled):
        if workspace_root is None:
            return None
        base = workspace_root.replace("\\", "/").rstrip("/")
        if spelled.lower() == base.lower():
            spelled = "."
        elif spelled.lower().startswith(base.lower() + "/"):
            spelled = spelled[len(base) + 1:]
        else:
            return None
    parts = [p for p in posixpath.normpath(spelled).lower().split("/") if p != "."]
    reserved = ROOT_WORKTREES.split("/")
    shared = min(len(parts), len(reserved))
    if parts[:shared] == reserved[:shared]:
        return f"worktrees '{worktrees}' overlaps '{ROOT_WORKTREES}', reserved for the workspace root's worktrees"
    return None


def workspace_env_problems(root: Path, environ: Mapping[str, str]) -> dict[str, str | None]:
    """Check the optional ``ATC_ROOT`` override against the workspace directory ``root``.

    Nothing requires the variable: tools find their root from the nearest
    ``workspace.yaml``. When it is set it must agree. Returns {variable:
    problem or None}; an unset variable is omitted.
    """
    results: dict[str, str | None] = {}
    root = root.resolve()
    value = environ.get("ATC_ROOT")
    if value:
        path = Path(value).expanduser()
        if not path.exists():
            results["ATC_ROOT"] = f"{value} does not exist"
        elif not path.is_dir():
            results["ATC_ROOT"] = f"{value} is a file; ATC_ROOT must be the workspace directory"
        elif path.resolve() != root:
            results["ATC_ROOT"] = f"resolves to {path.resolve()}, expected {root}"
        elif not (path / "workspace.yaml").is_file():
            results["ATC_ROOT"] = f"workspace.yaml missing: {path / 'workspace.yaml'}"
        else:
            results["ATC_ROOT"] = None
    return results


def governance_source(root: Path) -> str:
    """The locked source name: workspace.yaml's governance_source, else the
    origin remote's owner/repo, else ``unknown``."""
    named = map_or_empty(root / "workspace.yaml").get("governance_source")
    if isinstance(named, str):
        return named
    try:
        url = subprocess.check_output(["git", "-C", str(root), "remote", "get-url", "origin"], text=True, stderr=subprocess.DEVNULL).strip()
    except (subprocess.CalledProcessError, FileNotFoundError):
        return "unknown"
    match = re.search(r"[:/]([^/:]+/[^/]+?)(\.git)?$", url)
    return match.group(1) if match else "unknown"
