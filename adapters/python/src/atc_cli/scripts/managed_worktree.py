#!/usr/bin/env python3
"""Task worktrees from the workspace map: create, find, resume, audit and remove (contract 2).

Every path derives from workspace.yaml, the task ID and the harness that runs it: directory
`<project.worktrees>/<harness>+<ID>`, branch `<harness>+<ID>`, lock reason `<harness>:<ID>`. `atc task`
drives every operation; the canonical skill `shared/skills/atc-worktree/SKILL.md` documents the contract.
A task's worktree is found from its record's `branch`.
"""

from __future__ import annotations

import ctypes
import functools
import os
import re
import stat
import subprocess
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path

import cli_conventions
import git_preflight as gp
from atc_testkit import locations, owner as candidate_owner, scratch
import workspace_files

ROOT = Path(__file__).resolve().parents[5]
CONTRACT = 2
HARNESSES = ("claude", "codex", "dsh")
CODEX_SETTING = "CODEX_HOME"  # the user's own setting: it names no session
HARNESS_SIGNS = {"claude": ("CLAUDECODE",), "codex": ("CODEX_",), "dsh": ("DSH_",)}
REMOTE = "origin"
ARCHIVE_PREFIX = "archive/"
FILE_ATTRIBUTE_REPARSE_POINT = 0x400
# A probe covers only the deepest existing directory, so a refusal deeper in a
# missing worktrees root is recognised from Git's own message.
PERMISSION_TEXT = re.compile(r"permission denied|access is denied|operation not permitted", re.IGNORECASE)

HINTS = {
    "ALREADY_EXISTS": "atc task resume {task}",
    "NO_WORKTREE": "the task's worktree, if any: atc task list {task} -v",
    "IDENTITY_MISMATCH": "the worktree or branch belongs to something else; ask the Owner",
    "IDENTITY_AMBIGUOUS": "the worktree's lock is missing, so its holder is unknown; ask the Owner",
    "PATH_UNSAFE": "stop and hand to the Owner",
    "WORKTREE_DIRTY": "commit or discard the worktree's changes, then run it again",
    "NOT_MERGED": "integrate the task first, or close it with --abandon",
    "ARCHIVE_MISMATCH": "the tag archive/{task} exists at another commit; ask the Owner",
    "PERMISSION_DENIED": "sandbox, ACL or a busy directory; leave the directory or get approval, then run it again",
    "UNSUPPORTED_ENVIRONMENT": "a local capability is missing; fix it before running it again",
    "CANDIDATE_LEFTOVER": "the next test run prunes it",
    "CANDIDATE_IN_USE": "its run is still going; leave it until that ends",
}
ENVIRONMENT_CODES = {"PERMISSION_DENIED", "UNSUPPORTED_ENVIRONMENT"}


@dataclass
class Result:
    code: str
    target: str
    detail: str = ""
    evidence: dict = field(default_factory=dict)


def refusal(result: Result, task: str = "ID") -> cli_conventions.Refusal:
    """``result`` as the refusal a command prints: exit 2 when the environment is at fault."""
    detail = ": ".join(filter(None, (result.target, result.detail)))
    return cli_conventions.Refusal(result.code, detail, HINTS[result.code].format(task=task),
                                   cli_conventions.ERROR if result.code in ENVIRONMENT_CODES else cli_conventions.STOP)


class Stop(Exception):
    def __init__(self, result: Result) -> None:
        super().__init__(result.code)
        self.result = result


def filesystem_refusal_stops(function):
    """A filesystem refusal anywhere below ``function`` (an ACL, a busy or vanished entry) is `PERMISSION_DENIED`."""
    @functools.wraps(function)
    def guarded(ctx, *args, **kwargs):
        try:
            return function(ctx, *args, **kwargs)
        except OSError as exc:
            raise Stop(Result("PERMISSION_DENIED", exc.filename or ctx.project.worktrees,
                              f"{type(exc).__name__}: {exc.strerror or exc}")) from exc
    return guarded


class ProbeLeftBehind(Stop):
    """A writability probe was created but could not be removed; never confused with any other refusal."""


@dataclass(frozen=True)
class Project:
    name: str
    repo: str
    worktrees: str
    state: str | None


@dataclass(frozen=True)
class Workspace:
    root: str
    projects: dict[str, Project]


@dataclass(frozen=True)
class ExternalRoot:
    tool: str
    path: str | None
    evidence: str


def key(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))


def within(child: str, parent: str) -> bool:
    """True when ``child`` is ``parent`` or lies under it, compared lexically."""
    c, p = key(child), key(parent)
    return c == p or c.startswith(p.rstrip(os.sep) + os.sep)


def disjoint(a: str, b: str) -> bool:
    return not (within(a, b) or within(b, a))


def workspace(root: Path) -> Workspace:
    """The validated map of the workspace directory ``root``, or the refusal MAP_INVALID with every problem."""
    root_str = os.path.normpath(str(root))
    workspace_files.FAILURES.clear()
    configured, entries = workspace_files.load_and_check_workspace_yaml(root / "workspace.yaml")
    problems = list(workspace_files.FAILURES)
    workspace_files.FAILURES.clear()
    if configured and key(os.path.expanduser(configured)) != key(root_str):
        problems.append(f"workspace_root {configured} does not match the checkout {root_str}")
    if problems:
        raise workspace_files.map_invalid("; ".join(problems))
    projects = {
        name: Project(name, *(os.path.normpath(os.path.join(root_str, entry[f])) for f in ("repo", "worktrees", "state")))
        for name, entry in entries.items()
    }
    return Workspace(root_str, projects)


def root_project(ws: Workspace) -> Project:
    """The governance repository as a worktree target, named `root`: never an entry of ``ws.projects``, and without
    state. Its repository is the `governance_checkout` of `workspace.yaml`, else the workspace directory; its
    worktrees stay under the workspace directory's `worktrees/root/`."""
    import content
    checkout = content.governance_checkout(Path(ws.root))
    repo = ws.root if checkout is None or content.is_workspace_checkout(Path(ws.root)) else os.path.normpath(str(checkout))
    return Project(workspace_files.ROOT_TOPICS_NAME, repo,
                   os.path.join(ws.root, *workspace_files.ROOT_WORKTREES.split("/")), None)


def infer_project(ws: Workspace, cwd: str) -> Project | None:
    """The project whose repository or worktrees root holds ``cwd``; the deepest root wins.

    Under the root's worktrees root it is the root; elsewhere in the canonical checkout it is nothing.
    """
    root = root_project(ws)
    if within(cwd, root.worktrees):
        return root
    matches = [(len(key(path)), project) for project in ws.projects.values()
               for path in (project.repo, project.worktrees) if within(cwd, path)]
    return max(matches, key=lambda m: m[0])[1] if matches else None


def registered(ws: Workspace) -> list[str]:
    """The names `--project` takes: `root`, then the registered projects."""
    return [workspace_files.ROOT_TOPICS_NAME, *sorted(ws.projects)]


def project(ws: Workspace, name: str) -> Project:
    """The registered project ``name``, or `root`, with a repository commands can work in (`usable`); else the
    refusal UNKNOWN_PROJECT."""
    found = root_project(ws) if name == workspace_files.ROOT_TOPICS_NAME else ws.projects.get(name)
    if found is None:
        raise workspace_files.unknown_project(name, registered(ws))
    return usable(ws, found)


DECLARED, WORKSPACE = "declared", "workspace"  # where `root`'s repository comes from (`repository_problem`)
# Git's words for a folder that holds no checkout; any other message is about a repository it refuses.
NO_REPOSITORY = re.compile(r"not a git repository|must be run in a work tree")


def repository_problem(name: str, repo: str, root: str = "") -> cli_conventions.Refusal | None:
    """Why no command can work in ``repo``, the repository of ``name``: the one answer every command and the hook give
    for its state (shared/conformance/CLI.md § Tokens). ``root`` is empty for a registered project, DECLARED for a
    `governance_checkout`, WORKSPACE for the workspace directory without one."""
    import content
    is_folder = os.path.isdir(repo)
    top, sha, message = gp.top_and_main(Path(repo)) if is_folder else ("", "", "")
    is_top = bool(top) and gp.same_path(Path(top), Path(repo))
    if root == DECLARED and not is_top:
        return content.invalid_checkout(repo, message)
    if not is_folder:
        return cli_conventions.Refusal(
            "NOT_INITIALIZED", f"{name}: {repo}, its repo path in workspace.yaml, is missing",
            "clone the project there, or fix its repo path in workspace.yaml")
    if not top and not NO_REPOSITORY.search(message):
        return cli_conventions.Refusal("GIT_FAILED", f"{name}: {message}",
                                       "do what Git's message says, then run it again", cli_conventions.ERROR)
    if not is_top and root == WORKSPACE:
        return cli_conventions.Refusal(
            "NOT_A_REPOSITORY", f"the workspace folder {repo} is no Git repository, so root has no tasks",
            "name a registered project; the tasks of every one: atc task list --all")
    if not is_top:
        return cli_conventions.Refusal("NOT_A_REPOSITORY", f"{name}: {repo} is not the top of a Git checkout",
                                       "correct its repo path in workspace.yaml, or clone the project there")
    if not sha:
        return cli_conventions.Refusal("NO_MAIN", f"{name}: {repo} has no main branch", cli_conventions.NO_MAIN_HINT,
                                       cli_conventions.ERROR)
    return None


def problem_of(ws: Workspace, project: Project) -> cli_conventions.Refusal | None:
    """`repository_problem` of ``project`` as the map names it."""
    import content
    if project.name != workspace_files.ROOT_TOPICS_NAME:
        return repository_problem(project.name, project.repo)
    declared = content.governance_checkout(Path(ws.root)) is not None
    return repository_problem(project.name, project.repo, DECLARED if declared else WORKSPACE)


def usable(ws: Workspace, project: Project) -> Project:
    """``project``, or the refusal its repository's state gives."""
    if (problem := problem_of(ws, project)) is not None:
        raise problem
    return project


def repositories(ws: Workspace) -> list[tuple[Project, cli_conventions.Refusal | None]]:
    """What a command over every repository goes through, each with its problem: `root`, left out when the workspace
    directory is no repository, then the registered projects by name."""
    root = root_project(ws)
    problem = problem_of(ws, root)
    left_out = problem is not None and problem.token == "NOT_A_REPOSITORY"
    return [*([] if left_out else [(root, problem)]),
            *((one, problem_of(ws, one)) for _, one in sorted(ws.projects.items()))]


def harness_signs(environ: dict[str, str]) -> dict[str, list[str]]:
    """The variables that name each harness found in the environment, in name order."""
    found = {harness: sorted(name for name in environ if name != CODEX_SETTING
                             and any(name == sign or (sign.endswith("_") and name.startswith(sign)) for sign in signs))
             for harness, signs in HARNESS_SIGNS.items()}
    return {harness: names for harness, names in found.items() if names}


def detect_harness(environ: dict[str, str]) -> str | None:
    """The harness the environment names: one of HARNESSES, or None when none or several match."""
    found = list(harness_signs(environ))
    return found[0] if len(found) == 1 else None


def identity(harness: str, task_id: str) -> str:
    """The directory and branch name of a task worktree."""
    return f"{harness}+{task_id}"


def external_roots(ws: Workspace, environ: dict[str, str], home: str) -> list[ExternalRoot]:
    """Worktree roots other tools manage with a lifecycle of their own."""
    codex_home = environ.get("CODEX_HOME") or os.path.join(home, ".codex")
    try:
        with open(os.path.join(codex_home, "config.toml"), "rb") as fh:
            configured = tomllib.load(fh).get("desktop", {}).get("git-worktree-root")
    except FileNotFoundError:
        configured = None
    except (OSError, tomllib.TOMLDecodeError, AttributeError):
        configured = False
    if configured is False:
        roots = [ExternalRoot("codex-app", None, "UNVERIFIED")]
    elif isinstance(configured, str) and configured.strip():
        roots = [ExternalRoot("codex-app", os.path.normpath(os.path.expanduser(configured)), "CONFIG-ONLY")]
    else:
        roots = [ExternalRoot("codex-app", os.path.normpath(os.path.join(codex_home, "worktrees")), "DOCUMENTED")]
    for repo in (ws.root, *(project.repo for project in ws.projects.values())):
        roots.append(ExternalRoot("claude-code", os.path.join(repo, ".claude", "worktrees"), "DOCUMENTED"))
    return roots


def overlapping_roots(project: Project, externals: list[ExternalRoot]) -> list[ExternalRoot]:
    return [r for r in externals if r.path is not None and not disjoint(r.path, project.worktrees)]


def is_reparse(path: str) -> bool:
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False
    return bool(getattr(st, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT) or stat.S_ISLNK(st.st_mode)


def own_link(link: str, top: str) -> bool:
    """Whether a link in the worktree ``top`` is one its project or the task's tools made: it lies in a virtual
    environment or leads to a place in the worktree. `git worktree remove` unlinks it and never enters it; on Windows,
    where the entry can be a junction, that is not known, so there no link is."""
    return scratch.SYMLINKS and (scratch.environment_link(link, (top,))
                                 or within(os.path.realpath(link), os.path.realpath(top)))


def first_foreign_link(top: str) -> str | None:
    """Walk ``top`` without entering any reparse point; return the first one that is no ``own_link``."""
    pending = [top]
    while pending:
        current = pending.pop()
        with os.scandir(current) as it:
            for entry in it:
                st = entry.stat(follow_symlinks=False)
                if getattr(st, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT or stat.S_ISLNK(st.st_mode):
                    if not own_link(entry.path, top):
                        return entry.path
                elif stat.S_ISDIR(st.st_mode):
                    pending.append(entry.path)
    return None


ERROR_SHARING_VIOLATION = 32
DELETE_ACCESS = 0x00010000
SHARE_ALL = 0x7  # FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE
OPEN_EXISTING = 3
OPEN_FLAGS = 0x02000000 | 0x00200000  # FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT

if os.name == "nt":
    from ctypes import wintypes

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.CreateFileW.restype = wintypes.HANDLE
    _kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                      wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    INVALID_HANDLE = wintypes.HANDLE(-1).value


def _held(path: str) -> bool:
    """Whether another process holds ``path`` open without delete sharing: a ``DELETE`` open with every share mode
    fails with a sharing violation exactly then. The handle is closed at once; nothing changes. Windows only."""
    handle = _kernel32.CreateFileW("\\\\?\\" + os.path.abspath(path), DELETE_ACCESS, SHARE_ALL, None,
                                   OPEN_EXISTING, OPEN_FLAGS, None)
    if handle == INVALID_HANDLE:
        return ctypes.get_last_error() == ERROR_SHARING_VIOLATION
    _kernel32.CloseHandle(handle)
    return False


def first_held_in_tree(top: str) -> str | None:
    """The first entry of ``top``, itself included, that another process holds open (a working directory, an open
    file); Windows only, since elsewhere such a handle never stops a removal. Reparse points are not entered."""
    if os.name != "nt":
        return None
    if _held(top):
        return top
    pending = [top]
    while pending:
        with os.scandir(pending.pop()) as it:
            for entry in it:
                if _held(entry.path):
                    return entry.path
                if entry.is_dir(follow_symlinks=False):
                    pending.append(entry.path)
    return None


def git(repo: str, *args: str, readonly: bool = False, input: str | None = None) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in gp.SCRUBBED_ENV}
    env["GIT_OPTIONAL_LOCKS"] = "0"
    cmd = ["git", *(["--no-optional-locks"] if readonly else []), "-C", repo, *args]
    try:
        if input is not None:
            # Git's ref protocol requires LF bytes on Windows as well as POSIX.
            result = subprocess.run(cmd, input=input.encode("utf-8"), capture_output=True, env=env)
            return subprocess.CompletedProcess(result.args, result.returncode,
                                               result.stdout.decode("utf-8", errors="replace"),
                                               result.stderr.decode("utf-8", errors="replace"))
        # Closed stdin keeps filesystem mutations noninteractive.
        return subprocess.run(
            cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env
        )
    except FileNotFoundError as exc:
        raise Stop(Result("UNSUPPORTED_ENVIRONMENT", repo, "git not found on PATH")) from exc


def git_ok(repo: str, *args: str, readonly: bool = True) -> str:
    result = git(repo, *args, readonly=readonly)
    if result.returncode != 0:
        raise Stop(Result("UNSUPPORTED_ENVIRONMENT", repo, f"git {' '.join(args)}: {first_line(result.stderr)}"))
    return result.stdout.strip()


def first_line(text: str) -> str:
    return next((line.strip() for line in text.splitlines() if line.strip()), "")


def git_available(repo: str) -> bool:
    """False when Git cannot be executed at all, as opposed to refusing an argument."""
    try:
        git(repo, "--version", readonly=True)
    except Stop:
        return False
    return True


def supports_lock_reason(repo: str) -> bool:
    help_text = git(repo, "worktree", "add", "-h", readonly=True)
    return "--reason" in help_text.stdout + help_text.stderr


def list_worktrees(repo: str) -> list[dict]:
    entries: list[dict] = []
    for block in git_ok(repo, "worktree", "list", "--porcelain").split("\n\n"):
        entry: dict = {}
        for line in block.splitlines():
            name, _, value = line.partition(" ")
            entry[name] = value
        if "worktree" in entry:
            entry["worktree"] = os.path.normpath(entry["worktree"])
            entry["branch"] = entry.get("branch", "").removeprefix("refs/heads/") or None
            entries.append(entry)
    return entries


def probe(directory: str, create, remove) -> bool:
    """Create and remove one probe entry; a probe that cannot be removed is reported, never left silently."""
    path = os.path.join(directory, f"hami-worktree-probe-{os.getpid()}")
    try:
        create(path)
    except OSError:
        return False
    try:
        remove(path)
    except OSError as exc:
        raise ProbeLeftBehind(Result("PERMISSION_DENIED", path, f"probe left behind; remove it by hand ({exc.strerror or exc})")) from exc
    return True


def dir_writable(directory: str) -> bool:
    return probe(directory, lambda p: os.close(os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY)), os.remove)


def subdir_creatable(directory: str) -> bool:
    """The right Git needs at the destination: creating a subdirectory."""
    return probe(directory, os.mkdir, os.rmdir)


def nearest_existing(path: str) -> str:
    while not os.path.isdir(path) and os.path.dirname(path) != path:
        path = os.path.dirname(path)
    return path


def metadata_writable(repo: str) -> bool:
    """Probe the common Git dir and its worktrees/ dir."""
    common = git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir", readonly=True).stdout.strip()
    if not common:
        return False
    return all(dir_writable(d) for d in (common, os.path.join(common, "worktrees")) if os.path.isdir(d))


def require_writable(repo: str, target: str) -> None:
    if not metadata_writable(repo):
        raise Stop(Result("PERMISSION_DENIED", target, "Git metadata is not writable from this session"))


def check_target_path(ws: Workspace, project: Project, target: str, externals: list[ExternalRoot]) -> None:
    """The path-safety order, lexical only, nothing resolved: inside the root, directly under the project's
    worktrees root, clear of external roots and protected directories, no reparse point on the way."""
    if not within(target, ws.root) or not within(project.worktrees, ws.root) or key(project.worktrees) == key(ws.root):
        raise Stop(Result("PATH_UNSAFE", target, "outside-root"))
    unverified = [r.tool for r in externals if r.path is None]
    if unverified:
        raise Stop(Result("UNSUPPORTED_ENVIRONMENT", target, f"external worktree root unverified: {', '.join(unverified)}"))
    overlap = overlapping_roots(project, externals)
    if key(os.path.dirname(target)) != key(project.worktrees) or overlap:
        detail = "external-root-overlap" if overlap else "outside-root"
        raise Stop(Result("PATH_UNSAFE", target, detail, {"external_roots": [asdict(r) for r in overlap]}))
    protected = [ws.root, *(os.path.join(ws.root, d) for d in ("projects", "worktrees", "state"))]
    for other in ws.projects.values():
        protected += [other.repo, other.state]
    if any(within(p, target) for p in protected):
        raise Stop(Result("PATH_UNSAFE", target, "protected"))
    reparse = first_reparse_on_path(ws.root, target)
    if reparse is not None:
        raise Stop(Result("PATH_UNSAFE", target, "reparse", {"reparse_point": reparse}))


def first_reparse_on_path(root: str, path: str) -> str | None:
    """lstat every existing component below ``root`` down to ``path``."""
    relative = os.path.relpath(path, root).split(os.sep)
    for depth in range(1, len(relative) + 1):
        component = os.path.join(root, *relative[:depth])
        if is_reparse(component):
            return component
    return None


def check_resolved(target: str) -> None:
    """Only now resolve, and require it to equal the lexical path."""
    resolved = os.path.realpath(target)
    if key(resolved) != key(target):
        raise Stop(Result("PATH_UNSAFE", target, "resolved-mismatch", {"resolved": resolved}))


@dataclass
class Context:
    ws: Workspace
    project: Project
    externals: list[ExternalRoot]


def context(root: Path, environ: dict[str, str], name: str, home: str | None = None) -> Context:
    ws = workspace(root)
    return Context(ws, project(ws, name), external_roots(ws, environ, home if home is not None else os.path.expanduser("~")))


def commit_of(repo: str, rev: str) -> str | None:
    result = git(repo, "rev-parse", "--verify", "--quiet", rev + "^{commit}", readonly=True)
    return result.stdout.strip() if result.returncode == 0 else None


def is_ancestor(repo: str, ancestor: str, descendant: str) -> bool:
    return git(repo, "merge-base", "--is-ancestor", ancestor, descendant, readonly=True).returncode == 0


def branch_present(repo: str, branch: str) -> bool | None:
    """Whether the local branch exists; None when Git cannot say."""
    return {0: True, 1: False}.get(git(repo, "show-ref", "--verify", "--quiet", "refs/heads/" + branch, readonly=True).returncode)


def find(ctx: Context, branch: str) -> dict | None:
    """The registered worktree that has ``branch`` checked out, other than the main checkout."""
    return next((e for e in list_worktrees(ctx.project.repo)[1:] if e.get("branch") == branch), None)


@filesystem_refusal_stops
def create(ctx: Context, harness: str, task_id: str) -> Result:
    """The task's worktree and branch from main, locked with `<harness>:<ID>`."""
    name = identity(harness, task_id)
    target = os.path.join(ctx.project.worktrees, name)
    repo = ctx.project.repo
    check_target_path(ctx.ws, ctx.project, target, ctx.externals)
    if os.path.lexists(target):
        registered = any(key(e["worktree"]) == key(target) for e in list_worktrees(repo)[1:])
        return Result("ALREADY_EXISTS" if registered else "PATH_UNSAFE", target, "" if registered else "unregistered")
    holder = next((e for e in list_worktrees(repo)[1:]
                   if (e.get("branch") or "").endswith(f"+{task_id}") and e.get("branch") != name), None)
    if holder is not None:
        return Result("IDENTITY_MISMATCH", target, f"task {task_id} is held by {holder['branch']}")
    if branch_present(repo, name):
        return Result("IDENTITY_MISMATCH", target, f"branch {name} exists without this worktree")
    check_resolved(target)
    base = commit_of(repo, "main")
    if base is None:
        return Result("UNSUPPORTED_ENVIRONMENT", repo, "cannot resolve main")
    if not supports_lock_reason(repo):
        return Result("UNSUPPORTED_ENVIRONMENT", repo, "git worktree add does not support --lock --reason")
    require_writable(repo, target)
    # Git creates the worktrees root itself; probe the deepest directory that exists.
    destination = nearest_existing(ctx.project.worktrees)
    if not subdir_creatable(destination):
        return Result("PERMISSION_DENIED", target, f"cannot create directories under {destination} from this session")
    # The SHA, not the name, so the reported base is exactly the commit the worktree starts from.
    added = git(repo, "worktree", "add", "--lock", "--reason", f"{harness}:{task_id}", "-b", name, target, base)
    if added.returncode == 0:
        return Result("OK", target, evidence={"branch": name, "base": base})
    evidence = {"git": first_line(added.stderr)}
    if branch_present(repo, name):
        return Result("IDENTITY_MISMATCH", target, f"branch {name} was created by another process", evidence)
    if PERMISSION_TEXT.search(added.stderr) or not metadata_writable(repo):
        return Result("PERMISSION_DENIED", target, "Git metadata or the worktrees root is not writable from this session",
                      evidence)
    return Result("UNSUPPORTED_ENVIRONMENT", target, "git worktree add failed", evidence)


def registered_for(ctx: Context, branch: str | None) -> dict:
    """Git's entry of the worktree that has ``branch``, the one a record binds, checked out; Stop(NO_WORKTREE) for a
    record without a branch and for a branch checked out nowhere."""
    entry = find(ctx, branch) if branch else None
    if entry is None:
        raise Stop(Result("NO_WORKTREE", ctx.project.worktrees,
                          f"no worktree has {branch} checked out" if branch else "the record binds no branch",
                          {"branch_present": branch_present(ctx.project.repo, branch) if branch else False}))
    return entry


def folder_gone(ctx: Context, target: str) -> Result:
    return Result("NO_WORKTREE", target, f"registered but the directory is missing; in {ctx.project.repo} run git "
                                         f"worktree unlock {target}, then git worktree prune")


def checked_out(ctx: Context, branch: str | None) -> str:
    """The folder of the worktree that has ``branch`` checked out; Stop(NO_WORKTREE) without one."""
    target = registered_for(ctx, branch)["worktree"]
    if not os.path.isdir(target):
        raise Stop(folder_gone(ctx, target))
    return target


@filesystem_refusal_stops
def located(ctx: Context, branch: str | None) -> tuple[str, dict]:
    """The worktree of ``branch``, checked: registered, directly under the project's worktrees root, safe."""
    entry = registered_for(ctx, branch)
    target = entry["worktree"]
    check_target_path(ctx.ws, ctx.project, target, ctx.externals)
    if os.path.lexists(target):
        check_resolved(target)
    return target, entry


@filesystem_refusal_stops
def resume(ctx: Context, branch: str | None) -> Result:
    target, entry = located(ctx, branch)
    if not os.path.isdir(target):
        return folder_gone(ctx, target)
    behind = git_ok(ctx.project.repo, "rev-list", "--count", f"{entry.get('HEAD', '')}..main")
    return Result("OK", target, evidence={"branch": branch, "behind_main": int(behind)})


def restoration_evidence(repo: str, target: str, old_reason: str) -> dict:
    """Restore the lock ``old_reason`` after a failed removal and report what reads back."""
    try:
        git(repo, "worktree", "lock", "--reason", old_reason, target)
        entry = next((e for e in list_worktrees(repo)[1:] if key(e["worktree"]) == key(target)), None)
    except Stop:
        return {"restoration_observation": "UNOBSERVABLE", "lock_restored": None}
    return {"lock_restored": (entry or {}).get("locked") == old_reason}


def mutation_failure(repo: str, target: str, what: str, result: subprocess.CompletedProcess,
                     restoration: dict | None = None) -> Result:
    evidence: dict = {"git": first_line(result.stderr), **(restoration or {})}
    try:
        writable = metadata_writable(repo)
    except ProbeLeftBehind as stop:
        evidence["metadata_probe"] = {"result": "leftover", "path": stop.result.target}
        writable = False
    if not writable:
        return Result("PERMISSION_DENIED", target, f"{what}: Git metadata is not writable from this session", evidence)
    return Result("PERMISSION_DENIED", target, what, evidence)


def cleanup_branch_config(repo: str, branch: str) -> dict:
    """Remove local settings of a deleted branch; report conservative skips as warnings."""
    settings = git(repo, "config", "--local", "--get-regexp", rf"^branch\.{re.escape(branch)}\.", readonly=True)
    if settings.returncode == 1:
        return {"branch_config": "absent"}
    if settings.returncode != 0:
        return {"branch_config": "kept", "warning": "could not inspect local branch settings"}
    if git(repo, "show-ref", "--verify", "--quiet", "refs/heads/" + branch, readonly=True).returncode != 1:
        return {"branch_config": "kept", "warning": "branch recreated or its absence is unconfirmed; settings retained"}
    removed = git(repo, "config", "--local", "--remove-section", "branch." + branch)
    if removed.returncode != 0:
        return {"branch_config": "kept", "warning": "local branch settings cleanup failed"}
    return {"branch_config": "removed"}


def lock_problem(target: str, entry: dict) -> Result | None:
    """The worktree `<harness>+<ID>` must have the branch `<harness>+<ID>` and the lock `<harness>:<ID>`: a branch of
    another name, a missing lock or one naming another holder refuses its removal."""
    name = os.path.basename(target)
    if entry.get("branch") != name:
        return Result("IDENTITY_MISMATCH", target, f"branch {entry.get('branch')} does not name {name}")
    reason = entry.get("locked")
    if reason is None:
        return Result("IDENTITY_AMBIGUOUS", target, "lock missing")
    expected = name.replace("+", ":", 1)
    if reason != expected:
        return Result("IDENTITY_MISMATCH", target, f"lock reason {reason!r} does not name {expected}")
    return None


@filesystem_refusal_stops
def assess(ctx: Context, branch: str, abandon: bool = False, task_id: str = "") -> tuple[Result | None, str, dict]:
    """Whether the worktree of ``branch`` may be removed: (refusal or None, target, entry). Changes nothing."""
    target, entry = located(ctx, branch)
    if not os.path.isdir(target):
        return folder_gone(ctx, target), target, entry
    if (problem := lock_problem(target, entry)) is not None:
        return problem, target, entry
    try:
        report = gp.cleanup_preflight(Path(ctx.project.repo), Path(target))
    except gp.GitError as exc:
        return Result("UNSUPPORTED_ENVIRONMENT", target, str(exc)), target, entry
    dirty = report.evidence.get("dirty_paths", [])
    if report.reason == "WORKTREE_DIRTY" or (abandon and dirty):
        return Result("WORKTREE_DIRTY", target, "uncommitted or untracked changes", {"dirty_paths": dirty}), target, entry
    if report.verdict != "REMOVABLE" and not (abandon and report.reason == "NOT_MERGED"):
        code = report.reason if report.reason == "NOT_MERGED" else "PATH_UNSAFE"
        return Result(code, target, report.detail), target, entry
    if abandon:
        tag = ARCHIVE_PREFIX + task_id
        held = commit_of(ctx.project.repo, f"refs/tags/{tag}")
        if held is not None and held != entry.get("HEAD"):
            return Result("ARCHIVE_MISMATCH", target, f"{tag} names {held}"), target, entry
    reparse = first_foreign_link(target)
    if reparse is not None:
        return Result("PATH_UNSAFE", target, "reparse", {"reparse_point": reparse}), target, entry
    held = first_held_in_tree(target)
    if held is not None:
        inside = os.path.relpath(held, target).replace(os.sep, "/")
        return Result("PERMISSION_DENIED", target, f"held open: {inside}; a session or process has its working "
                      "directory or an open file there", {"held": held}), target, entry
    return None, target, entry


@filesystem_refusal_stops
def remove(ctx: Context, branch: str, abandon: bool = False, task_id: str = "") -> Result:
    """Remove the worktree of ``branch`` and the branch: merged into main, or under ``abandon`` kept reachable
    by the local tag `archive/<ID>` at its tip."""
    repo = ctx.project.repo
    refusal, target, entry = assess(ctx, branch, abandon, task_id)
    if refusal is not None:
        return refusal
    require_writable(repo, target)
    tip = entry.get("HEAD", "")
    tag = ARCHIVE_PREFIX + task_id
    if abandon and commit_of(repo, f"refs/tags/{tag}") is None:
        tagged = git(repo, "tag", tag, tip)
        if tagged.returncode != 0:
            return Result("ARCHIVE_MISMATCH", target, f"cannot tag {tag}: {first_line(tagged.stderr)}")
    # The tag as checked, before anything changes: the deletion below verifies it is still there.
    oid = git(repo, "rev-parse", f"refs/tags/{tag}", readonly=True).stdout.strip() if abandon else ""
    reason = entry["locked"]
    unlocked = git(repo, "worktree", "unlock", target)
    if unlocked.returncode != 0:
        return mutation_failure(repo, target, "unlock failed", unlocked)
    removed = git(repo, "worktree", "remove", target)
    if removed.returncode != 0:
        restoration = restoration_evidence(repo, target, reason)
        if "modified or untracked" in removed.stderr.lower():
            return Result("WORKTREE_DIRTY", target, "git refused removal", {"git": first_line(removed.stderr), **restoration})
        return mutation_failure(repo, target, "remove failed", removed, restoration)
    if abandon:
        # Verify the archive tag and compare-and-delete the branch in one ref transaction.
        deleted = git(repo, "update-ref", "--stdin",
                      input=f"start\nverify refs/tags/{tag} {oid}\ndelete refs/heads/{branch} {tip}\nprepare\ncommit\n")
    else:
        deleted = git(repo, "branch", "-d", branch)
    evidence = {"branch": branch, "branch_kept": deleted.returncode != 0, **({"archive": tag} if abandon else {})}
    if deleted.returncode != 0:
        evidence["git"] = first_line(deleted.stderr)
    else:
        evidence.update(cleanup_branch_config(repo, branch))
    return Result("OK", target, "removed", evidence)


def candidate_result(path: str, candidates: str) -> Result | None:
    """An `atc integrate` or `atc test --candidate` candidate under ``candidates``: in use while its owner runs,
    else left over."""
    if not within(os.path.realpath(path), os.path.realpath(candidates)):
        return None
    verdict, data = candidate_owner.state(Path(path))
    detail = candidate_owner.describe(data) + ("" if os.path.isdir(path) else "; record only")
    evidence = {"owner": data, "missing": not os.path.isdir(path)}
    if verdict == "leftover":
        return Result("CANDIDATE_LEFTOVER", path, detail, evidence)
    return Result("CANDIDATE_IN_USE", path, detail, evidence)


@filesystem_refusal_stops
def remove_leftover(ctx: Context, branch: str, check: bool = False) -> Result | None:
    """The empty directory Git left at ``branch``'s managed path after unregistering its worktree: removed, with
    the branch compare-and-deleted, when it is a plain empty directory no worktree holds and the branch is merged
    into main or already gone. None when no such directory exists."""
    repo = ctx.project.repo
    target = os.path.join(ctx.project.worktrees, branch)
    if not os.path.lexists(target):
        return None
    check_target_path(ctx.ws, ctx.project, target, ctx.externals)
    # A registered worktree is never empty (it holds its `.git` file), so the emptiness check refuses one.
    if is_reparse(target) or not os.path.isdir(target):
        return Result("PATH_UNSAFE", target, "the leftover is not a plain directory")
    with os.scandir(target) as entries:
        if next(entries, None) is not None:
            return Result("PATH_UNSAFE", target, "unregistered")
    tip = commit_of(repo, "refs/heads/" + branch)
    if tip is not None:
        main_tip = commit_of(repo, "main")
        if main_tip is None:
            return Result("UNSUPPORTED_ENVIRONMENT", target, "cannot resolve main")
        if not is_ancestor(repo, tip, main_tip):
            return Result("NOT_MERGED", target, f"branch {branch} is not merged into main")
    evidence: dict = {"branch": branch, "branch_present": tip is not None, "branch_kept": False}
    if check:
        return Result("OK", target, "leftover", evidence)
    require_writable(repo, target)
    # rmdir removes only an empty directory, so an entry that arrives after the check stops it.
    os.rmdir(target)
    if tip is not None:
        # Compare-and-delete: a branch that moved since the merge check is kept.
        deleted = git(repo, "update-ref", "-d", "refs/heads/" + branch, tip)
        evidence["branch_kept"] = deleted.returncode != 0
        if deleted.returncode != 0:
            evidence["git"] = first_line(deleted.stderr)
        else:
            evidence.update(cleanup_branch_config(repo, branch))
    return Result("OK", target, "leftover removed", evidence)


@filesystem_refusal_stops
def audit(ctx: Context, environ: dict[str, str] | None = None) -> list[Result]:
    """Every worktree of the project with whether it is removable; unregistered directories are findings."""
    ws, project = ctx.ws, ctx.project
    results: list[Result] = []
    unverified = [r.tool for r in ctx.externals if r.path is None]
    if unverified:
        results.append(Result("UNSUPPORTED_ENVIRONMENT", project.worktrees, f"external worktree root unverified: {', '.join(unverified)}"))
    reparse = first_reparse_on_path(ws.root, project.worktrees) if within(project.worktrees, ws.root) else None
    if reparse is not None:
        results.append(Result("PATH_UNSAFE", project.worktrees, "reparse", {"reparse_point": reparse}))
    entries = list_worktrees(project.repo)
    main_tip = commit_of(project.repo, "main") or ""
    registered = {key(e["worktree"]) for e in entries}
    try:
        candidates = str(locations.locate(environ).tmp / locations.CANDIDATES)
    except locations.Refusal:
        candidates = None
    for entry in entries[1:]:
        found = candidate_result(entry["worktree"], candidates) if candidates else None
        if found is not None:
            results.append(found)
            continue
        if key(os.path.dirname(entry["worktree"])) != key(project.worktrees):
            continue
        evidence = state_evidence(project.repo, entry, main_tip)
        try:
            check_target_path(ws, project, entry["worktree"], [])
            problem = lock_problem(entry["worktree"], entry)
            if problem is not None:
                problem.evidence = evidence
                results.append(problem)
                continue
            results.append(Result("OK", entry["worktree"], removability(evidence), evidence))
        except Stop as stop:
            stop.result.evidence = {**evidence, **stop.result.evidence}
            results.append(stop.result)
    if os.path.isdir(project.worktrees) and reparse is None:
        for child in sorted(os.scandir(project.worktrees), key=lambda e: e.name):
            if key(child.path) not in registered:
                results.append(Result("PATH_UNSAFE", child.path, "unregistered"))
    return results


def state_evidence(repo: str, entry: dict, main_tip: str) -> dict:
    path, head = entry["worktree"], entry.get("HEAD", "")
    evidence: dict = {"branch": entry.get("branch"), "head": head, "locked": "locked" in entry,
                      "lock_reason": entry.get("locked") or None}
    if "prunable" in entry or not os.path.isdir(path):
        evidence.update(missing=True, removable=False)
        return evidence
    status = git(path, "status", "--porcelain", readonly=True)
    evidence["clean"] = status.returncode == 0 and not status.stdout.strip()
    if main_tip and head:
        evidence["merged"] = is_ancestor(repo, head, main_tip)
    evidence["removable"] = evidence["clean"] and evidence.get("merged") is True
    return evidence


def removability(evidence: dict) -> str:
    """The audit line's detail: `removable`, or what keeps the worktree."""
    if evidence.get("removable"):
        return "removable"
    if evidence.get("missing"):
        return "not removable: missing"
    reasons = [reason for reason, holds in (("unmerged", evidence.get("merged") is not True),
                                            ("uncommitted changes", not evidence.get("clean"))) if holds]
    return f"not removable: {', '.join(reasons)}"


def readiness(root: Path, environ: dict[str, str], home: str) -> tuple[str, str]:
    """The doctor line: contract, Git support and disjoint external roots."""
    try:
        ws = workspace(root)
        if not git_available(ws.root):
            return "ERROR", f"contract {CONTRACT}; git is not available"
        asked = next((one.repo for one, problem in repositories(ws) if problem is None), None)
        lock_reason = asked is None or supports_lock_reason(asked)
    except Stop as stop:
        return "ERROR", f"contract {CONTRACT}; {stop.result.code}: {stop.result.detail}"
    except cli_conventions.Refusal as refused:
        return "ERROR", f"contract {CONTRACT}; {refused.token}: {refused.detail}"
    externals = external_roots(ws, environ, home)
    overlaps = [f"{r.tool} {r.path} ({r.evidence}) overlaps {p.name}"
                for p in ws.projects.values() for r in overlapping_roots(p, externals)]
    levels = sorted({f"{r.tool} {r.evidence}" for r in externals})
    answer = "not checked: no repository yet" if asked is None else "yes" if lock_reason else "no"
    detail = f"contract {CONTRACT}; git worktree add --lock --reason: {answer}; "
    unverified = [f"{r.tool} root unverified (not presumed disjoint)" for r in externals if r.path is None]
    if overlaps or unverified:
        return "ERROR", detail + "; ".join(overlaps + unverified)
    detail += f"no overlap among checked external roots ({', '.join(levels)})"
    return ("READY" if lock_reason else "ERROR"), detail


def display_target(target: str, ws: Workspace | None) -> str:
    """A worktree path relative to the workspace root; anything else as given."""
    if ws is None or not within(target, ws.root):
        return target
    return os.path.relpath(target, ws.root).replace(os.sep, "/")
