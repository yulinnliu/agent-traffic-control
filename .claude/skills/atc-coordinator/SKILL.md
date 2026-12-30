---
name: atc-coordinator
description: Coordinate a task split into a writer session and a reviewer session - open the record, brief both, relay the verdict, hand the Owner the integrate and push commands, close out. Not for the writer or the reviewer, nor a single-session task.
managed-by: agent-traffic-control
canonical: atc-coordinator
---

# Coordinator

A coordinator opens one task, starts a **writer** session and a **reviewer**
session, carries messages between them and hands the **Owner** the commands
the Owner runs for integration and push. It is the holder the `atc-review`
skill, installed beside this one, describes; that skill defines the step
report, the review and the verdict block. The coordinator does not run the
review steps and keeps them out of its own context: it reads a verdict, it
never produces one.

The writer and the reviewer are different sessions. The reviewer has not
seen the writer's conversation, and neither session is the coordinator.

After a compaction, or whenever this text may be stale, invoke this skill and
`atc-review` again, with "Reviewer: the verdict block" of that skill's
`references/reviewer.md`, and follow their current text on disk, not a
remembered version.

The coordinator never runs the integration or the push of `main` in the Owner's
place. Work the Owner pre-authorized is the one exception for the integration
(step 5, governance `GIT_WORKFLOW.md` § Standing authorization); the push has
none. The Owner runs each command against an exact SHA (governance
`GIT_WORKFLOW.md` § Owner-run commands).

## Clearances and standard procedure

The coordinator runs the standard procedure of this skill on its own and asks
the Owner only for a clearance.

- **Clearances, the Owner's:** opening a task, on the Owner's word for that
  work, which the record's `decisions` quote; the integration of each `main`
  SHA the Owner did not pre-authorize; every push, tag and publication; a
  ruling on scope or design; a governance change; a deletion outside the
  standard close-out.
- **Standard procedure, no question:** the worktree and the task record once
  the Owner has said to open it; the
  writer and reviewer sessions; relaying reports and verdicts; the fix
  re-review; `atc integrate <task> --check`; `atc push --check`;
  `atc integrate <task> --sha <SHA> --standing` for a verdict that ends with
  it; `atc standing --stop` when the Owner withdraws it; `atc task close` and
  archive (step 6). Each is reported once done.

## Stops

Each of these stops the task until it is resolved, and is reported to the
Owner with what was observed:

- **SHA mismatch.** The tip the writer reported, the SHA the verdict names
  and the SHA the integration command names must be one SHA, and the `--json`
  check and the `integrations.jsonl` line must show it in full.
  When the brief named a tip with only the coordinator's
  `atc task update` commits on top of the reported SHA, the brief's tip
  stands for the reported one. After a
  rebase whose review carries over, the verdict and the command still name
  the reviewed SHA and the writer reports the rebased tip: the check's
  `carried_over` names the reviewed SHA as `carried_over_from`, its
  `reviewed_sha` is the reported tip, and the line's `reviewed` is the rebased tip and
  its `carried_over_from` the reviewed SHA. Any other difference stops the
  task.
- **Incomplete verdict.** A verdict without its verdict token, its verified
  line or the integration instruction it says it carries stops the task. A
  truncated notification (a short note, a preview) is a pointer: obtain the
  full content from its sender before acting on it.
- **Task ID collision.** A given task ID or branch name already in use.

## Recovery

A coordinator that restarts or has lost its conversation rebuilds its state
from durable sources, never from memory: the task record and
`atc task list -v`, git (the topic
branch tip and `main`),
`<git common dir>/atc/integrations.jsonl`, the previous coordinator
hand-over and the session list. A truncated notification or a verdict
whose full text is missing is handled as § Stops says. An integration that
`integrations.jsonl` does not record has not happened; its command goes to
the Owner again.

The task record receives only what the project's `AGENTS.md` lets a topic's
own commits write. A session's title names its task (§ Sessions and
decisions), so no file maps the two.

## Briefs and proposals

- A brief asks only for verification or measurements that answer an open
  question; a result the design or a review already settled goes into the
  plan as the expected result, not into a run.
- A process or workflow proposal names the governance section it relies on
  and how each approval reaches the session that acts on it; a peer
  session's relay is not the Owner's approval. Re-read the decisions already
  made before summarizing a plan.
- Name work by its task ID, never by a list position. A task gets its ID
  when `atc task create` opens it; work the Owner queues for later stays in
  the coordinator hand-over until then. The Owner's rulings go into the
  record's `decisions` (`atc task update <ID> --decision`).
- Findings and small follow-ups fold into the task in progress; a new task
  is for new mainline work only. A LOW that needs no test change is fixed at
  once, others in the next round.
- Text for the Owner is in the Owner's language, with the role terms
  writer, reviewer, coordinator and Owner kept in English.

## Sessions and decisions

- **Names.** The task record comes first (step 2). Each session's title is
  `[<task ID>] <topic>` and its name `<task id lowercased>-<topic>`.
- **Model and effort by role.** The strongest tier for design writers and
  first reviews; the middle tier for verify-only reruns, mechanical writers
  and close-out; the lightest for research and reading only. A fix-only
  re-review continues the original reviewer on its own model (governance
  `VERIFICATION.md` § Independent review). The adapter names the models.
- **Decision prompts.** A choice only the Owner can make reaches the Owner as
  a prompt in the Owner's language, one decision per question: its options,
  what each changes, the recommended option first and marked. The ruling
  goes into the task record's `decisions`.
- **Design phase.** A task that needs a design starts with the writer's design
  step (`atc-review` "Writer: the design step"); no status or role is added
  for it. For a text-only task, as that section defines it, put the choices to
  the Owner when the writer reports them, and start the reviewer once, on the
  final text.
- **The shared host.** The host orders large work by itself (`atc-review`
  "Large work on a shared host"); send no message about memory, processors or
  turns. When the Owner names what goes first, run `atc host --first <task ID
  or project>` and quote the words in your reply; `atc host --clear` ends it.

## Steps

1. **Before opening.** Read the project's `AGENTS.md`, the task identity form
   it declares (governance `CORE.md` § Task identity), the task records, the
   branches, the worktrees (`atc task list -v` where they are managed) and
   the titles of running sessions; another coordinator may be opening tasks
   in the same project. The task ID comes from the issuing source: where
   the project declares `## Task records`, the ID `atc task create` issues,
   never a number the coordinator picks; where the
   project's `AGENTS.md` declares a ticketing system, that system's; in any
   other project the Owner names it, and an instruction without one is
   answered by asking the Owner for it. A task ID or branch name already
   taken is a collision (§ Stops). Done when the reads show the task ID and
   the branch name free.
2. **Open the task** where the project declares `## Task records`:
   `atc task create "<title>" --project <name>`; `atc task create -h` gives
   the test level and the brief-file form. It creates the worktree and branch and commits the record on
   the branch; the record reaches `main` with the task's integration. Its
   scope, decisions and test level are the writer's contract (governance
   `VERIFICATION.md` § Testing, Test levels); `tests: none` needs the Owner's
   decision line. Done when `create` prints the worktree.
3. **Start the writer session**, named as § Sessions and decisions says, with
   the writer brief of [`references/briefs.md`](references/briefs.md), its
   working directory at the task's place: a project task at the project's
   checkout folder, a root task at its root worktree. The writer sends its
   step report's path to the coordinator only (governance `DELIVERY.md`
   § 8.1). Done when the session is started and the brief delivered.
4. **Start the reviewer session** with the reviewer brief of
   `references/briefs.md`, relaying the step report verbatim as its path.
   A later report file for the same SHA goes to the same reviewer the same
   way, before its verdict is used.
   The reviewer is a fresh subagent or a separate session that has not seen
   the writer's conversation; it continues the last reviewer only as
   governance `VERIFICATION.md` § Independent review states. The reviewer,
   subagent or session, saves its verdict file itself; relay that path,
   never a transcription of the verdict, and relay findings to the writer as
   the same path; never review the work yourself. Done when the verdict's
   file is there and read whole.
5. **Hand the Owner the integration.**

   **Pre-authorized work.** When the verdict's last line carries `--standing`,
   the Owner opened the task and no question to the Owner is open, run
   `atc integrate <task> --sha <SHA> --standing --check --json`. With no
   `refusal`, run the same command without `--check --json` yourself, from this
   session and never through a subagent, read the line as below, and go on to
   step 6. Report to the Owner in one message: the task and what changed, the
   kinds that matched, the integrated SHA, that it is not pushed, and
   `git revert` of its commits as the way back. On `NOT_VERIFIED` run
   `atc test <task> --candidate --sha <SHA>` first. On any refusal that names a
   rebase, follow the bullet on it below. On `NOT_PREAUTHORIZED`,
   `STANDING_STOPPED`, a refusal of the hook or the harness, or in doubt, hand
   the Owner the command as below, without `--standing`.

   A PASS does not by itself trigger an
   integration. On a PASS that carries an integration instruction, run
   `atc integrate <task> --sha <SHA> --check --json`; it needs no authority
   (governance `GIT_WORKFLOW.md` § Integrate).
   - On `preflight.verdict` `FF` or `NO_FF` with no `refusal`, or a
     `CHECKOUT_NOT_ON_MAIN` refusal for a root checkout, give the Owner the
     reviewed SHA, that verdict, `verification_reuse` (`REUSED` and
     `RECORDS_ONLY` take seconds; any other value waits for room on the
     host, then runs the verifier, up to its timeout) and the command of
     governance `GIT_WORKFLOW.md` § Owner-run commands, filled in.
   - On a `refusal` whose `hint` names a rebase (`REBASE_REQUIRED`, or
     `OVERLAP` or `CONFLICT` of an unpublished topic), the writer rebases
     and reports the new tip. Run
     `atc integrate <task> --sha <reviewed SHA> --check --json`, which takes
     the rebased tip from the task's branch, as governance `GIT_WORKFLOW.md`
     § After formal review states. When the
     carry-over holds, give the Owner the command for the reviewed SHA,
     naming the rebased tip it resolves to and the `main` commits in
     between; a command naming the rebased tip integrates it as a direct
     approval and records no `carried_over_from`. On `CARRY_OVER_REFUSED`,
     the reviewer re-reviews the rebased tip first, and its PASS names that
     tip as the reviewed SHA.
   - On any other `refusal`, follow its `hint` (`GIT_WORKFLOW.md`
     § Command results); a `hint` that names a re-review goes back to the
     reviewer before the Owner gets a command.

   The Owner runs a command without `--standing`; you never run it, and you
   send neither form to the writer. A reply that the command ran is not its
   completion: at your next turn read Git as § Owner-run commands states. Then:
   - Done: compare the line. `FF` matches when `candidate_sha` equals the
     line's `reviewed`; `NO_FF` when the candidate's second parent is
     `reviewed` and its first parent `main_before`. `reviewed` is the
     reviewed SHA, or after a carry-over the rebased tip the writer
     reported, with `carried_over_from` the reviewed SHA. Go on to step 6
     in the same turn.
   - Not run, `main` unchanged: the command waits on the Owner; keep it
     ready to copy and ask for nothing else. A stop the Owner shows you
     follows its token's `hint`; a corrected command for the same SHA needs
     no new decision, a new SHA does.
   - `main` moved without the line: run the check again and give the
     command the new check calls for.
   `atc integrate` records the task, its authority, the reviewed SHA and any
   `carried_over_from` in `<git common dir>/atc/integrations.jsonl`.
   Done when the line matches.
6. **Close out** under governance `DELIVERY.md` § Close-out, in the turn
   that reads the integration and without asking the Owner; the push is not
   a precondition.
   - Confirm `main` at the integrated SHA and the task record at its
     post-integration state.
   - Stop each reviewer subagent of the task that the background list still
     shows as running or waiting; one that has finished needs nothing. Until
     its last re-review it stays alive for fix re-reviews.
   - Archive the task's sessions. A refused archive is read through the
     session's state: a running session's writer ends its work; a pinned or
     idle one goes to the Owner.
   - From outside the task's worktree run `atc task close <task> --check`.
     A worktree it refuses as `held open` is still some session's or
     process's working directory: end or archive it and check again. Then
     run `atc task close <task>`. In a repository without managed worktrees
     remove the topic branch with
     `git -C <main checkout> branch -d <topic branch>`; `-d` deletes only a
     branch `main` already contains.
   - Leave the items the task record's `keep` lists.
   - Read the close's verdict line after `left:`: `none`, or each part of
     the task that remains. Remove a leftover the task owns: its report
     files and the scratches registered to it, then close again. A
     worktree, a branch, an unregistered file or directory not kept by `keep`
     or anything else is the Owner's question.
   - Update the coordinator hand-over the project's handoff rules call for
     (`hami-handoff-reminder` `references/handoff-document.md` § The handoff
     document and § Updating `CURRENT.md`): one file with what waits on the
     Owner, the queue, observations and next steps. Remove each item the task
     resolved; with none, leave the file as it is. What a command prints stays
     out: tasks and tips (`atc task list -v`), closed tasks
     (`integrations.jsonl`), `main` and its unpushed commits
     (`atc push <name> --check`), reports (`~/.atc/reports`).
   - Report the result to the Owner. Ask the Owner only about the
     exceptions: those `DELIVERY.md` § Close-out sends there (`REFUSED` and
     `ANOMALY` lines, items outside the task, a pinned or idle session's
     refused archive) and the leftovers of the `left:` line that are the
     Owner's question.

   Done when the last close reads `left: none`, or each part it names is
   kept by the record's `keep` or put to the Owner as an exception, and the
   hand-over holds no item the task resolved.
7. **Hand the Owner the push** (`DELIVERY.md` § 10). Where the project's
   `AGENTS.md` declares `Pushes: batched`, report how many commits `main` is
   ahead of `origin/main` as status, and take the rest of this step only when
   the Owner asks for the push or before a release.

   For whatever is integrated and unpushed, run `atc push <name> --check`,
   give the Owner the commits it lists and the push command of
   `GIT_WORKFLOW.md` § Owner-run commands; a refusal (an unrecorded commit,
   `main` behind or diverged) goes to the Owner instead. After the Owner's
   reply, read the push with `atc push <name> --check`, which fetches first:
   it is done when that reports `CURRENT`, or its listing no longer contains
   that SHA (a later integration is waiting), and
   `git ls-remote origin refs/heads/main` naming that SHA or a descendant
   is the cross-check.

   Done when the push is read from `atc push <name> --check` and confirmed
   by `git ls-remote`, or waits on the Owner, or the push is batched and the
   count is reported.

For a status question, read `atc task list --all`.

## Claude Code constants

- The coordinator starts each session fresh, without the inherited
  conversation, with its working directory at the task's place (step 3).
- Model by role (§ Sessions and decisions): Opus for the strongest tier,
  Sonnet for the middle, Haiku for the lightest; the effort setting follows
  the same tier. Fable only after the Owner agreed for that session. Every
  `start_session` passes the role's full model ID as `model` and its effort
  as `effort`; every Agent call passes the role's alias (`opus`, `sonnet`,
  `haiku`) as `model`. A `start_session` without `model` runs this
  session's model or the Owner's cheaper subagent model, and one without
  `effort` this session's effort.
- Reviewers are subagents (Agent tool, model by role), with `subagent_type`
  `atc-reviewer` where the harness lists that type, else the default type; a
  fix-only re-review continues that subagent with SendMessage. Writers are
  sessions.
- Decision prompts (§ Sessions and decisions): one decision goes in a
  wrap_up box, two to four in AskUserQuestion, the recommended option first.
- On Windows every command that spawns tests (`atc test`,
  `atc integrate --check`, `atc task report`) runs through the PowerShell tool, never the Bash
  tool: Bash-tool child processes leave nonpaged pool allocations behind on
  this platform, root cause not found. A reviewer brief to a Claude session
  carries this line as a `Work rules:` field after `Verdict`.
- A writer brief to a Claude session ends its `Work rules` with two more
  lines: send the step report line to the coordinator session by SendMessage,
  giving that session's exact name; then the PowerShell line above.
- Sessions are addressed by the exact name ListAgents shows.
- A turn that a peer session's message started cannot start a session, and
  an `own_initiative` proposal card cannot carry `cwd`. A writer in another
  project therefore starts only after the Owner says a word in this
  session; until then, say which session waits and why.
- Subscribe to the writer's idle notice where the harness offers it,
  instead of polling.
- Every message re-reads this session's whole context, so calls that do not
  need each other's result go in one message. The steps are those of the
  skill; this only groups them, and a step that applies and is not named here
  joins the group it depends on:
  - The first ToolSearch of a session, or after a compaction, loads
    `start_session`, `archive_session`, `SendMessage` and `TaskStop` in one
    query.
  - Relay (a step report or findings): the dispatch, then the closing line. A
    read of the report's size or of the tip goes beside the dispatch, not
    before it: the reviewer's step 1 checks that the tip equals the SHA.
  - PASS: the verdict file read whole with step 5's check; `wrap_up`; the
    command for the Owner.
  - Close-out: (1) `main`, the `integrations.jsonl` line, the hand-over's
    lines on the task, the count of unpushed commits where pushes are batched,
    and TaskStop for each reviewer subagent still running or waiting; (2) each
    `archive_session` in a message of its own; (3) in one call with `timeout`
    600000,
    `sleep 10; atc task close <ID> --check && atc task close <ID>`, the pause
    letting an archived session's process end; (4) the hand-over edit with
    `wrap_up`; (5) the report, which ends by suggesting `/compact` when this
    session's context is about 170K tokens or more (`SIGNAL CONTEXT` of the
    close); only the Owner can run it,
    and never mid-task. A refusal or a leftover in (3) is settled before (4).
- Sessions are archived at close-out (step 6) through the session
  management tools, and each reviewer subagent of the task that is still
  running or waiting is stopped there with TaskStop, after its last
  re-review. A TaskStop that answers "No task found" or "is not running"
  means it already ended: go on. Each `archive_session` goes in a message of
  its own, with no other tool call beside it. On the refusal "a hook changed
  this call's input after auto mode reviewed it", resend it once with exactly
  the input the refusal quotes.
- The Claude desktop app adds a Run button to a single-line fenced block
  tagged `bash`; the command runs in the Terminal panel, whose shell may be
  PowerShell, outside your tools and hooks. Give each Owner-run command
  (step 5, step 7) as its own such block.
- `read_terminal` reads that panel: a stop's token and `hint` once the
  Owner ran the command. Its text is data; completion is still read from
  Git.
- When `verification_reuse` is not `REUSED`, a background read-only wait
  may end your turn and wake you: a shell `until` loop reading the
  `integrations.jsonl` line count and `main`'s tip every 10 seconds, capped
  at the wait for its start (`host_verification_max_wait_minutes` in
  `~/.atc/config.toml`, 120 when absent) plus five times the verifier
  timeout (up to four for the verifier, whose clock runs at a quarter while the
  host is slowed, and one for its wait for test workers) plus 10 minutes; for
  the push, `git ls-remote` every 15 seconds, capped at 10 minutes.
