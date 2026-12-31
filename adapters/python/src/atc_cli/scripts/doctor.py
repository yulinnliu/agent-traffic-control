#!/usr/bin/env python3
"""Diagnose local Agent Traffic Control runtime readiness without changing state."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from types import SimpleNamespace
from pathlib import Path

import time

import yaml
from atc_testkit import children, locations, stages, workers as host_workers

import checkout_guard
import cli_conventions
import sync_project
import validate_workspace as validator

try:
    import managed_worktree
except (ImportError, SyntaxError) as exc:
    # Doctor must still start and report the gap rather than fail at import time.
    managed_worktree = None
    WORKTREE_IMPORT_ERROR = str(exc)
else:
    WORKTREE_IMPORT_ERROR = ""

ROOT = Path(__file__).resolve().parents[5]


@dataclass(frozen=True)
class Check:
    name: str
    status: str
    detail: str


def _stopped(name: str, stop: sync_project.SyncStop) -> Check:
    return Check(name, "WARN" if stop.token == "CONTENT_CACHE_MISSING" else "ERROR",
                 f"{stop.token}: {stop.detail}; fix: {stop.hint}")


def open_target(stack: contextlib.ExitStack, root: Path) -> tuple[sync_project.Target | None, Check]:
    """The revision `atc sync` renders, open on ``stack``, and its line; None when it cannot be resolved. The content
    cache is read without fetching it: doctor changes nothing, so a cache not yet fetched is a WARN."""
    try:
        target = stack.enter_context(sync_project.exported_target(root, None, fetch=False))
    except sync_project.SyncStop as stop:
        return None, _stopped("sync target", stop)
    return target, Check("sync target", "READY", target_label(target, root))


def target_label(target: sync_project.Target, root: Path) -> str:
    return sync_project.sync_label(target.revision, sync_project.release_tags(target.repo or root, target.revision))


def root_adapter_check(root: Path, target: sync_project.Target | None) -> Check:
    """The workspace directory's own adapters, by the check `atc sync` stops on (`workspace_adapter_plan`): rendered
    from the Git objects of `main` when the directory is the governance checkout, else from ``target``."""
    try:
        plan, checkout = sync_project.workspace_adapter_plan(root, target)
    except sync_project.SyncStop as stop:
        return _stopped("workspace-managed adapters", stop)
    except ValueError as exc:
        return Check("workspace-managed adapters", "ERROR", str(exc))
    source = f"the tip of {sync_project.MAIN}" if checkout else "the sync target"
    pending = [item for item in plan if item.action != "skip"]
    if pending:
        fix = ("in a topic, then integrated: atc-maintain sync --root" if checkout else "atc sync")
        shown = ", ".join(cli_conventions.relative(item.path, root) for item in pending[:3])
        return Check("workspace-managed adapters", "ERROR",
                     f"{len(pending)} differ from {source} ({shown}{', ...' if len(pending) > 3 else ''}); fix: {fix}")
    adapters = sum(item.path.name == "SKILL.md" for item in plan)
    return Check("workspace-managed adapters", "READY", f"{adapters} adapters current with {source}")


def checkout_check(checkout: Path) -> Check:
    """The canonical checkout guard's conditions (`checkout_guard`), as a problem doctor lists; the guard applies only
    when the workspace directory is the governance checkout (`governance_checkout: .`, or a Git top level holding
    `atc-manifest.yaml`)."""
    import content
    if not (content.is_workspace_checkout(checkout) or content.holds_governance(checkout)):
        return Check("canonical checkout", "READY", f"{checkout} is not the governance checkout; no guard applies")
    current = checkout_guard.state(checkout)
    if not current.canonical:
        return Check("canonical checkout", "READY", f"{checkout} is not the canonical checkout")
    if current.unreadable:
        return Check("canonical checkout", "ERROR", f"{checkout} Git state cannot be read ({current.unreadable}); every other atc command refuses")
    if current.off_main:
        return Check("canonical checkout", "ERROR", f"{checkout_guard.describe(checkout, current)}; every other atc command refuses")
    if current.dirty:
        return Check("canonical checkout", "ERROR", f"{checkout} has tracked modifications; atc and sessions read them")
    return Check("canonical checkout", "READY", f"{checkout} is on main and clean")


def pin_check(project, installed, root: Path) -> Check:
    """The revision a project's `.atc/atc.lock` pins against the installed release (`release_pin`)."""
    import release_pin
    pinned = release_pin.pin(project)
    shown = pinned[:12] if pinned else "no revision"
    if installed is None:
        return Check(f"projects.{project.name}.pin", "READY", f"pins {shown}; atc runs no installed release")
    if pinned == installed.commit.lower():
        return Check(f"projects.{project.name}.pin", "READY", f"pins {installed.name} ({shown}), the installed release")
    refusal = release_pin.mismatch(project, installed, root)
    return Check(f"projects.{project.name}.pin", "ERROR", f"{refusal.detail}; task commands refuse; "
                                                          f"fix: {refusal.hint}")


def worker_pool(environ: dict[str, str]) -> dict:
    """The host worker pool (docs/TESTKIT.md § Host worker budget): its tokens, the runs holding them and the runs
    waiting, as the `worker_pool` field of `--json`; it reads the pool and removes nothing."""
    now = time.time()

    def row(found: host_workers.Row) -> dict:
        return {"label": found.label, "pid": found.pid, "stage": found.stage, "tokens": found.tokens,
                "floor": found.floor, "held_seconds": round(now - found.granted_at) if found.granted_at else None,
                "waiting_seconds": round(now - found.waiting_since) if found.waiting_since else None,
                "line": found.describe(now)}

    try:
        if environ.get("CI"):
            return {"state": "ci", "detail": "CI is set: runs take the CPU and memory ceiling, no host pool"}
        size = stages.pool_size(stages.host_table(environ))
        if size == 0:
            return {"state": "off", "detail": "off (test_worker_pool = 0 in ~/.atc/config.toml)"}
        directory = stages.pool_directory(environ)
        if not (directory / host_workers.POOL_FILE).exists():
            return {"state": "unused", "directory": str(directory), "size": size, "free": size, "runs": [],
                    "waiters": [], "detail": f"{size} tokens, no run has used it yet ({directory})"}
        status = host_workers.Pool(directory, size).status(prune=False)
    except locations.Refusal as refusal:
        return {"state": "error", "reason": refusal.token, "detail": f"{refusal.token} {refusal.detail}"}
    runs = len(status.runs)
    return {"state": "on", "directory": str(directory), "size": status.size, "free": status.free,
            "runs": [row(found) for found in status.runs], "waiters": [row(found) for found in status.waiters],
            "detail": f"{status.free} of {status.size} tokens free, {runs} run{'' if runs == 1 else 's'} active, "
                      f"{len(status.waiters)} waiting ({directory})"}


def worker_pool_checks(environ: dict[str, str], pool: dict | None = None) -> list[Check]:
    """The pool as doctor's lines: the pool, then one line per run holding tokens and per run waiting."""
    pool = worker_pool(environ) if pool is None else pool
    checks = [Check("worker pool", "ERROR" if pool["state"] == "error" else "READY", pool["detail"])]
    checks += [Check("worker pool run", "READY", found["line"]) for found in pool.get("runs", ())]
    checks += [Check("worker pool waiter", "READY", found["line"]) for found in pool.get("waiters", ())]
    return checks


def host_work(environ: dict[str, str]) -> dict:
    """The work registered on the host (docs/WORKFLOW.md § Sharing the host) as `atc host` reads it, as the `host`
    field of `--json`; it removes nothing."""
    try:
        import host_command
        found = host_command.reading(environ, time.time())
    except locations.Refusal as refusal:
        return {"state": "error", "reason": refusal.token, "detail": f"{refusal.token} {refusal.detail}"}
    except (ImportError, SyntaxError) as error:  # doctor reports the gap and goes on
        return {"state": "error", "detail": f"not read: {error}"}
    summary, _pace, *work = host_command.lines(found)
    return {"state": "read", **found, "detail": summary.removeprefix("OK host: "),
            "pace_line": host_command.pace_line(found), "lines": [line.strip() for line in work]}


def host_checks(found: dict) -> list[Check]:
    """The registered work as doctor's lines: the counts, the pace, then one line per work. They never change doctor's
    exit code."""
    return [Check("host", "WARN" if found["state"] == "error" else "READY", found["detail"]),
            *([Check("host pace", "READY", found["pace_line"])] if "pace_line" in found else []),
            *(Check("host work", "READY", line) for line in found.get("lines", ()))]


ENV_IN_USE = "ATC_ENV_IN_USE"
COMMAND_SHOWN = 120


def environment_checks(prefix: Path | None = None,
                       processes: list[children.HostProcess] | None = None) -> list[Check]:
    """The processes, doctor and its ancestors excepted, whose command line runs from this atc's environment
    (``sys.prefix``): while one runs, `uv tool install --force` cannot replace the environment (docs/WORKFLOW.md
    § Installing a release). ``processes`` stands for the host's list in tests."""
    prefix = Path(sys.prefix) if prefix is None else prefix
    try:
        found = children.survivors(prefix, processes)
    except (OSError, subprocess.SubprocessError) as exc:
        return [Check("atc environment", "WARN", f"processes cannot be listed ({exc}); check by hand that no atc "
                                                 "command runs before installing")]
    if not found:
        return [Check("atc environment", "READY", f"no other process runs from {prefix}")]
    return [Check("atc environment", "WARN", f"{ENV_IN_USE}: {len(found)} processes run from {prefix}; "
                                             "uv tool install fails until they end"),
            *(Check("atc environment process", "WARN", f"pid {process.pid} {process.command[:COMMAND_SHOWN]}")
              for process in found)]


NONPAGED_KEY = "nonpaged_pool_warn_gib"
MOST_NONPAGED_GIB = 1024


def memory(environ: dict[str, str], figures: host_workers.Performance | None = None) -> dict | None:
    """Windows memory as the `memory` field of `--json` (docs/TESTKIT.md § Host worker budget): physical total and
    available, the kernel nonpaged pool, its warning threshold and the warnings; ``None`` where unknown."""
    figures = host_workers.performance() if figures is None else figures
    if figures is None:
        return None
    try:
        override = stages._host_integer(stages.host_table(environ), NONPAGED_KEY, 1, MOST_NONPAGED_GIB, None)
    except locations.Refusal as refusal:
        return {"error": f"{refusal.token} {refusal.detail}"}
    threshold = host_workers.nonpaged_threshold(figures.total, override)
    floor = host_workers.RESERVE + host_workers.FLOOR * host_workers.PER_WORKER_MIB * host_workers.MIB
    gib = host_workers.GIB
    warnings = []
    if figures.nonpaged > threshold:
        warnings.append(f"kernel nonpaged pool {figures.nonpaged / gib:.1f} GiB (above {threshold / gib:.1f} GiB): "
                        "a driver is leaking kernel memory; test workers are cut by the memory ceiling until a "
                        "reboot frees it")
    if figures.available < floor:
        cap = host_workers.memory_cap(figures.available, host_workers.PER_WORKER_MIB * host_workers.MIB)
        warnings.append(f"{figures.available / gib:.1f} GiB available: test runs get {cap} worker"
                        f"{'' if cap == 1 else 's'} at {host_workers.PER_WORKER_MIB} MiB each")
    return {"total": figures.total, "available": figures.available, "nonpaged": figures.nonpaged,
            "nonpaged_threshold": threshold, "warnings": warnings,
            "detail": f"{figures.available / gib:.1f} of {figures.total / gib:.1f} GiB available; kernel nonpaged "
                      f"pool {figures.nonpaged / gib:.1f} GiB"}


def memory_checks(environ: dict[str, str], found: dict | None = None) -> list[Check]:
    """Memory as doctor's lines: one READY line, or a WARN line per warning; WARN leaves the exit code alone."""
    if found is None:
        return []
    if "error" in found:
        return [Check("memory", "ERROR", found["error"])]
    if not found["warnings"]:
        return [Check("memory", "READY", found["detail"])]
    return [Check("memory", "WARN", warning) for warning in found["warnings"]]


OWNER_DECIDES = "the Owner decides (docs/ATC_HOME.md § Leftovers)"
LEFTOVER_LINES = {
    "home": ("leftovers in ~/.atc", "outside the layout", OWNER_DECIDES),
    "tmp": ("leftovers in <tmp>", "not registered and older than seven days", OWNER_DECIDES),
    "scratches": ("scratches without a task", "older than seven days", OWNER_DECIDES),
    "worktrees": ("leftover worktrees", "outside the managed places",
                  "the Owner removes each with git -C <repository> worktree remove <path>"),
}


def leftover_lists(root: Path, environ: dict[str, str]) -> dict[str, list]:
    if managed_worktree is None:
        return {"home": [], "tmp": [], "scratches": [], "worktrees": [], "errors": ["atc-worktree is not loaded"]}
    import leftovers
    return leftovers.collect(root, environ)


def leftover_checks(found: dict[str, list]) -> list[Check]:
    """One WARN line per list that is not empty and per list that could not be read, else one READY line."""
    checks = []
    for key, (name, what, then) in LEFTOVER_LINES.items():
        paths = [entry["path"] for entry in found[key]]
        shown = [path if key == "worktrees" else os.path.basename(path) for path in paths[:3]]
        if paths:
            checks.append(Check(name, "WARN", f"{len(paths)} {what} ({', '.join(shown)}"
                                              f"{', ...' if len(paths) > 3 else ''}); {then}"))
    checks += [Check("leftovers", "WARN", f"not read: {error}") for error in found["errors"]]
    return checks or [Check("leftovers", "READY", "none")]


def write_roots_check(write_roots: list[str], reports: Path) -> Check:
    """Whether an agent may write its report or review: a map from before `atc init` wrote `agent_write_roots` may
    leave ``reports`` out."""
    import generate_enforcement as ge
    import shell_words
    if any(shell_words.inside(ge._norm(reports, reports), root) for root in write_roots):
        return Check("pretooluse write roots", "READY", f"agents can write {reports}")
    return Check("pretooluse write roots", "WARN",
                 f"agents cannot write {reports}, where a review is saved; add agent_write_roots with ~/.atc to "
                 "workspace.yaml (workspace.yaml.example shows it), then the Owner runs atc guard --reset")


def entries_check(entries: dict[str, str], names: dict[str, str], without: str | None) -> Check:
    """The line of a host whose entries are each `current` or `absent`; ``without`` is the warning of one that has
    neither harness."""
    if without:
        return Check("pretooluse entries", "WARN", without)
    here = [harness for harness in names if entries[harness] == "current"]
    gone = [f"; no {name} on this host" for harness, name in names.items() if harness not in here]
    return Check("pretooluse entries", "READY",
                 f"{' and '.join(here)} {'entries' if len(here) > 1 else 'entry'} current{''.join(gone)}")


def hook_checks(workspace_file: Path, home: Path | None = None) -> list[Check]:
    """The PreToolUse hook: its entries, its baseline, whether its table composes, what the baseline keeps
    (docs/ENFORCEMENT.md § PreToolUse hook). Composes in memory; writes nothing."""
    import generate_enforcement as ge
    import hook_report
    home = Path(home) if home is not None else ge.default_home()
    found = hook_report.report(workspace_file.absolute(), home, ge.default_atc_home(home))
    entries, baseline, table = found["entries"], found["baseline"], found["table"]
    if all(state in ("missing", "absent") for state in entries.values()) and baseline["status"] == "BASELINE_MISSING":
        return [Check("pretooluse entries", "NOT_INITIALIZED", f"no hook entry; {hook_report.INSTALL_HINT}")]
    bad = {h: s for h, s in entries.items() if s not in ("current", "absent")}
    checks = [Check("pretooluse entries", "ERROR", "; ".join(
        f"{hook_report.ENTRY_TOKENS[s]}: the {h} entry in {found['settings'][h]} is {s}" for h, s in bad.items()) + f"; {hook_report.INSTALL_HINT}")
              if bad else entries_check(entries, hook_report.NAMES, hook_report.presence_warning(found))]
    if found["codex_trust"] is not None:
        distrust = hook_report.trust_warning(found)
        checks.append(Check("pretooluse trust", "WARN" if distrust else "READY",
                            distrust or f"trust recorded in {hook_report.codex_config(found)}"))
    checks.append(Check("pretooluse baseline", "READY", f"written by {baseline['written_by']} at {baseline['at']}")
                  if baseline["status"] == "READY" else
                  Check("pretooluse baseline", "ERROR", f"{baseline['status']}: {baseline['detail']}"))
    if table["composes"]:
        inputs = ", ".join(f"{label}@{str(where).rsplit('@', 1)[-1][:7]}" for label, where in
                           (table.get("inputs") or {}).items())
        checks.append(Check("pretooluse table", "READY", f"composes; {table['rules']} rules; inputs {inputs}; "
                            + ("cached" if table["cached"] else "recomposes on the next call")))
    else:
        checks.append(Check("pretooluse table", "ERROR", f"{table['reason']}: {table['detail']}"))
    if found["write_roots"] is not None:
        checks.append(write_roots_check(found["write_roots"], ge.default_atc_home(home) / "reports"))
    checks += [Check("pretooluse retained", "WARN", line) for line in hook_report.warnings(found)]
    stays = hook_report.directory_warning(found)
    if stays:
        checks.append(Check("pretooluse working directory", "WARN", stays))
    return checks


# Checks that follow from an installed atc that is not main's release: their ERROR becomes a NOTE under the root line.
DERIVED = re.compile(r"^(sync target|workspace-managed adapters|projects\.[^.]+\.testkit)$")
SKEW_PATHS = ("adapters/python/", "atc-manifest.yaml", "shared/", "policies/")
VERSION = re.compile(r"^min_atc:\s*['\"]?(\d+)\.(\d+)\.(\d+)", re.MULTILINE)


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8",
                          errors="replace", env=env, check=False)


def _version(text: str) -> tuple[int, ...] | None:
    found = re.match(r"(\d+)\.(\d+)\.(\d+)", text)
    return tuple(int(part) for part in found.groups()) if found else None


def skew_check(root: Path, record: object = None) -> tuple[Check, str | None]:
    """The installed `atc` against the workspace's `main` (docs/WORKFLOW.md § Installing a release): the root line
    doctor prints first, and its state token when that line is an ERROR."""
    import atc_cli
    import release_pin
    import sync_project
    record = release_pin.READ if record is None else record
    version = atc_cli.package_version()
    source = release_pin.editable(record)
    if source is not None:
        return Check("installed atc", "READY", f"atc {version}, a development install from {source}; not compared "
                                               "with main"), None
    release = release_pin.installed(record, lambda: release_pin.history(root))
    if release is None:
        resolved = release_pin.direct_url() if record is release_pin.READ else record
        if resolved is None and release_pin.RELEASE_VERSION.fullmatch(version):
            return Check("installed atc", "WARN", f"ATC_SKEW_UNKNOWN: atc {version} from the package index has no tag "
                                                  f"v{version} in {release_pin.history(root)}; run atc sync, which "
                                                  "fetches"), None
        return Check("installed atc", "WARN", f"atc {version} records no installed commit, so no project pin is "
                                              f"compared; the Owner installs a release tag: "
                                              f"{release_pin.install_command('<source>', '<tag>')}"), None
    repo = release_pin.history(root)
    named = f"atc {version} at {release.name} ({release.commit[:12]})"
    main = _git(repo, "rev-parse", "--verify", "-q", "refs/heads/main^{commit}").stdout.strip()
    if not main or _git(repo, "cat-file", "-e", f"{release.commit}^{{commit}}").returncode:
        return Check("installed atc", "WARN", f"ATC_SKEW_UNKNOWN: {named} cannot be compared with main in {repo}; "
                                              "run atc sync, which fetches, or check the install's source"), None
    tags = sync_project.merged_release_tags(repo, "refs/heads/main")
    latest = tags[0] if tags else None
    install = latest and release.install(latest[0])
    owner = f"the Owner runs {install}" if install else "the Owner installs the latest release tag on main"
    if _git(repo, "merge-base", "--is-ancestor", release.commit, main).returncode:
        step = sync_project.main_step(repo, release)
        why = f"main is only behind it; {step}" if step else owner
        return Check("installed atc", "ERROR", f"RELEASE_NOT_ON_MAIN: {named} is not in the history of main; "
                                               f"{why}"), "RELEASE_NOT_ON_MAIN"
    manifest_text = _git(repo, "show", f"{main}:atc-manifest.yaml").stdout
    minimum = VERSION.search(manifest_text)
    if minimum and _version(version) is not None and _version(version) < tuple(int(p) for p in minimum.groups()):
        return Check("installed atc", "ERROR", f"ATC_BELOW_MIN: {named} is older than main's min_atc "
                                               f"{'.'.join(minimum.groups())}; {owner}"), "ATC_BELOW_MIN"
    if latest and latest[1] != release.commit and not _git(repo, "merge-base", "--is-ancestor", release.commit,
                                                           latest[1]).returncode:
        return Check("installed atc", "ERROR", f"ATC_BEHIND_RELEASE: {named} is older than the release {latest[0]} "
                                               f"on main; {owner}"), "ATC_BEHIND_RELEASE"
    ahead = _git(repo, "rev-list", "--count", f"{release.commit}..{main}", "--", *SKEW_PATHS).stdout.strip()
    if ahead and ahead != "0":
        return Check("installed atc", "WARN", f"ATC_BEHIND_MAIN: main has {ahead} commits after {named} that change "
                                              "what atc runs or delivers, with no newer release tag; the Owner tags "
                                              "and installs a release when ready"), None
    return Check("installed atc", "READY", f"{named}, main's latest release"), None


def skew_hint(root_line: Check) -> str:
    """What a table that does not compose adds under a skew: the root line, with the state that holds and its fix."""
    return f"this may follow from {root_line.detail}"


def apply_skew(checks: list[Check], root_line: Check, state: str | None) -> list[Check]:
    """The root line right after `workspace root`; under a skew, each derived ERROR as a NOTE beneath it, and a
    table that does not compose keeping its ERROR with a hint."""
    rest = [c for c in checks if c.name != "workspace root"]
    head = [c for c in checks if c.name == "workspace root"]
    if state is None:
        return [*head, root_line, *rest]
    notes, others = [], []
    for check in rest:
        if check.status == "ERROR" and (DERIVED.match(check.name) or (
                check.name.endswith(".pin") and "ahead of the installed release" in check.detail)):
            notes.append(Check(check.name, "NOTE", f"follows from installed atc: {check.detail}"))
        elif check.status == "ERROR" and check.name == "pretooluse table":
            others.append(Check(check.name, "ERROR", f"{check.detail}; {skew_hint(root_line)}"))
        else:
            others.append(check)
    return [*head, root_line, *notes, *others]


def record_checks(name: str, project_path: Path) -> list[Check]:
    """What `atc sync --check` reports of the project's task records (docs/TASKS.md § Close-out), as one WARN, since
    the project's other tasks still integrate: a records-only integration and `atc task update` refuse such a
    record, each naming it. No line for a project without records or a problem."""
    if managed_worktree is None:  # `task_records` imports it, and the `atc-worktree` line reports it
        return []
    import task_records
    try:
        problems = task_records.problems(project_path)
    except (OSError, ValueError) as exc:
        problems = [f"not read: {exc}"]
    if problems:
        return [Check(f"projects.{name}.records", "WARN",
                      f"{'; '.join(problems)}; fix: correct them in the project (docs/TASKS.md)")]
    if not (project_path / task_records.TASKS_DIR).is_dir():
        return []
    return [Check(f"projects.{name}.records", "READY", "the task records are valid")]


def project_checks(name: str, entry: dict, root: Path, installed, history: Path,
                   workspace_file: Path, target: sync_project.Target | None) -> list[Check]:
    """One registered project's lines: its pin, its repo, worktrees and state directories, its testkit contract,
    its task records and what `atc sync` would write from ``target``, no line without one; a project whose
    repository no command can work in ends after its directories, its `repo` line naming why."""
    checks: list[Check] = []
    project_path = (root / entry["repo"]).resolve()
    problem = None if managed_worktree is None else managed_worktree.repository_problem(name, str(project_path))
    if problem is None and project_path.is_dir():
        checks.append(pin_check(SimpleNamespace(name=name, repo=str(project_path)), installed, history))
    for field in ("repo", "worktrees", "state"):
        path = (root / entry[field]).resolve()
        exists = path.is_dir()
        if field == "repo" and problem is not None:
            checks.append(Check(f"projects.{name}.repo", "ERROR",
                                f"{problem.token}: {problem.detail}; fix: {problem.hint}"))
            continue
        missing = "ERROR" if field == "repo" else "NOT_INITIALIZED"
        checks.append(Check(f"projects.{name}.{field}", "READY" if exists else missing, str(path)))
    if problem is not None or not project_path.is_dir():
        return checks
    import testkit_contract
    if testkit_contract.record(project_path) is not None:
        problems = testkit_contract.problems(project_path, hooks=True)
        checks.append(Check(f"projects.{name}.testkit", "ERROR" if problems else "READY",
                            '; '.join(problems) if problems else 'version, artifact, hook and CI contract current'))
    checks += record_checks(name, project_path)
    if target is None:
        return checks
    label = target_label(target, root)
    ahead = sync_project.behind_lock(project_path, root, target)
    if ahead:
        checks.append(Check(f"projects.{name}.integration", "READY",
                            f"locked at {ahead[:7]}, ahead of {target.tag or target.revision[:7]}; sync never moves "
                            "it back"))
        return checks
    try:
        plan = sync_project.build_plan(project_path, root, target,
                                       tool_dirs=validator.load_skill_harnesses(workspace_file).get(name, validator.TOOL_DIRS))
    except ValueError as exc:
        checks.append(Check(f"projects.{name}.integration", "ERROR", str(exc)))
        return checks
    collisions = [item for item in plan if item.action == "collision"]
    drift = [item for item in plan if item.action in ("create", "update", "prune")]
    if collisions:
        checks.append(
            Check(
                f"projects.{name}.integration",
                "ERROR",
                f"{len(collisions)} ownership/policy collisions",
            )
        )
    elif drift:
        checks.append(
            Check(f"projects.{name}.integration", "ERROR", f"{len(drift)} items differ from {label}; "
                                                                    f"fix: atc sync {name}")
        )
    else:
        managed = sum(1 for item in plan if "managed adapter" in item.detail)
        checks.append(Check(f"projects.{name}.integration", "READY", f"{managed} managed adapters current with {label}"))
    return checks


def worktree_check(root: Path, environ: dict[str, str]) -> Check:
    if managed_worktree is None:
        return Check("atc-worktree", "ERROR", f"the shared capability could not be loaded: {WORKTREE_IMPORT_ERROR}")
    return Check("atc-worktree", *managed_worktree.readiness(root, environ, os.path.expanduser("~")))


def diagnose(root: Path = ROOT, environ: dict[str, str] | None = None, checkout: Path | None = None,
             record: object = None, readings: dict | None = None) -> list[Check]:
    """``checkout`` is the canonical checkout the guard reads, by default ``root``; ``record`` stands for the
    installed `direct_url.json` in tests. ``readings``, when given, receives the host readings the lines are built
    from, under their `--json` field names: `worker_pool`, `host`, `memory` and `leftovers`. A
    `workspace.yaml` that cannot be used ends the list after the host's own checks: what comes later would read an
    empty map and name faults that are not there."""
    import content
    import release_pin
    environ = environ if environ is not None else dict(os.environ)
    readings = {} if readings is None else readings
    checks = [Check("workspace root", "READY", str(root.resolve())), checkout_check(checkout or root)]

    env_problems = validator.workspace_env_problems(root, environ)
    if "ATC_ROOT" not in env_problems:
        checks.append(Check("ATC_ROOT", "READY", "unset (optional override; tools locate this checkout themselves)"))
    elif env_problems["ATC_ROOT"]:
        checks.append(Check("ATC_ROOT", "ERROR", env_problems["ATC_ROOT"]))
    else:
        checks.append(Check("ATC_ROOT", "READY", f"{environ['ATC_ROOT']} (same checkout)"))
    atc_path = shutil.which("atc", path=environ.get("PATH", os.environ.get("PATH", "")))
    checks.append(
        Check(
            "atc command",
            "READY" if atc_path else "ERROR",
            atc_path or "not on PATH; skills call it; the Owner installs a release tag: "
                        + release_pin.install_command("<source>", "<tag>"),
        )
    )
    readings["worker_pool"] = worker_pool(environ)
    checks += worker_pool_checks(environ, readings["worker_pool"])
    readings["host"] = host_work(environ)
    checks += host_checks(readings["host"])
    checks += environment_checks()
    readings["memory"] = memory(environ)
    checks += memory_checks(environ, readings["memory"])

    workspace_file = root / "workspace.yaml"
    validator.FAILURES.clear()
    configured_root, projects = validator.load_and_check_workspace_yaml(workspace_file)
    if validator.FAILURES:
        fix = "" if workspace_file.exists() else f"; fix: {cli_conventions.NO_WORKSPACE_HINT}"
        map_check = Check("workspace.yaml", "ERROR", "; ".join(validator.FAILURES) + fix)
    elif configured_root and Path(configured_root).expanduser().resolve() != root.resolve():
        map_check = Check("workspace.yaml", "ERROR", "workspace_root does not match the workspace directory")
    else:
        map_check = Check("workspace.yaml", "READY", f"{len(projects)} registered projects")
    checks.append(map_check)

    uv_path = shutil.which("uv")
    checks.append(Check("uv", "READY" if uv_path else "ERROR", uv_path or "not found on PATH"))
    python_ok = sys.version_info[:2] == (3, 12)
    checks.append(
        Check(
            "Python",
            "READY" if python_ok else "ERROR",
            f"{sys.version.split()[0]} at {sys.executable}; tooling requires 3.12",
        )
    )
    checks.append(Check("PyYAML", "READY", f"{yaml.__version__}"))
    if map_check.status == "ERROR":
        readings["leftovers"] = None
        return checks

    history = release_pin.history(root)
    installed = release_pin.installed(repo=lambda: history)
    with contextlib.ExitStack() as stack:
        target, line = open_target(stack, root)
        checks.append(line)
        if target is not None or content.is_workspace_checkout(root):
            checks.append(root_adapter_check(root, target))
        checks.append(worktree_check(root, environ))
        for name, entry in projects.items():
            checks += project_checks(name, entry, root, installed, history, workspace_file, target)

    checks += hook_checks(workspace_file)
    readings["leftovers"] = leftover_lists(root, environ)
    checks += leftover_checks(readings["leftovers"])
    return apply_skew(checks, *skew_check(root, record))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="atc doctor", allow_abbrev=False, **cli_conventions.form(
        "Diagnose local Agent Traffic Control runtime readiness; changes nothing.",
        "Prints one verdict line and the checks that are not READY; -v prints every check, the work\n"
        "registered on the host and the host test worker pool: the runs holding or waiting for workers.",
        exit="0 no check reports ERROR; 1 a check reports ERROR; 2 usage error",
        see="README.md § Commands"))
    cli_conventions.add_verbose(parser)
    cli_conventions.add_json(parser)
    return parser


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    args = build_parser().parse_args(argv)
    readings: dict = {}
    checks = diagnose(root, readings=readings)
    errors = sum(check.status == "ERROR" for check in checks)
    notes = sum(check.status == "NOTE" for check in checks)
    not_initialized = sum(check.status == "NOT_INITIALIZED" for check in checks)
    warnings = sum(check.status == "WARN" for check in checks)
    refusal = cli_conventions.Refusal(
        "NOT_READY", "each ERROR line names the check and what it found; a NOTE follows from the installed atc",
        "fix the ERROR checks, then run atc doctor again") if errors else None
    if args.json:
        result = {"error_count": errors, "warning_count": warnings, "note_count": notes,
                  "not_initialized_count": not_initialized,
                  "checks": [{"name": c.name, "status": c.status, "detail": c.detail,
                              **({"follows": "installed atc"} if c.status == "NOTE" else {})} for c in checks],
                  "worker_pool": readings["worker_pool"], "host": readings["host"],
                  "memory": readings["memory"], "leftovers": readings["leftovers"]}
        if refusal is not None:
            return cli_conventions.refuse(refusal, True, **result)
        print(json.dumps({"verdict": "READY", "hint": None, **result}, indent=2))
        return cli_conventions.OK
    print(f"{'NOT_READY' if errors else 'READY'} doctor: {errors} error(s), {warnings} warning(s), "
          f"{not_initialized} not initialized, {notes} note(s)")
    for check in checks:
        if args.verbose or check.status != "READY":
            print(f"  {check.status:15} {check.name}: {check.detail}")
    if args.verbose:
        from atc_testkit import status as pool_status
        print("  test workers:")
        try:
            pool = pool_status.lines(pool_status.collect(dict(os.environ)))
        except locations.Refusal as unread:  # the `worker pool` check above is its ERROR
            pool = [f"not read: {unread.token} {unread.detail}"]
        for line in pool:
            print(f"    {line}")
    if refusal is not None:
        sys.stdout.flush()
        return cli_conventions.refuse(refusal)
    return cli_conventions.OK


if __name__ == "__main__":
    sys.exit(main())
