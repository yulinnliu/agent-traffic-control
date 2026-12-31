"""The install test's workflow and script (docs/development/TESTING.md § The published install), without a run of them."""
from __future__ import annotations

import json
import os
import re
import shlex
from pathlib import Path

import pytest
import yaml

import published_install
from published_install import Failure, Install, Step

pytestmark = pytest.mark.unit

WORKFLOWS = Path(__file__).resolve().parents[3] / ".github" / "workflows"
README = """## Installation

```sh
git clone https://example.invalid/o/r.git atc
uv tool install --python 3.12.99 agent-traffic-control
cd atc
atc init                 # a comment
```

Then `atc add my-project`.

```sh
atc add my-project --url <url>
```

## A task from start to finish

```sh
atc test <ID>            # writer
```
"""


@pytest.fixture
def install(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Install:
    monkeypatch.setattr(Install, "document", lambda self, name: README)
    return Install("1.0.0", tmp_path / "f", None)


def test_the_workflow_is_started_by_hand_only_and_can_change_nothing():
    text = (WORKFLOWS / "published-install.yml").read_text(encoding="utf-8")
    document = yaml.safe_load(text)
    assert list(document[True]) == ["workflow_dispatch"]  # PyYAML reads the bare key `on` as True
    assert document["permissions"] == {"contents": "read"}
    [job] = document["jobs"].values()
    assert "permissions" not in job
    assert not re.search(r"secrets|github\s*\.\s*token|github\s*\[", text)
    assert [step["with"]["persist-credentials"] for step in job["steps"] if "checkout" in step.get("uses", "")] == [False]
    build, run = [step["run"] for step in job["steps"] if "run" in step]
    assert "${{" not in build + run
    assert ' -- "$VERSION" ' in run  # `-h` as the version is no option


def test_the_workflow_pins_the_actions_validate_pins():
    uses = {name: set(re.findall(r"uses: (\S+)", (WORKFLOWS / name).read_text(encoding="utf-8")))
            for name in ("published-install.yml", "validate.yml")}
    assert uses["published-install.yml"]
    assert uses["published-install.yml"] <= uses["validate.yml"]


def test_the_home_stands_for_a_machine_with_both_agents(install: Install):
    assert sorted(path.name for path in install.home.iterdir() if path.name.startswith(".")) == [".claude", ".codex"]


def test_the_commands_are_the_documents(install: Install, monkeypatch: pytest.MonkeyPatch):
    ran = []
    monkeypatch.setattr(install, "run", lambda command, *_, **__: ran.append(command) or "atc 1.0.0 (x)")
    install.install()
    install.init()
    assert ran == ["uv tool install --python 3.12.99 agent-traffic-control==1.0.0", "atc --version", "atc init"]


def test_the_workflow_builds_the_wheels_as_the_release_does_and_only_when_asked():
    document = yaml.safe_load((WORKFLOWS / "published-install.yml").read_text(encoding="utf-8"))
    option = document[True]["workflow_dispatch"]["inputs"]["build"]
    assert (option["type"], option["default"]) == ("boolean", False)
    [job] = document["jobs"].values()
    build, run = [step for step in job["steps"] if "run" in step]
    assert build["if"] == "inputs.build"
    release = (WORKFLOWS / "validate.yml").read_text(encoding="utf-8")
    commands = re.findall(r"&& (.*uv .*) --out", build["run"])
    assert len(commands) == 2 and all(f"&& {command} --out" in release for command in commands)
    assert run["env"]["WHEELS"].startswith("${{ inputs.build && ") and '${WHEELS:+--wheels "$WHEELS"} -- ' in run["run"]


def test_built_wheels_are_installed_with_the_checkouts_commit(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    read, ran = [], []
    monkeypatch.setattr(Install, "head", lambda self: "c0ffee")
    monkeypatch.setattr(Install, "document", lambda self, name: read.append(self.revision) or README)
    monkeypatch.setattr(Install, "run", lambda self, command, *_, **__: ran.append(command) or "atc 1.0.0 (x)")
    wheels = tmp_path / "w"
    wheels.mkdir()
    atc, testkit = (wheels / f"{name}-py3-none-any.whl" for name in ("agent_traffic_control-1.0.0", "atc_testkit-0.9.0"))
    testkit.touch()
    built = Install("1.0.0", tmp_path / "f", None, wheels)
    with pytest.raises(Failure, match="holds 0 wheels agent_traffic_control-1.0.0"):
        built.install()
    atc.touch()
    built.install()
    built.clone()
    assert set(read) == {"c0ffee"}
    assert ran[0] == ["uv", "tool", "install", "--python", "3.12.99", str(atc), "--with", str(testkit)]
    assert ran[-2:] == [["git", "fetch", "-q", str(published_install.CHECKOUT), "HEAD"],
                        ["git", "checkout", "-q", "-B", "main", "c0ffee"]]
    assert atc.name in built.differences[0] and testkit.name in built.differences[0]


@pytest.mark.parametrize("text", ["no command", "`atc init` and `atc  init --force`"])
def test_a_command_the_document_does_not_give_once_fails(text: str):
    with pytest.raises(Failure, match="not one"):
        published_install.documented(text, r"atc init.*")


def test_a_readme_command_no_step_ran_fails(install: Install):
    for pattern in (r"git clone .*", r"uv tool install .*", r"atc init", r"atc add my-project"):
        install.read(pattern)
    with pytest.raises(Failure, match=re.escape("['atc test <ID>']")):
        install.every_command()
    install.read(r"atc test <ID>")
    install.every_command()


def test_a_failed_step_skips_only_what_needs_it(install: Install):
    def fails(_: Install) -> None:
        raise Failure("why")

    steps = (Step("a", (), fails), Step("b", ("a",), fails), Step("c", (), lambda _: None))
    assert published_install.perform(install, steps) == [("a", "FAIL", "why"), ("b", "SKIP", "needs: a"), ("c", "PASS", "")]


def test_only_the_guard_is_needed_to_check_the_hook_and_a_task_for_its_worktree():
    needs = {step.name: step.needs for step in published_install.STEPS if step.name.startswith("hook, ")}
    assert len(needs) == 12
    of_a_task = {name for name, needed in needs.items() if needed == ("guard --install", "task create")}
    assert of_a_task == {name for name in needs if name.startswith("hook, claude: a cd ")} and len(of_a_task) == 2
    assert {needed for name, needed in needs.items() if name not in of_a_task} == {("guard --install",)}


def test_the_hook_steps_of_a_worktree_run_in_it_and_into_it(install: Install, monkeypatch: pytest.MonkeyPatch):
    settings = install.home / ".claude" / "settings.json"
    settings.parent.mkdir(exist_ok=True)
    settings.write_text('{"hooks": {"PreToolUse": [{"hooks": [{"command": "atc hook"}]}]}}', encoding="utf-8")
    install.worktree = install.workspace / "worktrees" / "t"
    ran = []

    def answered(command, cwd, agent, given):
        payload = json.loads(given)
        ran.append((cwd, payload["cwd"], payload["tool_input"]["command"]))
        return "" if payload["cwd"] == str(install.worktree) else (
            '{"permissionDecision": "deny", "reason": "makes the worktree the session\'s working directory"}')

    monkeypatch.setattr(install, "run", answered)
    install.hook("claude", "inside")
    install.hook("claude", "enter")
    assert ran == [(install.worktree, str(install.worktree), "cd src"),
                   (install.workspace, str(install.workspace), f"cd {shlex.quote(install.worktree.as_posix())}")]


def test_the_job_outlasts_the_limits_of_its_steps():
    [job] = yaml.safe_load((WORKFLOWS / "published-install.yml").read_text(encoding="utf-8"))["jobs"].values()
    [build] = [step["timeout-minutes"] for step in job["steps"] if "timeout-minutes" in step]
    assert build + sum(step.minutes for step in published_install.STEPS) + 10 <= job["timeout-minutes"]


def test_an_atc_already_present_leaves_the_install_out(install: Install):
    install.atc = Path("atc")
    ran = []
    steps = tuple(Step(name, (), lambda _, name=name: ran.append(name)) for name in ("install", "clone", "uninstall"))
    results = published_install.perform(install, steps)
    assert ran == ["clone"]
    assert [result for _, result, _ in results] == ["LEFT OUT", "PASS", "LEFT OUT"]


def test_a_command_gets_no_variable_of_the_ci_service_and_writes_into_the_folder(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setattr(Install, "document", lambda self, name: README)
    for name in ("CI", "GITHUB_TOKEN", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "CLAUDECODE"):
        monkeypatch.setenv(name, "x")
    folder = tmp_path / "f"
    env = Install("1.0.0", folder, None).env
    assert not {"CI", "GITHUB_TOKEN", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "CLAUDECODE"} & set(env)
    places = {name: value for name, value in env.items() if name.startswith("UV_") or name in (
        "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TMPDIR", "TEMP", "TMP")}
    assert {"HOME", "UV_TOOL_DIR", "UV_TOOL_BIN_DIR"} <= set(places)
    assert not {name: value for name, value in places.items() if not value.startswith(str(folder) + os.sep)}


@pytest.mark.parametrize("version", ["v1.0.0", "1.0", "-h", "1.0.0; id", "1.0.0\n", "$(id)"])
def test_another_form_than_a_version_is_refused(version: str, tmp_path: Path):
    with pytest.raises(SystemExit) as stopped:
        published_install.main(["--", version, str(tmp_path / "f")])
    assert stopped.value.code == 2
    assert not (tmp_path / "f").exists()
