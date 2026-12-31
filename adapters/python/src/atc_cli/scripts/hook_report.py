#!/usr/bin/env python3
"""What `atc guard`, `atc doctor` and `sync --check` report about the PreToolUse hook: its harness entries, its
baseline, whether its table composes, what the baseline keeps (docs/ENFORCEMENT.md § PreToolUse hook). Composes in
memory; writes nothing."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tomllib
from collections.abc import Mapping
from pathlib import Path

import cli_conventions
import generate_enforcement as ge
import hook_state
import shell_words
import workspace_files
from pretooluse_hook import MAINTAIN, returns

INSTALL_HINT = "from the Owner's own terminal: atc guard --install"
RESET_HINT = "from the Owner's own terminal: atc guard --reset"
NAMES = {"claude": "Claude Code", "codex": "Codex"}
HARNESSES = tuple(NAMES)


def settings_files(home: Path, environ: Mapping[str, str] | None = None) -> dict[str, Path]:
    """The file each agent reads its hooks from, in the folder `CLAUDE_CONFIG_DIR` or `CODEX_HOME` names, when set."""
    environ = os.environ if environ is None else environ

    def folder(variable: str, default: str) -> Path:
        named = environ.get(variable)
        return Path(named).expanduser().absolute() if named else home / default

    return {"claude": folder("CLAUDE_CONFIG_DIR", ".claude") / "settings.json",
            "codex": folder("CODEX_HOME", ".codex") / "hooks.json"}


def claude_on_path() -> bool:
    return shutil.which("claude") is not None


def codex_on_path() -> bool:
    return shutil.which("codex") is not None


def claude_present(home: Path, environ: Mapping[str, str] | None = None) -> bool:
    """Whether this host has Claude Code: `CLAUDE_CONFIG_DIR` names a folder, `~/.claude` is one, or `claude` is on
    PATH. Any one counts, so that a doubt writes the hook."""
    environ = os.environ if environ is None else environ
    return bool(environ.get("CLAUDE_CONFIG_DIR")) or (home / ".claude").is_dir() or claude_on_path()


def codex_present(home: Path, environ: Mapping[str, str] | None = None) -> bool:
    """Whether this host has Codex, by the same rule: `CODEX_HOME`, `~/.codex` or `codex` on PATH."""
    environ = os.environ if environ is None else environ
    return bool(environ.get("CODEX_HOME")) or (home / ".codex").is_dir() or codex_on_path()


def harnesses(home: Path) -> tuple[str, ...]:
    """The harnesses of this host, the ones that hold a hook entry; none on a host with neither."""
    present = {"claude": claude_present, "codex": codex_present}
    return tuple(harness for harness in HARNESSES if present[harness](home))


def groups(workspace: Path, home: Path, atc_home: Path) -> dict[str, dict]:
    return {h: ge.hook_group(h, ge.engine_command(workspace, h, home, atc_home)) for h in HARNESSES}


def entries(workspace: Path, home: Path, atc_home: Path) -> dict[str, str]:
    """Each harness's entry: `current`, `missing` or `outdated`, or `absent` for a harness this host has not."""
    wanted, here = groups(workspace, home, atc_home), harnesses(home)
    return {h: ge.entry_state(path, wanted[h]) if h in here else "absent" for h, path in settings_files(home).items()}


def codex_hash(group: dict) -> str:
    """The hash Codex 0.153 records as trust for a PreToolUse entry with one hook (docs/ENFORCEMENT.md § PreToolUse
    hook, Trust in Codex)."""
    [hook] = group["hooks"]
    normal = {"event_name": "pre_tool_use",
              "hooks": [{"async": hook.get("async", False), **{name: hook[name] for name in ("command", "timeout", "type")}}]}
    if "matcher" in group:
        normal["matcher"] = group["matcher"]
    text = json.dumps(normal, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _table(parent: dict, name: str) -> dict:
    value = parent.get(name, {})
    if not isinstance(value, dict):
        raise ValueError(f"{name} is not a table")
    return value


def _trust_under(states: dict, key: str, wanted: str) -> str:
    """What ``states``, the table `hooks.state` of Codex's `config.toml`, says of the entry with the hash ``wanted``
    under ``key``."""
    if key not in states:
        return "unknown" if key.casefold() in {name.casefold() for name in states} else "missing"
    state = _table(states, key)
    recorded, enabled = state.get("trusted_hash"), state.get("enabled", True)
    if recorded is None:
        return "missing"
    if not isinstance(recorded, str) or not isinstance(enabled, bool):
        return "unknown"
    if not enabled:
        return "disabled"
    return "recorded" if recorded == wanted else "changed"


def codex_trust(home: Path, group: dict, environ: Mapping[str, str] | None = None) -> str:
    """Whether Codex's `config.toml` records trust for ``group``, the current entry of its `hooks.json`: `recorded`,
    `missing`, `changed`, `disabled` (this hook switched off), `hooks_off` (all of them) or `unknown`.

    Codex keys the trust by the path of `hooks.json` and the hook's place in it. It resolves the folder `CODEX_HOME`
    names; how it spells `~/.codex` is not known, so where that folder and its real path differ, both have to agree."""
    environ = os.environ if environ is None else environ
    hooks = settings_files(home, environ)["codex"]
    try:
        config = tomllib.loads((hooks.parent / "config.toml").read_text(encoding="utf-8-sig"))
        enabled = _table(config, "features").get("hooks", True)
        if not isinstance(enabled, bool):
            return "unknown"
        if not enabled:
            return "hooks_off"
        states = _table(_table(config, "hooks"), "state")
        place = ge._settings(hooks)["hooks"]["PreToolUse"].index(group)
        folders = [os.path.realpath(hooks.parent)]
        if not environ.get("CODEX_HOME"):
            folders.append(str(hooks.parent))
        found = {_trust_under(states, f"{os.path.join(folder, hooks.name)}:pre_tool_use:{place}:0", codex_hash(group))
                 for folder in folders}
    except FileNotFoundError:
        return "missing"
    except (OSError, ValueError):
        return "unknown"
    return found.pop() if len(found) == 1 else "unknown"


def codex_config(found: dict) -> Path:
    return Path(found["settings"]["codex"]).parent / "config.toml"


def trust_warning(found: dict) -> str | None:
    """What a report's `codex_trust` asks the Owner to do; None when trust is recorded or there is no current entry."""
    config = codex_config(found)
    skips = "so {} the hook, under codex exec without a word; open codex, run /hooks and trust the entry of atc"
    return {
        "missing": f"Codex has no trust recorded for the hook in {config}, {skips.format('it skips')}",
        "changed": f"the trust recorded in {config} is not for the hook's entry as it is now, "
                   f"{skips.format('Codex skips')}",
        "hooks_off": f"all hooks are switched off in {config}, so Codex skips the hook; remove hooks = false under "
                     "[features]",
        "disabled": f"the hook is switched off in {config}; open codex, run /hooks and switch the entry of atc on",
        "unknown": f"{config} does not tell whether Codex trusts the hook; look in codex, /hooks",
    }.get(found["codex_trust"])


def working_directory(settings: Path) -> str:
    """What Claude Code's settings say of a main session's `cd`: `reset` after each call, `carried` (the entry has
    another value) or `unset`."""
    try:
        present = ge._settings(settings).get("env")
    except ValueError:
        present = None
    if not isinstance(present, dict) or MAINTAIN not in present:
        return "unset"
    return "reset" if returns(str(present[MAINTAIN])) else "carried"


def compose(workspace: Path, home: Path, atc_home: Path) -> dict:
    """The composing child's result, its failure under `failure`."""
    try:
        return hook_state.run_child(workspace, home, atc_home, hook_state.OWNER_TIMEOUT)
    except hook_state.Failure as failure:
        return {"failure": failure.as_dict()}


def table_refusal(token: str, detail: str, hint: str) -> cli_conventions.Refusal:
    """The refusal for a table that does not compose, with the exit code every command gives its token; for
    `workspace.yaml` itself, the one every command gives."""
    if token == "MAP_INVALID":
        return workspace_files.map_invalid(detail)
    return cli_conventions.Refusal(token, detail, hint, cli_conventions.ERROR if token in ("NO_MAIN", "GIT_FAILED")
                                   else cli_conventions.STOP)


def _table_of(path: Path) -> dict | None:
    """The table held by a baseline or a cache record; None when it holds none."""
    try:
        data = hook_state.read_json(path)
    except (OSError, ValueError):
        return None
    table = data.get("table") if isinstance(data, dict) else None
    return table if hook_state.valid_table(table) else None


def report(workspace: Path, home: Path, atc_home: Path) -> dict:
    """What `atc guard` and `atc doctor` report; composes in memory and writes nothing."""
    paths = hook_state.state_paths(atc_home, workspace)
    found: dict = {"entries": entries(workspace, home, atc_home),
                   "settings": {harness: str(path) for harness, path in settings_files(home).items()}}
    found["working_directory"] = (None if found["entries"]["claude"] == "absent"
                                  else working_directory(settings_files(home)["claude"]))
    found["codex_trust"] = (codex_trust(home, groups(workspace, home, atc_home)["codex"])
                            if found["entries"]["codex"] == "current" else None)
    try:
        baseline = hook_state.read_baseline(paths["baseline"])
        found["baseline"] = {"status": "READY", "written_by": baseline.get("written_by"), "at": baseline.get("at")}
    except hook_state.Failure as failure:
        baseline = None
        found["baseline"] = {"status": failure.token, "detail": failure.detail}
    result = compose(workspace, home, atc_home)
    record = hook_state._read_or_none(paths["cache"])
    cached = isinstance(record, dict) and record.get("key") == result.get("key")
    if "failure" in result:
        failure = dict(result["failure"])
        found["table"] = {"composes": False, "reason": failure.pop("token"), **failure}
    else:
        found["write_roots"] = shell_words.write_roots(result["table"])
        found["table"] = {"composes": True, "rules": len(result["table"]["commands"]) + len(result["table"]["filesystem"]),
                          "inputs": result.get("inputs"), "cached": bool(cached and record.get("table"))}
    found.setdefault("write_roots", None)
    found["retained"] = (hook_state.ratchet(baseline["table"], result["table"])[1]
                         if baseline is not None and "table" in result else {"rules": [], "write_roots": []})
    return found


def shown(found: dict) -> dict:
    """A report as `--json` prints it: its write roots as the system writes them."""
    retained = found["retained"]
    return {**found, "write_roots": found["write_roots"] and [*map(shell_words.on_disk, found["write_roots"])],
            "retained": {**retained, "write_roots": [*map(shell_words.on_disk, retained["write_roots"])]}}


ENTRY_TOKENS = {"missing": "ENTRY_MISSING", "outdated": "ENTRY_OUTDATED"}


def stop_of(found: dict) -> cli_conventions.Refusal | None:
    """The first problem of a report, as the refusal `atc guard` prints."""
    for harness, state in found["entries"].items():
        if state not in ("current", "absent"):
            return cli_conventions.Refusal(ENTRY_TOKENS[state], f"the {harness} hook entry in "
                                           f"{found['settings'][harness]} is {state}", INSTALL_HINT)
    if found["baseline"]["status"] != "READY":
        return cli_conventions.Refusal(found["baseline"]["status"], found["baseline"]["detail"], RESET_HINT)
    if not found["table"]["composes"]:
        return table_refusal(found["table"]["reason"], found["table"]["detail"],
                             "fix the input it names; every session is blocked until then")
    return None


def presence_warning(found: dict) -> str | None:
    if any(state != "absent" for state in found["entries"].values()):
        return None
    return ("no Claude Code and no Codex on this host, so no session is checked; after installing one, run atc guard "
            "--install")


def directory_warning(found: dict) -> str | None:
    if found["working_directory"] != "unset":
        return None
    return ("a cd in a main session stays for its later calls, so one into a worktree is refused; to set "
            f"{MAINTAIN}=1, the Owner runs: atc guard --install")


def warnings(found: dict) -> list[str]:
    lines, retained = [], found["retained"]
    if retained["rules"]:
        lines.append(f"{len(retained['rules'])} rules that the policies no longer have still deny "
                     f"({', '.join(retained['rules'])}); to drop them, the Owner runs: atc guard --reset")
    if retained["write_roots"]:
        roots = ", ".join(map(shell_words.on_disk, retained["write_roots"]))
        lines.append(f"write roots not in effect: {roots}; to put them in effect, the Owner runs: atc guard --reset")
    return lines
