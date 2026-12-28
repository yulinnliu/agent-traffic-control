#!/usr/bin/env python3
"""The command line of `atc task` (docs/TASKS.md § Commands)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import cli_conventions
from cli_conventions import Refusal
import close_out
import managed_worktree as hw
import task_costs
import task_records
import task_report
from atc_testkit import locations


def build_parser() -> argparse.ArgumentParser:
    parser = cli_conventions.Parser(prog="atc task", allow_abbrev=False, **cli_conventions.form(
        "Create, update, list, resume, report on and close tasks: a worktree, a branch and a record each.",
        exit="0 OK; 1 STOP; 2 ERROR; 3 PARTIAL (close: an item refused after another was deleted)",
        see="docs/TASKS.md § Commands; docs/WORKFLOW.md § The flow"))
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    create_parser = sub.add_parser("create", allow_abbrev=False, help="create the worktree, branch and record",
                                   **cli_conventions.form(
                                       "Create a task: its ID, worktree and branch <harness>+<ID> from main, and its "
                                       "record, committed on the branch.",
                                       "The harness is the session's own (Claude Code, Codex or dsh).",
                                       exit="0 created; 1 STOP; 2 ERROR", see="docs/TASKS.md § Commands"))
    create_parser.add_argument("title", nargs="?", metavar="TITLE", help="the task's title, a few words")
    update_parser = sub.add_parser("update", allow_abbrev=False, help="change a record in one commit",
                                   **cli_conventions.form(
                                       "Change the record in the task's worktree and commit it.",
                                       "A scope change appends the old scope as a decision; decisions only grow.",
                                       exit="0 updated; 1 STOP; 2 ERROR", see="docs/TASKS.md § Commands"))
    update_parser.add_argument("task", metavar="ID", help="the task")
    update_parser.add_argument("--title", metavar="TEXT", help="a new title")
    update_parser.add_argument("--decision", action="append", default=[], metavar="TEXT",
                               help="append one decision (repeatable)")
    for p in (create_parser, update_parser):
        p.add_argument("--scope", metavar="TEXT", help="what the task covers" +
                       (" (default: the title)" if p is create_parser else ""))
        p.add_argument("--tests", choices=task_records.TESTS, help="the test level (docs/TASKS.md § Test levels)")
        p.add_argument("--file", type=Path, metavar="FILE",
                       help="Markdown with # title, ## Scope, ## Decisions (a list) and ## Tests")
    cli_conventions.add_project(create_parser, " (default: the one whose folder holds the working directory; none is "
                                "UNKNOWN_PROJECT)")
    list_parser = sub.add_parser("list", allow_abbrev=False, help="list tasks with their status",
                                 **cli_conventions.form("List tasks from the records on main, every local branch "
                                                        "and the archive tags, with their status.",
                                                        exit="0 listed; 2 ERROR", see="docs/TASKS.md § Status"))
    list_parser.add_argument("task", nargs="?", metavar="ID", help="only this task")
    target = list_parser.add_mutually_exclusive_group()
    cli_conventions.add_project(target, " (default: the working directory's project); beside ID it may only "
                                "name the task's own project")
    target.add_argument("--all", action="store_true", help="every registered project and the root")
    list_parser.add_argument("--status", choices=task_records.STATUSES, help="only tasks with this status")
    cli_conventions.add_verbose(list_parser)
    resume_parser = sub.add_parser("resume", allow_abbrev=False, help="find and check a task's worktree",
                                   **cli_conventions.form("Find the task's worktree from its record and check it.",
                                                          exit="0 found; 1 STOP; 2 ERROR",
                                                          see="docs/TASKS.md § Commands"))
    resume_parser.add_argument("task", metavar="ID", help="the task")
    report_parser = sub.add_parser("report", allow_abbrev=False, help="write a step report on the branch's tip",
                                   **cli_conventions.form(
                                       "Check the tip of the task's branch as `atc integrate ID --check` does and write "
                                       "the step report ~/.atc/reports/ID-<sha>.md.",
                                       "The report holds the range, the recorded test runs, the check's verdict and "
                                       "what the options state. When that report exists, the options given go to "
                                       "ID-<sha>-2.md, then -3.",
                                       exit="0 written, whatever the check says; 1 STOP; 2 ERROR",
                                       see="docs/TASKS.md § Step report; DELIVERY.md § 8.1"))
    report_parser.add_argument("task", metavar="ID", help="the task")
    report_parser.add_argument("--done", metavar="TEXT", help="the scope completed")
    report_parser.add_argument("--deviation", action="append", default=[], metavar="TEXT",
                               help="a deviation, or none (repeatable)")
    report_parser.add_argument("--open", action="append", default=[], metavar="TEXT",
                               help="an open item, or none (repeatable)")
    report_parser.add_argument("--guard", action="append", default=[], metavar="TEXT",
                               help="under strict, a guard as FILE:LINE, what it blocks and its test (repeatable)")
    report_parser.add_argument("--next", metavar="TEXT", help="the next action")
    close_parser = sub.add_parser("close", allow_abbrev=False, help="remove a task's worktree, scratches and reports",
                                  **cli_conventions.form(
                                      "Close an integrated task: remove its worktree and branch, scratches and "
                                      "report files.",
                                      "Files and directories named for the task but not registered to it, and its "
                                      "reports other than ID-*.md, are listed for the Owner's consent and never "
                                      "deleted. --abandon closes a task that was not "
                                      "integrated, keeping its tip under the local tag archive/<ID>.",
                                      exit="0 every item deleted (under --check: would be); 1 STOP, or an item "
                                           "refused with nothing deleted; 3 PARTIAL; 2 ERROR; 9 REFUSED (an "
                                           "unsuitable ATC_TMP)",
                                      see="docs/TASKS.md § Close-out; DELIVERY.md § Close-out"))
    close_parser.add_argument("task", metavar="ID", help="the task")
    close_parser.add_argument("--check", action="store_true",
                              help="list what the run would delete and refuse; delete nothing")
    close_parser.add_argument("--abandon", action="store_true",
                              help="close a task that was not integrated; its tip stays under archive/<ID>")
    cli_conventions.add_verbose(close_parser)
    cost_parser = sub.add_parser("cost", allow_abbrev=False, help="show what closed tasks cost in tokens",
                                 **cli_conventions.form(
                                     "Show the token cost atc task close recorded: one row per task, or with ID one "
                                     "column per role.",
                                     "Costs are weighted, in thousands of input tokens; unsure is the share of the "
                                     "coordinator's cost that may belong to other tasks.",
                                     exit="0 shown; 1 STOP (no record of ID); 2 ERROR", see="docs/TASKS.md § Cost"))
    cost_parser.add_argument("task", nargs="?", metavar="ID", help="only this task, with every count")
    cli_conventions.add_project(cost_parser, " (default: the working directory's project); beside ID it may only "
                                       "name the task's own project")
    cost_parser.add_argument("--since", type=cli_conventions.utc_date, metavar="DATE", help="every task closed from this UTC date or time on "
                                                             "(default: the last 20)")
    for p in (update_parser, resume_parser, report_parser, close_parser):
        cli_conventions.add_project(p, "; the ID names the project, so another one is refused")
    for p in (create_parser, update_parser, list_parser, resume_parser, report_parser, close_parser, cost_parser):
        cli_conventions.add_json(p)
    return parser


def main(argv: list[str] | None = None, root: Path = task_records.ROOT, environ: dict[str, str] | None = None,
         cwd: str | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    environ = dict(os.environ) if environ is None else environ
    cwd = cwd or os.getcwd()
    try:
        if args.command != "create" and args.task is not None and args.project is not None:
            task_records.project_of_task(hw.workspace(root), args.task, args.project)
        if args.command == "create":
            fields = task_records.read_task_file(args.file) if args.file is not None else {}
            if args.title is not None and "title" in fields:
                parser.error("TITLE and the file's # title both name the title")
            if not (args.title or fields.get("title")):
                parser.error("create needs TITLE, or # title in --file")
            task_id, worktree = task_records.create(root, environ, cwd, args.title, args.scope, args.tests,
                                                    args.file, args.project, fields)
            path = cli_conventions.relative(worktree, root)
            print(json.dumps({"verdict": "CREATED", "task_id": task_id, "worktree": str(worktree)}, indent=2)
                  if args.json else f"CREATED {task_id} {path}")
            return cli_conventions.OK
        if args.command == "update":
            changed, added = task_records.update(root, environ, args.task, args.title, args.scope, args.tests,
                                          args.decision, args.file)
            print(json.dumps({"verdict": "UPDATED", "task_id": args.task, "changed": changed}, indent=2)
                  if args.json else f"UPDATED {args.task} ({task_records.update_words(changed, added)})")
            return cli_conventions.OK
        if args.command == "resume":
            worktree, behind = task_records.resume(root, environ, args.task)
            path = cli_conventions.relative(worktree, root)
            print(json.dumps({"verdict": "RESUMED", "task_id": args.task, "worktree": str(worktree),
                              "behind_main": behind}, indent=2)
                  if args.json else f"RESUMED {args.task} {path} (behind main {behind})")
            return cli_conventions.OK
        if args.command == "close":
            return close_out.close(root, environ, cwd, args.task, check=args.check, abandon=args.abandon,
                                   verbose=args.verbose, as_json=args.json)
        if args.command == "report":
            stated = task_report.Stated(args.done, args.deviation, args.open, args.guard, args.next)
            return task_report.report(root, environ, args.task, stated, as_json=args.json)
        if args.command == "cost":
            ws = hw.workspace(root)
            project = (task_records.project_of(ws, cwd, args.project) if args.task is None
                       else task_records.project_of_task(ws, args.task))
            return task_costs.show(project.name, args.task, args.since, args.json, environ, Path(project.repo))
        return list_main(args, root, environ, cwd)
    except Refusal as refusal:
        return cli_conventions.refuse(refusal, args.json)
    except locations.Refusal as refusal:
        return cli_conventions.refuse(cli_conventions.from_testkit(refusal), args.json)


def list_main(args: argparse.Namespace, root: Path, environ: dict[str, str], cwd: str) -> int:
    ws = hw.workspace(root)
    warnings: list[str] = []
    if args.task is not None:
        projects = [task_records.project_of_task(ws, args.task)]
    elif args.all:
        listed = hw.repositories(ws)
        warnings = [f"{problem.token} {problem.detail}; its tasks are not listed" for _, problem in listed if problem]
        for warning in warnings:
            print(f"WARNING {warning}", file=sys.stderr)
        projects = [p for p, problem in listed if problem is None]
    else:
        projects = [task_records.project_of(ws, cwd, args.project)]
    rows = [row for p in projects for row in task_records.tasks(p.name, Path(p.repo))]
    if args.task is not None:
        rows = [row for row in rows if row["task_id"] == args.task]
        if not rows:
            task_records.task_record(Path(projects[0].repo), args.task)  # says why no row holds it
    if args.status:
        rows = [row for row in rows if row["status"] == args.status]
    findings: list[str] = []
    if args.verbose and (rows or args.task is None):
        for p in projects:
            findings += worktree_findings(root, environ, ws, p.name, rows, args.task)
    found = task_records.overlaps({p.name: Path(p.repo) for p in projects}, rows)
    if args.json:
        for row in rows:
            row.pop("worktree", None)
        print(json.dumps({"tasks": rows, "overlaps": found, "warnings": warnings, **({"findings": findings} if args.verbose else {})},
                         indent=2))
    else:
        print("\n".join([*task_records.render(rows, with_project=len(projects) > 1, found=found), *findings]))
    return cli_conventions.OK


def worktree_findings(root: Path, environ: dict[str, str], ws, name: str, rows: list[dict],
                      task: str | None = None) -> list[str]:
    """``-v``: attach each row's worktree and whether it is removable; return the findings no row explains, with
    ``task`` only those in a folder named for it (`hw.identity`)."""
    try:
        results = hw.audit(hw.context(root, environ, name), environ)
    except hw.Stop as stop:
        return [f"{stop.result.code} {name}: {stop.result.detail}"]
    rows_by_branch = {row["branch"]: row for row in rows if row["project"] == name and row["branch"]}
    findings = []
    for result in results:
        row = rows_by_branch.get(result.evidence.get("branch"))
        where = hw.display_target(result.target, ws)
        if row is not None:
            row["worktree"] = [f"{where}: {result.detail or result.code}"]
            row["worktree_state"] = {"worktree": str(Path(result.target)), "reason": result.code, "detail": result.detail,
                                     "removable": result.evidence.get("removable")}
        elif task is None or Path(result.target).name.endswith(hw.identity("", task)):
            findings.append(f"{result.code} {where}" + (f" ({result.detail})" if result.detail else ""))
    return findings


if __name__ == "__main__":
    sys.exit(main())
