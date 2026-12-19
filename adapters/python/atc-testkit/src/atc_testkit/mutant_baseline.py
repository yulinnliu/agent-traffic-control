"""The record of a passed mutant baseline and its reuse (docs/TESTKIT.md § ``atc test ID --mutants FILE``)."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import functools
import hashlib
import json
import os
from pathlib import Path
import subprocess

from . import inputs, lines, scratch, testrun

BASELINE_RECORD = "baseline.json"
# The fields of a reused baseline's key (docs/development/TESTKIT_INTERNALS.md § Baseline record); ``files`` need only
# hold the files this run records. ``inputs`` holds the input digest and excluded paths of the commit the baseline
# ran on, so a commit with the same inputs, in any scratch of the task, reuses it.
KEY_FIELDS = ("inputs", "tests", "lines", "files", "recorder", "testkit", "python", "private", "boot")
NOT_REUSED = "NOTE baseline: not reused:"
SCRATCH_PREFIX = "<scratch>/"


def commit_tree(repository: str, commit: str) -> list[inputs.Entry] | None:
    """The ``(mode, blob, path)`` entries of ``commit``'s tree; ``None`` when Git cannot list them."""
    try:
        return inputs.entries(inputs.git_reader(Path(repository)), commit)
    except (OSError, subprocess.CalledProcessError):
        return None


def classified_inputs(export: Path, repository: str, commit: str, tree: Sequence[inputs.Entry] | None,
                      argv_file: str | None, environ: Mapping[str, str]) -> dict | None:
    """A baseline's ``inputs``: the input digest of ``commit`` and its excluded paths, as the verifier of its export
    classifies them (``testrun.classify_export``); ``None`` without a classification."""
    if tree is None or not argv_file:
        return None
    try:
        argv = json.loads(Path(argv_file).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    if not isinstance(argv, list) or not all(isinstance(item, str) for item in argv):
        return None
    classified = testrun.classify_export(argv, export, Path(repository), environ, commit)
    if classified is None:
        return None
    excluded = sorted(classified[0])
    return {"digest": inputs.digest(tree, excluded), "excluded": excluded}


def scratch_relative(path: str, place: Path) -> str:
    """An interpreter inside the scratch by its path from the scratch, so another scratch's equal one matches."""
    try:
        return SCRATCH_PREFIX + Path(path).resolve().relative_to(place.resolve()).as_posix()
    except (OSError, ValueError):
        return path


def _same_inputs(stored: object, key: object, tree: Sequence[inputs.Entry] | None) -> bool:
    """Whether the commit of ``tree`` has the stored baseline's inputs: a classified record's digest equals the
    tree's with that record's excluded paths left out (shared/conformance/verification-evidence/README.md § Input
    set); an unclassified record matches its own commit only."""
    if isinstance(stored, dict):
        digest, excluded = stored.get("digest"), stored.get("excluded")
        return (tree is not None and isinstance(digest, str) and isinstance(excluded, list)
                and all(isinstance(path, str) for path in excluded) and inputs.digest(tree, excluded) == digest)
    return stored == key


def _mismatch(stored: Mapping, key: Mapping[str, object], tree: Sequence[inputs.Entry] | None) -> str | None:
    """The first key field ``stored`` does not match, ``None`` when it matches."""
    for name in KEY_FIELDS:
        if name == "files":
            have = stored.get(name)
            matches = isinstance(have, list) and set(key[name]) <= set(have)
        elif name == "inputs":
            matches = _same_inputs(stored.get(name), key[name], tree)
        else:
            matches = stored.get(name) == key[name]
        if not matches:
            return name
    return None


def _copy_lines(source: Path, place: Path, recording: lines.Prepared) -> bool:
    """Copy another scratch's line records into the freshly prepared ``recording``, each recorded file's path moved
    from that scratch's tree to this one's; whether the copy reads back as a record."""
    data = source / lines.DIRECTORY / lines.DATA
    old, new = lines.real(source / "tree"), lines.real(place / "tree")
    for path in recording.data.iterdir():
        path.unlink()
    for path in data.iterdir():
        if not path.is_file():
            continue
        text = path.read_bytes()
        if path.suffix == ".tsv":
            rows = []
            for row in text.decode("utf-8", errors="replace").split("\n"):
                parts = row.split("\t")
                if len(parts) == 3 and parts[1].startswith(old):
                    parts[1] = new + parts[1][len(old):]
                rows.append("\t".join(parts))
            text = "\n".join(rows).encode("utf-8")
        (recording.data / path.name).write_bytes(text)
    return lines.read(recording.data) is not None


def adopt_baseline(root: Path, place: Path, task: str, key: Mapping[str, object], commit: str,
                   recording: lines.Prepared | None, tree: Sequence[inputs.Entry] | None) -> dict | None:
    """The newest passed baseline of another scratch of ``task`` whose key matches, kept as this scratch's record with
    its line records copied here; ``None`` when there is none."""
    found = []
    for row in scratch.registered(root):
        other = Path(row.scratch)
        if row.task != task or lines.real(other) == lines.real(place):
            continue
        try:
            stored = json.loads((other / BASELINE_RECORD).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(stored, dict) and _mismatch(stored, key, tree) is None:
            found.append((str(stored.get("time", "")), str(other), stored))
    for _time, name, stored in sorted(found, reverse=True):
        other = Path(name)
        try:
            if stored.get("recorded") and (recording is None or not _copy_lines(other, place, recording)):
                continue
            # A baseline of that scratch that started meanwhile deleted its record before touching its lines.
            if json.loads((other / BASELINE_RECORD).read_text(encoding="utf-8")) != stored:
                continue
        except (OSError, ValueError):
            continue
        adopted = {**stored, "sha": commit, "reused_from": {"scratch": other.name, "sha": stored.get("sha")}}
        keep_record(place, adopted)
        return adopted
    return None


@functools.cache
def package_digest() -> str:
    """The sources digest of the running atc_testkit package."""
    return sources_digest(Path(__file__).resolve().parent)


def sources_digest(base: Path) -> str:
    """The sha256 of every ``.py`` file under ``base``, each with its relative path, carriage returns dropped."""
    digest = hashlib.sha256()
    for path in sorted(base.rglob("*.py"), key=lambda path: path.relative_to(base).as_posix()):
        digest.update(path.relative_to(base).as_posix().encode("utf-8") + b"\0")
        digest.update(path.read_bytes().replace(b"\r", b"") + b"\0")
    return digest.hexdigest()


def reusable(place: Path, key: Mapping[str, object], recording: lines.Prepared | None,
             tree: Sequence[inputs.Entry] | None = None) -> dict | None:
    """The record of the scratch's last passed baseline when it matches ``key``; ``None`` otherwise, after a
    ``NOTE baseline: not reused:`` line naming the first mismatch when a record exists."""
    try:
        stored = json.loads((place / BASELINE_RECORD).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        stored = None
    if not isinstance(stored, dict):
        print(f"{NOT_REUSED} {BASELINE_RECORD} cannot be read", flush=True)
        return None
    name = _mismatch(stored, key, tree)
    if name is not None:
        print(f"{NOT_REUSED} {name}", flush=True)
        return None
    if stored.get("recorded"):
        try:
            found = recording is not None and lines.read(recording.data) is not None
        except OSError:
            found = False
        if not found:
            print(f"{NOT_REUSED} the line records are gone", flush=True)
            return None
    return stored


def record_key(commit: str, tests: list[str], by_lines: bool, recording: lines.Prepared | None, python: str,
               place: Path, private: bool, boot: bool) -> dict[str, object]:
    """The ``KEY_FIELDS`` of the baseline a run needs, keyed by its commit until that is classified; ``boot``: whether
    its children started with ``-I`` or ``-E`` are recorded."""
    return {"inputs": f"commit {commit}", "tests": tests,
            "lines": by_lines, "files": lines.watched(recording) if recording is not None else [],
            "recorder": lines.RECORDER_DIGEST, "testkit": package_digest(), "python": scratch_relative(python, place),
            "private": private, "boot": boot}


def renew(root: Path, place: Path, tree: Path, task: str, key: Mapping[str, object], commit: str,
          entries: Sequence[Mapping], recording: lines.Prepared | None,
          tree_entries: Sequence[inputs.Entry] | None) -> tuple[dict | None, lines.Prepared | None]:
    """Delete the old record, then adopt another scratch's; without one, ``None`` and a fresh recording."""
    (place / BASELINE_RECORD).unlink(missing_ok=True)
    if recording is not None:
        recording = lines.prepare(place, tree, entries)
    stored = adopt_baseline(root, place, task, key, commit, recording, tree_entries)
    if stored is None and recording is not None:
        recording = lines.prepare(place, tree, entries)
    return stored, recording


def keep_record(place: Path, record: Mapping[str, object]) -> None:
    """Write ``baseline.json`` whole or not at all."""
    staged = place / f"{BASELINE_RECORD}.tmp"
    staged.write_text(json.dumps(record, indent=1), encoding="utf-8")
    os.replace(staged, place / BASELINE_RECORD)
