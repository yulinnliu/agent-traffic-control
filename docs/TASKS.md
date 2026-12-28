# Task records

A task record binds one task of one repository: the machine form of the
canonical task contract's binding fields (`shared/governance/CORE.md`
§ Canonical task contract). Every repository that adopts Agent Traffic
Control, this one included, keeps its records in
`.atc/tasks/<task_id>.yaml`, a project-owned path that sync never writes. A
record holds what changes only when the task is bound, its authority changes
or it ends; a task's progress is read from Git, never written to the record.

## Declaration

A repository's `AGENTS.md` declares its records in a section of its own:

```markdown
## Task records

- Task prefix: DEMO
```

The prefix is 2 to 8 characters, an uppercase letter followed by uppercase
letters or digits, unique across the workspace map and the workspace root.
The section may carry prose after its lines; tools read only the prefix line and the line of
§ Closed records.

## Record

`shared/policies/schemas/task.schema.json` defines the shape.

| Field | Required | Value |
| --- | --- | --- |
| `task_id` | yes | `<prefix>-<four digits>`, equal to the file name without `.yaml` |
| `title` | no | one line naming the task; `atc task create` writes it |
| `repository` | yes | stable identity `<owner>/<repo>`; a repository without a remote gives its local name and a `repository_identity_status` string |
| `base_sha` | yes | full SHA of the merge base of the topic and `main` when the record was written |
| `scope` | yes | what the task changes; it defaults to the title |
| `tests` | no | the test level, `none`, `standard` (the default) or `strict` (§ Test levels) |
| `governance_source` | yes | the governance repository, `<owner>/<repo>` |
| `governance_revision` | yes | full SHA of the governance revision bound to the task |
| `branch` | yes | the bound topic branch, `<harness>+<ID>` |
| `authority` | yes | the six booleans `edit`, `commit`, `push_topic`, `integrate_main`, `push_main`, `deploy`, and no other key |
| `authority_basis` | when any of `push_topic`, `integrate_main`, `push_main`, `deploy` is `true` | the Owner's words granting it, quoted |
| `keep` | no | what `atc task close` keeps permanently, a list of `worktree`, `scratches` and `reports` (§ Close-out) |
| `decisions` | no | the Owner's rulings on the task, a list of text lines; `atc task update --decision` appends one |

Other keys (`repository_identity_status`, `writer`,
`verification_requirements`, `execution_context`, `delivery`) are optional
and free in shape; a project may add its own. Tools write records with a YAML
serializer, so every string is quoted where YAML needs it.

## Test levels

The record's `tests` field sets what verification the task needs; a reviewer
may fail a task whose diff exceeds its level. CI after the push still runs.

| Level | Means |
| --- | --- |
| `none` | text-only changes; the reviewer reads the diff and runs the candidate where `VERIFICATION.md` § Test levels calls for it, and the record carries an Owner decision line saying so |
| `standard` | the writer runs `atc test ID`; the reviewer runs `atc test ID --lint --sha SHA` and `atc test ID --candidate` |
| `strict` | changes to guards (refusal, deletion, authority, safety boundary, data integrity): `standard` plus `atc test ID --mutants FILE`, written and run by the reviewer from the guard list in the writer's step report |

A project with `atc-testkit` defaults to `standard`; a project without it
defaults to `none` and takes only `none`. There `atc task create` and
`update` refuse another level with `STOP TESTS_UNAVAILABLE`. The hint for a
level from `--tests` is `pass --tests none`; for a level from the `--file`
brief's `## Tests`, the refusal names that section and the file, and the hint
is to remove the section or set it to `none`.

## Authority on `main`

The rule of what a record grants and who writes it is governance
`GIT_WORKFLOW.md` § Task and authority; this section is the mechanism
`atc integrate` implements. `atc integrate ID` is the Owner's own run, and
that run is the authority: the integration records the quote
`Owner run: approve integration`.

- A task the Owner pre-authorizes is bound on `main` before its work: the
  coordinator commits the record alone as the topic's first commit and the
  Owner integrates it. One such commit may bind several tasks the Owner
  authorizes together.
- `atc integrate` reads `authority` and `authority_basis` from the record on
  `main`, never from the reviewed commit, and refuses a range that changes
  either field of a record that exists on `main`. Only a range that changes
  nothing but files under `.atc/tasks/`, integrated by the Owner, changes
  them. A range may remove the record of a task whose status is `closed` or
  `abandoned` in this clone (§ Closed records).
- A task not bound on `main` is integrated by the Owner's run each time; its
  record lands on `main` with its work. A range that mixes other changes with
  a new record refuses that record unless its `authority` grants `edit` and
  `commit` at most, so granted authority reaches `main` only through a
  records-only range.
- A narrowed or revoked grant reaches the record as a records-only range
  integrated by the Owner.
- A records-only range integrates under one of the records it changes: `ID`
  names one of them. The `branch` of that record is the branch integrated and
  must point at the reviewed SHA, or the run stops `NO_BRANCH_AT_REVIEWED`
  (`NO_BRANCH` when that branch does not exist here); a
  record committed on a topic whose branch has another name, or whose branch
  moved past the reviewed SHA, trips it.
- `atc integrate ID --check` of a records-only range runs the record check
  `atc integrate` runs in place of the verifier on the tree the candidate
  will hold, without building it: a missing `## Task records` section or a
  record the schema refuses stops `VERIFICATION_FAILED` at the check.
- The grant's commit is the most recent commit on `main`'s first-parent
  history of the record whose parsed `authority` or `authority_basis`
  differs from its first parent's copy, the commit that creates the record
  counting as a change; a later edit that changes neither leaves it in place.
  That commit must be one of the new commits of a records-only integration
  in this clone's `integrations.jsonl`: reachable from the line's candidate
  and not from its `main_before`, so a binding of several commits and a
  `NO_FF` merge both qualify. A record changed on `main` any other way, such
  as a push by someone who does not use Agent Traffic Control or a binding
  made on another machine, grants nothing here, and the refusal says why. A
  repository shared with other developers protects `.atc/tasks/` on its host
  (code owners, branch protection) when it needs a real boundary.
- The tool cannot tell who ran the command; it records the Owner's-run
  quote, and the integration record is the evidence the Owner audits. This is
  the limit of a governance layer that is not a security boundary (`CORE.md`:
  capability is not authority).
- `push_topic`, `push_main` and `deploy` are governance fields: no tool reads
  them yet, and each push and deploy still takes the Owner's word under
  `GIT_WORKFLOW.md`.

This is not the rejected approval ledger (`.out-of-scope/approval-ledger.md`):
no store or writer of its own exists; authority enters `main` only through
`atc integrate`, which the Owner runs, and its history is Git's.

## Status

`atc task list` derives a task's status at each run:

| Status | Derived from |
| --- | --- |
| `open` | its branch exists with commits not on `main` |
| `integrated` | `integrations.jsonl` names the task in a record that is not records-only, whose candidate SHA is reachable from `main`, and its branch still exists with nothing beyond `main`: everything on the branch so far is on `main` |
| `closed` | the same integration, and its branch is gone |
| `abandoned` | the tag `archive/<ID>` exists and the branch is gone (`atc task close --abandon`) |
| `bound` | the record is on `main`, it has at least one integration and every one is records-only |
| `unknown` | none of the above, such as a task integrated on another machine |

A task whose record left the tree (§ Closed records) is not listed;
`integrations.jsonl` and Git history keep it.

Rows are tried in order; a multi-step task reads `open` while a later step
has commits off `main` and `integrated` between steps.

## Commands

`atc task` reads and writes records and the worktrees they bind. It never
assigns work itself.

| Command | Does |
| --- | --- |
| `atc task create [TITLE] [--scope TEXT] [--tests none\|standard\|strict] [--file FILE] [--project P] [--json]` | opens a task in one step: the worktree `<project worktrees>/<harness>+<ID>`, the branch `<harness>+<ID>`, the worktree's lock reason `<harness>:<ID>` and the record `.atc/tasks/<ID>.yaml` (`task_id`, `title`, `repository`, `base_sha`, `scope`, `tests`, `governance_source`, `governance_revision`, `branch`, `authority`, `decisions`), in one commit `chore(tasks): open <ID>, <title>`. The harness comes from the environment (`CLAUDECODE` is `claude`, `CODEX_*` other than `CODEX_HOME` is `codex`, `DSH_*` is `dsh`), else `STOP HARNESS_UNKNOWN`. `--file` is Markdown: `# title`, `## Scope`, `## Decisions` as a list, `## Tests` as the level. The ID is one past the highest on `main` and in its history, every local and remote-tracking branch, the tags and `integrations.jsonl`, so a number is never reused on this machine. `authority` has `edit` and `commit` true, the rest false. Without `--project` the project is the one whose folder holds the working directory; elsewhere in the workspace, its root included, it stops with `UNKNOWN_PROJECT` and names the registered projects and `root`. In a repository that declares `Closed records: removed` the same commit removes the records and designs of closed tasks (§ Closed records) |
| `atc task update ID [--title T] [--decision TEXT]... [--scope S] [--tests L] [--file F] [--project P] [--json]` | changes the record in one commit; `--decision` appends a line to `decisions`; a commit that fails leaves the record and the index as they were |
| `atc task list [ID] [--project P \| --all] [--status S] [-v] [--json]` | reads the records on `main` and every local branch without a checkout, one line per task: `task_id`, status, `branch`, the first 60 characters of the title or `scope`. A record on several refs shows the copy on `main` for authority and the copy on its own `branch` for the rest. After the rows, one `OVERLAP <ID> <ID>: <n> files: <first five>` line names each pair of open tasks of one repository whose branches both change a file since their merge base with `main` (task records and designs left out); `--json` adds `overlaps`. When a row reads `unknown`, one line after the rows says what that status means. `-v` adds the worktree audit: whether each worktree is removable (merged into `main` and clean), and the candidate leftovers (`ATC_HOME.md` § Candidates); with an ID, the worktree of that task only: the one that has its branch checked out, or whose folder is named for the task. Without a target it infers the project from the working directory, and a working directory inside the workspace root that is in no registered project names the root; `--all` covers every registered project and the root, and a repository that cannot be read gives `WARNING <TOKEN> ...` on stderr, such as `NOT_INITIALIZED` for a missing folder or `NO_MAIN`, and an entry of `warnings` under `--json`; `--json` puts the rows under `tasks` |
| `atc task resume ID [--project P] [--json]` | prints the path of the worktree that has the record's `branch` checked out and how far behind `main` that branch is; it stops with `NO_WORKTREE` when no worktree has the branch or its directory is missing, and with `PATH_UNSAFE` when that worktree is not directly under the project's worktrees root inside the workspace root, that root overlaps another tool's worktree root, the worktree contains a protected directory, or its path passes through a reparse point |
| `atc task report ID [--done TEXT] [--deviation TEXT]... [--open TEXT]... [--guard TEXT]... [--next TEXT] [--project P] [--json]` | § Step report |
| `atc task close ID [--check] [--abandon] [-v] [--project P] [--json]` | § Close-out |
| `atc task cost [ID] [--project P] [--since DATE] [--json]` | § Cost |
| `atc-maintain task check [DIR]` | checks the records in the working tree of `DIR` (default: the working directory's repository) |

A task ID already names its project. `--project` beside an ID only confirms it:
another project is `ERROR PROJECT_MISMATCH` (exit 2), before anything is read or
changed.

## Closed records

A repository whose `## Task records` section also holds the line

```markdown
- Closed records: removed
```

keeps in its working tree the current specification and the records of
tasks in progress. A release removes them too, before its tag
(`development/RELEASING.md` § Prepare). `atc task create` there removes, in the opening commit
of the new topic, the record `.atc/tasks/<ID>.yaml` and the design
`docs/design/<ID>.md` of every task whose record is on `main` and whose
status is `closed` or `abandoned`; the commit's body names them. A task
`integrated` between steps, `bound` or `unknown` keeps its files. Git
history keeps every removed file.

A specification, code, a test or a skill cites the spec section that states
a behaviour, never a design or a task record: the design leaves the tree
with its task.

## Step report

`atc task report ID [--done TEXT] [--deviation TEXT]... [--open TEXT]...
[--guard TEXT]... [--next TEXT] [--json]` writes the writer's step report
(governance `DELIVERY.md` § 8.1) on the tip of the record's `branch`, in one
call, to `~/.atc/reports/<ID>-<sha>.md`, `<sha>` being that tip in full:

```text
Revision Delivery: <ID>, <title>
Branch: <branch>
Range: <merge base with main>..<sha>, <n> commits, <m> files
Scope completed: <--done>
Tests: <result> <command> <stage>, <p> passed, <f> failed, <s> skipped
Check: <verdict line of atc integrate ID --sha <sha> --check>
Rulings: <n> decisions in the record
Deviations: <--deviation>
Open items: <--open>
Guards: <--guard; left out when none is given>
Authority used: <the record's true authority keys>
Next action: <--next>
```

- `Tests` has one line per stage of the runs `~/.atc/run/timings.jsonl` holds
  for that task and `sha` with `command` `test` or `mutants`, the latest run of
  each, with `, after <n> failed run(s)` when runs before it at that `sha`
  failed; counts a stage does not have are left out. Without a run it reads
  `Tests: MISSING, no run recorded at <sha>`; an `atc test ID` that selects no
  test leaves none, and the writer says so with `--done`.
- A check that stops gives its `STOP` line; one that ends in an error reads
  `Check: MISSING, <token> <detail>`. The check's `WARNING` lines follow it.
- `--deviation`, `--open` and `--guard` repeat, one line each under their
  label. Without `--guard` the `Guards` line is left out; any other option not
  given reads `not stated`, never `none`: the writer says so when there is none.
- When the file exists, the options given go to `<ID>-<sha>-2.md`, then `-3`,
  under the same first line, and no check runs. When one of the `Tests` lines
  of the runs recorded now is in no report of that `sha`, as after a run that
  passes at last, the new file starts with all of them, and no option is needed.
- Success prints `WROTE <path>`, then the `Tests:` lines, the check's verdict line, when it stops
  its `hint:`, and its `WARNING` lines; exit 0 whatever that verdict is.
  `--json` has `path`, `check_verdict` (`CHECK`, `STOP` or `ERROR`),
  `check_reason` (its token, `null` for `CHECK`), `test_lines`, `check_line`,
  `hint` and `warnings`. The command writes no verdict of its own and sends nothing.

It stops (exit 1) before anything is written:

| Refusal | When | `hint:` |
| --- | --- | --- |
| `NO_BRANCH` | the record's branch does not exist here | `the task's status: atc task list <ID>` |
| `WORKTREE_DIRTY` | the branch's worktree has changes | `commit or remove the changes in <worktree>, then run it again` |
| `REPORT_EXISTS` | the file exists, no option is given, and no run is recorded or the reports of that `sha` hold every `Tests` line | `<path> is final; give what you add as an option` |
| `REPORT_TOO_LONG` | past 40 lines or 3,000 characters | `shorten the options: <n> lines, <m> characters` |

## Close-out

`atc task close ID [--check] [--abandon] [-v] [--json]` carries out governance
`DELIVERY.md` § Close-out for one task. The project is the repository, the
workspace root or a registered project, whose `AGENTS.md` on `main` declares
the task's prefix, as `atc integrate` resolves it; with none or several it
stops with `UNKNOWN_TASK`, or, with none while a repository cannot be read,
with that repository's token, such as `NOT_INITIALIZED`. A close that ends with exit 0 also records what the task
cost (§ Cost).

1. It runs only when `integrations.jsonl` names an integration of the task
   that is not records-only and whose candidate local `main` contains, and
   the record on `main` is readable with a valid `keep`; otherwise it stops
   with `STOP NOT_INTEGRATED` (exit 1), or with `ERROR UNKNOWN_TASK` for a
   task without a record or `ERROR RECORD_INVALID` (exit 2), before anything is removed. `--abandon`
   instead closes a task that was not integrated and keeps its tip as the
   tag `archive/<ID>`. With or without it, when no worktree has the record's
   `branch` checked out but one is locked for the task (the first task ID in
   its lock reason), as after a branch renamed by hand, the close stops with
   `STOP IDENTITY_MISMATCH` (exit 1), names that worktree, and its `hint` the
   Git command that puts the worktree back on that branch; nothing is removed.
   An unsuitable `<tmp>` (`ATC_HOME.md` § Location) refuses the close with
   `STOP ATC_TMP_UNSUITABLE` (exit 9), under `--check` too, and nothing is
   removed.
2. The worktree whose branch is the record's `branch`, and the branch, are
   removed after the checks that the worktree is clean and merged into
   `main`. When the task's latest integration on `main` is a `kind: squash`
   line that passes governance `GIT_WORKFLOW.md` § Explicitly authorized
   squash (Owner's words, the squash commit's only parent `main_before`, its
   tree that of `reviewed`, the branch still at `reviewed`), the branch counts
   as merged and its tip is kept as the tag `archive/<ID>`; any other squashed
   branch is refused `NOT_MERGED`; an empty directory left at that branch's managed path after Git
   unregistered the worktree goes too. A worktree that holds the command's
   own working directory ends `REFUSED` (`the working directory is inside
   it; run it from elsewhere`). On Windows a worktree with an entry another
   process holds open, as a session's working directory or a file it has
   open, ends `REFUSED` (`PERMISSION_DENIED: held open: <path inside it>;
   ...`) before anything is changed, and `hint` says to end or archive that
   session or process first; elsewhere such a handle does not stop the
   removal.
3. The scratches whose registry line names the task, or whose `tree` lies
   inside the task's worktree (paths compared as real paths without case),
   with their dependent runs (`ATC_HOME.md` § Deleting), are deleted as
   `atc scratch clean ID` deletes them. Every command that creates a scratch
   writes the task into the scratch's line (`ATC_HOME.md` § Scratch
   registry). A file or directory under `<tmp>` whose name starts with the task ID,
   both compared without case and with `-` and `_` skipped, where the
   name's own character right after that match is the end of the name or
   not a digit (`demo0062-probe`, `DEMO_0062`, `DEMO-0062-1bfe51e` for
   `DEMO-0062`, not `DEMO-00621`), and that is not among those scratches,
   prints
   `CONSENT <path> (...)`: the close never deletes it, and the Owner decides.
   Such lines change no exit code, and the summary line adds
   `, <n> need the Owner's consent` when there are any; under `--json` each
   is an item with verdict `CONSENT` and `counts` has `consent`.
4. Each report file `~/.atc/reports/<ID>-*.md` is deleted. A writer report
   `<ID>-<sha>.md` is deleted with no ledger line (`--check`:
   `writer report, no ledger line`); any other first appends one line to the
   repository's `integrations.jsonl`:
   `{"kind": "report", "task", "role", "sha", "verdict", "file", "closed_at"}`.
   `role` is `reviewer` for `<ID>-<sha>-review.md`, else `unknown` with `sha`
   `null`; a reviewer's `verdict` is the first whole word `CONDITIONAL PASS`
   (also written `CONDITIONAL-PASS` or `CONDITIONAL_PASS`), `PASS` or `FAIL`
   of the file's first non-empty line in any case, a leading `#` ignored and
   a word after `NO` or `NOT` skipped, also across `A`, `AN` or `YET`, else
   `null`. A `PASS` followed by an unnegated `CONDITIONAL` before any `FAIL`,
   as in `PASS (conditional)`, is `CONDITIONAL PASS`. A line that cannot be
   written ends the file `REFUSED` with the error and keeps it. Readers of
   integrations take only lines with a `candidate_sha`, so these lines change
   no status.
   Any other entry of `~/.atc/reports` named for the task as item 3 says,
   such as `<ID>-real-run.json`, prints `CONSENT <path> (...)` like an
   unregistered directory, or `KEPT` when the record's `keep` names
   `reports`.

An item the record's `keep` names (`worktree`, `scratches` or `reports`)
ends `KEPT <path> (record keep)` on every run; `keep` is permanent. Every
item ends on one line with its reason: `DELETED`, `KEPT`, `REFUSED`,
`CONSENT`, or `SKIPPED` for a scratch already gone, and a scratch's
`ANOMALY` and `LEFT` link lines (`ATC_HOME.md` § Deleting). The verdict
line `CLOSED|REFUSED ID: <n> deleted[, <n> need the Owner's consent]`
counts them and ends with `; left: none`, or `; left: ` and each part of
the task that remains after the run, in this order and only when present:
`worktree <path>`, `branch <name>`, `scratches <n>`, `runs <n>` (dependent
runs of those scratches), `reports <n>`, `unregistered <n>` (the files
and directories named for the task that the close does not delete); kept
items count. The exit code is 0 when none is
`REFUSED`, 3 when one is `REFUSED` and another `DELETED`, else 1. A
refusal also prints `STOP ITEM_REFUSED: <n> refused, <n> deleted` on
stderr, then `hint:`. `-v` lists every item, and without it only the
`REFUSED` and `CONSENT` lines follow the verdict line. `--json` prints
`verdict`, `hint`, `task_id`, `check`, the `items` (`verdict`, `path`, `detail`),
the `counts` and `left` (`worktree` and `branch` a path or name or `null`,
`scratches`, `runs`, `reports` and `unregistered` lists of paths). The working
directory a failed verification kept belongs to no task, so the close does not
name it: the stop of `atc integrate` does, and a later test run removes it after
seven days.

`--check` rehearses the run: it deletes nothing, writes no ledger line,
unregisters no scratch and takes no lock. Every item ends on the line the
run would give it, with `DELETE` for what the run would delete, and
`KEPT`, `REFUSED`, `CONSENT` or `SKIPPED` as on the run, each with its
reason: a worktree's comes from the checks the run makes before it changes
anything (`removable`, or what keeps it, a held-open entry included), a
scratch's names it a registered scratch or a dependent run, or is the
`REFUSED` with its `ANOMALY` links that step 4 of `ATC_HOME.md`
§ Deleting would give it, and a report's previews its ledger line's
`role` and `verdict`. The verdict line `CHECK|REFUSED ID: <n> to
delete[, <n> need the Owner's consent]` counts them and has no `left:`
part. The exit code is 0 when no item would be `REFUSED`, else 1 with
`STOP ITEM_REFUSED: <n> refused, <n> to delete` on stderr; `--json` gives
`verdict` `CHECK` or `REFUSED`, `check: true` and `left: null`. A step the
check cannot see, such as a file locked at deletion time, still ends
`REFUSED` on the run.

`atc-maintain validate` runs the record check on this repository and
`atc sync --check` on every registered project. A check reports: a file that
is not valid YAML; a record the schema rejects; a `task_id` unlike its file
name or prefix; records without a declaration; a declaration with no prefix
line; and one prefix declared by two repositories. `atc doctor` reports the
same of each registered project, but for the shared prefix, as a `WARN` that
leaves its exit code alone. `atc task list` marks a `task_id` that two refs
bind to different branches as `CONFLICT`.

The project is named as `--project <name>` names it, `root` for the workspace
root, or inferred from the working directory.

## Cost

A close that ends with exit 0 records what the task cost in tokens, from the
transcripts Claude Code keeps on the host, which are only read. The record
holds counts: no message text, no title, no path. It never changes the close's
exit code or what the close deletes.

### What is read

- The transcripts are `<config>/projects/*/*.jsonl` (sessions) and
  `<config>/projects/*/*/subagents/*.jsonl` (subagents), `<config>` being
  `CLAUDE_CONFIG_DIR`, else `~/.claude`. On a host without
  `<config>/projects` the close records and prints nothing. Files last changed
  before both the commit time of the record's `governance_revision` and the
  interval below are skipped. That revision existed before the task was opened,
  and no rebase or regrouping of the topic changes it. When the workspace root
  does not hold that commit, every file is read.
- A transcript belongs to task `ID` when the text of its first user message
  that is not `isMeta` has a line that starts with `Task: ID`. It is a
  `reviewer` when that text also has a line that starts with `Verdict:`, else a
  `writer`.
- The `coordinator` is every session whose folder holds a reviewer subagent of
  the task, and the session that runs the close (`CLAUDE_CODE_SESSION_ID`).
- The coordinator's calls count in the task's **interval**, which the
  `kind: report` lines of `integrations.jsonl` give. A task's close time is the
  first `closed_at` of its lines, or now when it has none. The interval ends at
  the task's close time and starts at the latest close time before it of
  another task, whether that task's cost was recorded or not; with none, at the
  first call of the task's writers; with neither, there is no coordinator line.
- A task closed without a reviewer's report, or with `keep: reports`, leaves no
  `closed_at`: the next task's interval then includes its own. A session that
  coordinates two projects counts in both.
- A call is one message `id` of type `assistant` with `usage` that is not all
  0, counted once over all the task's files, with the largest `output_tokens`
  its lines give. A line that is not JSON is skipped.
- Reading stops after 20 seconds, and nothing is recorded. A task that was open
  for weeks on a host with thousands of transcripts can reach that limit when
  their files are not in the system's file cache; the first run puts them there,
  so the same close, run again, normally records the task.

### What is stored

The close appends to `~/.atc/run/costs.jsonl` when the file has no line of that
task; `--check` appends nothing. A close run again so records a task whose first
close said `cost not recorded`, while `main`, a branch or an `archive/` tag
still holds its record; a task with a `closed_at` keeps its interval then, also
after other tasks closed. One JSON object per role that has calls:

| Field | Value |
| --- | --- |
| `until` | the task's close time, UTC |
| `task`, `project`, `role`, `atc_version` | as named |
| `sessions`, `calls` | counts of the transcripts and of the calls |
| `input`, `cache_read`, `cache_write`, `cache_write_1h`, `output` | token sums; `cache_write` includes the 1-hour part |
| `max_context`, `last_context` | input, cache read and cache write of the largest and of the last call, by time |
| `rewritten` | the cache writes of calls, each transcript's first excepted, that wrote more than half of their context |
| `large_results` | the characters of tool results over 14,400 characters (about 4k tokens), each `tool_use_id` once |
| `rounds` | on the reviewer line, the task's review files; else `null` |
| `unsure` | on the coordinator line, the share (0 to 1) of its weighted cost in calls before the first call of the task's writers, or while another transcript with a `Task:` line of the same prefix was between its first call and its last change; else `null` |

The weighted cost is derived, never stored: `input` + 0.1 `cache_read` + 1.25
five-minute cache writes + 2 `cache_write_1h` + 5 `output`.

### What the close prints

After its verdict line and items, which stand before the transcripts are read,
one line `cost <n>k: coordinator <n>k (<p>% may belong to other tasks), writers
<n>k, reviewers <n>k` (weighted; a role without calls is left out), then one line
`SIGNAL ...` for each signal below. A close that finds the task recorded prints
none of them. A source or store that cannot be read or written, a limit reached
or a task no transcript names gives one line `cost not recorded (<reason>)`
instead. `--json` has `cost`, the list of the lines appended or `null`, and
`cost_lines`, the lines above.

### `atc task cost`

`atc task cost [ID] [--project P] [--since DATE] [--json]` reads the store alone
and writes nothing. A line without every field of the table above, or with a
value of another kind, is skipped, here and by the close; a store that cannot
be read stops with `ERROR COST_STORE` (exit 2).

- Without `ID`: one row per task recorded in the project, the last 20 or all
  since `DATE`, oldest `until` first, and a `mean` row, with the columns `task`,
  `total`, `coordinator`, `unsure`, `writers`, `reviewers`, `calls` and
  `signals`; the costs weighted, in k. `mean` has no `unsure`: over consecutive
  tasks each coordinator call counts once. No task: `no cost records`, exit 0.
- With `ID`: one column per role and one line per count, then the signals. A
  task without lines stops with `STOP NO_COST_RECORD` (exit 1), an ID without
  a record either with `ERROR UNKNOWN_TASK` (exit 2).
- `--json`: `tasks`, each with `task_id`, `total`, `roles` (the stored lines) and
  `signals`, and `mean`.

| Signal | When | Line |
| --- | --- | --- |
| `CONTEXT` | the coordinator's `last_context` is 170000 or more | `SIGNAL CONTEXT <n>k: compact this session after the report` |
| `REWRITE` | the writers' or the reviewers' `rewritten` is 100000 or more | `SIGNAL REWRITE <role> <n>k: context written again, after a wait or a compaction` |
| `HIGH` | the total is at least twice the median of the project's 20 recorded tasks before it by `until`, with five or more there | `SIGNAL HIGH <n>k, median <m>k` |
