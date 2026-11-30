"""The environment of the processes the gate and the verifier start (docs/TESTKIT.md § Isolated environment)."""
from __future__ import annotations

from collections.abc import Iterable, Mapping, MutableMapping
import os
from pathlib import Path
import re
import secrets

from . import inputs, locations, toolchain as toolchains
from .toolchain import Toolchain

CREDENTIAL_SUFFIXES = ("_API_KEY", "_API_SECRET", "_SECRET", "_TOKEN", "_PASSWORD")
WORK_NAME_BOUND = 8
WORK_NAME = re.compile(r"w[0-9a-f]{6}")
GITCONFIG = "[user]\n\tname = ATC Test\n\temail = atc-test@example.invalid\n[core]\n\tlongpaths = true\n"
CHILD_ENCODING = ("PYTHONIOENCODING", "utf-8")  # docs/TESTKIT.md § Isolated environment
XDG_VARIABLES = ("XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME")
BLAS_THREADS = ("OPENBLAS_NUM_THREADS", "1")  # docs/TESTKIT.md § Isolated environment
BLAS_THREAD_VARIABLES = ("OPENBLAS_NUM_THREADS", "GOTO_NUM_THREADS", "OMP_NUM_THREADS")


def default_blas_threads(environ: MutableMapping[str, str]) -> None:
    """Set ``OPENBLAS_NUM_THREADS=1`` in ``environ`` unless it gives a value to one of the variables OpenBLAS reads
    for its thread count; names compare case-insensitively on Windows."""
    fold = str.upper if os.name == "nt" else str
    named = {fold(name) for name, value in environ.items() if value}
    if not named & {fold(name) for name in BLAS_THREAD_VARIABLES}:
        for name in [name for name in environ if fold(name) == fold(BLAS_THREADS[0])]:
            del environ[name]
        environ[BLAS_THREADS[0]] = BLAS_THREADS[1]


def drop_hami_variables(environ: MutableMapping[str, str]) -> None:
    for name in [name for name in environ if name.upper().startswith("HAMI_")]:
        del environ[name]


def create_working_directory(environ: MutableMapping[str, str] | None = None) -> Path:
    """A new directory of at most eight characters under ``<tmp>/systmp``."""
    systmp = locations.locate(environ).systmp
    while True:
        work = systmp / ("w" + secrets.token_hex((WORK_NAME_BOUND - 1) // 2))
        try:
            work.mkdir()
        except FileExistsError:
            continue
        return work


def _removed(name: str, credentials: frozenset[str]) -> bool:
    """Whether the caller's ``name`` stays out of a child's environment; an outer run's outcomes file is never a
    child's, which gets one only from the run that records its input evidence (docs/development/TESTKIT_INTERNALS.md
    § Input evidence)."""
    upper = name.upper()
    return (upper.startswith(("GIT_", "HAMI_")) or upper in credentials or upper.endswith(CREDENTIAL_SUFFIXES)
            or upper == inputs.OUTCOMES)


class IsolatedRun:
    """One run's working directory and the environment each process in it gets; ``toolchain`` adds the variables
    it points into the directory and builds the options of each test command, the Python one by default."""

    def __init__(self, work: Path, *, environ: Mapping[str, str] | None = None, credentials: Iterable[str] = (),
                 data_roots: Iterable[str] = (), toolchain: Toolchain | None = None):
        self.work = Path(work)
        self.toolchain = toolchains.resolve() if toolchain is None else toolchain
        self.caller = dict(os.environ if environ is None else environ)
        self.credentials = frozenset(name.upper() for name in credentials)
        self.data_roots = tuple(data_roots)
        self.home = self.work / "home"
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / ".gitconfig").write_text(GITCONFIG, encoding="utf-8")

    def base_directory(self, stage: str) -> Path:
        """pytest's base directory of ``stage``; its parent exists, as pytest creates only the last component."""
        (self.work / stage).mkdir(exist_ok=True)
        return self.work / stage / "bt"

    def data_root(self, stage: str) -> Path:
        return self.work / stage / "data"

    def environment(self, stage: str) -> dict[str, str]:
        """The caller's environment by the rules of the section; ``stage`` names the stage or static check."""
        data = self.data_root(stage)
        pointed = {"HOME": self.home, "USERPROFILE": self.home,
                   "APPDATA": self.home / "AppData" / "Roaming", "LOCALAPPDATA": self.home / "AppData" / "Local",
                   **self.toolchain.pointed_variables(self.work),
                   **{name: self.work / name.lower() for name in XDG_VARIABLES},
                   **{name: data for name in self.data_roots}}
        for path in pointed.values():
            path.mkdir(parents=True, exist_ok=True)
        replaced = {name.upper() for name in pointed} if os.name == "nt" else set(pointed)
        env = {name: value for name, value in self.caller.items()
               if not _removed(name, self.credentials)
               and (name.upper() if os.name == "nt" else name) not in replaced}
        env.update({name: str(path) for name, path in pointed.items()})
        env.update(locations.cache_directories(self.caller))
        env[CHILD_ENCODING[0]] = CHILD_ENCODING[1]
        default_blas_threads(env)
        return env

    def run_options(self, stage: str) -> list[str]:
        """The toolchain's options that place one test command's base directory and cache in the stage's directory."""
        return self.toolchain.run_options(self.base_directory(stage), self.work / stage / "cache")
