"""The scratch run behind ``atc test ID`` (docs/TESTKIT.md § Commands)."""
from __future__ import annotations

import argparse
from collections.abc import Mapping, MutableMapping, Sequence
from dataclasses import dataclass
import glob
import json
import os
from pathlib import Path
import posixpath
import re
import shutil
import subprocess
import threading
import time

from . import checkout, config, dependents, desktop, elapsed, evidence, import_edge, inputs, isolation, lines, lint, \
    locations, pace, python_toolchain, scratch, stages, stall
from . import private_directory, timing, verifier_environment
from . import toolchain as toolchains
from . import workers as host_workers
from .git import git_env
from .isolation import drop_hami_variables
from .locations import Refusal
from .pytest_options import is_test

TAIL_LINES = 15
WAIT_STEP, LEAST_WAIT = 1.0, 0.05  # seconds of one wait for a run with a timeout
GUARD_EXIT = 8
PRIVATE_DESKTOP_VARIABLE = "ATC_PRIVATE_DESKTOP"
INTERACTIVE_EXCLUSION = stages.PRIVATE_EXCLUSION
EXCLUSION_NOTE = (f"NOTE private desktop: interactive_desktop tests are excluded; {PRIVATE_DESKTOP_VARIABLE}=0 "
                  "runs on the interactive desktop with them")
PROJECT_DEPTH = 3
# Imports each package of the PYTHONPATH directories, which must load from the tree; then locates, without running
# it, each package of every other project `src` up to PROJECT_DEPTH levels below the tree, which must resolve to the
# tree or not at all: an environment built from another checkout installs that checkout's copy.
IMPORT_GUARD = r"""
import glob, importlib, importlib.util, os, sys
top, depth = sys.argv[1], int(sys.argv[2])
real = lambda path: os.path.normcase(os.path.realpath(path))
tree = real(top) + os.sep
bad = []
def where(name, listed):
    if listed:
        return importlib.import_module(name).__file__
    spec = importlib.util.find_spec(name)
    return None if spec is None else spec.origin or next(iter(spec.submodule_search_locations or ()), None)
def visit(src, rel, listed):
    here = os.path.join(src, *rel)
    if os.path.isfile(os.path.join(here, "__init__.py")):
        name = ".".join(rel)
        try:
            found = where(name, listed)
        except Exception as exc:
            if listed:
                bad.append(f"{name}: {exc!r}")
            return
        if found is not None and not real(found).startswith(tree):
            bad.append(f"{name}: {found} (tree {tree})")
        return
    for child in sorted(os.listdir(here)):
        if os.path.isdir(os.path.join(here, child)) and not child.startswith((".", "_")) and child.isidentifier():
            visit(src, rel + [child], listed)
listed = glob.glob(os.path.join(top, "packages", "*", "src")) + glob.glob(os.path.join(top, "src"))
seen = {real(src) for src in listed}
others = []
for here, dirs, files in os.walk(top):
    rel = os.path.relpath(here, top)
    level = 0 if rel == os.curdir else rel.count(os.sep) + 1
    dirs[:] = [] if level >= depth else sorted(
        name for name in dirs if not name.startswith((".", "_")) and name not in ("src", "node_modules", "tests", "test"))
    src = os.path.join(here, "src")
    if "pyproject.toml" in files and os.path.isdir(src) and real(src) not in seen:
        others.append(src)
for srcs, flag in ((listed, True), (others, False)):
    for src in srcs:
        for child in sorted(os.listdir(src)):
            if os.path.isdir(os.path.join(src, child)) and not child.startswith((".", "_")) and child.isidentifier():
                visit(src, [child], flag)
print("\n".join(bad))
sys.exit(1 if bad else 0)
"""
GUARD_NEXT = ("hint: run with the copy's own environment, built by `atc test ID --sha` or the project's AGENTS.md "
              "preparation in the copy, and its interpreter")


@dataclass(frozen=True)
class Result:
    """A pytest run: its exit code, ``None`` after a timeout or a stall, its output lines, and its stall."""
    code: int | None
    lines: list[str]
    stalled: stall.Stalled | None = None


def resolve_python(argument: str, cwd: str | None = None) -> str:
    """A path-form ``<python>`` against the caller's directory with its last component kept; a bare name on PATH."""
    if "/" in argument or "\\" in argument:
        path = os.path.abspath(os.path.join(cwd or os.getcwd(), argument))
        real = os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path))
        if not os.path.isfile(real):
            raise Refusal("PYTHON_NOT_FOUND", argument)
        return real
    found = shutil.which(argument)
    if found is None:
        raise Refusal("PYTHON_NOT_FOUND", argument)
    return found


def resolve_tree(argument: str) -> Path:
    try:
        tree = Path(os.path.realpath(argument))
        if tree.is_dir():
            return tree
    except (OSError, ValueError):
        pass
    raise Refusal("TREE_NOT_FOUND", argument)


def check_task(task: str) -> None:
    """Refuse a ``--task`` that is not of the task form with ``TASK_INVALID`` (exit 9)."""
    if not scratch.TASK_ID.fullmatch(task):
        raise Refusal("TASK_INVALID", f"{task!r} is not a task ID such as ATC-0008")


def copy_interpreter(root: Path, place: Path) -> str:
    """The interpreter of the copy's own environment: the ``.venv`` of the tree the scratch's registry line names
    inside it, as the export records it, else of ``<scratch>/tree``; ``VENV_MISSING`` without."""
    row = next((row for row in scratch.registered(root) if locations.same_path(row.scratch, place)), None)
    tree = place / "tree"
    if row is not None and row.tree and Path(os.path.realpath(row.tree)).is_relative_to(os.path.realpath(place)):
        tree = Path(row.tree)
    return toolchains.for_tree(tree).interpreter(tree)


def locate_scratch(argument: str, environ: MutableMapping[str, str]) -> tuple[Path, Path]:
    """``<tmp>`` and the scratch, checked and nothing created; a scratch path that holds a file is
    ``SCRATCH_NOT_CREATED``. Refusals exit 9."""
    root = locations.locate(environ).tmp
    place = scratch.resolve_scratch(argument, root)
    if place.exists() and not place.is_dir():
        raise Refusal("SCRATCH_NOT_CREATED", f"{argument}: {place} exists and is no directory")
    return root, place


def claim_scratch(root: Path, place: Path, tree: Path, task: str) -> None:
    """Register the scratch with ``task``, then create it and its data root: every check that can refuse runs
    before this, so no refusal leaves an unregistered directory, and one after it leaves a registered one."""
    scratch.register(root, place, tree, task=task)
    try:
        (place / "qdr").mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise Refusal("SCRATCH_NOT_CREATED", f"{place.name}: {error}") from error


def pythonpath_directories(tree: Path) -> list[str]:
    return [*sorted(path for path in glob.glob(str(tree / "packages" / "*" / "src")) if os.path.isdir(path)),
            *([str(tree / "src")] if (tree / "src").is_dir() else [])]


def capture(command: Sequence[str], cwd: Path, env: Mapping[str, str], private: bool,
            timeout: float | None) -> Result:
    """Run ``command`` with its output collected; a timeout ends its tree and returns code ``None``."""
    process, _kind = desktop.start(command, cwd=cwd, env=env, private=private, new_session=timeout is not None)
    job = host_workers.StageJob(process)
    try:
        chunks: list[bytes] = []
        reader = threading.Thread(target=lambda: chunks.extend(process.stdout), daemon=True)
        reader.start()
        timed_out = not _ended(reader, timeout)
        if timed_out:
            desktop.kill_tree(process.pid)
            reader.join(10.0)
        code = process.wait()
    finally:
        job.close()
    lines = b"".join(chunks).decode("utf-8", errors="replace").splitlines()
    return Result(None if timed_out else code, lines)


def _ended(reader: threading.Thread, timeout: float | None) -> bool:
    """Whether ``reader`` ends within ``timeout`` seconds of the paced clock."""
    if timeout is None:
        reader.join()
        return True
    began = pace.clock()
    while reader.is_alive() and (left := timeout - (pace.clock() - began)) > 0:
        reader.join(max(LEAST_WAIT, min(left, WAIT_STEP)))
    return not reader.is_alive()


def isolate(tree: Path, place: Path, python: str, environ: MutableMapping[str, str]) -> bool:
    """Steps 2 to 4 of the section; whether the run goes to a private desktop."""
    timing.resolve(environ)
    drop_hami_variables(environ)
    for name in config.data_root_variables(tree) or (config.DEFAULT_DATA_ROOT,):
        environ[name] = str(place / "qdr")
    for name, path in toolchains.for_tree(tree).pointed_variables(place).items():
        environ[name] = str(path)
    locations.enter(place, environ)

    directories = pythonpath_directories(tree)
    environ["PYTHONPATH"] = lines.keep_hook(environ, os.pathsep.join(directories))
    os.chdir(tree)
    for directory in directories:
        if not os.path.isdir(directory):
            raise Refusal("PYTHONPATH_MISSING", directory, GUARD_EXIT)

    guard = capture([python, "-c", IMPORT_GUARD, str(tree), str(PROJECT_DEPTH)], tree, environ, False, None)
    if guard.code != 0:
        raise Refusal("COPY_IMPORT_MISMATCH", "\n".join([*guard.lines, GUARD_NEXT]), GUARD_EXIT)
    return private_desktop(environ)


def child_environment(tree: Path, place: Path, environ: Mapping[str, str]) -> dict[str, str]:
    """The environment of a process the run starts: the verifier's (docs/TESTKIT.md § Isolated environment), the
    scratch as its working directory and the run's data roots kept."""
    return isolation.IsolatedRun(place, environ=environ, credentials=config.credential_variables(tree),
                                 toolchain=toolchains.for_tree(tree)).environment(CHILD_STAGE)


def private_desktop(environ: Mapping[str, str]) -> bool:
    """On Windows a run is private unless ``ATC_PRIVATE_DESKTOP=0``; another value than 0 or 1 is refused."""
    value = environ.get(PRIVATE_DESKTOP_VARIABLE, "")
    if value not in ("", "0", "1"):
        raise Refusal("PRIVATE_DESKTOP_INVALID", f"{PRIVATE_DESKTOP_VARIABLE}={value!r}: use 0 for the interactive "
                                                 "desktop, 1 or nothing for a private one")
    return os.name == "nt" and value != "0"


def xdist_installed(python: str, tree: Path, environ: Mapping[str, str]) -> bool:
    return capture([python, "-c", "import xdist"], tree, environ, False, None).code == 0


def pytest_command(python: str, tree: Path, place: Path, environ: Mapping[str, str], private: bool,
                   pytest_arguments: Sequence[str], junit: Path | None = None,
                   xdist: bool | None = None) -> list[str]:
    """The run's pytest command; a private run adds ``not interactive_desktop`` to the caller's ``-m``. In a sandbox
    that restricts the token the base directory is ``bts``: such a run cannot delete the ``bt`` of a run outside."""
    has_xdist = xdist_installed(python, tree, environ) if xdist is None else xdist
    expression, rest = python_toolchain.split_marker(pytest_arguments)
    if private:
        expression = python_toolchain.combine(expression, INTERACTIVE_EXCLUSION)
    base = place / ("bts" if private_directory.sandbox_sids() else "bt")
    options = python_toolchain.pytest_arguments(select=expression, xdist=has_xdist, no_cache=True,
                                                basetemp=base, junit=junit)
    options += python_toolchain.stall_options(stall.seconds(environ))
    return [python, "-m", "pytest", *options, *rest]


def blob_at(worktree: str, sha: str, path: str) -> bytes:
    return subprocess.run(["git", "-C", worktree, "show", f"{sha}:{path}"], capture_output=True, check=True,
                          env=git_env(), stdin=subprocess.DEVNULL, creationflags=scratch.WINDOW_HIDDEN).stdout


TOUCHED = "mutants-touched.txt"


def touched_before(place: Path) -> list[str]:
    try:
        return [line for line in (place / TOUCHED).read_text(encoding="utf-8").splitlines() if line]
    except FileNotFoundError:
        return []


def check_pristine(tree: Path, worktree: str, sha: str, paths: Sequence[str]) -> None:
    """Refuse with ``TREE_NOT_PRISTINE`` (exit 9) when a file of ``paths`` differs from its object at ``sha``,
    carriage returns ignored; a path ``sha`` lacks, or a directory, is left to the mutant that names it."""
    for path in sorted(set(paths)):
        if (tree / path).is_dir():
            continue
        try:
            blob = blob_at(worktree, sha, path)
        except subprocess.CalledProcessError:
            continue
        try:
            same = inputs.text_digest((tree / path).read_bytes()) == inputs.text_digest(blob)
        except OSError:
            same = False
        if not same:
            raise Refusal("TREE_NOT_PRISTINE", f"{path} differs from {sha[:7]}")


# One run (docs/TESTKIT.md § Commands)

TIMEOUT_EXIT = 124
INTERRUPTED_EXIT = 130
QUEUE_INTERRUPTED = "INTERRUPTED while waiting for host workers; no test ran"
PYTEST_INTERRUPTED = 2
PYTEST_NO_TESTS = 5
RUNS = "runs"
LABEL_CHARACTERS = re.compile(r"[^A-Za-z0-9._-]+")
COUNTS = re.compile(r"\b\d+ (?:passed|failed|errors?|skipped|deselected|xfailed|xpassed|warnings?)\b")
SELECTOR_KEY = "selector"
DIRECT_OPTION = "--direct"


def _registered_row(root: Path, place: Path) -> scratch.Row | None:
    return next((row for row in scratch.registered(root) if locations.same_path(row.scratch, place)), None)


def git_lines(directory: Path | str, *args: str) -> list[str] | None:
    done = subprocess.run(["git", "-C", str(directory), *args], capture_output=True, text=True, encoding="utf-8",
                          env=git_env(), stdin=subprocess.DEVNULL, creationflags=scratch.WINDOW_HIDDEN)
    return None if done.returncode else [line for line in done.stdout.splitlines() if line]


def changed_paths(tree: Path, base: str, row: scratch.Row | None) -> list[str]:
    """Paths relative to the repository top that differ from ``base``: the tree's own, or its export's source."""
    if git_lines(tree, "rev-parse", "--show-toplevel") is not None:
        tracked = git_lines(tree, "diff", "--name-only", base)
        if tracked is None:
            raise Refusal("SELECTION_BASE_UNKNOWN", f"{base} names no commit in {tree}")
        untracked = git_lines(tree, "ls-files", "--others", "--exclude-standard", "--full-name") or []
        return sorted({*tracked, *untracked})
    if row is None or not row.source or not row.commit:
        raise Refusal("SELECTION_SOURCE_UNKNOWN", f"{tree} is no Git working tree and its scratch names no source "
                                                  "commit; make it with `atc test ID --sha`")
    paths = git_lines(row.source, "diff", "--name-only", base, row.commit)
    if paths is None:
        raise Refusal("SELECTION_BASE_UNKNOWN", f"{base} or {row.commit} names no commit in {row.source}")
    return paths


def _logged(command: Sequence[str], cwd: Path, env: Mapping[str, str], private: bool, timeout: float | None,
            log: Path, progress: bool, name: str = "tests") -> Result:
    """Run ``command`` with its output written to ``log`` as it arrives; code ``None`` after a timeout.
    ``stall.Stalled`` when it writes nothing for ``ATC_TEST_STALL_SECONDS`` of ``env``."""
    process, kind = desktop.start(command, cwd=cwd, env=env, private=private, new_session=True)
    job = host_workers.StageJob(process)
    try:
        log.write_bytes(stages.log_header(command, cwd, kind, env).encode("utf-8"))
        watch = stall.Watch(process, log=log, name=name, limit=stall.seconds(env), echo=progress, own_session=True,
                            job=job, keep_lines=True)
        code = watch.run(timeout)
    finally:
        job.close()
    return Result(code, watch.lines)


WORKER_OPTION = re.compile(r"^(?:-n|--numprocesses)(?:=?(.+))?$")


def worker_option(arguments: Sequence[str]) -> tuple[int, int, str] | None:
    """The last ``-n``/``--numprocesses`` among ``arguments``: its first index, its last index and its value."""
    found = None
    for at, argument in enumerate(arguments):
        match = WORKER_OPTION.match(argument)
        if match is None:
            continue
        if match.group(1):
            found = (at, at, match.group(1))
        elif at + 1 < len(arguments):
            found = (at, at + 1, arguments[at + 1])
    return found


def distinct_tests(arguments: Sequence[str]) -> list[str]:
    """``arguments`` with each test path once: a path or node ID equal to or below an earlier one, or below a later
    one, is left out, since pytest given a directory and a path in it collects only the narrower. An option, and the
    value of an option that takes one (``is_test``), stays in place and covers nothing."""
    def normal(item: str) -> str:
        file, sep, rest = item.partition("::")
        return posixpath.normpath(file.replace("\\", "/")) + sep + rest

    paths = {index: normal(arguments[index]) for index in range(len(arguments)) if is_test(arguments, index)}

    def covered(index: int) -> bool:
        path = paths[index]
        return any((other == path and at < index) or path.startswith((f"{other}/", f"{other}::"))
                   or (other == "." and path != ".") for at, other in paths.items() if at != index)

    return [item for index, item in enumerate(arguments) if index not in paths or not covered(index)]


DEFAULT_VALUES = ("auto", "logical")


def _without_workers(arguments: Sequence[str]) -> list[str]:
    """``arguments`` without any ``-n``/``--numprocesses`` option, for a collection."""
    arguments = list(arguments)
    while (option := worker_option(arguments)) is not None:
        del arguments[option[0]:option[1] + 1]
    return arguments


def _worker_request(arguments: Sequence[str], tree: Path, environ: Mapping[str, str],
                    xdist: bool = True) -> tuple[stages.Workers | None, list[str]]:
    """The workers a run asks for and its arguments: no ``-n``, ``-n auto`` or ``-n logical`` is the default count
    (``stages.resolve_workers``), written as ``-n auto`` until the grant; ``-n K`` a flag cut to the workers memory
    holds; ``-n 0``, another value, or a Python without pytest-xdist and no ``-n``, ``None`` for one serial token."""
    arguments = list(arguments)
    option = worker_option(arguments)
    if option is None:
        if not xdist:
            return None, arguments
        arguments = [*arguments, "-n", DEFAULT_VALUES[0]]
        option = worker_option(arguments)
    first, last, value = option
    if value in DEFAULT_VALUES:
        return stages.resolve_workers(None, environ, root=tree), arguments
    if not value.isdigit() or not int(value):
        return None, arguments
    workers = stages.resolve_workers(int(value), environ, root=tree)
    if workers.clamp:
        arguments[first:last + 1] = ["-n", str(workers.count)]
    return workers, arguments


def granted_arguments(arguments: list[str], grant: host_workers.Grant, want: int,
                      workers: stages.Workers | None) -> tuple[list[str], str]:
    """The arguments with the count the run got, and the ``workers:`` line naming what cut or delayed it (empty for
    a serial run): ``-n auto``, ``-n logical`` and an ``-n K`` above the grant become the granted count. Two or more
    workers share the tests by ``loadgroup``, as the parallel stage's do, unless an argument names a ``--dist``."""
    option = worker_option(arguments)
    if option is None or workers is None:
        return arguments, ""
    first, last, value = option
    if value in DEFAULT_VALUES or grant.count < want:
        count = 0 if value in DEFAULT_VALUES and grant.count == 1 else grant.count
        arguments = [*arguments[:first], "-n", str(count), *arguments[last + 1:]]
    if run_workers(arguments) > 1 and not any(item.startswith("--dist") for item in arguments):
        arguments = [*arguments, "--dist", "loadgroup"]
    return arguments, workers.granted(grant).line()


def _count(python: str, tree: Path, place: Path, environ: Mapping[str, str], private: bool,
           arguments: Sequence[str]) -> int | None:
    """The tests pytest collects for ``arguments`` (worker options dropped); ``None`` when it cannot tell."""
    command = pytest_command(python, tree, place, environ, private, [*_without_workers(arguments), "--collect-only"],
                             xdist=False)
    return stages.collected_items(command, tree, environ)


@dataclass(frozen=True)
class Sizing:
    """The workers a run asks the host budget for: the request, its pytest arguments and its token counts."""
    workers: stages.Workers | None
    arguments: list[str]
    xdist: bool
    want: int
    floor: int


def size_workers(arguments: Sequence[str], python: str, tree: Path, place: Path, child: Mapping[str, str],
                 private: bool, environ: Mapping[str, str], budget: host_workers.Budget) -> Sizing:
    """The default count is cut to the tests pytest collects, in the host pool only (``stages.Workers.capped``)."""
    xdist = xdist_installed(python, tree, child)
    workers, arguments = _worker_request(arguments, tree, environ, xdist)
    if workers is not None and workers.source == stages.SOURCE_DEFAULT and budget.active:
        workers = workers.capped(_count(python, tree, place, child, private, arguments))
    want, floor = (workers.count, workers.floor()) if workers is not None else (1, 1)
    return Sizing(workers, arguments, xdist, max(1, want), max(1, floor))


def touched(tree: Path, python: str, paths: Sequence[str], environ: Mapping[str, str]) -> import_edge.Edge:
    """The test paths the declared selector prints for ``--direct`` (changed test files and the test files that
    import a changed module directly), or the changed test files of the tree when it fails, each with the test files
    that import them; for a tree with no ``selector`` key the default import edge (docs/TESTKIT.md § Default import
    edge)."""
    table = config.tool_table(tree)
    selector = table.get(SELECTOR_KEY)
    if isinstance(selector, list) and selector and all(isinstance(item, str) for item in selector) and paths:
        done = capture([python, *selector, *paths, DIRECT_OPTION], tree, environ, False, None)
        try:
            chosen = json.loads(done.lines[-1]) if done.code == 0 and done.lines else None
        except ValueError:
            chosen = None
        if isinstance(chosen, list) and all(isinstance(item, str) for item in chosen):
            return import_edge.with_importers(tree, chosen)
    prefix = (git_lines(tree, "rev-parse", "--show-prefix") or [""])[0]
    relative = [path[len(prefix):] for path in paths if path.startswith(prefix) and path[len(prefix):]]
    if SELECTOR_KEY not in table:
        return import_edge.direct(tree, relative)
    return import_edge.with_importers(tree, import_edge.changed_tests(tree, relative))


def declared_dependents(tree: Path, top: Path) -> dependents.Dependents:
    """``tree``'s ``[tool.atc-testkit.dependents]``; a declaration that breaks § Declared dependents is refused with
    ``ATC_CONFIG_INVALID``."""
    try:
        return dependents.load(tree, top)
    except dependents.DependentsInvalid as error:
        raise Refusal(stages.CONFIG_INVALID, f"{tree / 'pyproject.toml'}: [tool.atc-testkit] {error}",
                      stages.CONFIG_EXIT) from None


def with_declared(chosen: Sequence[str], paths: Sequence[str],
                  declared: dependents.Dependents) -> tuple[list[str], list[str]]:
    """The selector's test paths with the declared dependents ``paths`` select, and one ``DECLARED`` line per test
    path the declaration added."""
    hits = declared.select(paths)
    merged, added = dependents.merge(chosen, hits)
    notes = []
    for test in added:
        more = len(hits[test]) - 1
        notes.append(f"DECLARED {test} <- {hits[test][0]}" + (f" (+{more} more)" if more else ""))
    return merged, notes


def _related(tree: Path, python: str, base: str, paths: Sequence[str], declared: dependents.Dependents,
             child: Mapping[str, str]) -> tuple[list[str] | None, int]:
    """The test paths ``paths`` select, ``[]`` for the full suite and ``None`` when they select none, and the number
    of declared dependents added; the selection's lines are printed."""
    picked = touched(tree, python, paths, child)
    if picked.notes:
        print(*picked.notes, sep="\n", flush=True)
    chosen, notes = with_declared(picked.tests, paths, declared) if not picked.full else ([], [])
    if notes:
        print(*notes, sep="\n", flush=True)
    head = f"RELATED {base}: {len(paths)} changed paths, {'all' if picked.full else len(chosen)} test paths"
    if not chosen and not picked.full:
        print(head, "NO_TESTS no test selected", sep="\n", flush=True)
        return None, 0
    print(head, flush=True)
    return chosen, len(notes)


GROUP_SUFFIX = re.compile(r"(::[^\[@]+(?:\[.*\])?)@[^\]]*$")


def failed_tests(result: Result) -> list[str]:
    """The node IDs of the ``FAILED`` and ``ERROR`` lines of a run, as pytest takes them: without the ``@<group>``
    that pytest-xdist's ``loadgroup`` appends to a grouped test's."""
    return [GROUP_SUFFIX.sub(r"\1", line.split(" ", 1)[1].split(" - ", 1)[0]) for line in result.lines
            if line.startswith(("FAILED ", "ERROR ")) and " " in line]


def summary(result: Result | None, log: Path, slowed: str = "") -> tuple[str, int]:
    """The one console line after a run and the command's exit code; ``None`` is an interrupted wait. ``slowed`` is
    ``pace.slowed_text`` of the run."""
    if slowed and result is not None and (result.stalled is not None or result.code not in (
            0, PYTEST_INTERRUPTED, PYTEST_NO_TESTS)):
        slowed += f", {pace.SHORT_LIMIT}"
    where = f"{slowed}; log: {log}" if slowed else f"log: {log}"
    if result is None:
        return f"INTERRUPTED {where}", INTERRUPTED_EXIT
    if result.stalled is not None:
        return (f"{stall.TOKEN} {result.stalled.name}: no output for {int(result.stalled.silent)}s; {where}",
                stall.EXIT)
    if result.code is None:
        return f"TIMEOUT {where}", TIMEOUT_EXIT
    status = {0: "PASS", 1: "FAIL", PYTEST_INTERRUPTED: "INTERRUPTED", PYTEST_NO_TESTS: "NO_TESTS"}.get(
        result.code, f"ERROR exit {result.code}")
    counts = next((", ".join(COUNTS.findall(line)) for line in reversed(result.lines) if COUNTS.search(line)), "")
    failed = failed_tests(result)
    parts = [status, *([counts] if counts else [])]
    tail = [*([f"failed: {', '.join(failed)}"] if failed else []), where]
    return f"{' '.join(parts)}; {'; '.join(tail)}", result.code


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="atc test", allow_abbrev=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="One isolated pytest run in a scratch, its output kept in a log.",
        epilog="Exit: pytest's code; 124 after --timeout or when the wait for host workers passes its limit,\n"
               "130 when interrupted; 8 for a guard refusal, 9 for a refusal before the run.\n"
               "See: docs/TESTKIT.md § Commands")
    parser.add_argument("--scratch", required=True, metavar="NAME",
                        help="scratch name, a direct child of the ATC temporary root")
    parser.add_argument("--tree", metavar="DIR", help="the tree the tests run in (default: the tree the scratch's registry line "
                                       "names, as the export records it)")
    parser.add_argument("--python", metavar="PATH", help="interpreter that runs pytest (default: the tree's .venv)")
    parser.add_argument("--task", required=True, metavar="ID",
                        help="the task the scratch belongs to, for example ATC-0008; a scratch registered to another "
                             "task is refused")
    parser.add_argument("--related", metavar="SHA",
                        help="run only the related tests of the paths changed since SHA (docs/TESTKIT.md § Default "
                             "import edge) and the declared dependents")
    parser.add_argument("--lint", action="store_true",
                        help="first run the lint stage over the whole tree; a failure ends the run")
    parser.add_argument("--lint-only", action="store_true", help="run the lint stage of --lint and no test")
    parser.add_argument("--verifier-argv", metavar="FILE",
                        help="the project's verifier argv file, which classifies the input set; with it a clean run "
                             "of whole test files records each passed file (docs/TESTKIT.md § Input evidence)")
    parser.add_argument("--label", default="run", metavar="NAME", help="name of the run, in its log's file name")
    parser.add_argument("--timeout", type=float, metavar="SECONDS", help="seconds before the run is ended and reported as TIMEOUT")
    parser.add_argument("--progress", action="store_true", help="also stream pytest's output to the console")
    return parser


def run(argv: Sequence[str], environ: MutableMapping[str, str] | None = None) -> int:
    """``--scratch <name> --task <ID> [--tree <tree>] [--python <py>] [<option>...] [-- <pytest args>]``."""
    argv = list(argv)
    pytest_arguments: list[str] = []
    if "--" in argv:
        at = argv.index("--")
        argv, pytest_arguments = argv[:at], argv[at + 1:]
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.lint_only and (not args.lint or pytest_arguments or args.related):
        parser.error("--lint-only takes --lint and no tests")
    environ = os.environ if environ is None else environ
    with pace.following(environ, stall.say_error):
        return _run(args, pytest_arguments, environ)


def _run(args: argparse.Namespace, pytest_arguments: list[str], environ: MutableMapping[str, str]) -> int:
    check_task(args.task)
    given = dict(environ)
    stages.export_stall(environ)
    root, place = locate_scratch(args.scratch, environ)
    row = _registered_row(root, place)
    if args.tree is not None:
        tree = resolve_tree(args.tree)
    elif row is not None and row.tree and os.path.isdir(row.tree):
        tree = Path(os.path.realpath(row.tree))
    else:
        raise Refusal("TREE_NOT_FOUND", f"the scratch {place.name} names no tree; pass --tree")
    python = resolve_python(args.python) if args.python else toolchains.for_tree(tree).interpreter(tree)
    claim_scratch(root, place, tree, args.task)
    declared = declared_dependents(tree, repository_top(tree, place))
    paths = changed_paths(tree, args.related, row) if args.related else None
    if paths is not None:
        selected = (elapsed.RELATED, f"{len(paths)} changed paths")
    elif pytest_arguments:
        selected = (elapsed.EXPLICIT, "pytest arguments")
    else:
        selected = (elapsed.FULL, "--all" if args.label == "all" else "no related selection")
    environ["PYTHONUNBUFFERED"] = "1"
    private = isolate(tree, place, python, environ)
    child = child_environment(tree, place, environ)
    if args.lint:
        code = run_lint(tree, place, python, child)
        if code or args.lint_only:
            return code
    source = RunSource.of(tree, place, row) if args.verifier_argv and not pytest_arguments else None
    if paths is not None:
        chosen, added = _related(tree, python, args.related, paths, declared, child)
        if chosen is None:
            return 0
        if added:
            selected = (elapsed.RELATED, f"{len(paths)} changed paths, {added} declared")
        pytest_arguments = [*chosen, *pytest_arguments]
    prepared = None if source is None else prepare_evidence(source, Path(args.verifier_argv), tree, place, python,
                                                            given, environ)
    (place / RUNS).mkdir(exist_ok=True)
    label = LABEL_CHARACTERS.sub("_", args.label)[:40] or "run"
    log = place / RUNS / f"{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-{label}.log"
    print(f"LOG {log}", flush=True)
    if private:
        print(EXCLUSION_NOTE, flush=True)
    budget = stages.open_budget(f"atc test {place.name}", environ, root=tree, max_wait=args.timeout,
                                quiet=True)
    sizing = size_workers(pytest_arguments, python, tree, place, child, private, environ, budget)
    try:
        grant = budget.acquire("tests", sizing.want, sizing.floor)
    except KeyboardInterrupt:
        print(QUEUE_INTERRUPTED, flush=True)
        return INTERRUPTED_EXIT
    try:
        if budget.active:
            environ[host_workers.HELD] = budget.held_id()
        shared = grant.shared_line("tests", sizing.want)
        if shared:
            print(shared, flush=True)
        pytest_arguments, workers_line = granted_arguments(sizing.arguments, grant, sizing.want, sizing.workers)
        if workers_line:
            print(workers_line, flush=True)
            environ[stages.WORKERS_LINE] = workers_line
        budget.annotate(log=str(log), limit=workers_line)
        child = child_environment(tree, place, environ)
        outcomes = log.with_suffix(".outcomes.json")
        if source is not None:
            child[inputs.OUTCOMES] = str(outcomes)
        report = log.with_suffix(".xml") if prepared is not None and prepared.classified is not None else None
        command = pytest_command(python, tree, place, child, private, pytest_arguments, report, sizing.xdist)
        started, slowed = time.monotonic(), pace.slowed()
        try:
            result: Result | None = _logged(command, tree, child, private, args.timeout, log, args.progress, label)
        except KeyboardInterrupt:
            result = None
        except stall.Stalled as stalled:
            result = Result(None, stall.tail(log), stalled)
        seconds, slowed = time.monotonic() - started, pace.slowed() - slowed
    finally:
        budget.release(grant)
    stalled_run = result is not None and result.stalled is not None  # its STALL line printed the log's end
    if not stalled_run and (result is None or result.code is None or result.code == PYTEST_INTERRUPTED):
        lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
        for line in lines[-TAIL_LINES:]:
            print(line, flush=True)
    line, code = summary(result, log, pace.slowed_text(slowed, seconds))
    if source is not None and prepared is not None and result is not None and result.code in (0, 1):
        print(record_inputs(source, prepared, outcomes, log.with_suffix(".xml"), private, child), flush=True)
    if result is not None:
        clock = elapsed.Clock.create(args.task, tree_commit(tree, row), RUN_COMMAND, stages.pool_directory(environ),
                                     environ, tree)
        clock.select(*selected)
        clock.stage(label, seconds, run_workers(pytest_arguments), line.split(" ", 1)[0].rstrip(";"), summary=line,
                    slowed=slowed)
    print(line, flush=True)
    return code


@dataclass(frozen=True)
class RunSource:
    """Where a run's commit lives: the repository's top in the tree, the commit, a Git reader that holds it and
    whether the tree equals it, read before the run (docs/TESTKIT.md § Input evidence)."""
    top: Path
    commit: str
    repository: Path
    clean: str | None
    worktree: bool

    @classmethod
    def of(cls, tree: Path, place: Path, row: scratch.Row | None) -> RunSource | None:
        top = git_lines(tree, "rev-parse", "--show-toplevel")
        if top is not None:
            commit = (git_lines(tree, "rev-parse", "HEAD") or [""])[0]
            return cls(Path(top[0]), commit, tree, worktree_unclean(tree), True)
        if row is None or not row.source or not row.commit:
            return None
        export = repository_top(tree, place)
        touched = [path for path in touched_before(place) if (export / path).is_file()]
        try:
            check_pristine(export, row.source, row.commit, touched)
            unclean = None
        except Refusal as refusal:
            unclean = refusal.detail
        return cls(export, row.commit, Path(row.source), unclean, False)

    def differs(self, change: str) -> str:
        return f"the tree is not {self.commit[:12]} ({change})"

    def unclean_after(self) -> str | None:
        """Why a worktree is no longer its commit after the run, which a commit or a switch may have moved; an
        export stays its commit while the scratch is held."""
        if not self.worktree:
            return None
        head = git_lines(self.top, "rev-parse", "HEAD")
        if head != [self.commit]:
            return f"HEAD is {head[0][:12]}" if head else "git rev-parse failed"
        return worktree_unclean(self.top)

    def classify(self, argv: Sequence[str], env: Mapping[str, str]) -> tuple[list[str], list[str]] | None:
        """The commit's input set as its own verifier classifies it: in the worktree, or in the export with Git
        reads served from the source repository's objects (``classify_export``)."""
        if self.worktree:
            return inputs.classify(argv, self.top, env, self.commit)
        return classify_export(argv, self.top, self.repository, env, self.commit)


CLASSIFY_GIT = "classify.git"


def _export_git(top: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(top), *args], check=True, capture_output=True, env=git_env(),
                   stdin=subprocess.DEVNULL, creationflags=scratch.WINDOW_HIDDEN)


def classify_export(argv: Sequence[str], top: Path, repository: Path, env: Mapping[str, str], commit: str
                    ) -> tuple[list[str], list[str]] | None:
    """``commit``'s input set as the verifier of its export ``top`` classifies it, run in the export: an export is
    no Git checkout, so it gets a Git directory beside it (``<scratch>/classify.git``) that reads the source
    repository's objects through ``objects/info/alternates``, with ``HEAD`` and the index at ``commit``, removed
    with its ``.git`` pointer file afterwards. Nothing runs in, or writes to, the source checkout. ``None`` when
    the export already has a ``.git`` or the Git directory cannot be made."""
    marker, directory = top / ".git", top.parent / CLASSIFY_GIT
    if os.path.lexists(marker):
        return None

    def clean() -> None:
        marker.unlink(missing_ok=True)
        if os.path.isdir(directory):
            scratch.remove_tree(directory, lambda _link: False, say=lambda _line: None)
    try:
        clean()
        objects = inputs.common_directory(repository) / "objects"
        _export_git(top, "init", "-q", f"--separate-git-dir={directory}")
        # Git reads a carriage return as part of the path, so the line ends in a bare LF on every platform.
        (directory / "objects" / "info" / "alternates").write_bytes(f"{objects.as_posix()}\n".encode())
        _export_git(top, "update-ref", "HEAD", commit)
        _export_git(top, "read-tree", commit)
    except (OSError, subprocess.CalledProcessError):
        clean()
        return None
    try:
        return inputs.classify(argv, top, {name: value for name, value in env.items()
                                           if not name.upper().startswith("GIT_")}, commit)
    finally:
        clean()


def worktree_unclean(tree: Path) -> str | None:
    """Why a Git working tree is not its ``HEAD``: its first changed or untracked path; ``None`` when it is."""
    status = git_lines(tree, "status", "--porcelain", "--untracked-files=all")
    if status is None:
        return "git status failed"
    return f"changed: {status[0].strip()}" if status else None


def prepare_evidence(source: RunSource, argv_file: Path, tree: Path, place: Path, python: str,
                     given: Mapping[str, str], environ: Mapping[str, str]) -> verifier_environment.Prepared:
    """What ``record_inputs`` needs from before the tests: the commit's classification, when the run has the
    environment the verifier would have. ``given`` is the caller's environment, ``environ`` the run's own."""
    if source.clean:
        return verifier_environment.Prepared(None, source.differs(source.clean))
    try:
        argv = json.loads(argv_file.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return verifier_environment.Prepared(None, f"the verifier argv file {argv_file} cannot be read")
    pointed = toolchains.for_tree(tree).pointed_variables(place)
    caller = {**verifier_environment.caller(given, config.credential_variables(tree)),
              **{name: environ[name] for name in pointed if name in environ}}
    prepared = verifier_environment.prepare(lambda env: source.classify(argv, env), tree, place, python, caller,
                                            pythonpath_directories(tree))
    if prepared.classified is None and not prepared.reason:
        return verifier_environment.Prepared(None, f"the verifier did not classify {source.commit[:12]}'s input set")
    return prepared


def record_inputs(source: RunSource, prepared: verifier_environment.Prepared, outcomes: Path, report: Path,
                  private: bool, env: Mapping[str, str]) -> str:
    """Write an input record for each test file the run passed without a skipped test, when the run was ``prepared``
    for it and the tree equalled its commit before and after; the line that says what was recorded or why nothing
    was."""
    if prepared.classified is None:
        return f"{INPUTS_NOT_RECORDED} {prepared.reason}"
    unclean = source.unclean_after()
    if unclean:
        return f"{INPUTS_NOT_RECORDED} {source.differs(unclean)}"
    whole = inputs.repository_files(outcomes, source.top, "passed")
    if not whole:
        return f"{INPUTS_NOT_RECORDED} no test file passed whole"
    skipped, unknown = verifier_environment.skipped_files(report, inputs.listed_files(outcomes))
    if unknown:
        return f"{INPUTS_NOT_RECORDED} {unknown}"
    passed = inputs.repository_files(outcomes, source.top, "passed", skipped)
    if not passed:
        return f"{INPUTS_NOT_RECORDED} no test file passed whole without a skipped test"
    excluded, dependency_files = prepared.classified
    filed = evidence.recorded_version(source.top)
    try:
        common = inputs.common_directory(source.repository)
        tree = inputs.entries(inputs.git_reader(source.repository), source.commit)
        dependencies = evidence.dependency_digests(source.top, dependency_files)
        marker = stages.PRIVATE_EXCLUSION if private else ""
        for file in passed:
            identity = evidence.test_file_identity(file, marker, dependencies, timing.slack(env), filed.version)
            inputs.write(common, identity, tree, excluded, source.commit)
        inputs.prune(common)
    except (OSError, subprocess.CalledProcessError) as error:
        return f"{INPUTS_NOT_RECORDED} {type(error).__name__}: {error}"
    left = f"; {len(whole) - len(passed)} with a skipped test not recorded" if len(passed) < len(whole) else ""
    return (f"EVIDENCE {len(passed)} test files recorded for {source.commit[:12]} (inputs "
            f"{inputs.digest(tree, excluded)[:12]}, testkit {filed.version}{filed.note}){left}")


INPUTS_NOT_RECORDED = "NOTE input evidence: not recorded:"
RUN_COMMAND = "test"
LINT_LABEL = "lint"
CHILD_STAGE = "tests"


def repository_top(tree: Path, place: Path) -> Path:
    """The top of the repository ``tree`` belongs to: its Git working tree, or the export ``<place>/tree``."""
    found = git_lines(tree, "rev-parse", "--show-toplevel")
    return Path(found[0]) if found else place / checkout.TREE


def run_lint(tree: Path, place: Path, python: str, env: Mapping[str, str]) -> int:
    """The lint stage over the whole tree (docs/TESTKIT.md § Lint stage): 0 when it passes or is not adopted,
    else 1."""
    top = repository_top(tree, place)
    if not lint.configured(top):
        print(lint.not_configured_line(top), flush=True)
        return 0
    (place / RUNS).mkdir(exist_ok=True)
    log = place / RUNS / f"{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-{LINT_LABEL}.log"
    code = lint.run_tree(top, place, python, env, log)
    if code == 0:
        print(f"LINT PASS every file; log {log}", flush=True)
        return 0
    for line in lint.failures(log):
        print(line, flush=True)
    print(f"STOP {lint.TOKEN}: pre-commit exited {code}; log {log}", flush=True)
    return 1


def tree_commit(tree: Path, row: scratch.Row | None) -> str:
    """The commit a run tests: the source commit an export's registry line names, else the tree's ``HEAD``; empty
    when neither is known."""
    if row is not None and row.commit:
        return row.commit
    return (git_lines(tree, "rev-parse", "HEAD") or [""])[0]


def run_workers(arguments: Sequence[str]) -> int:
    """The worker processes a pytest command line runs: its last ``-n K``, else 1 for an in-process run."""
    option = worker_option(arguments)
    return int(option[2]) if option is not None and option[2].isdigit() and int(option[2]) > 0 else 1
