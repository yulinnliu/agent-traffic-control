# Task lifecycle

How one task moves from start to push, with the command each step runs, who
runs it and the refusals met most often. This page says how; the rules are
governance `DELIVERY.md`, `GIT_WORKFLOW.md` and `VERIFICATION.md`, and the
protocols are the skills `atc-coordinator`, `atc-review` and `atc-worktree`.
Where this page and those differ, they win.

`<ID>` is the task ID, `<project>` a registered project (`root` for the
workspace root) and `<sha>` a full 40-character commit SHA. Every command
prints one verdict line on success; a refusal prints `STOP <TOKEN>: ...` or
`ERROR <TOKEN> ...` and a `hint:` line with the fix
(`shared/conformance/CLI.md` § Output).

## The flow

| Step | Who | Command |
| --- | --- | --- |
| 1. Open the task | coordinator | `atc task create "<title>" --project <project> [--tests <level>]` |
| 2. Work and test | writer | commit, then `atc test <ID>`; under `strict` the step report lists the guards |
| 3. Check and report | writer | `atc task report <ID> --done "<text>"`: checks the tip against `main` and writes the step report `~/.atc/reports/<ID>-<sha>.md` |
| 4. Review | reviewer | `atc test <ID> --lint --sha <sha>`, `atc test <ID> --candidate --sha <sha>`; under `strict` also `atc test <ID> --mutants <file> --sha <sha>`, before the candidate; verdict to `~/.atc/reports/<ID>-<sha>-review.md` |
| 5. Integrate | the Owner, or the coordinator for pre-authorized work | `atc integrate <ID> --sha <sha>`; `atc integrate <ID> --sha <sha> --standing` by the coordinator |
| 6. Close | coordinator | `atc task close <ID> --check`, then `atc task close <ID>` |
| 7. Push | the Owner | `atc push <project>` after the coordinator's `atc push <project> --check` |

The record's test level decides steps 2 and 4 (`VERIFICATION.md` § Testing,
Test levels): `none` has the reviewer read the diff and run the candidate
only where that level calls for it,
`standard` runs the commands above, `strict` adds the mutants, which the
reviewer writes and runs from the guards the writer's step report lists.

## 1. Open the task

The coordinator, on the Owner's word to start:

```text
atc task create "<title>" --project <project> --tests standard
atc task create --file <brief.md> --project root
```

`create` allocates the ID, adds the worktree
`worktrees/<project>/<harness>+<ID>` on the branch `<harness>+<ID>` from
`main`, and commits the record `.atc/tasks/<ID>.yaml` on it. `--file` reads
`# title`, `## Scope`, `## Decisions` and `## Tests` from a Markdown brief.
The Owner's later rulings go in with `atc task update <ID> --decision "..."`.
A new session continues the task from `atc task resume <ID>`.

- `HARNESS_UNKNOWN`: the harness is read from the environment it sets:
  `CLAUDECODE` names `claude`, a `CODEX_*` variable other than `CODEX_HOME`,
  a user setting, names `codex`, a `DSH_*` variable `dsh`. With none of them,
  or more than one harness's, `create` stops; run it from a Claude Code, Codex
  or DSH session.
- `CHECKOUT_NOT_ON_MAIN`: the workspace root's canonical checkout is off
  `main`; switch it back before any other `atc` command.

## 2. Writer: work and test

The writer, in the worktree:

```text
atc test <ID>
atc test <ID> -- tests/test_one.py
```

`atc test <ID>` runs the tests related to the task's changes since its
`base_sha`, in the worktree's test directory, isolated in the scratch
`<ID>`; it prints `LOG <path>` and one summary line. A run counts for the
worktree's `HEAD`, so the writer commits the change before the run the step
report is to show: one made earlier is not at the tip, and the report then says
`Tests: MISSING` (`TASKS.md` § Step report). `--all` runs the full
suite and `-v` streams pytest's output. A command that opens windows runs
under `atc test --private -- <command>` (`docs/TESTKIT.md` § Private
desktop). A root writer also runs the checks root `AGENTS.md` § Changing
this repo names for its change.

- `NO_TESTKIT`: the project has no `[tool.atc-testkit]`; its tasks use
  `tests: none`.
- `VENV_MISSING`: a new worktree has no `.venv`; run `uv sync --locked` there,
  or prepare it as the project's `AGENTS.md` says.

### Codex's sandbox

Settings for a Codex writer on Windows, in `~/.codex/config.toml`, with your own
home folder for `<home>`:

```toml
approval_policy = "on-request"
sandbox_mode = "workspace-write"

[windows]
sandbox = "unelevated"

[sandbox_workspace_write]
writable_roots = ['<home>\.atc\tmp', '<home>\.atc\run']
```

Create the two folders if they do not exist. The others of `~/.atc` stay closed
on purpose: `enforcement` holds the hook's rules, `cache` the programs that
`atc integrate` also runs outside the sandbox, and `reports` the verdicts it
reads. This lowers the risk and is no full isolation: `tmp` also holds the
candidate trees that `atc integrate` verifies, and the workspace folder holds the
checkouts, so a program in the sandbox can change those.

Start Codex in the workspace folder: a commit in a worktree also writes to
the project's repository under `projects/`. The first command after you add a
large folder can take minutes, because Codex then sets permissions on everything
in it.

Approve these outside the sandbox when Codex asks. `codex exec` cannot ask, so
with it they are yours to run:

- `uv sync --locked`, which writes uv's cache and may download;
- `atc task report`, which fetches from `origin` and writes `~/.atc/reports`;
- `atc test` in a project with a lint stage (`TESTKIT.md` § Lint stage), whose
  hook environments the sandbox cannot read;
- `atc test` with `--sha` or `--candidate`, which builds an environment with
  `uv sync`, as a reviewer runs it;
- `atc test` in a project whose vendored atc-testkit is older than 0.26.0, where
  pytest stops with `PermissionError: [WinError 5]` on its own temporary folder;
- a test that starts another Python program which makes a private temporary
  folder, and whatever needs Git Bash's `sh.exe`, such as a clone from a local
  path.

Every other `atc test <ID>` in the task's worktree runs inside the sandbox. Its
line `NOTE input evidence: not recorded` is expected there: the tests count, and
a later verification runs them again. Codex's administrator sandbox is not
tested.

## 3. Writer: check and report

```text
atc task report <ID> --done "<text>"
```

It runs `atc integrate <ID> --check` on the branch's tip and writes that
verdict into the step report (`TASKS.md` § Step report). The writer sends the
report as `atc-review` "Writer: the step report" says.

- `REBASE_REQUIRED` or `OVERLAP`: rebase onto `main` and run it again on the
  new tip.

## 4. Reviewer

The reviewer, as `atc-review` `references/reviewer.md` "Reviewer: the
review" says:

```text
atc test <ID> --lint --sha <sha>
atc test <ID> --mutants <mutants.json> --sha <sha>
atc test <ID> --candidate --sha <sha>
```

The lint stage runs before the reviewer reads the diff, the mutants only under
`strict` (`VERIFICATION.md` § Independent review). In a project without a lint
stage `--lint` prints `LINT_NOT_CONFIGURED`, checks nothing and exits 0
(`TESTKIT.md` § Lint stage). A test the reviewer chooses itself runs with
`atc test <ID> --sha <sha> -- <test>`. `--sha` exports the reviewed commit into
the scratch `<ID>-<sha7>` and builds its environment once.

`--candidate` runs the integration verifier on the
candidate `atc integrate` would build, without a slot, a ref update or the
Owner's run; its PASS is recorded, and `atc integrate` reuses it while the
candidate and its inputs are unchanged
(`shared/conformance/verification-evidence/README.md` § Integration reuse).
Run it while no integration runs. A refusal is a blocker finding. The
verdict's first line is its token; a PASS ends with
`atc integrate <ID> --sha <sha>`. Its whole form is in the `atc-review` skill,
[Reviewer: the verdict block](../shared/skills/atc-review/references/reviewer.md#reviewer-the-verdict-block).

## 5. The Owner integrates

The coordinator runs `atc integrate <ID> --sha <sha> --check --json` and
gives the Owner the command (`GIT_WORKFLOW.md` § Owner-run commands):

```text
atc integrate <ID> --sha <sha>
```

The ID names the repository by its prefix and the branch by the record's
`branch`. With `--sha` it reads no review report, so the Owner reads the verdict
first; without `--sha` the newest PASS review report names the reviewed SHA, and
with none the run stops with `NO_PASS_REVIEW`, and `--check` checks the
branch's tip with a `WARNING`.

A branch rebased onto `main` after the review carries the approval over
when every patch-id matches (governance `GIT_WORKFLOW.md` § After formal
review); the command still names the reviewed SHA, and
`atc integrate` takes the rebased tip from the record's branch and records it
as `reviewed`, with the reviewed SHA as `carried_over_from`. A command naming
the rebased tip integrates it as a direct approval without
`carried_over_from`. The check's `verification_reuse` tells the Owner
how long it takes: `REUSED` and `RECORDS_ONLY` take seconds, any other value
runs the verifier. Without `--standing` only the Owner runs it: the hard-deny
policy refuses it to an agent except with `--check`, and with `--standing`
where the workspace policy opens it to a coordinator (below).

While it runs, stderr shows one
`STEP <step> <project> <seconds>s <result>` line per step: `fetch`,
`preflight`, `candidate`, `verify`, `fast-forward` and `ledger`, the result
a refusal's token where the step stopped. The `verify` step's `START` line
names the verifier's log, and the verifier's lines follow as `  verify: `
lines while it runs (`TESTKIT.md` § Running and logging). Stdout keeps the
verdict lines and the `--json` object; `--check` prints no step line.

A run that needs the verifier first waits for its start (§ Sharing the host),
before it takes the repository's Integration Slot, so `atc sync` of the project
goes on meanwhile. After a wait it reads `main` anew. The wait is outside the
verifier's timeout. While the host runs the verifier at a reduced pace, its
timeout counts a quarter of the time (§ Sharing the host). A run that has waited
`host_verification_max_wait_minutes` stops with `VERIFIER_TURN_TIMEOUT` (exit 3, `main` unchanged), judges nothing
and writes no record. A reused verification and a records-only range wait for
nothing, and neither does a verifier run inside another verification or a test
run; inside `atc run` it stops with `HOST_NESTED`. The verifier's program is
looked up on `PATH` before the wait, and the file found is what starts, so a
`.cmd` such as `npm` runs on Windows.

The coordinator reads completion from Git at its next turn: the task's line
in `<git common dir>/atc/integrations.jsonl` with the reviewed SHA as
`reviewed`, or after a carry-over as `carried_over_from` with the rebased tip
as `reviewed`, and `main` at or past its `candidate_sha`. An
integration interrupted after `main` moved has no line yet: the same command,
run again, writes it and prints `RECOVERED`, and so does the next integration
of the repository. A stop the Owner shows follows its `hint`;
`VERIFICATION_FAILED` names the failed check and the failing test in its first
line, then the verifier's log, and the fix goes back to review.

**When the check command on `main` is broken**, no candidate can pass, a
repair's included, because the command is read from `main`. The Owner repairs
it by hand, from their own terminal: commit the corrected argv file, and
nothing else, on the project's `main`, then `git push origin main` there;
`atc push` would stop on that commit with `UNRECORDED_COMMITS`. The repair moved
`main`: rebase the task's branch onto it, then run the task's `atc integrate`
again; an unchanged patch keeps its review.

**Pre-authorized work.** A repository's Owner may name kinds of work that its
coordinator integrates without them (governance `GIT_WORKFLOW.md` § Standing
authorization). They stand in `policies/standing-integration.yaml` on `main`:

```yaml
version: 1
kinds:
  - name: documents
    paths: ["docs/**/*.md"]
  - name: application code
    paths: ["src/**", "tests/**"]
owner:
  - path: "src/billing/**"
    reason: Critical for this project.
```

The coordinator then runs, and `--check` rehearses:

```text
atc integrate <ID> --sha <sha> --standing
```

- Globs are relative to the repository; `**` crosses directories and `*` does
  not. A range may mix kinds. `owner` wins over `kinds` and is compared without
  case; `kinds` are compared with case. A path in no kind is the Owner's.
- Always the Owner's, whatever the file says and in any case: `policies/**`,
  `generated/enforcement/**`, `scripts/git-hooks/**`, `.claude/settings*.json`,
  `.claude/hooks/**`, `.codex/**`, `**/AGENTS.md`, `**/CLAUDE.md`, the
  verifier's argv file, `.github/**`, `atc-manifest.yaml` and `.atc/**`.
- The task's own record needs no kind, and neither do the removed records and
  designs of closed tasks.
- The PreToolUse hook does not read the file: a mistake in it closes the
  authorization and blocks no session. `atc sync --check` reports it.

`atc integrate --standing` integrates when all of this holds:

| Condition | What `atc` checks |
| --- | --- |
| Not withdrawn | no stop is set (`atc standing --stop`), at the start and again just before `main` moves |
| The project pre-authorized something | the file in the commit `main` names, never the one in the task's range |
| The Owner put it there | the last commit on `main` that changed the file came by an integration the Owner ran, in this clone's `integrations.jsonl` |
| Not a guard change | the record's `tests` in the integrated commit is `none` or `standard`, and `main`'s copy of the record, if it has one, is not `strict` |
| Nothing is removed | the range deletes no file but the records and designs of closed tasks; a rename counts as a deletion |
| The kind of work | every path of the range is in a kind, and none is the Owner's |
| Unconditional PASS on this SHA | the task's newest review file, whatever its verdict, is the one of the reviewed SHA, and its first line reads PASS |
| The reviewer sees no reason to ask the Owner | the last line of that file is `atc integrate <ID> --sha <SHA> --standing`, the SHA in full |
| Candidate run passed | `verification_reuse` is `REUSED`; the run starts no verifier |

The other checks of `atc integrate` hold as always. The review file, the test
level and what the reviewer or the coordinator knows of an open question are
declarations of the agents that made them. A stop holds for a call that leaves
the home directory alone; going around it is deliberate, and removing the file
from `main` ends the authorization for every call. A project whose verifier
writes no report cannot use `--standing`, since no candidate run of it can be
reused.

A refusal leaves `main` unchanged. `NOT_PREAUTHORIZED` names the condition, and
the Owner integrates that task with the usual command; so they do on
`STANDING_STOPPED`, which exits 3 when the stop came after the candidate was
built. `POLICY_INVALID` names the first problem of the file. `NO_PASS_REVIEW`
names the newest review; with `--check`, while no review names the SHA, it is a
`WARNING` and the other conditions are judged. `NOT_VERIFIED` asks for
`atc test <ID> --candidate --sha <sha>` first, also after a rebase.

`--json` and the ledger line give the `authority` as `{"kind": "standing",
"policy_commit", "kinds", "review"}`; `atc push <project> --check` prints
`authority=standing` for it. A refused run gives `null`, unless `main` had
already moved.

```text
atc standing            what each repository pre-authorizes, and whether it is stopped
atc standing --stop     no standing integration in any repository of the workspace
atc standing --resume   lift the stop; the Owner's
```

A standing integration needs an opening in the hook, which refuses it as long
as the workspace policy does not have one. The Owner changes the entry for
`atc integrate` in the workspace's `policies/hard-deny.yaml` and adds two, then
runs `atc guard --reset`. Every host that reads the policy needs an `atc` that
knows `lead_session` first (`ENFORCEMENT.md` § Mapping):

```yaml
- id: atc-integrate
  argv_prefix: [atc, integrate]
  unless_args: [--check, --help, -h, --standing]
  reason: Integration is the Owner's act; an agent runs only --check, and a coordinator --standing for work the Owner pre-authorized (governance GIT_WORKFLOW.md § Integrate).
- id: atc-integrate-standing
  argv_prefix: [atc, integrate]
  with_args: [--standing]
  unless_args: [--check, --help, -h]
  lead_session: true
  reason: Only a coordinator's own session integrates pre-authorized work; a subagent or a session started with a task brief gives it to the coordinator (governance GIT_WORKFLOW.md § Standing authorization).
- id: atc-standing-resume
  argv_prefix: [atc, standing]
  with_args: [--resume]
  reason: Only the Owner lifts a stop on standing authorizations.
```

## 6. Coordinator: close

```text
atc task close <ID> --check
atc task close <ID>
```

The coordinator first archives the task's sessions (`DELIVERY.md`
§ Close-out). Run from outside the task's worktree. `--check` lists each item
and deletes nothing. `close` removes the worktree, the branch, the task's registered
scratches and its reports; items that need the Owner's consent are listed,
never deleted, and the record's `keep` keeps its items. It finds the
worktree from the record's `branch`. A topic integrated by a recorded,
Owner-authorized squash closes plainly too, its tip kept as the tag
`archive/<ID>` (governance `GIT_WORKFLOW.md` § Explicitly authorized squash).
`atc task close <ID> --abandon`
closes a task that will not be integrated and keeps its tip as the tag
`archive/<ID>`.

- `PERMISSION_DENIED`: a shell still sits in the worktree; leave it and run
  the same command again.

In a repository that declares `Closed records: removed`, the next
`atc task create` removes the closed task's record and design from the
tree (`docs/TASKS.md` § Closed records).

## 7. The Owner pushes

```text
atc push <project> --check
atc push <project>
```

The coordinator runs `--check`, which fetches `origin` and lists each commit
of `origin/main..main`, and gives the Owner the second command; in a project
whose `AGENTS.md` declares `Pushes: batched`, only when the Owner asks or
before a release. A push of integrated commits, several integrations together
included, reuses their evidence (`TESTKIT.md` § Pre-push gate). `atc push`
refuses a commit that no integration or sync recorded, pushes exactly the
checked `main` tip and reads `origin/main` back. A commit counts as recorded
when a line of the integration ledger names it in its `commits`, also after
the Owner reset `main` below that integration's candidate; the listing marks
such a group `candidate off main`. `atc integrate` adds the `commits` of
older ledger lines while their commits still exist. `atc push --all` asks y/N
per repository, or takes `--yes`, also under `--json`, where the listing and the question go to
stderr; no answer is a no.

`atc push` shows its progress on stderr, one line as each step of a
repository ends, `STEP <step> <name> <seconds>s <result>`, with one decimal
like the `ELAPSED` lines (`TESTKIT.md` § Stage times). A step whose own
output follows also has a line as it starts, `0.0s START <what>`:

```text
STEP fetch demo 2.5s OK
STEP ledger demo 0.1s 3 commits in origin/main..main, 3 recorded
STEP gate demo 0.0s START 1a2b3c4d5e6f
<the pre-push hook's output, as it runs>
STEP gate demo 362.4s OK
STEP push demo 0.0s START 1a2b3c4d5e6f -> origin/main
<git push's output, as it runs>
STEP push demo 4.1s OK
STEP read-back demo 2.4s origin/main 1a2b3c4d5e6f
PUSHED demo 1a2b3c4 (3 commits)
```

- `fetch` is `git fetch origin`; `ledger` checks each commit of
  `origin/main..main` against the integration ledger, and its result is the
  count and how many are recorded, or the stop that ends the run.
- `gate` runs the repository's pre-push hook with `git hook run`, giving it
  what `git push` would: the remote's name and push URL as arguments and
  `refs/heads/main <sha> refs/heads/main <origin/main>` on stdin. It runs
  before git connects to origin: git runs the hook only after connecting,
  and a remote drops a connection left idle through a long gate. A failing
  hook is `GATE_FAILED` (exit 2, or 3 when the run had pushed another
  repository), its output streamed once above, and nothing connects.
- `push` streams `git push --no-verify` as it runs, with git's transfer
  progress when stderr is a terminal; the hook has run in `gate`. If origin
  moved in between, git refuses the push as not a fast-forward. A failed
  push is `PUSH_FAILED`. Its refusal names git's exit code, with its meaning
  when git prints nothing of its own (141: the connection closed), and
  repeats only git's and the transport's own lines (`error:`, `fatal:`,
  `remote:`, `To`, `ssh:`, `Connection to … closed`).
- `read-back` is `git ls-remote origin refs/heads/main`, the remote's own
  answer that it names the pushed SHA (governance `GIT_WORKFLOW.md`
  § Publication boundary). The push itself moves the remote-tracking
  `origin/main`, so no second fetch follows.
- Under `--json` the progress stays on stderr and stdout holds only the JSON
  object, as for every human line (`shared/conformance/CLI.md` § Output).

## A pull request from outside

A pull request from someone who holds no task is a proposal, a Change-set
Handoff the pull request carries (governance `DELIVERY.md` § 8.2): it has no
task, no writer and no reviewed SHA until a task takes it in. `main` moves
only through `atc integrate`, so the pull request is never merged on the
host.

| Step | Who | Does |
| --- | --- | --- |
| 1. Decide | the Owner | reads the pull request and says to take it in, or closes it with the reason |
| 2. Open the task | coordinator | `atc task create "<title> (PR #<n>)" --project <project>`, then `atc task update <ID> --decision "Owner <date>: take in pull request #<n> at <head SHA>"` |
| 3. Bring the commits in | writer | the commands below |
| 4. Review, integrate, push | reviewer, the Owner | steps 4 to 7 above |
| 5. Close the pull request | the Owner | nothing when the host shows it merged; else `gh pr close <n> --comment "Integrated as <sha> (<ID>)."` |

The writer, in the task's worktree:

```text
git fetch origin pull/<n>/head
git diff main...FETCH_HEAD
git cherry-pick main..FETCH_HEAD
```

- **The head is the one the Owner named.** `git rev-parse FETCH_HEAD` equals
  the SHA in the record's decision; a pull request that moved since goes
  back to the Owner.
- **Read before running.** The fetched commits are untrusted. The writer
  reads the whole diff before any command runs code from it, the tests and
  the lint stage included. It stops and reports to the coordinator when the
  diff changes what runs on the Owner's host or in CI beyond its stated
  purpose (a hook, a workflow, a build script, `.pre-commit-config.yaml`, the
  verifier's argv file, a dependency), or reaches the network or a
  credential.
- **Authorship stays.** `git cherry-pick` keeps each commit's author. A pull
  request whose head descends from the tip of `main` is taken with
  `git rebase FETCH_HEAD` instead: its commit SHAs survive, so the host marks
  it merged when `main` is pushed. A pull request that holds a merge commit
  is rebased by its author first.
- **The writer's own commits follow**: a missing test, a fix the review asks
  for, a document the change makes untrue. From there the task is like any
  other.

## Sharing the host

Projects on one host run side by side and wait only for what they lack.
Verifications (`atc integrate`, `atc test ID --candidate`) take part by
themselves. Other large work goes through `atc run`:

```text
atc run <ID> --memory 11 --gpu-memory 10 --minutes 10 -- python draw.py
```

It registers the work, waits, runs the command and releases. Memory is in GiB;
a first claim is a guess. A session starts it in the background and is woken by
its end. The `END` line on stderr gives the peak to claim next time. The memory
is read every 5 seconds, so the peak of a command that ends sooner may read too
low.

`atc run` ends its command's whole process tree, and only that. Start a server
the command needs inside the command, or, when it stays up outside, name the
port it listens on: `--server 8500`. What that server grows by during the run
then counts as the work's memory, so claim it in `--memory`. Work that names
the same port runs one after another. What you do in the server by hand
meanwhile counts too. `atc run` stops with `HOST_SERVER_NOT_FOUND` when nothing
listens there; where the server's memory cannot be read, the `START` line says
so and nothing is measured.

Name the processors the command keeps busy with `--processors`, 1 when absent. A
command of 1 or 2 runs beside anything the memory allows, while all of them
together keep to the processors outside the worker pool, 2 at least. One of 3 or
more takes that many of the pool's workers, so test runs get fewer meanwhile. A
verification takes its workers from the pool itself, one verification at a time;
one of a project named in `host_outside_pool` takes the number given there,
whatever it is.

Running work gives way to programs and at times the user names. While a program
of `host_yield_programs` runs, and inside a quiet window, the pace is `low`: all
running work, tests included, moves to the processor's efficiency cores (without
such cores, the last third of its cores) and goes on there. It moves back within
5 seconds after the program ended. Nothing is stopped or started again. What a
program uses does not matter, only that it runs: name one that suffers beside
test runs. Programs are looked for on Windows only. On Linux and macOS
running work is not moved, so its limits count in full; new test runs still
start with fewer workers. The settings (`ATC_HOME.md`
§ Host settings) are read when a run starts: a program added to the list later
counts from the next run on, and `atc host --pace low` helps meanwhile. With a
bad value in them the pre-push gate and the verifier's stages, and a test run
with the worker pool turned off, run on without giving way and say so in a
`WARNING` line.

While the pace is `low`:

- the limits on running work (the verifier's timeout, `atc test`'s, the stall
  limit) count a quarter of the time, so a hung run ends after 4 times its limit
  at most, and a sound one that uses most of its limit at `full` can reach it;
  limits on waits run on;
- new test runs start with as many workers as there are efficiency cores;
- a verification that lacks memory starts once its place is kept, whatever else
  runs; an `atc run` waits until its memory is free.

`PACE` lines name each change and its cause while work runs, on stderr, and for
a verifier in its log. The `END` line says how long the work was slowed. A test
with a short time limit of its own can fail for being slowed; the run then says
that it was.

`atc host --pace low` gives way at once, `--pace full` takes the whole host, and
`--pace auto` goes back to the settings. The first two end at `--until HH:MM`,
or after 3 hours. By hand goes before the settings. `--pace full` opens no
window.

Work starts when the host has its memory, its graphics memory, its processors
and the server it names, and when it would end before the next quiet window. Two
kinds of work do not wait for that: an `atc run` of 1 or 2 processors without
graphics memory starts inside a window too, and work longer than the longest
time between two windows less 10 minutes starts at any time outside one; its
`START` line names the window it runs into. When nothing else runs, the first
one that neither a window nor another program's use of the graphics card holds
back starts whatever memory it claims, and its `START` line says when memory is
tight; not so while the pace is `low` (above). Graphics work also waits while
another program uses the graphics card, by the card's own figure from
`nvidia-smi`, for at least 15 seconds of readings; where that tool is missing,
only the claims count, and the `START` line says so.

Among those that wait, what `atc host --first` names goes first, then what has a
`--finish-by HH:MM`, then work that has waited `host_keep_place_minutes`, then
the shorter, then the earlier. Later work may start first when it fits, until
the place of the earlier one is kept, which is after `host_keep_place_minutes`,
and at once for what `--first` names: then nothing after it starts that takes
what it lacks. Two kinds of work keep nothing from the others even then:
graphics work while another program uses the card, and at a `low` pace an `atc
run` that lacks memory. What a window holds back keeps nothing from the others.

A wait has an end. An `atc run` that has waited `host_run_max_wait_minutes`
stops with `HOST_WAIT_TIMEOUT`, and one that can no longer end by its
`--finish-by` with `HOST_TOO_LATE`; a verification stops as § 5 says.

`atc host` shows what runs and what waits, and why. `atc host --first NAME`
puts a task or a project first until midnight, and `--clear` ends that;
running work is never stopped.

Nothing that queues by itself starts inside `atc run`: `atc test`, a
verification or another `atc run` stops there with `HOST_NESTED`. Run them one
after another. The settings, quiet windows among them, are `ATC_HOME.md` § Host
settings; `atc` ships no window. With `test_worker_pool = 0` test runs neither
wait nor count here, and no window cuts them; `HOST_NESTED` stays.

## Build trees

```text
atc checkout <project> <sha>
atc checkout <project> <sha> --remove
atc checkout <project> <sha> --no-git --task <ID>
```

A build runs from a clean tree of a project at an exact commit on its
`main`, never from a task worktree. `atc checkout` makes a detached worktree
`worktrees/<project>/build+<sha7>/`, locked so no worktree cleanup removes
it; it has no task record and no branch, so no commit comes from it.
`--no-git` exports the commit into a scratch under the ATC home instead.
Both are registered scratches, so `atc scratch list` shows them; a SHA that
names no commit stops with `SHA_NOT_FOUND`, a commit not in the history of
`main` with `NOT_ON_MAIN`, and a path that holds
something else with `PATH_OCCUPIED`. `--remove` removes the tree and its
registry line.

`--task ID` with `--no-git` makes a review's scratch copy in a project
without `atc-testkit`: the scratch `<ID>-<sha7>`, registered to the task, of
a commit in the history of the task's branch or of `main` (else
`NOT_ON_TASK`), its `tree` the export. `atc scratch list ID` shows it, and
`atc scratch clean ID` and `atc task close ID` remove it; `--json` names the
task under `task_id`. `--task` without `--no-git` is a usage error. The scratch
has the name `atc test ID --sha SHA` gives the same commit, which reuses its
`tree` and builds no environment there: in a project with `atc-testkit` that
run stops with `VENV_MISSING` until `atc scratch clean ID` removes it.

## Installing a release

The installed `atc` is the Owner's `uv tool install` of a release tag, never
`main` and never a working tree: integrating a root task, even one that
changes the CLI, changes nothing a host runs, and every step of the flow runs
the commands of the installed release. Installing is the Owner's act, run
from their own terminal after the release is tagged on `main`; agents never
install `atc`.

Before installing, no `atc test`, verifier or other `atc` command runs:
`atc doctor` reports its `atc environment` line READY. While a process runs
from the installed environment, `uv tool install --force` cannot replace it
(os error 5, or `WinError 32` on `atc.exe`) and can leave an `atc.exe` that
cannot start, so every session's PreToolUse hook fails closed until an install
succeeds. `ATC_ENV_IN_USE` lists each such process with its PID and command.

Each install command below needs uv 0.12.5 or later and names an exact Python
patch, which keeps uv off its `3.12` directory link: on Windows that link loses
kernel memory at each start by a desktop agent's hook or shell tool.

On the host whose workspace directory is the ATC checkout, the source is
that checkout:

```text
uv tool install --force --python 3.12.14 "git+file:///<checkout>@<tag>#subdirectory=adapters/python"
```

Every other host installs the same tag from GitHub:

```text
uv tool install --force --python 3.12.14 "git+https://github.com/<owner>/<repo>@<tag>#subdirectory=adapters/python"
```

Or the same release from PyPI, where the distribution is
`agent-traffic-control` and each version is the build of the tag
`v<version>`:

```text
uv tool install --force --python 3.12.14 "agent-traffic-control==<version>"
```

An install from PyPI records no commit. `atc` takes its release from its
own version, as the tag `v<version>` in the content repository
(`docs/LAYOUT.md` § The manifest), and compares, syncs and reports as for
a tag install. Until that repository holds the tag, `atc doctor` reports
`ATC_SKEW_UNKNOWN` and no pin is compared; `atc sync` fetches it.

Once per host, after the first install, the Owner also runs:

```text
atc guard --install
```

With Codex, the Owner then trusts the entry in `/hooks` (`ENFORCEMENT.md`
§ PreToolUse hook, **Trust in Codex**).

The `<checkout>` URL uses forward slashes and `%20` for a space. uv builds
the wheel at the tag, keeps it in its own tool environment and records the
installed commit and the requested tag in the distribution's
`direct_url.json` (PEP 610); `atc doctor` reports the version, commit, tag
and source from it, and compares it with the workspace's `main` first: an installed `atc` that is
not on `main`, older than `min_atc` of `atc-manifest.yaml`, or older than the
latest release tag on `main` is one ERROR line naming the install command, or,
when `main` is only behind the installed release, the step that brings `main`
to it, and
what follows from it (the sync target, workspace-managed adapters, a project's
testkit, a pin ahead of the installed release) is listed beneath it as NOTE.
Commits on `main` after the installed release that change what `atc` runs or
delivers are a WARN. Each project is compared with the revision `atc sync`
renders, the installed release, so a workspace synced to it is READY while
`main` is ahead. An ERROR line makes the verdict `NOT_READY` (exit 1); without
one it is `READY` (exit 0). `atc guard --install` writes the baseline of the
PreToolUse hook's table, the hook entry `atc hook`, which runs the engine
of whatever `atc` is installed and composes its table from `main`, so a later
install, a policy change on `main` or `atc add` needs no new entry, and, on a
host with Claude Code, in its settings
`CLAUDE_BASH_MAINTAIN_PROJECT_WORKING_DIR=1`, with which a `cd` lasts for one
call (`ENFORCEMENT.md` § PreToolUse hook). On such a host `atc guard` warns while
that setting is missing. A rollback is the same command with an
earlier tag; it does not loosen the hook's table, which only
`atc guard --reset` does. On Windows, uv
cannot replace `atc.exe` while it runs: the Owner installs when no session
runs, and reruns the command after a `WinError 32`. Cutting a release is the
maintainer's `docs/development/RELEASING.md`; building and publishing the
docs site is `docs/development/DOCS_SITE.md`.

Upgrading from 0.x: `MIGRATION.md`.

**From 1.0.0 on Linux or macOS**, run `atc guard --reset` once after the
install, from your own terminal: it puts the temporary directory in effect for
agents. The reset takes the temporary directory of the terminal it runs in.
`workspace.yaml` needs no edit. **Back to 1.0.0** there, run it once more after
that install; without it the hook can refuse every edit in a workspace whose
path has a capital letter.

On a host whose workspace directory is itself the ATC checkout, its
`workspace.yaml` names it with `governance_checkout: .`. Without that line
`atc sync` and `atc add` stop with `GOVERNANCE_CHECKOUT_UNSET`, and the
PreToolUse hook denies every call with the same token.

A release acts only on projects whose `.atc/atc.lock` pins it. While a
project pins another revision, or none, the commands that run the task flow
under its contract stop with `STOP RELEASE_MISMATCH` and a hint. A project
behind the installed release, or with no lock, takes `atc sync <project>`:
sync with no `--revision` targets the installed release, not the latest tag,
and moves the lock to it even when no synced file changes.
A project ahead of it, which sync never moves back without `--revision`,
takes the Owner's `uv tool install` of the release it pins. These are
`task create`, `update`, `resume` and `close`, `test` without
`--timings` or `--private`, `integrate` and `push`, their `--check`
rehearsals included, since a rehearsal answers whether the command would
pass. `doctor`, `guard` and `task list` read and stay usable; `sync` is the
fix; `init`, `add` and `remove` manage the map. The workspace root is never
compared: its `main` is the governance itself. An `atc` that is neither a
tag install nor an install from PyPI (`uv run atc` in a topic worktree, an
editable or local install) has no installed release, so nothing is compared. `atc doctor`
lists each project's pin against the installed release.

The canonical checkout stays the workspace that `atc` and every session
read: task records, policies, governance and skills. Off `main` every `atc`
command but `doctor` and `guard --uninstall` refuses with `CHECKOUT_NOT_ON_MAIN`.

## Leaving

From your own terminal, while no agent session runs:

1. `atc guard --uninstall`, first. Without `atc`, the entry in Claude Code's
   settings blocks every call it guards, and Codex runs its calls unchecked.
   In Codex, trust your own hooks again when the command says that they changed
   place.
2. In each project, integrate and `atc push` what you keep, and close its
   tasks with `atc task close <ID>`, with `--abandon` for one you drop.
3. `atc remove <project>` for each. It keeps the checkout and its state.
4. In a project, what ATC put there is ordinary files in Git: `.atc/`, the
   `atc-*` folders in `.claude/skills/`, `.agents/skills/` and
   `.dsh/skills/`, and the sections `## Integration verification` and
   `## Task records` of `AGENTS.md`. Remove what you do not want and commit. A
   project with atc-testkit keeps working without `atc`; `git config --unset
   core.hooksPath` turns its pre-push gate off.
5. `uv tool uninstall agent-traffic-control`.
6. Delete `~/.atc` (reports, evidence, scratches) when you need none of it.
   `state/` in the workspace folder holds your projects' data: move it before
   you delete that folder. Remove `CLAUDE_BASH_MAINTAIN_PROJECT_WORKING_DIR`
   from Claude Code's `settings.json` unless you set it yourself.
