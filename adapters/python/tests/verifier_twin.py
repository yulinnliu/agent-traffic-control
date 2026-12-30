"""A stand-in for a project's verifier argv in classifier mode, as `atc test` runs it before its tests: at
``UV_PROJECT_ENVIRONMENT`` it lays an environment equal to its own interpreter's, as uv builds one, then prints the
commit's classification (docs/TESTKIT.md § Input evidence)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sys


def argv(excluded: tuple[str, ...] = (), dependency_files: tuple[str, ...] = (), *, prepares: bool = True) -> list[str]:
    """The argv; with ``prepares`` false it lays no environment."""
    return [sys.executable, os.path.abspath(__file__), json.dumps([list(excluded), list(dependency_files), prepares])]


def lay(environment: Path) -> None:
    """The interpreter and settings of this process's environment copied, its packages linked."""
    own = Path(sys.prefix)
    environment.mkdir(parents=True)
    shutil.copy2(own / "pyvenv.cfg", environment)
    if os.name == "nt":
        import _winapi
        (environment / "Scripts").mkdir()
        shutil.copy2(own / "Scripts" / "python.exe", environment / "Scripts")
        _winapi.CreateJunction(str(own / "Lib"), str(environment / "Lib"))
        return
    (environment / "bin").mkdir()
    (environment / "bin" / "python").symlink_to(os.path.realpath(sys.executable))
    (environment / "lib").symlink_to(own / "lib", target_is_directory=True)


if __name__ == "__main__":
    without, files, wanted = json.loads(sys.argv[1])
    if wanted and os.environ.get("UV_PROJECT_ENVIRONMENT"):
        lay(Path(os.environ["UV_PROJECT_ENVIRONMENT"]))
    print(json.dumps({"commit": os.environ["ATC_INPUTS_OF"], "excluded": without, "dependency_files": files}))
