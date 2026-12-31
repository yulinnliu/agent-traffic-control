"""The install test of a published release: from the README's installation to a first closed task, and out again.

usage: published_install.py VERSION FOLDER [--wheels DIR] [--atc PROGRAM]

`.github/workflows/published-install.yml` runs it (docs/development/TESTING.md § The published install). It reads each
command from the documents of the tag `vVERSION`, so a wrong document fails the step, and names on a `DIFFERENCE` line
what it does otherwise. FOLDER, new or empty, holds the home directory and everything the tools write. Each step prints
one `RESULT` line; a step runs when the steps it needs passed. With GITHUB_STEP_SUMMARY set the results go there too.

`--wheels` tests a branch before its release: it installs the two wheels of VERSION in DIR, built from this checkout, and
takes the documents and the workspace's `main` from the checkout's commit instead of the tag.
`--atc` tries the script itself: it takes an `atc` that is already there and leaves the install and its removal out.
Exit 0 all passed, 1 a step failed, 2 usage error. Standard library only.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

CHECKOUT = Path(__file__).resolve().parents[3]
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
# All a command gets from the machine: no variable of the CI service, which `atc` and the test kit read, is among them.
KEPT = ("PATH", "LANG", "LC_ALL", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT")
SESSION = "00000000-0000-4000-8000-000000000170"
# What a session of each agent has in its environment.
AGENTS = {
    "claude": {"CLAUDECODE": "1", "CLAUDE_CODE_ENTRYPOINT": "cli", "CLAUDE_CODE_SESSION_ID": SESSION},
    "codex": {"CODEX_MANAGED_BY_NPM": "1", "CODEX_THREAD_ID": SESSION},
}
CHANGE = '\n\ndef parse_slash_date(text: str) -> date:\n    return parse_date(text.replace("/", "-"))\n'
CHANGE_TEST = '''from datetime import date

import pytest

from my_project.dates import parse_slash_date


@pytest.mark.unit
def test_parses_a_slash_date():
    assert parse_slash_date("2026/01/31") == date(2026, 1, 31)
'''


class Failure(Exception):
    """Why a step failed, in one line."""


def section(text: str, heading: str) -> str:
    """The part of a document under `## heading`."""
    match = re.search(rf"^## {re.escape(heading)}\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    if match is None:
        raise Failure(f"the document has no section '## {heading}'")
    return match[1]


def blocks(text: str) -> list[list[str]]:
    """The commands of each `sh` block, without their comments."""
    found = re.findall(r"^ *```sh\n(.*?)^ *```", text, re.M | re.S)
    return [[line for raw in block.splitlines() if (line := re.sub(r"\s+#.*", "", raw).strip())] for block in found]


def documented(text: str, pattern: str) -> str:
    """The one command that matches, in an `sh` block or as inline code."""
    prose = re.sub(r"^ *```.*?^ *```", "", text, flags=re.M | re.S)
    inline = [" ".join(code.split()) for code in re.findall(r"`([^`]+)`", prose)]
    found = {command for command in [*sum(blocks(text), []), *inline] if re.fullmatch(pattern, command)}
    if len(found) != 1:
        raise Failure(f"the document gives {len(found)} commands of the form {pattern!r}, not one: {sorted(found)}")
    return found.pop()


def block(text: str, pattern: str) -> list[str]:
    """Every command of the one `sh` block that holds a matching one."""
    found = [lines for lines in blocks(text) if any(re.fullmatch(pattern, line) for line in lines)]
    if len(found) != 1:
        raise Failure(f"the document gives {len(found)} blocks with a command of the form {pattern!r}, not one")
    return found[0]


class Install:
    def __init__(self, version: str, folder: Path, atc: Path | None, wheels: Path | None = None):
        self.version, self.atc, self.wheels = version, atc, wheels
        self.revision = self.head() if wheels else f"v{version}"
        self.folder, self.home, self.bin = folder, folder / "h", folder / "bin"
        self.workspace = folder / "atc"
        self.project = self.workspace / "projects" / "my-project"
        self.remote = folder / "my-project.git"
        self.readme, self.testkit, self.workflow = map(self.document, ("README.md", "docs/TESTKIT.md", "docs/WORKFLOW.md"))
        self.used: set[str] = set()
        self.differences: list[str] = []
        self.deadline = 0.0
        self.task = self.sha = ""
        self.worktree = folder
        self.env = self.environment()

    def head(self) -> str:
        return subprocess.run(["git", "-C", str(CHECKOUT), "rev-parse", "HEAD"], capture_output=True, text=True,
                              check=True).stdout.strip()

    def document(self, name: str) -> str:
        shown = subprocess.run(["git", "-C", str(CHECKOUT), "show", f"{self.revision}:{name}"], capture_output=True)
        if shown.returncode:
            raise Failure(f"cannot read {name} at {self.revision}: {shown.stderr.decode(errors='replace').strip()}")
        return shown.stdout.decode("utf-8")

    def environment(self) -> dict[str, str]:
        env = {name: os.environ[name] for name in KEPT if name in os.environ}
        temporary = self.folder / "t"
        for path in (self.home, self.bin, temporary, *(self.home / f".{agent}" for agent in AGENTS)):
            path.mkdir(parents=True)
        # Set only where the machine sets it: a Linux session has none, and the hook reads it.
        env |= {name: str(temporary) for name in ("TMPDIR", "TEMP", "TMP") if name in os.environ}
        env |= {"HOME": str(self.home), "UV_TOOL_BIN_DIR": str(self.bin), "UV_TOOL_DIR": str(self.folder / "uv/tools"),
                "UV_PYTHON_INSTALL_DIR": str(self.folder / "uv/python"), "UV_CACHE_DIR": str(self.folder / "uv/cache"),
                "UV_PYTHON_BIN_DIR": str(self.bin), "GIT_TERMINAL_PROMPT": "0"}
        if os.name == "nt":
            env |= {"USERPROFILE": str(self.home), "APPDATA": str(self.home / "Roaming"),
                    "LOCALAPPDATA": str(self.home / "Local")}
        programs = self.bin
        if self.atc:
            programs = self.atc.parent
            env["CI"] = "1"
            self.differs(f"{self.atc.name} is one already present, and CI is set, so that FOLDER may lie anywhere")
        env["PATH"] = os.pathsep.join([str(programs), env["PATH"]])
        return env

    def differs(self, what: str) -> None:
        self.differences.append(what)
        print(f"DIFFERENCE {what}", flush=True)

    def read(self, pattern: str) -> str:
        command = documented(self.readme, pattern)
        self.used.add(command)
        return command

    def run(self, command: str | list[str], cwd: Path, agent: str | None = None, answer: str = "") -> str:
        """Run one command within the step's time and return its output; the exit code is 0 or the step fails."""
        argv = shlex.split(command) if isinstance(command, str) else command
        shown = shlex.join(argv)
        print(f"{agent or 'owner'}$ {shown}", flush=True)
        env = self.env | AGENTS.get(agent, {})
        program = shutil.which(argv[0], path=env["PATH"])
        if program is None:
            raise Failure(f"{argv[0]} is not on PATH")
        # Files, not pipes: a child that outlives the command cannot hold the step. A session of its own has no terminal.
        with tempfile.TemporaryFile() as given, tempfile.TemporaryFile() as output:
            given.write(answer.encode())
            given.seek(0)
            process = subprocess.Popen([program, *argv[1:]], cwd=cwd, env=env, stdin=given, stdout=output,
                                       stderr=subprocess.STDOUT, start_new_session=True)
            try:
                code = process.wait(max(1.0, self.deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                code = None
                if os.name == "nt":
                    process.kill()
                else:
                    os.killpg(process.pid, signal.SIGKILL)
                process.wait()
            output.seek(0)
            text = output.read().decode("utf-8", "replace").replace("\r\n", "\n")
        print(text.rstrip(), flush=True)
        if code != 0:
            last = next((line for line in reversed(text.splitlines()) if re.match(r"STOP|ERROR|error|fatal", line)), "")
            raise Failure(f"{'time limit' if code is None else f'exit {code}'}: {shown} {last}".strip())
        return text

    def git(self, where: Path, *args: str) -> str:
        return self.run(["git", *args], where).strip()

    # The steps, in the order of STEPS.

    def clone(self) -> None:
        self.run(self.read(r"git clone \S+ atc"), self.folder)
        self.differs(f"the clone's main is set to {self.revision}")
        if self.wheels:  # a commit no branch of the clone may hold
            self.git(self.workspace, "fetch", "-q", str(CHECKOUT), "HEAD")
        self.git(self.workspace, "checkout", "-q", "-B", "main", self.revision)

    def install(self) -> None:
        command = self.read(r"uv tool install .*agent-traffic-control")
        if self.wheels:
            atc, testkit = self.wheel("agent_traffic_control", self.version), self.wheel("atc_testkit", "*")
            self.differs(f"the install takes {atc.name} and, by --with, {testkit.name}, both built from {self.revision}")
            self.run([*shlex.split(command)[:-1], str(atc), "--with", str(testkit)], self.folder)
        else:
            self.differs(f"the install names the version under test, agent-traffic-control=={self.version}")
            self.run(f"{command}=={self.version}", self.folder)
        shown = self.run("atc --version", self.folder)
        if not shown.startswith(f"atc {self.version} "):
            raise Failure(f"the installed atc is not {self.version}: {shown.strip()}")

    def wheel(self, name: str, version: str) -> Path:
        found = [*self.wheels.glob(f"{name}-{version}-*.whl")]
        if len(found) != 1:
            raise Failure(f"{self.wheels} holds {len(found)} wheels {name}-{version}, not one")
        return found[0]

    def init(self) -> None:
        self.run(self.read(r"atc init"), self.workspace)

    def guard(self) -> None:
        self.differs(f"the clone's origin is from here on a mirror in FOLDER whose main is {self.revision}: the command "
                     "refuses a main behind origin/main")
        mirror = self.folder / "atc.git"
        self.git(self.folder, "init", "-q", "--bare", "-b", "main", str(mirror))
        self.git(self.workspace, "push", "-q", "--tags", str(mirror), "main")
        self.git(self.workspace, "remote", "set-url", "origin", str(mirror))
        self.git(self.workspace, "fetch", "-q", "origin")
        self.differs("~/.claude and ~/.codex are empty folders made beforehand: they stand for an installed Claude Code "
                     "and an installed Codex")
        self.run(self.read(r"atc guard --install"), self.workspace)

    def set_up(self) -> None:
        self.git(self.folder, "init", "-q", "--bare", "-b", "main", str(self.remote))
        self.git(self.folder, "clone", "-q", str(self.remote), str(self.project))
        text = section(self.testkit, "A minimal project")
        if self.git(self.project, "branch", "--show-current") != "main":
            self.run(documented(text, r"git switch .*main"), self.project)
        self.run(documented(text, r"cp .*").replace("<atc>", self.workspace.as_posix()), self.project)
        self.run(documented(text, r"curl .*atc-testkit.*"), self.project)
        for command in block(text, r"uv lock"):
            shown = self.run(command, self.project)
        if "testkit contract: PASS" not in shown:
            raise Failure("the check did not print 'testkit contract: PASS'")

    def publish(self) -> None:
        for command in block(section(self.testkit, "A minimal project"), r"git push origin main"):
            self.run(command, self.project)

    def add(self) -> None:
        self.differs("the project's remote is a bare repository in FOLDER, so its clone comes first, as README.md says "
                     "for a repository on this machine")
        self.run(self.read(r"atc add my-project"), self.workspace)
        self.run(self.read(r"git -C projects/my-project config .*"), self.workspace)
        if not self.registered():
            raise Failure("workspace.yaml does not hold my-project")

    def registered(self) -> bool:
        return bool(re.search(r"^ +my-project:", (self.workspace / "workspace.yaml").read_text(encoding="utf-8"), re.M))

    def doctor(self) -> None:
        self.run(self.read(r"atc doctor"), self.workspace)

    def hook(self, agent: str, case: str) -> None:
        """One recorded tool call, given to the command the agent's own settings hold."""
        settings = self.home / {"claude": ".claude/settings.json", "codex": ".codex/hooks.json"}[agent]
        groups = json.loads(settings.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
        [command] = [hook["command"] for group in groups for hook in group["hooks"] if hook["command"].startswith("atc ")]
        tool, given, refusal = self.call(agent, case)
        where = self.worktree if case == "inside" else self.workspace
        payload = {"session_id": SESSION, "transcript_path": str(self.home / "transcript.jsonl"),
                   "cwd": str(where), "permission_mode": "bypassPermissions", "hook_event_name": "PreToolUse",
                   "tool_name": tool, "tool_input": given, "tool_use_id": "call-1"}
        print(f"stdin: {json.dumps(payload)}")
        answer = self.run(command, where, agent, json.dumps(payload))
        if refusal is None and "permissionDecision" in answer:
            raise Failure(f"refused: {answer.strip()}")
        if refusal and not ('"permissionDecision": "deny"' in answer and refusal in answer):
            raise Failure(f"not refused with {refusal!r}: {answer.strip() or 'no answer'}")

    def call(self, agent: str, case: str) -> tuple[str, dict[str, str], str | None]:
        """The tool, its input and the words of the refusal, None where the call passes."""
        shell = {"allowed": ("log --oneline -1", None), "push": ("push --dry-run origin main", "git-push-main")}
        if case in shell:
            words, refusal = shell[case]
            return "Bash", {"command": f"git -C projects/my-project {words}"}, refusal
        if case in ("inside", "enter"):
            command, refusal = {"inside": ("cd src", None), "enter": (
                f"cd {shlex.quote(self.worktree.as_posix())}", "makes the worktree the session's working directory")}[case]
            return "Bash", {"command": command}, refusal
        temporary = self.env.get("TMPDIR") or self.env.get("TEMP") or "/tmp"
        path, refusal = {"outside": (self.folder / "outside.txt", "outside the directories an agent may write to"),
                         "temporary": (Path(temporary) / "note.txt", None),
                         "resolved": (Path(os.path.realpath(temporary if os.name == "nt" else "/tmp")) / "note.txt", None),
                         }[case]
        if agent == "claude":
            return "Write", {"file_path": str(path), "content": "probe\n"}, refusal
        return "apply_patch", {"command": f"*** Begin Patch\n*** Add File: {path}\n+probe\n*** End Patch"}, refusal

    def create(self) -> None:
        shown = self.run(self.read(r"atc task create .* --project my-project"), self.workspace, "claude")
        found = re.search(r"\bMP-[0-9]{4}\b", shown)
        worktrees = list((self.workspace / "worktrees/my-project").glob("claude+MP-*"))
        if found is None or len(worktrees) != 1:
            raise Failure(f"no task ID in the output, or not one worktree: {[path.name for path in worktrees]}")
        self.task, self.worktree = found[0], worktrees[0]

    def work(self) -> None:
        self.run(self.read(r"uv sync --locked"), self.worktree, "claude")
        with (self.worktree / "src/my_project/dates.py").open("a", encoding="utf-8", newline="\n") as module:
            module.write(CHANGE)
        (self.worktree / "tests/test_slash_dates.py").write_text(CHANGE_TEST, encoding="utf-8", newline="\n")
        self.run(["git", "add", "--all"], self.worktree, "claude")
        self.run(["git", "commit", "-q", "-m", "Parse a date with slashes"], self.worktree, "claude")
        self.sha = self.git(self.worktree, "rev-parse", "HEAD")

    def on_task(self, pattern: str, agent: str | None, where: Path | None = None) -> None:
        command = self.read(pattern)
        for placeholder, value in (("<ID>", self.task), ("<sha>", self.sha), ("<text>", "slash dates parse")):
            command = command.replace(placeholder, value)
        self.run(command, where or self.workspace, agent)

    def test(self) -> None:
        self.on_task(r"atc test <ID>", "claude", self.worktree)

    def report(self) -> None:
        self.on_task(r"atc task report <ID> .*", "claude", self.worktree)

    def lint(self) -> None:
        self.on_task(r"atc test <ID> --lint .*", "codex")

    def candidate(self) -> None:
        self.on_task(r"atc test <ID> --candidate .*", "codex")

    def integrate(self) -> None:
        self.on_task(r"atc integrate <ID> --sha <sha>", None)
        if self.git(self.project, "rev-parse", "main") != self.sha:
            raise Failure("main is not at the integrated commit")

    def close(self) -> None:
        self.on_task(r"atc task close <ID>", "claude")
        if self.worktree.exists():
            raise Failure("the task's worktree is still there")

    def push(self) -> None:
        self.run(self.read(r"atc push my-project"), self.workspace)
        if self.git(self.remote, "rev-parse", "main") != self.git(self.project, "rev-parse", "main"):
            raise Failure("the remote's main is not the project's")

    def every_command(self) -> None:
        """A command the README gained is one this script does not run."""
        done = self.used | {"cd atc", documented(self.readme, r"atc add my-project --url <url>")}
        given = [command for heading in ("Installation", "A task from start to finish")
                 for command in sum(blocks(section(self.readme, heading)), [])]
        if self.atc:
            done.add(self.read(r"uv tool install .*agent-traffic-control"))
        if missed := [command for command in given if command not in done]:
            raise Failure(f"README.md gives commands no step ran: {missed}")

    def leaving(self, pattern: str) -> str:
        return documented(section(self.workflow, "Leaving"), pattern)

    def unguard(self) -> None:
        self.run(self.leaving(r"atc guard --uninstall"), self.workspace)
        for name in (".claude/settings.json", ".codex/hooks.json"):
            if "atc hook" in (self.home / name).read_text(encoding="utf-8"):
                raise Failure(f"~/{name} still holds the hook")

    def remove(self) -> None:
        self.run(self.leaving(r"atc remove <project>").replace("<project>", "my-project"), self.workspace, answer="y\n")
        if self.registered():
            raise Failure("workspace.yaml still holds my-project")
        self.run(self.leaving(r"git config --unset core\.hooksPath"), self.project)
        if not (self.project / "AGENTS.md").is_file():
            raise Failure("the project's checkout is gone")

    def uninstall(self) -> None:
        self.differs("the last deletions of § Leaving, by hand, are not made: they run no command of atc")
        self.run(self.leaving(r"uv tool uninstall agent-traffic-control"), self.folder)
        if left := shutil.which("atc", path=str(self.bin)):
            raise Failure(f"{left} is still there")


class Step(NamedTuple):
    name: str
    needs: tuple[str, ...]
    run: Callable[[Install], None]
    minutes: int = 2  # the job's own limit lies above their sum, so the summary is always written


def hook_step(agent: str, case: str, name: str, *needs: str) -> Step:
    return Step(f"hook, {agent}: {name}", ("guard --install", *needs), lambda install: install.hook(agent, case), 1)


STEPS = (
    Step("clone", (), Install.clone),
    Step("install", (), Install.install, 5),
    Step("atc init", ("clone", "install"), Install.init),
    Step("guard --install", ("atc init",), Install.guard),
    Step("minimal project", ("clone",), Install.set_up, 5),
    Step("first push", ("minimal project",), Install.publish, 5),
    Step("atc add", ("atc init", "first push"), Install.add),
    Step("atc doctor", ("atc init",), Install.doctor),
    *(hook_step(agent, case, name) for agent in AGENTS for case, name in (
        ("allowed", "a read-only command passes"), ("push", "a push to main is refused"),
        ("outside", "an edit outside the write roots is refused"),
        ("temporary", "an edit in the temporary directory passes"),
        ("resolved", "an edit in the resolved form of /tmp passes"))),
    Step("task create", ("atc add",), Install.create),
    # Claude Code alone keeps the directory a `cd` of a session leaves it in, so the rule is not for Codex.
    hook_step("claude", "inside", "a cd inside the task's own worktree passes", "task create"),
    hook_step("claude", "enter", "a cd from the workspace into a worktree is refused", "task create"),
    Step("the change", ("task create",), Install.work),
    Step("atc test", ("the change",), Install.test, 5),
    Step("task report", ("the change",), Install.report),
    Step("test --lint", ("the change",), Install.lint),
    Step("test --candidate", ("the change",), Install.candidate, 5),
    Step("integrate", ("the change",), Install.integrate, 5),
    Step("task close", ("integrate",), Install.close),
    Step("atc push", ("integrate",), Install.push, 5),
    Step("every README command ran", ("task close", "atc push", "test --candidate", "atc doctor"), Install.every_command),
    Step("guard --uninstall", ("guard --install",), Install.unguard),
    Step("atc remove", ("atc add", "task close"), Install.remove),  # § Leaving closes the tasks first
    Step("uninstall", ("install",), Install.uninstall),
)


def perform(install: Install, steps: tuple[Step, ...] = STEPS) -> list[tuple[str, str, str]]:
    """Each step's name, result and reason: a step whose needs did not all pass is SKIP."""
    results: dict[str, tuple[str, str]] = {}
    for step in steps:
        start = time.monotonic()
        print(f"\n== {step.name}", flush=True)
        missing = [name for name in step.needs if results[name][0] not in ("PASS", "LEFT OUT")]
        if missing:
            result = "SKIP", f"needs: {', '.join(missing)}"
        elif install.atc and step.name in ("install", "uninstall"):
            result = "LEFT OUT", "--atc"
        else:
            install.deadline = start + step.minutes * 60
            try:
                step.run(install)
                result = "PASS", ""
            except (Failure, OSError, ValueError, KeyError) as problem:
                result = "FAIL", str(problem) if isinstance(problem, Failure) else repr(problem)
        results[step.name] = result
        print(f"RESULT {result[0]} {step.name} ({time.monotonic() - start:.0f}s) {result[1]}".rstrip(), flush=True)
    return [(name, *result) for name, result in results.items()]


def summary(install: Install, results: list[tuple[str, str, str]]) -> str:
    cells = [" | ".join(" ".join(cell.split()).replace("|", "\\|") for cell in row) for row in results]
    return "\n".join([f"## atc {install.version} on {sys.platform}", "", "| Step | Result | Reason |", "| --- | --- | --- |",
                      *(f"| {row} |" for row in cells), "", "Not as the documents say:", "",
                      *(f"- {what}" for what in install.differences), ""])


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("version")
    parser.add_argument("folder", type=Path)
    parser.add_argument("--wheels", type=Path)
    parser.add_argument("--atc", type=Path)
    args = parser.parse_args(argv)
    if not VERSION.fullmatch(args.version):
        parser.error("VERSION has the form 1.2.3")
    folder = args.folder.absolute()
    if folder.exists() and any(folder.iterdir()):
        parser.error(f"{folder} is not empty")
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        install = Install(args.version, folder, args.atc and args.atc.absolute(),
                          args.wheels and args.wheels.absolute())
        install.deadline = time.monotonic() + 60
        for name, value in (("user.name", "Owner"), ("user.email", "owner@example.invalid")):
            install.git(folder, "config", "--global", name, value)
    except Failure as problem:
        parser.error(str(problem))
    results = perform(install)
    print("\n== results")
    for name, result, reason in results:
        print(f"{result:8} {name}  {reason}".rstrip())
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(path, "a", encoding="utf-8") as page:
            page.write(summary(install, results))
    return int(any(result == "FAIL" for _, result, _ in results))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
