#!/usr/bin/env python3
"""`atc guard`: check the PreToolUse hook (its harness entries, its baseline, whether its table composes), or, the
Owner's, `--install` it on this host or `--reset` the table to the current inputs (docs/ENFORCEMENT.md
§ PreToolUse hook).

The hook composes its own table from the workspace map and each repository's `main`; a project's committed
enforcement files are `atc policy render`.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import sys
from pathlib import Path

import cli_conventions
import generate_enforcement as ge
import git_preflight as gp
import hook_state
import shell_words
from hook_report import (ENTRY_TOKENS, NAMES, _table_of, codex_trust, compose, directory_warning, entries, groups, harnesses,
                         presence_warning, report, settings_files, shown, stop_of, table_refusal, trust_warning, warnings)
from pretooluse_hook import MAINTAIN
import workspace_files

ROOT = Path(__file__).resolve().parents[5]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="atc guard", allow_abbrev=False, **cli_conventions.form(
        "Check the PreToolUse hook: its harness entries, its baseline, and whether its table composes.",
        "The hook composes its table from the workspace map and each repository's main and caches it; a\n"
        "composition only tightens the baseline. --install (once per host) writes the baseline and the hook\n"
        "entries of ~/.claude/settings.json and ~/.codex/hooks.json, each on a host with that tool (in the folder\n"
        "CLAUDE_CONFIG_DIR or CODEX_HOME names, when set), and in Claude Code's file the setting with which a cd lasts for one\n"
        f"call, {MAINTAIN}=1. --reset replaces the baseline with the\n"
        "current inputs after listing what it drops: the one way to loosen the table. --uninstall removes the\n"
        "hook entries and nothing else, and reads no workspace. All three are the Owner's.",
        exit="0 current, installed, reset or uninstalled; 1 STOP (an entry, the baseline, a table that does not "
             "compose, a refused or declined reset, a settings file --uninstall cannot read); 2 ERROR; 3 PARTIAL, a "
             "settings file not written after the baseline or the other one",
        see="docs/ENFORCEMENT.md § PreToolUse hook"))
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--install", action="store_true",
                        help="write the baseline and the hook entries (the Owner's, once per host)")
    action.add_argument("--reset", action="store_true",
                        help="replace the baseline with the current inputs, after confirmation (the Owner's)")
    action.add_argument("--uninstall", action="store_true",
                        help="remove the hook entries from both settings files (the Owner's)")
    parser.add_argument("--yes", action="store_true", help="with --reset: write without asking")
    cli_conventions.add_json(parser)
    return parser


def _git_lines(repo: Path, args: list[str], home: Path) -> list[str]:
    found = hook_state.git(repo, args, home)
    return found.stdout.decode("utf-8", "replace").splitlines() if found.returncode == 0 else []


def inspect_sources(sources: list[dict], home: Path) -> tuple[list[tuple[str, str, str | None]], list[str]]:
    """Refusals, each (token, detail, the command that fixes it or None): replace refs, alternates, a `main` behind
    its upstream or diverged from it; and the lines naming each Git input against its upstream,
    `refs/remotes/origin/main` as this checkout last fetched it: informative only, since an agent can move that ref
    too. Refusal(`GIT_FAILED`) when Git cannot compare the two."""
    refusals: list[tuple[str, str, str | None]] = []
    lines: list[str] = []
    for source in sources or []:
        if source["kind"] != "git":
            lines.append(f"  {source['label']} {source['path']} (files)")
            continue
        repo = Path(source["path"])
        main = hook_state.main_sha(repo, home) or "?"
        if _git_lines(repo, ["for-each-ref", "--format=%(refname)", "refs/replace"], home):
            refusals.append(("REPLACE_REFS_PRESENT", f"{source['label']} {repo} has refs/replace/*; remove them", None))
        common = _git_lines(repo, ["rev-parse", "--git-common-dir"], home)
        alternates = (repo / common[0] if common else repo / ".git") / "objects" / "info" / "alternates"
        if alternates.is_file() and alternates.read_text(encoding="utf-8", errors="replace").strip():
            refusals.append(("ALTERNATES_PRESENT", f"{source['label']} {repo} has {alternates}; remove it", None))
        upstream = _git_lines(repo, ["rev-parse", "--verify", "-q", "refs/remotes/origin/main^{commit}"], home)
        if not upstream:
            lines.append(f"  {source['label']} {repo}@{main} (no upstream to compare)")
            continue
        try:
            state = gp.origin_state(repo, "main", main)
        except gp.GitError as exc:
            raise cli_conventions.Refusal("GIT_FAILED", f"{source['label']} {repo}: {exc}",
                                          "fix what Git's message names, then run it again",
                                          cli_conventions.ERROR) from None
        if behind := gp.origin_stop(state, "main", main):
            fix = f'git -C "{repo}" merge --ff-only origin/main' if behind[0] == "MAIN_BEHIND_ORIGIN" else None
            refusals.append((behind[0], f"{source['label']} {repo}: {behind[1]}", fix))
            continue
        count = state["main_ahead_of_origin"]
        lines.append(f"  {source['label']} {repo}@{main}" + (f" ({count} commits ahead of origin/main)" if count
                                                            else " (= origin/main)"))
        lines += [f"    changes policies/: {line}" for line in
                  _git_lines(repo, ["log", "--format=%h %s", f"{upstream[0]}..refs/heads/main", "--", "policies/"],
                             home)]
    return refusals, lines


def skew_hint(root: Path) -> str | None:
    """The hint a table that does not compose carries when the installed atc and main are apart (doctor's root line
    is an ERROR)."""
    import doctor
    try:
        root_line, state = doctor.skew_check(root)
    except Exception:  # noqa: BLE001 - the hint is extra; the refusal stands without it
        return None
    return doctor.skew_hint(root_line) if state else None


def check(workspace: Path, home: Path, atc_home: Path, as_json: bool, root: Path | None = None) -> int:
    found = report(workspace, home, atc_home)
    refusal = stop_of(found)
    if refusal is not None and not found["table"]["composes"] and refusal.token == found["table"]["reason"]:
        hint = skew_hint(root or workspace.parent)
        if hint:
            refusal.detail = f"{refusal.detail}; {hint}"
    if refusal is not None:
        return cli_conventions.refuse(refusal, as_json, **shown(found))
    if as_json:
        print(json.dumps({"verdict": "CURRENT", **shown(found)}, indent=2))
    else:
        print("CURRENT guard")
        for line in [*warnings(found), *filter(None, [presence_warning(found), trust_warning(found),
                                                               directory_warning(found)])]:
            print(f"  WARN {line}")
    return cli_conventions.OK


def _refuse(token: str, detail: str, hint: str, as_json: bool) -> int:
    return cli_conventions.refuse(cli_conventions.Refusal(token, detail, hint), as_json)


def _composed(workspace: Path, home: Path, atc_home: Path, as_json: bool, command: str) -> dict | int:
    result = compose(workspace, home, atc_home)
    if "failure" in result:
        return cli_conventions.refuse(table_refusal(result["failure"]["token"], result["failure"]["detail"],
                                                    f"fix it, then run atc guard {command} again"), as_json)
    try:
        refusals, lines = inspect_sources(result.get("sources"), home)
    except cli_conventions.Refusal as refusal:
        return cli_conventions.refuse(refusal, as_json)
    if refusals:
        steps = [step for _, _, step in refusals if step]
        if len(steps) < len(refusals):
            steps.append("fix the others" if steps else "fix them")
        return _refuse(refusals[0][0], "; ".join(detail for _, detail, _ in refusals),
                       f"{'; '.join(steps)}, then run atc guard {command} again", as_json)
    result["lines"] = [*lines, *ge.temporary_notes(workspace_files.read_map(workspace), os.environ)]
    return result


def with_settings(table: dict, workspace: Path, home: Path) -> dict:
    """``table`` with the settings files that hold the hook's entries among its protected paths."""
    files = [ge._norm(path, workspace.parent) for path in settings_files(home).values()]
    return {**table, "protected": [*table["protected"], *(path for path in dict.fromkeys(files)
                                                          if path not in table["protected"])]}


def moved_line(moved: int | None, path: Path) -> list[str]:
    if not moved:
        return []
    return [f"  WARN {moved} of your own hooks in {path} changed place, and Codex keeps trust by place: open codex, "
            "run /hooks and trust them again"]


def install(workspace: Path, home: Path, atc_home: Path, as_json: bool) -> int:
    result = _composed(workspace, home, atc_home, as_json, "--install")
    if isinstance(result, int):
        return result
    paths = hook_state.state_paths(atc_home, workspace)
    table = result["table"]
    before = _table_of(paths["baseline"])
    if before is not None:
        table = hook_state.ratchet(before, table)[0]
    table = with_settings(table, workspace, home)
    lock = hook_state.Lock(paths["lock"])
    written: list[str] = []
    try:
        lock.acquire(float("inf"))
        hook_state.write_json(paths["baseline"], {"version": hook_state.FORMAT, "table": table,
                                                  "inputs": result.get("inputs"), "written_by": "install",
                                                  "at": hook_state._now()})
        written.append("baseline")
        hook_state.remove(paths["cache"])
    except OSError as exc:
        return cli_conventions.refuse(cli_conventions.after_change(cli_conventions.Refusal(
            "INSTALL_FAILED", str(exc), "fix what the error names, then run it again", cli_conventions.ERROR),
            written), as_json)
    finally:
        lock.release()
    installed = {}
    environment: dict = {"path": None, "added": {}}
    moved: int | None = None
    wanted = groups(workspace, home, atc_home)
    here = harnesses(home)
    for harness, path in settings_files(home).items():
        if harness not in here:
            continue
        try:
            before_write = ge._settings(path)
            added = ge.install_hook(path, wanted[harness], {MAINTAIN: "1"} if harness == "claude" else None)
            if harness == "codex":
                moved = ge.moved_hooks(before_write, ge._settings(path))
        except (OSError, ValueError) as exc:
            return cli_conventions.refuse(cli_conventions.after_change(cli_conventions.Refusal(
                "INSTALL_FAILED", f"{path}: {exc}", "fix the settings file, then run it again",
                cli_conventions.ERROR), ["baseline", *installed]), as_json)
        installed[harness] = str(path)
        if harness == "claude":
            environment = {"path": str(path), "added": added}
    trust = codex_trust(home, wanted["codex"]) if "codex" in installed else None
    distrust = trust_warning({"settings": {"codex": installed.get("codex", "")}, "codex_trust": trust})
    if as_json:
        print(json.dumps({"verdict": "INSTALLED", "baseline_path": str(paths["baseline"]), "settings": installed,
                          "environment": environment, "codex_trust": trust, "moved_hooks": moved,
                          "inputs": result.get("inputs")}, indent=2))
    else:
        print(f"INSTALLED guard (baseline and {len(installed)} hook {'entry' if len(installed) == 1 else 'entries'})",
              *(f"  {harness} {path}" for harness, path in installed.items()),
              *([f"  WARN {distrust}"] if distrust else []), *moved_line(moved, settings_files(home)["codex"]),
              *(f"  no {name} on this host, so nothing is written for it; after installing {name}, run atc guard "
                "--install again" for harness, name in NAMES.items() if harness not in installed), sep="\n")
        for name, value in environment["added"].items():
            print(f"  env {name}={value} {environment['path']}")
        print(*result["lines"], sep="\n")
    return cli_conventions.OK


def uninstall(home: Path, atc_home: Path, as_json: bool) -> int:
    """Remove the hook's entries from both settings files. Neither the map nor the baseline is read, so that it works in
    a workspace that is broken or gone; both files are read before one is written."""
    found: dict[str, tuple[Path, dict]] = {}
    moved: int | None = None
    keeps = []
    directory = atc_home / hook_state.ENFORCEMENT
    if any(directory.glob("baseline-*.json")):
        keeps.append(f"the baseline under {directory}")
    for harness, path in settings_files(home).items():
        try:
            doc = ge._settings(path)
            before = copy.deepcopy(doc)
            removed = ge.without_hook(doc)
            named = harness == "claude" and MAINTAIN in (doc.get("env") or {})
        except (OSError, ValueError, TypeError) as exc:
            cause = str(exc).removeprefix(f"{path}: ")
            return _refuse("SETTINGS_INVALID", f"{path}: {cause}",
                           "fix the file's JSON, then run atc guard --uninstall again", as_json)
        if removed:
            found[harness] = path, doc
            if harness == "codex":
                moved = ge.moved_hooks(before, doc)
        if named:
            keeps.append(f"{MAINTAIN} in {path}")
    written: dict[str, str] = {}
    for harness, (path, doc) in found.items():
        try:
            ge.write_settings(path, doc)
        except OSError as exc:
            return cli_conventions.refuse(cli_conventions.after_change(cli_conventions.Refusal(
                "WRITE_FAILED", f"{path}: {exc}", "make the path the line names writable, then run it again",
                cli_conventions.ERROR), list(written.values())), as_json)
        written[harness] = str(path)
    if as_json:
        print(json.dumps({"verdict": "UNINSTALLED", "settings": written, "moved_hooks": moved, "keeps": keeps}, indent=2))
    else:
        print(f"UNINSTALLED guard ({len(written)} hook entries removed)",
              *(f"  {harness} {path}" for harness, path in written.items()),
              *moved_line(moved, settings_files(home)["codex"]), *(f"  kept {what}" for what in keeps),
              sep="\n")
    return cli_conventions.OK


YES_HINT = "pass --yes to write it"


def reset(workspace: Path, home: Path, atc_home: Path, as_json: bool, yes: bool, answer=input) -> int:
    for harness, state in entries(workspace, home, atc_home).items():
        if state not in ("current", "absent"):
            return _refuse(ENTRY_TOKENS[state], f"the {harness} hook entry in {settings_files(home)[harness]} is "
                           f"{state}; a hook with it would not read the table a reset writes", "first, the Owner runs: atc guard --install", as_json)
    result = _composed(workspace, home, atc_home, as_json, "--reset")
    if isinstance(result, int):
        return result
    paths = hook_state.state_paths(atc_home, workspace)
    fresh = result["table"]
    try:
        before, against = hook_state.read_baseline(paths["baseline"])["table"], "the baseline"
    except hook_state.Failure:
        before, against = _table_of(paths["cache"]), "no baseline: compared with the cache"
        if before is None:
            against = "no baseline: compared with nothing"
    dropped = hook_state.ratchet(before, fresh)[1]["rules"] if before else []
    old, new = shell_words.write_roots(before) if before else [], shell_words.write_roots(fresh)
    dropped_roots = [shell_words.on_disk(r) for r in old if r not in new]
    added_roots = [shell_words.on_disk(r) for r in new if before and r not in old]
    plan = {"inputs": result.get("inputs"), "against": against, "drops_rules": dropped, "drops_write_roots": dropped_roots,
            "adds_write_roots": added_roots}
    if as_json and not yes:
        return cli_conventions.refuse(cli_conventions.Refusal("DECLINED", "nothing was written", YES_HINT), True, **plan)
    if not as_json:
        print("RESET plan for the PreToolUse table", *result["lines"], f"  {against}",
              *(f"  drop rule {rule}" for rule in dropped), *(f"  drop write root {r}" for r in dropped_roots),
              *(f"  add write root {r}" for r in added_roots), sep="\n")
        if not yes:
            try:
                reply = answer("reset the table to these inputs? [y/N] ")
            except EOFError:
                reply = ""
            if reply.strip().lower() not in ("y", "yes"):
                return _refuse("DECLINED", "the table was not reset", "run atc guard --reset again and answer y",
                               False)
    lock = hook_state.Lock(paths["lock"])
    try:
        lock.acquire(float("inf"))
        hook_state.write_json(paths["baseline"], {"version": hook_state.FORMAT,
                                                  "table": with_settings(fresh, workspace, home),
                                                  "inputs": result.get("inputs"), "written_by": "reset",
                                                  "at": hook_state._now()})
        hook_state.remove(paths["cache"])
    finally:
        lock.release()
    if as_json:
        print(json.dumps({"verdict": "RESET", **plan}, indent=2))
    else:
        print(f"RESET guard ({len(dropped)} rules dropped)")
    return cli_conventions.OK


def main(argv: list[str] | None = None, root: Path = ROOT, home: Path | None = None, answer=input) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.yes and not args.reset:
        parser.error("--yes goes with --reset")
    home = Path(home) if home is not None else ge.default_home()
    atc_home = ge.default_atc_home(home)
    if args.uninstall:
        return uninstall(home, atc_home, args.json)
    workspace = (root / "workspace.yaml").absolute()
    try:
        workspace_files.read_map(workspace)
    except cli_conventions.Refusal as refusal:
        return cli_conventions.refuse(refusal, args.json)
    if args.install:
        return install(workspace, home, atc_home, args.json)
    if args.reset:
        return reset(workspace, home, atc_home, args.json, args.yes, answer)
    return check(workspace, home, atc_home, args.json, root)


if __name__ == "__main__":
    sys.exit(main())
