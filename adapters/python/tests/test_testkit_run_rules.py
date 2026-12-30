"""docs/development/TESTKIT_INTERNALS.md § Input evidence: how ``atc test`` starts pytest, for each value
``evidence.SAME_RUN_SINCE`` had. A verifier of a carried testkit takes the records of a newer ``atc test``, so the two
start their tests the same way."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

import verifier_twin
from atc_testkit import evidence, testrun

# A difference from the entry of SAME_RUN_SINCE is a changed start. When that version is released, set SAME_RUN_SINCE
# to the next minor version after __version__ and add its entry; while it is not, edit its entry. The entry of a
# released version is final.
RUNS: dict[str, dict] = {
    "0.22.0": {
        "argv": [
            "<python>", "-m", "pytest", "-q", "-m", "not interactive_desktop", "-p", "no:cacheprovider",
            "--basetemp", "<run>/bt", "-o", "faulthandler_timeout=300",
        ],
        "cwd": "<tree>",
        "private": True,
        "env": {
            "APPDATA": "<run>/home/AppData/Roaming", "ATC_FILE_OUTCOMES": "<run>/runs/<log>.outcomes.json",
            "ATC_TEST_STALL_SECONDS": "600", "ATC_TEST_WORKERS_HELD": "<id>", "ATC_TMP": "<tmp>",
            "COMSPEC": "<caller>", "HOME": "<run>/home", "LOCALAPPDATA": "<run>/home/AppData/Local",
            "MY_DATA": "<run>/qdr", "OPENBLAS_NUM_THREADS": "1", "PATH": "<caller>", "PATHEXT": "<caller>",
            "PLAIN": "1", "PRE_COMMIT_HOME": "<home>/.atc/cache/pre-commit", "PYTHONIOENCODING": "utf-8",
            "PYTHONPATH": "<tree>/src", "PYTHONPYCACHEPREFIX": "<run>/pyc", "PYTHONUNBUFFERED": "1",
            "RUFF_CACHE_DIR": "<home>/.atc/cache/ruff", "SYSTEMROOT": "<caller>", "TEMP": "<run>", "TMP": "<run>",
            "TMPDIR": "<run>", "USERPROFILE": "<run>/home", "UV_CACHE_DIR": "<home>/.atc/cache/uv",
            "UV_PYTHON_INSTALL_DIR": "<home>/.atc/cache/python", "XDG_CACHE_HOME": "<run>/xdg_cache_home",
            "XDG_CONFIG_HOME": "<run>/xdg_config_home", "XDG_DATA_HOME": "<run>/xdg_data_home",
        },
    },
}

CALLERS = ("PATH", "SYSTEMROOT", "COMSPEC", "PATHEXT")
TASK = "ATC-0044"


def git(repo: Path, *args: str) -> None:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                   check=True, capture_output=True, env=env)


def options(argv: list[str]) -> list[str]:
    """``argv`` without what may differ: the worker count, ``--dist`` when it is ``loadgroup``, the junit report."""
    kept: list[str] = []
    given = iter(argv)
    for item in given:
        if item == "-n":
            next(given)
        elif item == "--dist":
            value = next(given)
            kept += [] if value == "loadgroup" else [item, value]
        elif item != "--dist=loadgroup" and not item.startswith(("--junitxml=", "-n=")):
            kept.append(item)
    return kept


def variables(env: dict[str, str], caller: dict[str, str]) -> dict[str, str]:
    """``env`` with the variables that name the caller's machine or this one run replaced; one that neither has, as
    ``COMSPEC`` outside Windows, counts as equal."""
    shown = {name.upper() if name.upper() in CALLERS else name: value for name, value in env.items()}
    given = {name.upper(): value for name, value in caller.items()}
    shown |= {name: "<caller>" for name in CALLERS if shown.get(name) == given.get(name)}
    shown.pop("ATC_TEST_WORKERS_LINE", None)
    if "ATC_TEST_WORKERS_HELD" in shown:
        shown["ATC_TEST_WORKERS_HELD"] = "<id>"
    return shown


def started(tmp_path: Path, atc_tmp: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    """How a run of every test of a small tree starts pytest."""
    tree, home = tmp_path / "tree", tmp_path / "home"
    for name, text in {"src/pkg/__init__.py": "", "tests/test_a.py": "def test_a():\n    pass\n",
                       "pyproject.toml": '[tool.atc-testkit]\ncredential_variables = ["MY_CRED"]\n'
                                         'data_root_variables = ["MY_DATA"]\n'}.items():
        (tree / name).parent.mkdir(parents=True, exist_ok=True)
        (tree / name).write_text(text, encoding="utf-8")
    home.mkdir()
    git(tree, "init", "-q", "-b", "main")
    git(tree, "add", "-A")
    git(tree, "commit", "-q", "-m", "base")
    argv_file = tmp_path / "verify.json"
    argv_file.write_text(json.dumps(verifier_twin.argv()), encoding="utf-8")
    caller = {name: value for name, value in os.environ.items() if name.upper() in CALLERS}
    caller |= {"HOME": str(home), "USERPROFILE": str(home), "ATC_TMP": str(atc_tmp), "PLAIN": "1", "HAMI_X": "x",
               "GIT_X": "x", "A_TOKEN": "x", "MY_CRED": "x", "MY_DATA": "x", "ATC_FILE_OUTCOMES": "x"}
    seen: list[tuple] = []

    def logged(command, cwd, env, private, *_rest) -> testrun.Result:
        seen.append((list(command), str(cwd), dict(env), private))
        return testrun.Result(0, ["1 passed in 0.01s"])
    monkeypatch.setattr(testrun, "_logged", logged)
    monkeypatch.setattr(testrun, "private_desktop", lambda _environ: True)
    assert testrun.run(["--scratch", "s", "--task", TASK, "--tree", str(tree), "--python", sys.executable,
                        "--verifier-argv", str(argv_file)], dict(caller)) == 0
    [(command, cwd, env, private)] = seen
    log = Path(env["ATC_FILE_OUTCOMES"]).name.removesuffix(".outcomes.json")
    places = {str(atc_tmp / "s"): "<run>", str(tree): "<tree>", str(home): "<home>", str(atc_tmp): "<tmp>",
              sys.executable: "<python>"}

    def placed(value: str) -> str:
        for path, name in places.items():
            value = value.replace(path, name)
        return value.replace("\\", "/").replace(log, "<log>")
    return {"argv": [placed(item) for item in options(command)], "cwd": placed(cwd), "private": private,
            "env": dict(sorted((name, placed(value)) for name, value in variables(env, caller).items()))}


@pytest.mark.integration
def test_a_run_is_started_as_the_recorded_version_started_it(tmp_path: Path, atc_tmp: Path,
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    shown = started(tmp_path, atc_tmp, monkeypatch)
    assert shown == RUNS[evidence.SAME_RUN_SINCE], "the start changed: raise evidence.SAME_RUN_SINCE (see RUNS)"


@pytest.mark.unit
def test_the_mark_has_an_entry() -> None:
    assert evidence.SAME_RUN_SINCE in RUNS


@pytest.mark.unit
def test_another_distribution_is_a_difference() -> None:
    plain = ["python", "-m", "pytest", "-q"]
    assert options([*plain, "-n", "4", "--dist", "loadgroup", "--junitxml=a.xml"]) == plain
    assert options([*plain, "--dist=loadgroup"]) == plain
    assert options([*plain, "--dist", "loadfile"]) == [*plain, "--dist", "loadfile"]
    assert options([*plain, "--dist=loadfile"]) == [*plain, "--dist=loadfile"]


@pytest.mark.unit
def test_a_changed_path_is_a_difference() -> None:
    caller = {"Path": "a;b", "SystemRoot": "c"}
    same = dict.fromkeys(CALLERS, "<caller>")
    assert variables({"PATH": "a;b", "SYSTEMROOT": "c"}, caller) == same, "a variable neither has is no difference"
    assert variables({"PATH": "x;a;b", "SYSTEMROOT": "c"}, caller) == {**same, "PATH": "x;a;b"}
