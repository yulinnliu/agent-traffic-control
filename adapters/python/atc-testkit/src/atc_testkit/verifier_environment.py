"""Whether a run of ``atc test`` had the environment the project's own verifier prepares, and which of its files
skipped a test: what decides, beside the tree, that its records may stand for a stage of that verifier
(docs/TESTKIT.md § Input evidence)."""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess
from xml.etree import ElementTree

from . import isolation, python_toolchain, scratch
from .locations import Refusal

REFERENCE = "reference"
PROJECT_ENVIRONMENT = "UV_PROJECT_ENVIRONMENT"
# What the caller's shell sets for its own Python; the verifier's argv chooses its own.
SHADOWING = ("PYTHONPATH", *python_toolchain.SYNC_SHADOWING)
# -I leaves PYTHONPATH and the working directory out, and with them PYTHONPYCACHEPREFIX, so -B keeps bytecode out of
# the tree.
BARE = ("-I", "-B", "-c")
LISTING = r"""
import glob, importlib.metadata, json, os, re, sys
def placed(path):
    for home, name in ((sys.prefix, "<env>"), (sys.base_prefix, "<python>")):
        if os.path.normcase(path).startswith(os.path.normcase(home)):
            return name + path[len(home):]
    return path
print(json.dumps({
    "python": sys.version,
    "distributions": sorted([re.sub(r"[-_.]+", "-", found.name).lower(), found.version,
                             found.read_text("direct_url.json") or ""] for found in importlib.metadata.distributions()),
    "pth": sorted(os.path.basename(file) for path in sys.path for file in glob.glob(glob.escape(path) + "/*.pth")),
    "path": [placed(path) for path in sys.path]}))
"""
# The first package or module of the source roots that does not resolve to its own file there, by name. None is
# imported: a stand-in with the search path the finders gave takes a parent's place.
MODULES = r"""
import os, sys, types
real = lambda path: os.path.normcase(os.path.realpath(path))
def find(name, path):
    for finder in sys.meta_path:
        spec = finder.find_spec(name, path) if hasattr(finder, "find_spec") else None
        if spec is not None:
            return spec
def visit(directory, prefix, path):
    entries = {os.path.splitext(entry.name)[0] if entry.is_file() else entry.name: entry
               for entry in sorted(os.scandir(directory), key=lambda entry: (entry.is_dir(), entry.name))
               if entry.name.endswith(".py") or entry.is_dir() and holds(entry.path)}
    for name, entry in sorted(entries.items()):
        if not name.isidentifier() or name in ("__init__", "__pycache__"):
            continue
        full, own = prefix + name, entry.path
        if entry.is_dir():
            own = os.path.join(entry.path, "__init__.py")
        spec = find(full, path)
        if spec is None or os.path.isfile(own) and (not spec.origin or real(spec.origin) != real(own)):
            sys.exit(print(full))
        if entry.is_dir():
            if spec.submodule_search_locations is None:
                sys.exit(print(full))
            before = sys.modules.get(full)
            sys.modules[full] = stand_in = types.ModuleType(full)
            stand_in.__path__ = spec.submodule_search_locations
            visit(entry.path, full + ".", stand_in.__path__)
            if before is None:
                del sys.modules[full]
            else:
                sys.modules[full] = before
def holds(directory):
    # A directory without __init__.py loses to a module of its name; one without Python files is no package.
    if os.path.isfile(os.path.join(directory, "__init__.py")):
        return True
    return not os.path.isfile(directory + ".py") and any(
        file.endswith(".py") for _here, _names, files in os.walk(directory) for file in files)
for root in sys.argv[1:]:
    visit(root, "", None)
"""


@dataclass(frozen=True)
class Prepared:
    """The commit's classification (excluded paths, dependency files) when a run may be recorded; else ``None`` and
    the reason, empty when the verifier gave no classification."""
    classified: tuple[list[str], list[str]] | None
    reason: str = ""


def caller(environ: Mapping[str, str], credentials: Iterable[str]) -> dict[str, str]:
    """The environment the verifier argv gets: ``environ``, the caller's, without what a run's isolated environment
    removes and without ``SHADOWING``. It keeps the caller's store of interpreters, as ``atc integrate`` does."""
    named = frozenset(name.upper() for name in credentials)
    return {name: value for name, value in environ.items()
            if not isolation.removed(name, named) and name.upper() not in SHADOWING}


def _output(command: Sequence[str], cwd: Path) -> str | None:
    """The standard output of ``command``; ``None`` when it fails or cannot start."""
    try:
        done = subprocess.run(list(command), cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", stdin=subprocess.DEVNULL, creationflags=scratch.WINDOW_HIDDEN)
    except OSError:
        return None
    return done.stdout if done.returncode == 0 else None


def listing(python: str, cwd: Path) -> dict | None:
    """``{"python": sys.version, "distributions": [[name, version, direct_url], ...], "pth": [...], "path": [...]}``
    as ``python -I`` sees it; ``None`` when it cannot tell."""
    shown = _output([python, *BARE, LISTING], cwd)
    try:
        return json.loads(shown.splitlines()[-1]) if shown else None
    except ValueError:
        return None


def difference(reference: Mapping, own: Mapping) -> str:
    """The first difference of a run's environment ``own`` from the verifier's in words, with the number of the
    others; empty when they are equal."""
    found = []
    if own["python"] != reference["python"]:
        ours, theirs = own["python"].split(" ", 1)[0], reference["python"].split(" ", 1)[0]
        found.append(f"python {ours}, the verifier's {theirs}" if ours != theirs
                     else f"python {own['python']}, the verifier's {reference['python']}")
    has = {entry[0] for entry in own["distributions"]}
    found += [f"{name} {version} is not the verifier's" for name, version, source in own["distributions"]
              if [name, version, source] not in reference["distributions"]]
    found += [f"{name} is missing" for name, _version, _source in reference["distributions"] if name not in has]
    found += [f"{name} is not the verifier's" for name in sorted({*own["pth"]} ^ {*reference["pth"]})]
    if own["path"] != reference["path"]:
        at = next((index for index, pair in enumerate(zip(own["path"], reference["path"])) if pair[0] != pair[1]),
                  min(len(own["path"]), len(reference["path"])))
        found.append(f"sys.path differs at {[*own['path'][at:], *reference['path'][at:]][0]}")
    if not found and own != reference:
        found.append("a distribution is installed more than once")
    return found[0] + (f", and {len(found) - 1} more" if len(found) > 1 else "") if found else ""


def _remove(directory: Path) -> bool:
    """Whether ``directory`` is gone; an environment's own links are removed as links."""
    if not os.path.lexists(directory):
        return True
    try:
        scratch.remove_tree(directory, lambda _link: True, say=lambda _line: None)
    except OSError:
        pass
    return not os.path.lexists(directory)


def prepare(classify: Callable[[Mapping[str, str]], tuple[list[str], list[str]] | None], tree: Path, place: Path,
            python: str, environ: Mapping[str, str], directories: Sequence[str]) -> Prepared:
    """Whether a run with ``python`` in ``tree`` may be recorded. ``classify`` runs the verifier argv with the
    environment it is given: once to build a new one at ``<place>/reference``, and, when the run's differs from
    that, once more to let it complete the tree's own. Every module of the source roots ``directories`` must be found
    there without the ``PYTHONPATH`` that a stage does not have."""
    reference = place / REFERENCE
    if not _remove(reference):
        return Prepared(None, f"the reference environment {reference} of an earlier run cannot be removed")
    try:
        classified = classify({**environ, PROJECT_ENVIRONMENT: str(reference)})
        if classified is None:
            return Prepared(None)
        wanted = listing(str(python_toolchain.environment_python(reference)), tree)
        if wanted is None:
            return Prepared(None, f"the verifier argv prepares no environment at {PROJECT_ENVIRONMENT} to compare with")
        own = listing(python, tree)
        if own is None or difference(wanted, own):
            classify(environ)
            if not Path(python).is_file():
                raise Refusal("VENV_MISSING", f"{tree} has no .venv")
            own = listing(python, tree)
    finally:
        _remove(reference)
    if own is None:
        return Prepared(None, "the run's interpreter cannot list its environment")
    differs = difference(wanted, own)
    if differs:
        return Prepared(None, f"the run's environment is not the verifier's ({differs}); prepare the .venv anew as "
                              "AGENTS.md says")
    missing = _output([python, *BARE, MODULES, *directories], tree)
    if missing is None:
        return Prepared(None, "the run's interpreter cannot list the modules of the source roots")
    if missing.strip():
        return Prepared(None, f"the run needs PYTHONPATH: {missing.strip()} is not found at its own file without it")
    return Prepared(classified)


def skipped_files(report: Path, files: Iterable[str]) -> tuple[set[str], str]:
    """Those of ``files`` in which the junit ``report`` has a skipped test, and why no file may be recorded: no
    readable report, or a skip that belongs to none of them. ``files`` are all of the run's, relative to pytest's
    root directory as its plugin names them. An expected failure ran and is no skip."""
    try:
        cases = list(ElementTree.parse(report).getroot().iter("testcase"))
    except (OSError, ElementTree.ParseError):
        return set(), "no readable junit report, so skipped tests are unknown"
    dotted: dict[str, set[str]] = {}
    for file in files:
        dotted.setdefault(re.sub(r"\.py$", "", file).replace("/", "."), set()).add(file)
    skipped: set[str] = set()
    for case in cases:
        if not any(mark.get("type") == "pytest.skip" for mark in case.iter("skipped")):
            continue
        name = case.get("classname", "")
        owner = max((known for known in dotted if name == known or name.startswith(f"{known}.")), key=len, default=None)
        if owner is None:
            return set(), f"the skipped test {name}::{case.get('name', '')} belongs to no file of the run"
        skipped |= dotted[owner]
    return skipped, ""
