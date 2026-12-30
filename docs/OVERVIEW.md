# Overview

What the README leaves out: the problems ATC's rules answer, the skills, the
test kit behind `atc test`, the repository map, installing the skills without
the workspace, more on installing the workspace and keeping installed files
current.

## The problems it answers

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

## Skills

Skills are model-invoked unless marked user-invoked. A skill named
`atc-<name>` teaches an `atc` command; a skill named `hami-<name>` covers
agent working practice, calls no `atc` command, works in any repository and
ships in the `hami-skills` plugin (§ Skills without the workspace).

- **atc-worktree** creates, resumes, audits and cleans up per-topic worktrees
  whose identity lives in git.
- **atc-coordinator** runs one task across a writer session and a reviewer
  session: it opens the task, briefs both, hands the Owner the integrate and
  push commands for an exact SHA, or integrates the kinds of work the Owner
  pre-authorized, reads the completion from Git and closes the task.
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
  `docs/TESTKIT.md` § A minimal project holds one to copy.

`docs/TESTKIT.md` is the reference.

## Skills without the workspace

The copied skills are instructions an agent reads; the README's guarantees
come from `atc` and its hook, installed as
[`README.md` § Installation](../README.md#installation) says.

### The `hami-` skills alone

The six `hami-` skills need no `atc`, no governance files and no workspace.
With the `skills` CLI, into the current repository, or with `-g` for every
repository:

```sh
npx skills add yulinnliu/agent-traffic-control --skill 'hami-*'
```

As a Claude Code plugin, whose skills are then named `hami-skills:<skill>`:

```text
/plugin marketplace add yulinnliu/agent-traffic-control
/plugin install hami-skills@agent-traffic-control
```

By hand, for Claude Code and for Codex:

```sh
git clone https://github.com/yulinnliu/agent-traffic-control.git atc
cp -r atc/.claude/skills/hami-* ~/.claude/skills/
cp -r atc/.agents/skills/hami-* ~/.agents/skills/
```

All three read the managed copies at the tip of `main`;
`.claude-plugin/plugin.json` lists the plugin's six. Without `--skill`,
`npx skills add` also offers the `atc-` skills, which need what the next
subsection installs.

### Every skill, with governance

Prerequisites: git.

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
uv tool install --python 3.12.14 agent-traffic-control
```

uv installs the distribution `agent-traffic-control`, whose command is `atc`,
in its own tool environment (`docs/WORKFLOW.md` § Installing a release). It
needs uv 0.12.5 or later. The command names `--python 3.12.14` because `atc`
runs on Python 3.12 only, and the exact patch keeps uv off its `3.12` directory
link, which on Windows loses kernel memory at each start by a desktop agent's
hook or shell tool.

## More on installing the workspace

`add` also takes `--skills atc-worktree,hami-writing-for-agents` to install
opt-in adapters beside the baseline ones, and accepts a checkout you already
placed at `projects/<name>` when `--url` is omitted. `add` commits the files it
creates on the project's `main` and records the commit, as `atc sync` does.
When it stops, nothing is registered; fix what it names and run the same
command again. The layout it expects is
in `docs/LAYOUT.md`. Run `atc` inside the workspace folder: it takes the nearest
`workspace.yaml` in the working directory or above it, unless `--root` or
`ATC_ROOT` names another workspace (`shared/conformance/CLI.md` § Root
resolution).

## Keeping installed files current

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

## What is here

| Path | Holds |
| --- | --- |
| `shared/governance/` | The rules every agent reads at a pinned revision: `CORE.md` plus modules routed by `INDEX.md` |
| `shared/policies/` | JSON Schemas and examples for hard deny, approval required, permission presets and the escalation gate |
| `shared/skills/` | Canonical skills shared across harnesses and repositories; `.claude/`, `.agents/` and `.dsh/` hold the managed copies rendered from them |
| `shared/templates/` | The pointer line sync places in a project's `AGENTS.md`, the bootloader it writes to `.atc/README.md`, and the files a project copies itself: a minimal project and the lint stage's list |
| `shared/conformance/` | Language-neutral fixtures every tool implementation must pass |
| `scripts/` | POSIX sh entry points that need no language runtime: install and check skill adapters |
| `adapters/python/` | The Python reference implementation of the tools |
| `adapters/python/atc-testkit/` | The test kit behind `atc test`, which projects vendor as a wheel |
| `.atc/tasks/` | This repository's task records |
| `docs/` | How the tools work: `WORKFLOW.md` walks one task; `LAYOUT.md`, `TASKS.md`, `TESTKIT.md`, `ENFORCEMENT.md` and `ATC_HOME.md` are the references; `MIGRATION.md` upgrades a workspace from 0.x |
| `workspace.yaml.example` | The machine-local map from project name to repository, worktree and state roots |

Contracts are files: Markdown rules, YAML policies, JSON Schemas, git
metadata. Tools are replaceable implementations of those contracts. Python is
the reference implementation, not a requirement.

## Scope

`SCOPE.md` says what belongs here and which issues are accepted.
`.out-of-scope/` records concepts that were tried or considered and rejected,
with the evidence. `GLOSSARY.md` defines the terms the rules use.
