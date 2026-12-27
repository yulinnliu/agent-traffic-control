#!/usr/bin/env python3
"""`atc scratch`: the registered scratches, listed or deleted (docs/TESTKIT.md § `atc scratch clean ID`,
`atc scratch list [ID]`; docs/ATC_HOME.md § Scratch registry and § Deleting)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from atc_testkit import locations, scratch

import cli_conventions
import managed_worktree as hw
import task_records
from cli_conventions import Refusal

ROOT = hw.ROOT
OUTCOMES = ("DELETED", "SKIPPED", "REFUSED")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="atc scratch", allow_abbrev=False, **cli_conventions.form(
        "List the registered scratches, or delete a task's.",
        exit="0 OK; 1 STOP; 2 ERROR; 3 PARTIAL (clean: a scratch refused after another was deleted)",
        see="docs/ATC_HOME.md § Scratch registry, § Deleting"))
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    list_parser = sub.add_parser("list", allow_abbrev=False, help="list the registered scratches, or the task's",
                                 **cli_conventions.form(
                                     "List the registered scratches, or the task's.",
                                     exit="0 listed; 2 ERROR", see="docs/ATC_HOME.md § Scratch registry"))
    list_parser.add_argument("task", nargs="?", metavar="ID", help="only this task's scratches")
    clean_parser = sub.add_parser("clean", allow_abbrev=False, help="delete the task's scratches",
                                  **cli_conventions.form(
                                      "Delete the task's scratches and the runs made on them.",
                                      "Each scratch passes the registry's safety checks; a refused one is left and "
                                      "the others are still deleted.",
                                      exit="0 deleted, or nothing to delete; 1 STOP, none deleted; 2 ERROR; "
                                           "3 PARTIAL, one refused after another was deleted",
                                      see="docs/ATC_HOME.md § Deleting"))
    clean_parser.add_argument("task", metavar="ID", help="the task record ID")
    for p in (list_parser, clean_parser):
        cli_conventions.add_json(p)
    return parser


def item(line: str, known: list[str]) -> dict | None:
    """The outcome one line of ``scratch.clean`` states for a scratch, whose path is one of ``known``; None for any
    other line."""
    outcome, _, rest = line.partition(" ")
    if outcome not in OUTCOMES:
        return None
    path = max((path for path in known if rest == path or rest.startswith(f"{path} (")), key=len,
               default=rest.partition(" (")[0])
    why = rest[len(path):].strip()
    return {"verdict": outcome, "path": path, "detail": why[1:-1] if why else None}


def clean(task_id: str, environ: dict[str, str], as_json: bool = False) -> int:
    root = locations.locate(environ).tmp
    rows = scratch.registered(root)
    names = [Path(row.scratch).name for row in rows if row.task == task_id]
    known = [path for row in rows for path in (row.scratch, os.path.join(root, Path(row.scratch).name))]
    items: list[dict] = []

    def say(line: str) -> None:
        found = item(line, known)
        if found is not None:
            items.append(found)
    if names:
        scratch.clean(names, with_runs=True, say=say, environ=environ)
    refused = [one for one in items if one["verdict"] == "REFUSED"]
    deleted = sum(one["verdict"] == "DELETED" for one in items)
    if not as_json:
        print(f"{'REFUSED' if refused else 'CLEAN'} {task_id}: "
              + (f"{deleted} scratches deleted" if names else "no scratch"))
        for one in refused:
            print(f"  REFUSED {one['path']}" + (f" ({one['detail']})" if one["detail"] else ""))
    if refused:
        return cli_conventions.refuse(
            Refusal("ITEM_REFUSED", f"{len(refused)} refused", "each REFUSED line names the scratch and why",
                    cli_conventions.PARTIAL if deleted else cli_conventions.STOP),
            as_json, task_id=task_id, items=items)
    if as_json:
        print(json.dumps({"verdict": "CLEAN", "task_id": task_id, "items": items}, indent=2))
    return cli_conventions.OK


def list_json(environ: dict[str, str], task: str | None) -> int:
    """`scratch list --json`: the registry's rows, a column without a value as `null` (CLI.md § JSON fields)."""
    printed: list[str] = []
    code = scratch.list_scratches(say=printed.append, environ=environ, as_json=True, task=task)
    result = json.loads(printed[0])
    result["scratches"] = [{name: None if value == "" else value for name, value in row.items()}
                           for row in result["scratches"]]
    print(json.dumps(result, indent=2))
    return code


def main(argv: list[str] | None = None, root: Path = ROOT, environ: dict[str, str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    environ = dict(os.environ) if environ is None else environ
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    try:
        hw.workspace(root)
        if args.task is not None:
            task_records.require_id(args.task)
        if args.command == "list":
            return (list_json(environ, args.task) if args.json
                    else scratch.list_scratches(environ=environ, task=args.task))
        return clean(args.task, environ, args.json)
    except Refusal as refusal:
        return cli_conventions.refuse(refusal, args.json)
    except locations.Refusal as refusal:
        return cli_conventions.refuse(cli_conventions.from_testkit(refusal), args.json)


if __name__ == "__main__":
    sys.exit(main())
