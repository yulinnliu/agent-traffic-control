# Agent Traffic Control

![Many agents. One runway. Clearance before landing.](docs/assets/atc-banner.png)

[![Release](https://img.shields.io/github/v/release/yulinnliu/agent-traffic-control)](https://github.com/yulinnliu/agent-traffic-control/releases/latest)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)](adapters/python/pyproject.toml)
![Works with Claude Code / Codex](https://img.shields.io/badge/works%20with-Claude%20Code%20%2F%20Codex-555.svg)

[繁體中文](README.zh-TW.md)

Agent Traffic Control (`atc`) is a human-in-the-loop workflow for multi-agent
coding: many agents, one published `main`, and nothing reaches it without
your clearance. You, the Owner, run several Claude Code or Codex sessions on
the same repositories, and each change passes a quality gate on its way: a
reviewer session's verdict on one exact commit, then your project's check on
the result `main` would get. The guardrails hold because tools enforce them,
not because an agent read them: the agent's own tool refuses a forbidden
command before it runs, only you run `atc integrate` and `atc push`, unless you
[pre-authorize kinds of work](docs/WORKFLOW.md#5-the-owner-integrates) for a
coordinator to integrate; the push stays yours. `atc push` publishes only what
an integration or `atc sync` recorded. It does not launch or route agents.

## Who it is for

ATC is for you if you run several agent sessions at once on one or more
repositories and review their work before it lands. The problems it answers:

**Several agents on one repository:**

- **They share one checkout.** Switching branches carries one agent's
  uncommitted changes onto another's branch, or the agents wait in turn.
  `atc task create` gives each task its record, branch and worktree in one
  command.
- **Worktrees pile up.** Nobody knows whose each one is or which can go, and
  a cleanup deletes unfinished work or a worktree in use. Each is named
  `<tool>+<ID>` and locked with the reason `<tool>:<ID>`; `atc task list -v`
  shows which are removable, merged and clean; `atc task close` refuses a
  worktree with uncommitted changes, and one with commits not merged into
  `main` unless `--abandon` keeps its tip as the tag `archive/<ID>`.
- **Two agents change the same files and find out at merge.** `atc task list`
  prints an `OVERLAP` line for each pair of open tasks whose branches change
  the same file. When `main` has moved, `atc integrate` asks for a rebase
  of the unpublished branch, and a clean rebase keeps the review: same
  commits, same patches, no conflict.
- **An agent says it tested, but did not, or tested another version.** The
  reviewer runs the project's check on the exact commit
  (`atc test <ID> --candidate --sha <sha>`), and commits added after that one
  stop the integration.
- **An agent integrates or pushes to `main` on its own.** The hook refuses it
  before it runs ([See it refuse](#see-it-refuse)).
- **A session ends or another takes over, and nobody knows how far it got
  or what was decided.**
  The task record is in git, with its scope, your decisions and its test
  level, and `atc task resume <ID>` prints the worktree and how far its
  branch is behind `main`.

**Several repositories:**

- **Each repository's governance and skills drift apart.** `atc sync`
  renders them from one release and commits them into every registered
  project; `atc sync --check` reports drift.
- **Nobody knows which tasks are open or what is unpushed.**
  `atc task list --all` lists the tasks of every project, and
  `atc push --check` lists what each repository would push.

Know before you use it:

- **With one agent at a time there is less to gain.** Records, review and the
  integration check still apply, but no other session can collide with it,
  and git and your own review cover most of the rest.
- **The last step pushes `main` directly.** You integrate on a local `main`
  and `atc push` pushes it to the remote's `main`; it opens no pull request.
  A host that accepts changes to `main` only through pull-request merges
  refuses that push. ATC governs the quality of the agents' work, not your
  team's process, and host rules that still let you push stay in place
  beside it.
- **The hook guards against an agent's mistakes, not against a malicious
  program.** It reads the text of each tool call, not what a program does
  once it runs: a mistaken command becomes a refusal, but a program written
  to get around it is not stopped. To limit what code can do, run the agents
  in a container or a virtual machine.
- **The hook confines every agent session on the machine, not only those in
  the workspace.** An edit outside the workspace folder and the folders
  `agent_write_roots` in `workspace.yaml` lists is refused, your other
  checkouts included. Add a folder there, then run `atc guard --reset`.
- **In other agent tools, your own commands still stop unreviewed work;
  the hook does not run.** The hook installs for Claude Code and Codex. In
  another tool, task records, review, the stop on commits added after the
  reviewed one and the integration check in `atc integrate`, and
  `atc push`'s stop on unrecorded commits still hold, because you run those
  commands; what is missing is the refusal before a call runs, so an agent
  there can run `atc integrate` or `git push` itself. The skills that carry
  the protocol reach a tool only through `.claude/`, `.agents/` or `.dsh/`.

## What it guarantees

- **Agents cannot integrate or publish their own work.** With ATC's hook
  installed, and in Codex also trusted, a check Claude Code and Codex run
  before each shell command and file edit, and Claude Code also before each
  file read, an agent's `atc integrate`, `atc push` or `git push` to `main` is
  refused before it runs, with the reason; `atc integrate --check` and
  `atc push --check` still run
  ([`docs/ENFORCEMENT.md`](docs/ENFORCEMENT.md#pretooluse-hook)). You can open
  one exception: a coordinator session may integrate kinds of work you
  listed in advance, never a push
  ([`docs/WORKFLOW.md`](docs/WORKFLOW.md#5-the-owner-integrates)).
- **`atc integrate` lands only the commit you name, after it passes.** It
  builds the result `main` would get from that exact SHA and moves `main`
  only when that result passes the integration check: your project's
  verifier, or for a range of task records alone, the record check.
  `atc push` publishes only commits an integration or `atc sync` recorded,
  so a commit made on `main` any other way stops the push
  ([`docs/WORKFLOW.md`](docs/WORKFLOW.md#5-the-owner-integrates)).
- **Closing a task never throws work away.** Each agent works in its own
  worktree, locked with its tool and task. `atc task close` refuses one with
  uncommitted changes, or with commits not merged into `main` unless
  `--abandon` keeps its tip as the tag `archive/<ID>`
  ([`docs/TASKS.md`](docs/TASKS.md)).

## See it refuse

An agent tries to integrate its own task, then to push to `main`. The hook
stops each call before it runs: `agent$` is the call, `hook:` the reason the
agent gets back.

```text
agent$ atc integrate DEMO-0001 --sha 3f2a9c1e8b7d6a5f4e3d2c1b0a9f8e7d6c5b4a39
hook:  Refused: `atc integrate DEMO-0001 --sha 3f2a9c1e8b7d6a5f4e3d2c1b0a9f8e7d6c5b4a39` matches hard-deny rule `atc-integrate` (policies/hard-deny.yaml). Integration is the Owner's act; an agent runs only --check (governance GIT_WORKFLOW.md § Integrate).

agent$ git push origin HEAD:main
hook:  Refused: `git push origin HEAD:main` matches hard-deny rule `git-push-main` (policies/hard-deny.yaml). main moves only through atc integrate, and its push is the Owner's.
```

The same `atc integrate` call with `--check` passes, so the agent can still
ask whether its branch would integrate. Each rule is an entry in
`policies/hard-deny.yaml`; a rule you commit there on `main` reaches every
session on the machine at its next call.

## How changes are tested

Each task record carries a test level: `none` for text-only changes,
`standard` by default where atc-testkit runs the tests, `strict` for changes
to guards such as refusals, deletions and authority
([`docs/TASKS.md`](docs/TASKS.md#test-levels)). In a project that carries
atc-testkit, the test kit behind `atc test`, the steps are mechanical:

- **The writer runs the related tests.** `atc test <ID>` runs the test files
  the change touches, the ones that import a changed module or a selected test
  file, directly or through test helper modules, and the ones the project
  declares as dependents. Each run is isolated: it drops the host's workspace
  settings, points the data and temporary directories into a scratch
  directory, and stops if the code under test comes from anywhere but the tree
  being tested. It is not a sandbox: the tests keep your account's file and
  network access.
- **The reviewer tests the exact commit.**
  `atc test <ID> --candidate --sha <sha>` runs the project's integration
  check on the result `main` would get from that commit, and `atc integrate`
  moves `main` only when it passes. Under `strict` the reviewer also changes
  one guard at a time (`--mutants`), and the run reports each change the
  tests miss.
- **Fast without overloading the machine.** Parallel tests run first across
  workers, serial ones after. The worker count is cut to what free memory
  holds, and every run on the host draws from one shared worker pool, three
  quarters of the logical CPUs by default, so concurrent runs wait instead
  of piling up. A test file that already passed on the same inputs is reused
  instead of run again.

atc-testkit runs pytest only. A project in another language keeps its own
integration check for `atc integrate`, and its tasks take only the level
`none`. [`docs/TESTKIT.md`](docs/TESTKIT.md) is the reference.

## Installation

You need git, with `user.name` and `user.email` in its global configuration,
and [uv](https://docs.astral.sh/uv/) 0.12.5 or later. Run these from your own
terminal while no agent session runs: an install replaces the program every
session's hook runs, and the hook refuses installing `atc` or the hook to an
agent.

```sh
git clone https://github.com/yulinnliu/agent-traffic-control.git atc
uv tool install --python 3.12.14 agent-traffic-control
cd atc
atc init                                    # workspace.yaml, projects/ worktrees/ state/
atc guard --install                         # the hook, once per machine
```

The install names `--python 3.12.14` because `atc` runs on Python 3.12 only, and
the exact patch keeps uv off its `3.12` directory link, which on Windows loses
kernel memory at each start by a desktop agent's hook or shell tool.

Install Claude Code or Codex before `atc guard --install`: it writes the hook
only for the tools it finds, so run it again after you add one.

With Codex, trust the hook next: open `codex`, run `/hooks` and trust the
entry of `atc`. Until then Codex skips it, under `codex exec` without a word,
and `atc doctor` warns. Codex asks again when the entry changes or moves. The
sandbox settings a Codex session needs are in
[`docs/WORKFLOW.md`](docs/WORKFLOW.md#codexs-sandbox).

`atc init` lists in `agent_write_roots` the folders outside the workspace an
agent may write to: the temporary directory, `~/.claude` and `~/.atc`, where
reports and reviews are saved.

Then prepare the project, in its own checkout. On its `main`, `AGENTS.md` needs
two sections:

```markdown
## Integration verification

- Verifier argv file: scripts/integration-verify.json

## Task records

- Task prefix: MP
```

The first names the file that holds, as a JSON array, the command
`atc integrate` runs to check a result; the second is the prefix of the
project's task IDs, one no other project of the workspace uses. To run the
project's tests with `atc test`, start from the minimal project in
[`docs/TESTKIT.md`](docs/TESTKIT.md#a-minimal-project), which has both
sections; without it, tasks take the level `none`. Commit and push before
`atc add`: from then on `atc push` publishes only commits `atc` recorded.

Back in the `atc` folder:

```sh
atc add my-project --url <url>              # clone, commit its ATC files, validate, register
git -C projects/my-project config core.hooksPath .githooks  # only with atc-testkit: its pre-push gate
atc doctor                                  # host and workspace checks
```

`--url` takes an `https://`, `ssh://` or `git@` URL. For a repository on this
machine, clone it to `projects/my-project` yourself and run
`atc add my-project`. When `atc add` stops, nothing is registered: fix what it
names, commit and `git push` any change you made in `projects/my-project`, and
run the same command again.

PyPI holds each release, built from its tag; `atc doctor` says when the
clone's `main` is ahead of the installed release. Without the first section
`atc add` and `atc integrate` stop with `VERIFICATION_SECTION_MISSING`
(governance `GIT_WORKFLOW.md` § Project verification section), and without the
second `atc task create` stops with `NO_DECLARATION`. To install only the
skills, as a plugin or a copy, without `atc` or the hook, see
[`docs/OVERVIEW.md`](docs/OVERVIEW.md#skills-without-the-workspace). To
unregister one project, run `atc remove my-project` from your own terminal; it
keeps the checkout and its state. To stop using ATC, follow
[`docs/WORKFLOW.md`](docs/WORKFLOW.md#leaving): removing the hook comes first.

## A task from start to finish

A task is a record, a branch and a worktree that `atc task create` makes. It
runs across separate agent sessions: a coordinator opens and closes it, a
writer changes and tests the code, a reviewer checks the exact commit, and
you, the Owner, integrate and push. Where a step stops, `main` stays where it
was:

```mermaid
flowchart LR
    W["Writer<br/>commits the change"] --> R{"Reviewer<br/>verdict on one commit"}
    R -- FAIL --> W
    R -- PASS --> O["Owner<br/>gives clearance"]
    O --> C["Automatic check<br/>only what was reviewed,<br/>only if it passes"]
    C --> M[("main")]
    A["An agent that integrates<br/>or pushes on its own"] -- "refused before it runs" --x M
```

Start the coordinator in the workspace folder, the `atc` clone, and tell it
what you want: "Use the atc-coordinator skill: open a task in my-project to fix
the date parser." It opens the task, then starts the writer and the reviewer or
gives you the brief to start each with. Tasks named `ATC-` in the clone's own
list are ATC's, not yours. The writer works in the worktree
`atc task create` prints, `worktrees/my-project/<tool>+<ID>`; the other roles'
commands run in the workspace folder. A new worktree has no environment: the
writer first builds it (`uv sync --locked`). The writer commits its change before
`atc test`, because `atc task report` lists only the test runs of the commit it
reports.

With `<ID>` the task's ID and `<sha>` the reviewed commit, the commands of a
`standard` task are as below. The coordinator's, writer's and reviewer's lines
run inside an agent session (in a plain terminal `atc task create` stops with
`HARNESS_UNKNOWN`); the Owner's run in your own terminal.

```sh
atc task create "Fix the date parser" --project my-project  # coordinator: record, branch, worktree
atc test <ID>                                               # writer, after the commit: the tests the change affects
atc task report <ID> --done "<text>"                        # writer: would it integrate? writes the report
atc test <ID> --lint --sha <sha>                            # reviewer: the lint stage, before reading the change
atc test <ID> --candidate --sha <sha>                       # reviewer: the project's check on the result
atc integrate <ID> --sha <sha>                              # Owner: move main
atc task close <ID>                                         # coordinator: worktree, branch, scratch
atc push my-project                                         # Owner: publish main
```

`LINT_NOT_CONFIGURED` in a run's output is not a failure: the project has no lint
stage. The reviewer saves its verdict as a file in
[this form](shared/skills/atc-review/references/reviewer.md#reviewer-the-verdict-block);
read it before you integrate, because `atc integrate` with `--sha` does not.

The [`atc-coordinator`](shared/skills/atc-coordinator/SKILL.md) and
[`atc-review`](shared/skills/atc-review/SKILL.md) skills carry the protocol
between the sessions, and [`docs/WORKFLOW.md`](docs/WORKFLOW.md) gives each
step's refusals.

## Commands

`atc --help` lists the commands and `atc <command> --help` gives the flags.
[`adapters/python/README.md` § Commands](adapters/python/README.md#commands)
lists every command with what it does and where its reference lives;
`shared/conformance/CLI.md` gives exit codes, `--json`, output and naming.

## Learn more

[`docs/OVERVIEW.md`](docs/OVERVIEW.md) holds the rest: the problems each
rule answers, the skills, the test kit behind `atc test`, the repository map,
installing the skills without the workspace, more on installing the workspace
and keeping installed files current. [`GLOSSARY.md`](GLOSSARY.md) defines the
terms the rules use, and [`SCOPE.md`](SCOPE.md) says what belongs here.
[`CONTRIBUTING.md`](CONTRIBUTING.md) says how to report a failure and how a
change from outside enters.

## Status

Version 1.0.0, the version the Python adapter carries. From 1.0.0 on, `atc`
follows Semantic Versioning: a command, exit code, listed token or `--json`
field, or file format you build on changes incompatibly only in a new major
version ([what the promise covers](shared/conformance/CLI.md#versions-and-compatibility)).
`atc-testkit`, the test kit, stays on 0.x, and its minor versions may break.
CI tests every release on Windows and Linux; macOS is not tested.
[`docs/MIGRATION.md`](docs/MIGRATION.md) takes a workspace from 0.x to 1.0.0,
and [`docs/development/RELEASING.md`](docs/development/RELEASING.md) says how a
release is validated and published.

## License

MIT.
