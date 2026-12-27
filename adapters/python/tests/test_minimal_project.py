"""The minimal project a user copies before `atc add` (docs/TESTKIT.md § A minimal project): its files satisfy the
testkit's contract, its gate and its tests run, the document names its files and copies them safely, and a workspace
integrates a task of it."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import task_section
import verification_section
from atc_testkit.check import repository_problems
from test_wheel_install import SHADOWING, TESTKIT, offline, uv

ROOT = Path(__file__).resolve().parents[3]
TEMPLATE = ROOT / "shared" / "templates" / "project"
DOCUMENT = ROOT / "docs" / "TESTKIT.md"
SETTINGS = {".gitattributes", ".gitignore", ".python-version"}


def section() -> str:
    text = DOCUMENT.read_text(encoding="utf-8")
    return text.split("\n## A minimal project\n", 1)[1].split("\n## ", 1)[0]


def template_files() -> set[str]:
    return {path.relative_to(TEMPLATE).as_posix() for path in TEMPLATE.rglob("*")
            if path.is_file() and "__pycache__" not in path.parts}


def environment(**values: str) -> dict[str, str]:
    dropped = ("GIT_", "CODEX_", "DSH_")
    env = {key: value for key, value in os.environ.items()
           if key not in (*SHADOWING, "ATC_ROOT", "CLAUDECODE") and not key.upper().startswith(dropped)}
    return {**env, "PYTHONIOENCODING": "utf-8", **values}


def run(*args: str | Path, cwd: Path, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([str(arg) for arg in args], cwd=cwd, env=env or environment(), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, timeout=900, check=False)


def good(*args: str | Path, cwd: Path, env: dict[str, str] | None = None) -> str:
    done = run(*args, cwd=cwd, env=env)
    assert done.returncode == 0, f"{args}: {done.returncode}\n{done.stdout}\n{done.stderr}"
    return done.stdout


@pytest.fixture(scope="module")
def vendor(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The files a project downloads to `vendor/`, built from this checkout as its release builds them."""
    base = tmp_path_factory.mktemp("minimal")
    source = base / "atc-testkit"  # setuptools builds inside its source tree
    shutil.copytree(TESTKIT, source, ignore=shutil.ignore_patterns("build", "*.egg-info", "__pycache__", "*.md"))
    offline("build", "--wheel", "--no-build-isolation", "--python", sys.executable, "--out-dir", base / "vendor", source)
    [wheel] = (base / "vendor").glob("*.whl")
    (base / "vendor" / "atc-testkit.json").write_text(json.dumps({
        "managed_by": "agent-traffic-control", "version": wheel.name.split("-")[1], "wheel": wheel.name,
        "wheel_sha256": hashlib.sha256(wheel.read_bytes()).hexdigest()}), encoding="utf-8")
    for extra in set((base / "vendor").iterdir()) - {wheel, base / "vendor" / "atc-testkit.json"}:
        extra.unlink()
    return base / "vendor"


def copy_of_the_template(place: Path, vendor: Path) -> Path:
    shutil.copytree(TEMPLATE, place, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(vendor, place / "vendor")
    return place


@pytest.fixture
def project(tmp_path: Path, vendor: Path) -> Path:
    place = copy_of_the_template(tmp_path / "project", vendor)
    record = json.loads((place / "vendor/atc-testkit.json").read_text(encoding="utf-8"))
    (place / "uv.lock").write_text(
        f'[[package]]\nname = "atc-testkit"\nversion = "{record["version"]}"\n'
        f'source = {{ path = "vendor/{record["wheel"]}" }}\n'
        f'wheels = [{{ hash = "sha256:{record["wheel_sha256"]}" }}]\n', encoding="utf-8")
    return place


@pytest.mark.integration
def test_the_template_meets_the_testkit_contract_and_its_tests_pass(project: Path) -> None:
    assert repository_problems(project) == []
    done = run(sys.executable, "-m", "atc_testkit.ci", "--stages", cwd=project)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "1 passed" in done.stdout


@pytest.mark.integration
def test_the_template_gate_selects_the_suite_for_any_change_but_markdown(project: Path) -> None:
    source = good(sys.executable, "scripts/gate.py", "--paths", "src/my_project/dates.py", cwd=project)
    document = good(sys.executable, "scripts/gate.py", "--paths", "README.md", cwd=project)
    assert "full default suite" in source and "a path that is not Markdown" in source
    assert "full default suite" not in document


@pytest.mark.unit
def test_the_template_agents_md_declares_a_verifier_and_a_prefix() -> None:
    text = (TEMPLATE / "AGENTS.md").read_text(encoding="utf-8")
    declared = verification_section.declaration(text)
    assert declared is not None and (TEMPLATE / declared.argv_file).is_file()
    assert task_section.prefix(text) == "MP"


@pytest.mark.unit
def test_the_document_names_every_file_of_the_template() -> None:
    rows = [line.split("|")[1] for line in section().splitlines() if line.startswith("| `")]
    named = {name for row in rows for name in re.findall(r"`([^`]+)`", row)}
    folders = tuple(name for name in named if name.endswith("/"))
    files = template_files() - SETTINGS
    assert {name for name in files if not name.startswith(folders)} == named - set(folders)
    assert all(any(name.startswith(folder) for name in files) for folder in folders)


@pytest.mark.integration
def test_the_copy_command_puts_the_files_at_the_root_and_keeps_one_that_exists(tmp_path: Path) -> None:
    """The command of this platform's shell; its exit code differs between versions of `cp`, so only files count."""
    clone, place = tmp_path / "an atc clone", tmp_path / "my project"
    shutil.copytree(TEMPLATE, clone / "shared/templates/project", ignore=shutil.ignore_patterns("__pycache__"))
    place.mkdir()
    (place / "AGENTS.md").write_text("mine\n", encoding="utf-8")
    language = "powershell" if os.name == "nt" else "sh"
    [command] = [body.strip() for body in re.findall(rf"```{language}\n(.*?)```", section(), re.S) if "<atc>" in body]
    command = command.replace("<atc>", str(clone))
    shell = ["powershell.exe", "-NoProfile", "-Command"] if os.name == "nt" else ["sh", "-c"]
    done = run(*shell, command, cwd=place)
    copied = {path.relative_to(place).as_posix() for path in place.rglob("*") if path.is_file()}
    assert copied == template_files(), done.stdout + done.stderr
    assert (place / "AGENTS.md").read_text(encoding="utf-8") == "mine\n"


@pytest.mark.integration
@pytest.mark.slow
@pytest.mark.skipif(not (ROOT / ".git").exists(),
                    reason="builds a workspace from the checkout's tracked files; this tree is an export without .git")
def test_a_workspace_integrates_a_task_of_the_minimal_project(tmp_path: Path, vendor: Path, atc_tmp: Path) -> None:
    """From the documents' commands alone: lock, `atc add`, `atc task create`, `uv sync`, `atc test`, `atc integrate`.
    Reads the package index."""
    home = tmp_path / "home"
    home.mkdir()
    remote, url = tmp_path / "remote.git", "https://minimal.invalid/my-project.git"
    (home / ".gitconfig").write_text(
        "[user]\n\tname = t\n\temail = t@example.invalid\n[core]\n\tautocrlf = false\n"
        f'[url "{remote.as_posix()}"]\n\tinsteadOf = {url}\n', encoding="utf-8")
    cache = uv("cache", "dir").stdout.strip()
    interpreters = uv("python", "dir").stdout.strip()
    env = environment(HOME=str(home), USERPROFILE=str(home), ATC_TMP=str(atc_tmp), UV_CACHE_DIR=cache,
                      UV_PYTHON_INSTALL_DIR=interpreters)
    session = {**env, "CLAUDECODE": "1"}

    own = copy_of_the_template(tmp_path / "own", vendor)
    good("uv", "lock", cwd=own, env=env)
    good("git", "init", "-q", "-b", "main", cwd=own, env=env)
    good("git", "add", "--all", cwd=own, env=env)
    good("git", "add", "--chmod=+x", ".githooks/pre-push", cwd=own, env=env)
    good("git", "commit", "-q", "-m", "Set up atc-testkit", cwd=own, env=env)
    good("git", "clone", "-q", "--bare", own, remote, cwd=tmp_path, env=env)

    root = tmp_path / "atc"
    good("git", "checkout-index", "--all", f"--prefix={root.as_posix()}/", cwd=ROOT, env=env)
    good("git", "init", "-q", "-b", "main", cwd=root, env=env)
    good("git", "add", "--all", cwd=root, env=env)
    good("git", "commit", "-q", "-m", "release", cwd=root, env=env)
    import atc_cli
    good("git", "tag", "-a", "-m", "release", f"v{atc_cli.package_version()}", cwd=root, env=env)

    def atc(*args: str, env: dict[str, str] = env) -> subprocess.CompletedProcess:
        return run(sys.executable, "-m", "atc_cli", *args, cwd=root, env=env)

    def passed(done: subprocess.CompletedProcess) -> str:
        assert done.returncode == 0, f"{done.args}: {done.returncode}\n{done.stdout}\n{done.stderr}"
        return done.stdout

    passed(atc("init", "--governance-source", "owner/repo"))
    assert "ADDED my-project" in passed(atc("add", "my-project", "--url", url))
    created = passed(atc("task", "create", "Fix the date parser", "--project", "my-project", "--tests", "standard",
                         env=session))
    assert created.startswith("CREATED MP-0001 ")
    worktree = root / "worktrees" / "my-project" / "claude+MP-0001"
    missing = atc("test", "MP-0001", env=session)
    assert missing.returncode == 9 and "STOP VENV_MISSING: " in missing.stderr, missing.stdout + missing.stderr
    assert "hint: in that directory, run: uv sync --locked;" in missing.stderr
    good("uv", "sync", "--locked", cwd=worktree, env=session)
    dates = worktree / "src/my_project/dates.py"
    dates.write_text(dates.read_text(encoding="utf-8").replace("(text)", "(text.strip())"), encoding="utf-8")
    good("git", "commit", "-q", "-a", "-m", "fix(dates): accept surrounding spaces", cwd=worktree, env=session)
    tip = good("git", "rev-parse", "HEAD", cwd=worktree, env=session).strip()
    assert "PASS 1 passed" in passed(atc("test", "MP-0001", env=session))
    passed(atc("integrate", "MP-0001", "--sha", tip))
    main = good("git", "rev-parse", "main", cwd=root / "projects/my-project", env=env).strip()
    assert main == tip
