"""docs/TESTKIT.md § Git Bash's /tmp. Each test copies the host's msys files: a copy maps its own ``/tmp``."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys

import pytest

from atc_testkit import children, msys

HOST = msys.installation(os.environ) if os.name == "nt" else None
pytestmark = pytest.mark.skipif(HOST is None, reason="the host has no Git Bash")
PROGRAMS = ("bash.exe", "cat.exe", "cygpath.exe", "sleep.exe")
ENTER = """
import os, signal, sys
from atc_testkit import locations
locations.enter(sys.argv[1])
print("entered", flush=True)
if sys.stdin.read():
    os.kill(os.getpid(), signal.SIGTERM)  # TerminateProcess: no exit handler runs
"""
RUN = """
import pathlib, sys
from atc_testkit import msys, testrun
copy = pathlib.Path(sys.argv[1])  # the run itself needs the host's git on its PATH
msys.installation = lambda environ: copy
sys.exit(testrun.run(sys.argv[2:]))
"""
MAPPING_TEST = """
import os, subprocess, tempfile

def test_mapping():
    shown = subprocess.run(["{cygpath}", "-w", "/tmp"], capture_output=True, text=True).stdout.strip()
    assert not os.path.samefile(shown, tempfile.gettempdir())
    assert os.path.samefile(shown, r"{expected}")
"""


@pytest.fixture()
def copy(tmp_path: Path) -> Path:
    """The msys files of the host's Git in a directory of their own, with a ``git.exe`` that is only found."""
    root = tmp_path / "git"
    binaries = root / "usr" / "bin"
    binaries.mkdir(parents=True)
    for source in (*(HOST / "usr" / "bin" / name for name in PROGRAMS), *(HOST / "usr" / "bin").glob("msys-*.dll")):
        shutil.copy2(source, binaries)
    (root / "etc").mkdir()
    shutil.copy2(HOST / "etc" / "fstab", root / "etc")
    (root / "cmd").mkdir()
    (root / "cmd" / "git.exe").touch()
    return root


def path_of(copy: Path) -> str:
    return os.pathsep.join([str(copy / "cmd"), os.environ["PATH"]])


def mapped(copy: Path, temporary: str) -> str:
    """The Windows directory ``/tmp`` of ``copy`` names for a process whose own temporary directory is ``temporary``."""
    done = children.run([str(copy / "usr/bin/cygpath.exe"), "-w", "/tmp"], capture_output=True, text=True, timeout=60,
                        env={**os.environ, "TEMP": temporary, "TMP": temporary}, stdin=subprocess.DEVNULL)
    return done.stdout.strip()


def start_bash(copy: Path, temporary: Path) -> subprocess.Popen:
    """A bash of ``copy`` in ``temporary`` that has started and stays until its input closes."""
    process = children.start([str(copy / "usr/bin/bash.exe"), "--noprofile", "--norc", "-c", "echo up; read"],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             env={**os.environ, "TEMP": str(temporary), "TMP": str(temporary)})
    assert process.stdout.readline() == b"up\n"
    return process


def enter(copy: Path, scratch: Path) -> subprocess.Popen:
    """A process that made ``scratch`` its temporary directory as a run does, and stays until its input closes."""
    process = children.start([sys.executable, "-c", ENTER, str(scratch)], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, env={**os.environ, "PATH": path_of(copy)})
    assert process.stdout.readline().strip() == b"entered"
    return process


@pytest.mark.integration
def test_a_bash_in_a_scratch_leaves_tmp_where_the_user_has_it(copy: Path, atc_tmp: Path) -> None:
    scratch, users = atc_tmp / "s", msys.user_temporary_directory()
    scratch.mkdir()
    alone = start_bash(copy, scratch)
    assert os.path.samefile(mapped(copy, users), scratch), "the copy does not show the fault this file guards"
    alone.communicate(timeout=60)

    run = enter(copy, scratch)
    bash = start_bash(copy, scratch)
    assert os.path.samefile(mapped(copy, users), users)
    bash.communicate(timeout=60)
    run.communicate(timeout=60)
    assert os.path.samefile(mapped(copy, str(scratch)), scratch), "a process of the ended run still holds /tmp"


@pytest.mark.integration
def test_the_idle_process_ends_with_a_killed_run(copy: Path, atc_tmp: Path) -> None:
    run = enter(copy, atc_tmp / "s")
    idle = [entry.command for entry in children.survivors(copy)]
    assert len(idle) == 1 and "cat.exe" in idle[0]
    run.communicate(b"end", timeout=60)
    assert run.returncode == signal.SIGTERM
    assert children.lasting_survivors(copy) == []


@pytest.mark.integration
def test_a_runs_test_sees_the_users_tmp(copy: Path, atc_tmp: Path, tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    (tree / "tests").mkdir(parents=True)
    (tree / "pyproject.toml").write_text('[project]\nname = "fixture-name"\nversion = "1"\n', encoding="utf-8")
    (tree / "tests" / "test_mapping.py").write_text(MAPPING_TEST.format(
        cygpath=(copy / "usr/bin/cygpath.exe").as_posix(), expected=msys.user_temporary_directory()), encoding="utf-8")
    run = children.run([sys.executable, "-c", RUN, str(copy), "--scratch", "s", "--task", "ATC-0001", "--tree",
                        str(tree), "--python", sys.executable, "--progress", "--", "-n", "0", "tests"],
                       capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert run.returncode == 0, run.stdout + run.stderr


@pytest.mark.integration
def test_a_path_without_git_bash_starts_nothing(tmp_path: Path) -> None:
    (tmp_path / "git.exe").touch()
    before = dict(msys._held)
    for path in ("", str(tmp_path)):
        assert msys.installation({"PATH": path}) is None
        msys.hold({"PATH": path})
    assert msys._held == before
