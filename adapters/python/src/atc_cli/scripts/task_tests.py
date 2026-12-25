#!/usr/bin/env python3
"""`atc test`: a task's tests in isolation (docs/TESTKIT.md § Commands).

`atc test ID` runs the lint stage over the whole tree and then the tests related to the task's changes since its record's `base_sha`
in the task's own worktree, or exactly the pytest arguments after `--`; `--lint` runs the lint stage alone; `--sha` runs either in an export of that commit, `--mutants` judges a mutant list there, and
`--candidate` verifies the candidate `atc integrate ID` would build. Every run happens in a registered
scratch named after the task, and every run prunes stale scratch entries first.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from atc_testkit import checkout, desktop, locations, mutant_run, pytest_options, scratch, testrun, \
    toolchain as toolchains
from atc_testkit.config import tool_table

import cli_conventions
import git_preflight as gp
import managed_worktree as hw
import task_records
import verification_section
from cli_conventions import Refusal

ROOT = hw.ROOT
TESTKIT_HINTS = {
    "TREE_NOT_FOUND": "the task's worktree is gone; pass --sha to test a commit",
    "SCRATCH_TREE_EXISTS": "atc test ID --clean deletes the task's scratches",
    "SHA_NOT_FOUND": "name a commit of the task's repository",
    "MUTANTS_RUNNING": "wait for that run to end; one --mutants run uses a scratch at a time",
    "TREE_NOT_PRISTINE": "atc test ID --clean, then run again to export the tree anew",
    "VENV_MISSING": "atc test ID --clean, then run again to rebuild the scratch",
}
WORKTREE_VENV_HINT = ("run uv sync --locked in that directory, or the preparation the project's AGENTS.md names, then "
                      "run it again")
SELECTED_MUTANTS = "mutants-selected.json"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="atc test", allow_abbrev=False, **cli_conventions.form(
        "Run a task's tests in isolation, its output kept in a log.",
        "atc test ID [--sha SHA] [--all] [-v] [-- PYTEST_ARG...]\n"
        "    the lint stage over the whole tree, then the tests related to the files changed since the task's\n"
        "    base_sha\n"
        "    (--all: the full suite; PYTEST_ARGs: exactly those, with no related selection, --all or not), in\n"
        "    the task's worktree, or with --sha in an export of SHA (scratch ID-SHA7, its environment built\n"
        "    once); a lint failure runs no test\n"
        "atc test ID --lint [--sha SHA]\n"
        "    the lint stage alone: the repository's .pre-commit-config.yaml over every file of the tree\n"
        "atc test ID --mutants FILE [--sha SHA] [-- TEST...]\n"
        "    apply each mutant of FILE alone to an export of SHA (default: the branch tip) and run its tests:\n"
        "    the TESTs after --, else of the tests the tree's selector picks for its edited paths plus its own\n"
        "    tests those the baseline saw run its edited lines (NOT_COVERED when none did); a mutant's kill_rule\n"
        "    is failure or assertion. TESTs, a mutant's tests and its edit paths are relative to the repository\n"
        "    root, unlike the tests of atc test ID --: one that names no path there is TEST_PATH_NOT_FOUND. The\n"
        "    baseline runs on the host's workers, and a later run on the same SHA, tests, recorder and testkit\n"
        "    reuses it; one --mutants run uses a scratch at a time\n"
        "atc test ID --candidate [--sha SHA]\n"
        "    the integration verifier on the candidate atc integrate ID would build (default SHA: the branch tip)\n"
        "atc test ID --clean      delete the task's scratches\n"
        "atc test --list [ID]     list the registered scratches, or the task's\n"
        "atc test --timings [--project NAME] [--since DATE]\n"
        "    test efficiency from the host's stage-time records, per project, atc and atc-testkit version and per\n"
        "    command: runs, tests, test seconds, seconds per test, full-suite runs and their mean seconds, the share\n"
        "    of test files whose evidence was reused, and the runs reused whole\n"
        "atc test --private -- COMMAND   run one command on a private desktop\n\n"
        "The tests run in the shallowest directory of the tree whose pyproject.toml has [tool.atc-testkit];\n"
        "its timeout key bounds the run. -v streams pytest's output.",
        exit="pytest's code for a run (0 passed); 1 a mutant run that survived or failed its baseline, a STOP;\n"
             "2 ERROR; 8 a guard refusal; 9 a refusal before the run; 124 a timeout; 130 interrupted",
        see="docs/TESTKIT.md § Commands; docs/WORKFLOW.md § The flow"))
    parser.add_argument("task", nargs="?", metavar="ID", help="the task record ID")
    form = parser.add_mutually_exclusive_group()
    form.add_argument("--mutants", metavar="FILE", help="JSON list of mutants: {label, edits: [{path, old, new}], "
                                                        "tests?: [...], kill_rule?: failure|assertion}")
    form.add_argument("--candidate", action="store_true", help="verify the integration candidate")
    form.add_argument("--lint", action="store_true", help="run the lint stage alone")
    form.add_argument("--clean", action="store_true", help="delete the task's scratches")
    form.add_argument("--list", action="store_true", help="list registered scratches")
    form.add_argument("--timings", action="store_true", help="report test efficiency from the stage-time records")
    form.add_argument("--private", action="store_true", help="run the command after -- on a private desktop")
    parser.add_argument("--sha", metavar="SHA", help="test this commit in an export instead of the worktree")
    parser.add_argument("--all", action="store_true", help="the full suite instead of the related tests")
    cli_conventions.add_project(parser, help="--timings: only this project")
    parser.add_argument("--since", metavar="DATE", help="--timings: only records from this UTC date or time on "
                                                         "(2026-11-17, 2026-11-17T08:00)")
    cli_conventions.add_verbose(parser)
    cli_conventions.add_json(parser)
    return parser


class Task:
    """A task's repository, branch, base and worktree."""

    def __init__(self, root: Path, environ: dict[str, str], task_id: str) -> None:
        ws = task_records.workspace(root, environ)
        self.project = task_records.project_of_task(ws, task_id)
        self.id = task_id
        self.repo = Path(self.project.repo)
        self.branch, self.record = task_records.task_record(self.repo, task_id)
        base = self.record.get("base_sha")
        self.base = base if isinstance(base, str) else None
        try:
            target, _ = hw.located(hw.context(root, environ, self.project.name), self.branch or "")
            self.worktree = Path(target) if os.path.isdir(target) else None
        except hw.Stop:
            self.worktree = None

    def tip(self) -> str:
        found = gp.git(self.repo, "rev-parse", "--verify", "-q", f"refs/heads/{self.branch}^{{commit}}",
                       check=False).stdout.strip() if self.branch else ""
        if not found:
            raise Refusal("NO_BRANCH", f"the branch {self.branch} of {self.id} is no local branch",
                          "pass --sha with the commit to test")
        return found

    def source(self) -> Path:
        return self.worktree or self.repo


def test_dir(tree: Path, task: Task) -> Path:
    found = task_records.test_directory(tree)
    if found is None:
        raise Refusal("NO_TESTKIT", f"{task.project.name} has no pyproject.toml with [tool.atc-testkit]",
                      "its tasks use tests: none; the reviewer reads the diff")
    return found


def timeout_of(directory: Path) -> list[str]:
    value = tool_table(directory).get("timeout")
    return ["--timeout", str(value)] if isinstance(value, (int, float)) and value > 0 else []


def export(task: Task, sha: str, environ: dict[str, str]) -> tuple[str, str, Path]:
    """The scratch ``<ID>-<sha7>`` holding an export of ``sha`` with its environment built: (name, full SHA,
    the export's test directory)."""
    commit = checkout.resolve_commit(task.source(), sha)
    name = f"{task.id}-{commit[:checkout.SHORT_SHA]}"
    root = locations.locate(environ).tmp
    tree = root / name / checkout.TREE
    if not tree.is_dir():
        shown = gp.git(task.repo, "ls-tree", "-r", "--name-only", commit, check=False).stdout.splitlines()
        lock = next((str(Path(p).parent.as_posix()) for p in sorted(shown, key=lambda p: p.count("/"))
                     if Path(p).name == "pyproject.toml" and p.count("/") <= task_records.TEST_DIR_DEPTH
                     and "atc-testkit" in gp.git(task.repo, "show", f"{commit}:{p}", check=False).stdout), None)
        if lock is None:
            raise Refusal("NO_TESTKIT", f"{commit[:12]} has no pyproject.toml with [tool.atc-testkit]",
                          "its tasks use tests: none; the reviewer reads the diff")
        code = checkout.checkout([commit, "--task", task.id, "--worktree", str(task.source()), "--scratch", name,
                                  "--lock-dir", lock], {**environ, **locations.cache_directories(environ)},
                                 say=lambda _line: None)
        if code:
            raise Refusal("SYNC_FAILED", f"building the environment of {name} failed",
                          f"atc test {task.id} --clean, then run again", cli_conventions.STOP)
    return name, commit, test_dir(tree, task)


def repository_top(directory: Path, worktree: Path | None) -> Path:
    """The top of the tree a run tests: the worktree, or the ``tree`` directory of an export."""
    if worktree is not None:
        return worktree
    top = directory
    while top.name != checkout.TREE and top.parent != top:
        top = top.parent
    return top


def verifier_argv_file(top: Path) -> Path | None:
    """The verifier argv file the tree's `AGENTS.md` names, which classifies its input set (docs/TESTKIT.md
    § Input evidence); ``None`` when it names none."""
    try:
        declared = verification_section.declaration((top / "AGENTS.md").read_text(encoding="utf-8"))
    except OSError:
        return None
    if declared is None or declared.argv_file is None:
        return None
    path = top / declared.argv_file
    return path if path.is_file() else None


def run_tests(task: Task, args: argparse.Namespace, pytest_args: list[str], environ: dict[str, str]) -> int:
    if args.sha:
        name, _commit, directory = export(task, args.sha, environ)
    else:
        if task.worktree is None:
            raise Refusal("NO_WORKTREE", f"{task.id} has no worktree", f"atc test {task.id} --sha SHA tests a commit")
        name, directory = task.id, test_dir(task.worktree, task)
    # Pytest arguments after -- are an explicit run: exactly those, with no related selection (docs/TESTKIT.md
    # § Commands, step 2).
    label = "explicit" if pytest_args else "all" if args.all else "related"
    argv = ["--scratch", name, "--task", task.id, "--tree", str(directory), "--label", label,
            *timeout_of(directory), *(["--progress"] if args.verbose else [])]
    argv += ["--lint"]
    # The tree's own verifier classifies its commit's input set (docs/TESTKIT.md § Input evidence).
    argv_file = verifier_argv_file(repository_top(Path(directory), None if args.sha else task.worktree))
    if argv_file is not None:
        argv += ["--verifier-argv", str(argv_file)]
    if args.lint:
        argv += ["--lint-only"]
    elif not args.all and not pytest_args and task.base:
        argv += ["--related", task.base]
    return testrun.run([*argv, *(["--", *pytest_args] if pytest_args else [])], environ)


def test_paths(arguments: list[str]) -> list[tuple[str, str]]:
    """Each judging test that names a path, with its file part (the text before ``::``): no option, no value of an
    option that takes one (``pytest_options.is_test``) and no ``@argfile``."""
    return [(item, item.partition("::")[0]) for index, item in enumerate(arguments)
            if pytest_options.is_test(arguments, index) and not item.startswith("@")]


def check_test_paths(tests: list[str], entries: list[dict], directory: Path, commit: str) -> None:
    """Every judging test given after ``--`` or in a mutant's ``tests`` names a file or directory of the export,
    relative to its repository root (docs/TESTKIT.md § ``atc test ID --mutants FILE``); else
    ``TEST_PATH_NOT_FOUND``, whose hint gives the root-relative form of a path written from the test directory."""
    top = repository_top(directory, None)
    prefix = directory.relative_to(top).as_posix()
    given = [("after --", tests), *((f"in the tests of the mutant {entry['label']}", entry.get("tests", []))
                                    for entry in entries)]
    for where, arguments in given:
        for item, path in test_paths(arguments):
            if (top / path).exists():
                continue
            hint = "name the judging tests relative to the repository root"
            if prefix != "." and (directory / path).exists():
                hint = f"write {prefix}/{item}: judging tests are relative to the repository root, not to {prefix}"
            raise Refusal("TEST_PATH_NOT_FOUND", f"{path} ({where}) names no file or directory of the export of "
                                                 f"{commit[:checkout.SHORT_SHA]}", hint, code=9)


def selected_mutants(entries: list[dict], directory: Path, place: Path,
                     environ: dict[str, str]) -> tuple[Path, list[str]]:
    """Each mutant judged by the tests the tree's selector picks for its edited paths, then its own ``tests``,
    written to ``<scratch>/mutants-selected.json``: that file and every judging test, relative to the export's
    root."""
    tree = directory
    while tree.name != checkout.TREE:
        tree = tree.parent
    prefix = directory.relative_to(tree).as_posix()
    python = toolchains.for_tree(directory).interpreter(directory)
    chosen: list[str] = []
    for entry in entries:
        paths = sorted({edit["path"] for edit in entry["edits"]})
        edge = testrun.touched(directory, python, paths, environ)
        picked = [t if prefix == "." else f"{prefix}/{t}" for t in edge.tests]
        # A mutant that names no tests may be judged by a recorded test outside its selection (docs/TESTKIT.md).
        entry[mutant_run.SELECTED] = not entry.get("tests")
        entry["tests"] = list(dict.fromkeys([*picked, *entry.get("tests", ())]))
        if not entry["tests"]:
            raise Refusal("NO_TESTS", f"no test judges the mutant {entry['label']}: the selection picks none for "
                                      f"{', '.join(paths)} and it names no tests", "name the judging tests after -- "
                                                                                    "or in the mutant's tests")
        chosen += entry["tests"]
    listing = place / SELECTED_MUTANTS
    listing.write_text(json.dumps(entries, indent=1), encoding="utf-8")
    return listing, list(dict.fromkeys(chosen))


def run_mutants(task: Task, args: argparse.Namespace, tests: list[str], environ: dict[str, str]) -> int:
    try:
        entries = mutant_run.read_mutants(args.mutants)
    except locations.Refusal as refusal:
        raise Refusal(refusal.token, refusal.detail, f"write {mutant_run.MUTANTS_SHAPE}") from None
    name, commit, directory = export(task, args.sha or task.tip(), environ)
    listing = Path(args.mutants).resolve()
    narrow = not tests
    place = locations.locate(environ).tmp / name
    with scratch.mutants_lock(place):
        check_test_paths(tests, entries, directory, commit)
        if narrow:
            listing, tests = selected_mutants(entries, directory, place, environ)
        # The export's own verifier classifies its commit's input set.
        argv_file = verifier_argv_file(repository_top(directory, None))
        return mutant_run.run([name, commit, str(task.source()), str(listing), "--task", task.id,
                               *(["--lines"] if narrow else []),
                               *(["--verifier-argv", str(argv_file)] if argv_file is not None else []),
                               "--tests", *tests], environ)


def clean(task_id: str, environ: dict[str, str]) -> int:
    root = locations.locate(environ).tmp
    names = [Path(row.scratch).name for row in scratch.registered(root) if row.task == task_id]
    if not names:
        print(f"CLEAN {task_id}: no scratch")
        return cli_conventions.OK
    refused = []

    def say(line: str) -> None:
        if line.startswith("REFUSED "):
            refused.append(line)
    code = scratch.clean(names, with_runs=True, say=say, environ=environ)
    print(f"{'REFUSED' if refused else 'CLEAN'} {task_id}: {len(names) - len(refused)} scratches deleted")
    for line in refused:
        print(f"  {line}")
    if refused:
        print(f"STOP SCRATCH_REFUSED: {len(refused)} refused", file=sys.stderr)
        print("hint: each REFUSED line names the scratch and why", file=sys.stderr)
    return code


def timings(root: Path, environ: dict[str, str], args: argparse.Namespace) -> int:
    """`atc test --timings`: the host's stage-time records; a record without a project is named by its task's
    prefix."""
    import timings_report
    from atc_testkit import elapsed, stages
    ws = task_records.workspace(root, environ)
    projects: dict[str, str | None] = {}

    def by_task(task: str) -> str | None:
        prefix = task.rsplit("-", 1)[0]
        if prefix not in projects:
            try:
                projects[prefix] = task_records.project_of_task(ws, task).name
            except Refusal:
                projects[prefix] = None
        return projects[prefix]
    return timings_report.report(elapsed.records(stages.pool_directory(environ)), by_task, project=args.project,
                                 since=args.since, as_json=args.json)


def list_scratches(task_id: str | None, environ: dict[str, str], as_json: bool) -> int:
    if task_id is None:
        return scratch.list_scratches(environ=environ, as_json=as_json)
    root = locations.locate(environ).tmp
    rows = [row for row in scratch.registered(root) if row.task == task_id]
    print(f"{len(rows)} scratches of {task_id}")
    for row in rows:
        print(f"  {Path(row.scratch).name} {row.tree} {row.created_utc}")
    return cli_conventions.OK


def main(argv: list[str] | None = None, root: Path = ROOT, environ: dict[str, str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    rest: list[str] = []
    if "--" in argv:
        at = argv.index("--")
        argv, rest = argv[:at], argv[at + 1:]
    parser = build_parser()
    args = parser.parse_args(argv)
    environ = dict(os.environ) if environ is None else environ
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    if args.json and not (args.candidate or args.timings or args.list):
        parser.error("--json goes with --candidate or --timings")
    if args.private:
        if args.task or not rest:
            parser.error("--private takes no ID and a command after --")
        return desktop.run(rest, cwd=os.getcwd(), env=environ)
    try:
        if args.list:
            return list_scratches(args.task, environ, args.json)
        if args.timings:
            if args.task or rest or args.sha or args.all:
                parser.error("--timings takes no ID, tests, --sha or --all")
            return timings(root, environ, args)
        if args.project or args.since:
            parser.error("--project and --since go with --timings")
        if args.task is None:
            parser.error("an ID is required")
        if (args.clean or args.candidate or args.lint) and (rest or args.all):
            parser.error("--clean, --candidate and --lint take no tests and no --all")
        if args.clean and args.sha:
            parser.error("--clean takes no --sha")
        if args.clean:
            task_records.workspace(root, environ)
            return clean(args.task, environ)
        if args.candidate:
            import git_integrate
            return git_integrate.run_candidate(args.task, args.sha, root, as_json=args.json)
        task = Task(root, environ, args.task)
        environ = {**environ, **cli_conventions.testkit_inputs(task.project.name, [task.id])}
        scratch.prune(say=lambda _line: None, environ=environ)
        if args.mutants:
            return run_mutants(task, args, rest, environ)
        return run_tests(task, args, rest, environ)
    except Refusal as refusal:
        return cli_conventions.refuse(refusal, args.json)
    except locations.Refusal as refusal:
        print(f"STOP {refusal.token}: {refusal.detail}", file=sys.stderr)
        hint = TESTKIT_HINTS.get(refusal.token)
        if refusal.token == "VENV_MISSING" and not (args.sha or args.mutants):
            hint = WORKTREE_VENV_HINT
        if hint:
            print(f"hint: {hint}", file=sys.stderr)
        return refusal.code


if __name__ == "__main__":
    sys.exit(main())
