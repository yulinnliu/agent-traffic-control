# Agent Traffic Control

![Many agents. One runway. Clearance before landing.](docs/assets/atc-banner.png)

[![Release](https://img.shields.io/github/v/release/yulinnliu/agent-traffic-control)](https://github.com/yulinnliu/agent-traffic-control/releases/latest)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)](adapters/python/pyproject.toml)
![Works with Claude Code / Codex](https://img.shields.io/badge/works%20with-Claude%20Code%20%2F%20Codex-555.svg)

[繁體中文](README.zh-TW.md)

Agent Traffic Control (`atc`) is a governance layer for one person, the
Owner, running several coding agents (Claude Code, Codex) on the same
repositories. Each branch and git worktree has one writer, handoffs name exact
SHAs, and `main` moves only to a reviewed, verified commit. It does not run or
route the agents: it is not a gateway and not an orchestrator.

Three guarantees are held by tooling, not by an agent reading the rules:

- **`main` moves only to a reviewed, verified SHA.** `atc integrate`
  fast-forwards `main`, only on the Owner's own run, to a candidate built from
  the exact SHA named as reviewed, once the integration verifier passes on that
  candidate (a range of task records alone gets the record check instead;
  [`docs/WORKFLOW.md`](docs/WORKFLOW.md#5-the-owner-integrates)).
- **Every worktree says whose it is.** `atc task create` locks each worktree
  with its harness and task ID, and `atc task close` refuses one with
  uncommitted changes, or with commits not merged into `main` unless
  `--abandon` keeps the branch tip as the tag `archive/<ID>`
  ([`docs/TASKS.md`](docs/TASKS.md)).
- **Hard denies are harness configuration, not prose.** One
  `hard-deny.yaml` becomes Claude Code's `permissions.deny`, a Codex rules
  block, a git pre-commit hook and a PreToolUse hook the Owner installs once
  per machine, so the harness itself refuses the denied action
  ([`docs/ENFORCEMENT.md`](docs/ENFORCEMENT.md)).

## Why

Running Claude Code, Codex and your own tooling against the same repositories
fails in ways no single harness fixes. The rules here answer each one:

- **Two sessions write the same branch.** Each is right about its own diff
  and wrong about the branch. A topic branch has one writer at a time, and
  handing it over is explicit.
- **A session resumes from a stale SHA.** The handoff note said where things
  were; the branch has moved since. A handoff names its base and target SHAs,
  and the receiver rechecks the ref before its first change.
- **"Done" in the summary, unpushed in git.** The next session trusted the
  prose. Runtime evidence and git outrank design records, handoff notes and
  tool memory.
- **One tool's worktree, another tool's cleanup.** Nothing recorded whose it
  was. The worktree's git lock names its harness and task.
- **An agent pushes because it can.** Having the credential was taken for
  having the permission. Authority is what the task grants, governance allows
  and project policy permits, all three at once.

## Installation

Prerequisites: git. The full workspace also needs [uv](https://docs.astral.sh/uv/).

### Skills only, no Python

```sh
git clone https://github.com/yulinnliu/agent-traffic-control.git atc
atc/scripts/link-skills.sh path/to/your-repo     # every baseline skill
atc/scripts/link-skills.sh path/to/your-repo atc-worktree hami-writing-for-agents
```

`link-skills.sh` makes the repository self-contained:

- It copies each skill into `.claude/skills/`, `.agents/skills/` and
  `.dsh/skills/` as a complete managed copy.
- It vendors the governance rules into `.atc/governance/`, with the
  bootloader in `.atc/README.md` and their source and revision in
  `.atc/atc.lock`.
- It adds `CLAUDE.md` when the repository has none, and inserts the pointer
  line before the first section of `AGENTS.md`.

Every file it writes is committed, so it stops before writing anything when
`AGENTS.md` has no `## Integration verification` section or Git ignores one of
those files. The repository then needs no environment variable and no path
back to this checkout. Files the repository owns are reported and left alone.
`--link` symlinks instead of copying; `--prune` removes adapters whose
canonical skill no longer exists. On Windows, run it from Git Bash.

The skills that run a tool (`atc-worktree`, `atc-review`, `atc-coordinator`,
`atc-shared-skill`) call the `atc` command, so install a release once per
machine:

```sh
uv tool install --force "git+https://github.com/yulinnliu/agent-traffic-control@vX.Y.Z#subdirectory=adapters/python"
```

uv installs the distribution `agent-traffic-control`, whose command is `atc`,
in its own tool environment (`docs/WORKFLOW.md` § Installing a release). On a
machine where `atc` was installed under the earlier name `atc-python-adapter`,
run `uv tool uninstall atc-python-adapter` first (`adapters/python/README.md`).

### Full workspace

```sh
git clone https://github.com/yulinnliu/agent-traffic-control.git atc
uv tool install --force "git+file:///<absolute path of atc>@vX.Y.Z#subdirectory=adapters/python"
cd atc
atc init                                    # workspace.yaml, projects/ worktrees/ state/
atc add my-project --url <url>              # clone, register, create its ATC files, validate
atc doctor                                  # host and workspace checks
```

`add` also takes `--skills atc-worktree,hami-writing-for-agents` to install
opt-in adapters beside the baseline ones, and accepts a checkout you already
placed at `projects/<name>` when `--url` is omitted. The layout it expects is
in `docs/LAYOUT.md`. `atc` finds the workspace from the nearest
`workspace.yaml` above the working directory or from the checkout it was
installed from; `ATC_ROOT` is an optional override, never a requirement.

### Keeping installed files current

Project skill files and `.atc/governance/` are rendered copies, so after
this repository changes they are re-rendered, never edited:

```sh
atc/scripts/check-skills.sh path/to/your-repo        # current / drifted / orphaned / stale
atc/scripts/link-skills.sh --prune path/to/your-repo # repair
atc sync                                             # every registered project, committed on its main
atc sync my-project --check                          # one project, writing nothing
atc sync --revision <sha>                            # a SHA on main the Owner names instead
```

Every rendered file carries `managed-by: agent-traffic-control`; a file
without it is project-owned and never touched. `atc sync` renders from the
installed release and also deletes a managed copy whose canonical skill is
gone. `skill_harnesses` in `workspace.yaml` picks which of `.claude/`,
`.agents/` and `.dsh/` a project gets copies in (`docs/LAYOUT.md`).

## A task from start to finish

A task runs across separate sessions: a coordinator opens and closes it, a
writer changes and tests the code, a reviewer checks the exact SHA, and the
Owner integrates and pushes. With `<ID>` the task's ID and `<sha>` the
reviewed commit:

```sh
atc task create "Fix the date parser" --project my-project  # coordinator: record, branch, worktree
atc test <ID>                                               # writer: the tests the change affects
atc integrate <ID> --sha <sha> --check                      # writer: mainline check
atc test <ID> --candidate --sha <sha>                       # reviewer: the verifier on the candidate
atc integrate <ID> --sha <sha>                              # Owner: fast-forward main
atc task close <ID>                                         # coordinator: worktree, branch, scratch
atc push my-project                                         # Owner: publish main
```

The `atc-coordinator` and `atc-review` skills carry the protocol between the
sessions, and [`docs/WORKFLOW.md`](docs/WORKFLOW.md) gives each step's
refusals.

## Skills

Skills are model-invoked unless marked user-invoked. A skill named
`atc-<name>` teaches an `atc` command; a skill named `hami-<name>` covers
agent working practice, calls no `atc` command and works in any repository.

- **atc-worktree** creates, resumes, audits and cleans up per-topic worktrees
  whose identity lives in git.
- **atc-coordinator** runs one task across a writer session and a reviewer
  session: it opens the task, briefs both, hands the Owner the integrate and
  push commands for an exact SHA, reads their completion from Git and closes
  the task.
- **atc-review** runs writer/reviewer work across two sessions that cannot
  see each other, whatever carries the messages: step reports, reviews,
  verdict blocks and the integration check.
- **atc-shared-skill** creates a shared skill and its rendered per-tool
  copies.
- **hami-handoff-reminder** decides whether to hand off, compact or write a
  handoff note.
- **hami-retro** (user-invoked) reviews a session record and proposes
  improvements.
- **hami-writing-for-agents** is the reference for writing skills,
  `AGENTS.md` and pointers.
- **hami-token-audit** audits a repository for recurring context cost.
- **hami-token-hygiene** keeps a session cheap when delegating noisy work.
- **hami-offload-to-chatgpt** prepares a self-contained research prompt for a
  web model.

## Commands

`atc --help` lists the commands and `atc <command> --help` gives the flags.
[`adapters/python/README.md` § Commands](adapters/python/README.md#commands)
lists every command with what it does and where its reference lives;
`shared/conformance/CLI.md` gives exit codes, `--json`, output and naming.

## atc-testkit

atc-testkit is the pytest side of the verification contract and the code
behind `atc test`:

- **Tests run against the tree you name.** `atc test ID` runs them in the
  task's worktree; `atc test ID --sha SHA` exports that exact commit into a
  scratch directory and runs them there. The output goes to a log, and an
  import-location guard stops the run when the code under test comes from
  anywhere else.
- **Each run gets its own settings.** The run drops the host's workspace
  settings and points the project's data-root variables and the temporary
  directory into the scratch (`docs/TESTKIT.md` § Isolated environment). It
  is not a sandbox: the tests keep your account's file and network access.
- **Tests carry a category and run in stages.** Markers classify each test,
  stages run the parallel ones first and the serial ones after, and a
  change-impact selection picks the test files a change can affect.
- **Guards get mutated.** `atc test ID --mutants FILE` changes one guard at a
  time on an exported commit and reports which mutants the tests missed.
- **Projects get the gate skeletons.** A project builds its pre-push gate and
  integration verifier from the testkit's skeletons and vendors the wheel this
  repository builds, so its CI needs nothing from this checkout.

`docs/TESTKIT.md` is the reference.

## What is here

| Path | Holds |
| --- | --- |
| `shared/governance/` | The rules every agent reads at a pinned revision: `CORE.md` plus modules routed by `INDEX.md` |
| `shared/policies/` | JSON Schemas and examples for hard deny, approval required, permission presets and the escalation gate |
| `shared/skills/` | Canonical skills shared across harnesses and repositories; `.claude/`, `.agents/` and `.dsh/` hold the managed copies rendered from them |
| `shared/templates/` | The pointer line sync places in a project's `AGENTS.md` and the bootloader it writes to `.atc/README.md` |
| `shared/conformance/` | Language-neutral fixtures every tool implementation must pass |
| `scripts/` | POSIX sh entry points that need no language runtime: install and check skill adapters |
| `adapters/python/` | The Python reference implementation of the tools |
| `adapters/python/atc-testkit/` | The test kit behind `atc test`, which projects vendor as a wheel |
| `.atc/tasks/` | This repository's task records |
| `docs/` | How the tools work: `WORKFLOW.md` walks one task; `LAYOUT.md`, `TASKS.md`, `TESTKIT.md`, `ENFORCEMENT.md` and `ATC_HOME.md` are the references |
| `workspace.yaml.example` | The machine-local map from project name to repository, worktree and state roots |

Contracts are files: Markdown rules, YAML policies, JSON Schemas, git
metadata. Tools are replaceable implementations of those contracts. Python is
the reference implementation, not a requirement.

## Scope

`SCOPE.md` says what belongs here and which issues are accepted.
`.out-of-scope/` records concepts that were tried or considered and rejected,
with the evidence. `GLOSSARY.md` defines the terms the rules use.

## Status

Version 0.13.0, the version the Python adapter carries. Governance, policies,
schemas, skills, conformance fixtures and the Python reference implementation
are in place. `docs/development/RELEASING.md` says how a release is validated
and published.

## License

MIT.
