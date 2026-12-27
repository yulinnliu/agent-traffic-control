"""What lies under the ATC home, in ``<tmp>`` and among the repositories' worktrees that nothing accounts for
(docs/ATC_HOME.md § Leftovers). It reads and changes nothing."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
import os
from pathlib import Path

from atc_testkit import locations, owner, scratch

import cli_conventions
import managed_worktree as hw

LAYOUT = frozenset({"config.toml", "tmp", "run", "enforcement", "content", "cache", "reports", "notes"})
TMP_LAYOUT = frozenset({locations.SYSTMP, locations.CANDIDATES, scratch.REGISTRY_NAME, scratch.LOCK_NAME})


def _entries(directory: Path) -> list[os.DirEntry]:
    try:
        return sorted(os.scandir(directory), key=lambda entry: entry.name)
    except FileNotFoundError:
        return []


def home_entries(home: Path, tmp: Path) -> list[dict]:
    return [{"path": entry.path, "detail": "outside the layout"} for entry in _entries(home)
            if entry.name.lower() not in LAYOUT and not hw.within(str(tmp), entry.path)]


def tmp_entries(tmp: Path, now: datetime) -> list[dict]:
    scratches = [row.scratch for row in scratch.registered(tmp)]
    found = []
    for entry in _entries(tmp):
        if (entry.name.lower() in TMP_LAYOUT or entry.name.endswith(owner.MARKER_SUFFIX)
                or any(locations.same_path(entry.path, path) for path in scratches)):
            continue
        marked = owner.read_marker(Path(entry.path))
        if marked is not None and owner.alive(marked["pid"], marked.get("created")):
            continue
        try:
            changed = datetime.fromtimestamp(entry.stat(follow_symlinks=False).st_mtime, UTC)
        except FileNotFoundError:
            continue
        if changed < now - scratch.PRUNE_AGE:
            found.append({"path": entry.path, "detail": "not registered, older than seven days"})
    return found


def taskless_scratches(tmp: Path, now: datetime) -> list[dict]:
    found = []
    for row in scratch.registered(tmp):
        try:
            created = datetime.strptime(row.created_utc, scratch.TIME_FORMAT).replace(tzinfo=UTC)
        except ValueError:
            continue
        if not row.task and not row.source and created < now - scratch.PRUNE_AGE and os.path.lexists(row.scratch):
            found.append({"path": row.scratch, "detail": "names no task"})
    return found


def stray_worktrees(root: Path, environ: dict[str, str], tmp: Path) -> list[dict]:
    ws = hw.workspace(root)
    elsewhere = [str(tmp / locations.CANDIDATES),
                 *(found.path for found in hw.external_roots(ws, environ, os.path.expanduser("~")) if found.path)]
    trees = [row.tree for row in scratch.registered(tmp)]
    found = []
    for project in (hw.root_project(ws), *ws.projects.values()):
        if not os.path.lexists(os.path.join(project.repo, ".git")):
            continue
        for entry in hw.list_worktrees(project.repo)[1:]:
            path = entry["worktree"]
            if (any(hw.within(path, place) for place in (project.worktrees, *elsewhere))
                    or any(locations.same_path(path, tree) for tree in trees)):
                continue
            found.append({"path": path, "detail": f"a worktree of {project.name} outside the managed places"})
    return found


def collect(root: Path, environ: dict[str, str], now: datetime | None = None) -> dict[str, list]:
    """The four lists, and under ``errors`` the list that could not be read with why."""
    result: dict[str, list] = {"home": [], "tmp": [], "scratches": [], "worktrees": [], "errors": []}
    if environ.get("CI"):
        return result
    now = now or datetime.now(UTC)
    try:
        tmp = locations.tmp_root(environ)
    except locations.Refusal as refusal:
        return {**result, "errors": [f"tmp: {refusal.token} {refusal.detail}"]}
    readers: dict[str, Callable[[], list[dict]]] = {
        "home": lambda: home_entries(locations.atc_home(environ), tmp),
        "tmp": lambda: tmp_entries(tmp, now),
        "scratches": lambda: taskless_scratches(tmp, now),
        "worktrees": lambda: stray_worktrees(root, environ, tmp)}
    for name, read in readers.items():
        try:
            result[name] = read()
        except hw.Stop as stop:
            result["errors"].append(f"{name}: {stop.result.code}: {stop.result.detail}")
        except cli_conventions.Refusal as refusal:
            result["errors"].append(f"{name}: {refusal.token}: {refusal.detail}")
        except (OSError, UnicodeError) as error:
            result["errors"].append(f"{name}: {error}")
    return result
