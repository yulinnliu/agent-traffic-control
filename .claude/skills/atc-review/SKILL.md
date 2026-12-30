---
name: atc-review
description: Writer/reviewer protocol for work split across sessions that cannot see each other, whatever carries the messages (the user's paste, a session message, a notes file) - the step report, the review on a scratch copy, the verdict block, the integration check. Not for reviewing your own uncommitted work, nor a diff inside the session that wrote it.
managed-by: agent-traffic-control
canonical: atc-review
---

# Review

**Reviewing a commit? Read [`references/reviewer.md`](references/reviewer.md)
whole before you open the diff or run anything.** The steps of the review and
the form of the verdict are only there. This file holds what both roles share
and the writer's part.

A coordinator reads one section of that file, "Reviewer: the verdict block",
before it acts on a verdict. A writer works from this file alone, except in
the design step: its writer reads there, in "Reviewer: the review", the two
lenses a design is judged by, zoom out and implementation readiness.

Two sessions share one task and never see each other: the **writer** commits
on its topic branch, the **reviewer** reviews and never edits that branch,
and the **holder** carries every message between them. The holder is the
user, or a coordinator session following the `atc-coordinator` skill
installed beside this one. A message travels by whatever carrier the setting
provides: the user's paste, a message from one session to another, or a file
in a notes folder. "Writer" is a permission boundary, not a component name.
Everything you send is a **cold read**: the receiving session has this skill
and the message, nothing else.

The **Owner** is the person who holds the task's authority. Only the Owner
approves an integration, by running its command, or beforehand for kinds of
work (governance `GIT_WORKFLOW.md` § Standing authorization).

Integration runs through `atc integrate` in every project. Project specifics
(the checkout a session works in, stricter integration gates, required
gates, frozen snapshot files, build steps) live in that project's
`AGENTS.md`, its runbooks and its current session handoff; read them before
the first report or review. The coordinator's briefs to both sessions follow
the `atc-coordinator` skill's `references/briefs.md`.

## Every block you write

- Carry what varies, in full: results, SHAs, filled commands, choices to rule
  on, deviations. Never "as discussed" or "see above". Rules this skill states
  are already known to both sessions and stay out of the block, and so does
  what the receiver can read: a reviewer reads the code at the named SHA, so a
  report gives results rather than narrating the implementation.
- On session messaging, and for a reviewer running as a subagent, a report
  or verdict is saved as a file under `~/.atc/reports/`, and the message's
  or returned verdict's first line is its conclusion plus that path. The
  session that integrates the task deletes its report files at close-out
  (governance `DELIVERY.md` § Close-out). A notification that truncates (a
  short note, a preview) is a pointer, never the report.
- On the paste carrier, the report or verdict goes inline, in full, in the
  one code block the user pastes whole; the file and path are for session
  messaging and subagent reviewers only. A prompt that is long and revised repeatedly, or a
  lasting template, goes in a file.
- A block the user pastes must not contain nested code fences: internal
  triple backticks prematurely close the outer block. Put commands, scripts
  and quoted output on plain text lines or use indentation instead.
- Commands the user runs are pasted as-is, so they carry zero placeholders:
  capture a value in a variable on an earlier line, show the fields the user
  must check, then reference the variable.
- Cite a checklist or spec row by its section and the start of its text; line
  numbers are hints only, because earlier batches shift them.
- Name the task in the form the project's `AGENTS.md` declares (governance
  `CORE.md` § Task identity); with no declaration, repository, branch and SHA
  identify it. A task ID from another project's numbering is dropped and
  pointed out.

## Scratches and .venv

Where the project runs its tests through `atc-testkit`, run the task's
related tests against the worktree with `atc test <task>`; `atc test -h`
gives the other forms. Elsewhere the targeted test commands are the ones the
project's `AGENTS.md` names, and a scratch copy of a commit is
`atc checkout <project> <sha> --no-git --task <task>`: the export
`<tmp>/<task>-<sha7>/tree`, where the project's install runs. Every run and
every such export registers its scratch to the task
(`atc scratch list <task>` lists them), so `atc task close` removes it; a
file or directory under `<tmp>` named for the task but not registered to it is
listed for the Owner's consent and never deleted. A reviewer, a subagent
included, writes its own output files (captured output, notes, logs) only
inside a scratch registered to the task, never directly under `<tmp>`,
where close-out does not collect them; the verdict file alone goes to
`~/.atc/reports/`. `<tmp>` is `~/.atc/tmp`,
or `ATC_TMP` when that is set. The run removes every
`HAMI_*` variable so the host's project settings stay out of it, points each
data-root variable the tree's `[tool.atc-testkit]` names, or
`QUANT_DATA_ROOT` when it names none, at `<scratch>/qdr`, makes the scratch
the temporary directory, and proves with its import-location guard that the
imports come from the tree (`COPY_IMPORT_MISMATCH`, exit 8).

A tree that runs source child processes needs a `.venv`:

- Prepare it as the project's `AGENTS.md` says; never with Git Bash `ln -s`,
  which copies the whole venv here.
- `atc scratch clean <task>` takes every `.venv` beside a `pyproject.toml`
  in the task's scratches out as a link.
- A worktree's `.venv` junction comes out as the link alone, with
  `cmd //c rmdir` on its literal path, before the worktree's own cleanup.

## Large work on a shared host

`atc test` and verifications queue by themselves. Start through `atc run
<task> --memory GIB --minutes N -- <command>` any other work that takes 4 GiB
of memory or more, uses the graphics card (`--gpu-memory`), or keeps 3 or more
processors busy for over 5 minutes (`--processors`). Run it in the background
and end the turn: its end wakes you. Keep `atc test` and verifications out of
it; they stop there with `HOST_NESTED`. Claim the peak its last `END` line gave.
Work that uses a server which stays up outside the command names its port,
`--server PORT`, and claims what the server loads for it.
Send no message to other sessions about it. `atc host` shows what a wait is
for.

## Writer: the design step

A task that needs a design first starts with it: the writer's first step
produces the design, and the implementation follows as later steps of the
same task and record.

- The design is committed as `docs/design/<task ID>.md` (in a project
  without task records, at the place its `AGENTS.md` or docs layout
  gives), and the release notes at the place the project's `AGENTS.md` or
  docs layout gives; a report alone holds neither, since close-out deletes
  `~/.atc/reports`. A specification, code or a test cites the spec section
  that states the behaviour, never the design: where the repository's
  `## Task records` declares `Closed records: removed`, `atc task create`
  removes the design with the task's record once the task is closed.
- The Owner's decisions on the design go into the task record's `decisions`.
- The design step adds no status and no role: the same writer and reviewer
  carry it, with the step report below and the review of
  `references/reviewer.md`.
- A **text-only** task has one review, of the design and the final text
  together. Text-only means that the range changes only `.md` files and task
  records, and no line a program acts on: no fixture, conformance
  contract, frontmatter, or value a tool reads from `AGENTS.md`. The design then holds the evidence,
  the reasons and the Owner's choices, and leaves the final text to its own
  files. The writer first reports the choices, asking for no review; after
  the rulings it writes the text and sends the step report. Once the range
  stops being text-only, the design is reviewed first.

## Writer: the step report

End every completed step with a step report in the shape governance
`DELIVERY.md` § 8.1 gives, sent to the coordinator only:

1. Consolidate the topic's open commits (governance `GIT_WORKFLOW.md`
   § Before formal review); a design step that an implementation follows may
   leave it to the implementation's report. Then run the tests the task's
   test level names (governance `VERIFICATION.md`
   § Testing, Test levels): `atc test <task>` for the related tests; the
   report gives each command with its summary line. Under `strict` you write
   and run no mutant: the report lists every guard the change adds or alters,
   launchers and scripts included, each as `file:line` → what it blocks →
   the test node ID expected to kill its mutant, the reviewer's starting
   point for its mutants; a guard with no such test is a test gap the report
   names. Under `none` no test runs.
2. Run `atc task report <task>` on the tip. It runs
   `atc integrate <task> --check` (governance
   `GIT_WORKFLOW.md` § Mainline check before final self-verification) and
   writes the report file with that verdict, the range and the recorded test
   results; its options take what only you know: `--done`, `--deviation`,
   `--open`, `--next`, and under `strict` one `--guard` per guard. On `REBASE_REQUIRED` or
   `OVERLAP`, rebase onto `main`, rerun the selection and report only the
   new tip.
3. Stop every background job (governance `DELIVERY.md` § Background work).
4. Deliver the report to the coordinator as "Every block you write" says;
   on session messaging its file is `~/.atc/reports/<task>-<sha>.md`. Once
   sent, that file is final. What you add or correct at the same SHA goes,
   by the same command, in
   `<task>-<sha>-2.md`, then `-3`, holding only the addition, sent the same
   way.
5. Your session's final message to the Owner is that one line and nothing
   else: no summary before or after it. Write it plainly in the Owner's
   language with no tokens, the role terms writer, reviewer, coordinator and
   Owner kept in English, for example
   「報告已送 coordinator（tip `<sha>`），等審查與你核准；尚未整合、未 push。」.
   When there is a problem the line names it plainly instead (for example,
   a rebase is needed). Every detail and token stays in the step report and
   the coordinator message.

When taking over a topic from another session, fetch first and commit
only on the fetched tip; never continue from a stale base. For a published
topic, confirm that the remote branch tip equals the tip you continue from
before the first commit.

Which commits are open, and the `<base>` of a regrouping, is governance
`GIT_WORKFLOW.md` § Before formal review. The coordinator commits
`atc task update` on your branch while you work, so regroup from a clean
tree: note the branch tip, `git reset --soft <base>`, commit each group by its
paths (`git commit -- <paths>`), the opening commit with all the paths it had,
then read `git status --porcelain`, which is empty, and
`git diff <noted tip> <new tip>`. Content the new tip lacks is restored. A
task record update the new tip adds is a ruling committed meanwhile: keep it,
folded like the others. Nothing else differs. `git commit -- <paths>` takes a
file whole: for a file two groups share, first write the earlier group's
version of it, and after that group's commit restore the final one with
`git checkout <noted tip> -- <file>`.

## Writer: after a PASS

A PASS ends the writer's work on the reviewed SHA. The Owner runs the
integration and the push, or the coordinator a pre-authorized integration, and
the holder closes the task out (governance `GIT_WORKFLOW.md` § Owner-run
commands, `DELIVERY.md` § Close-out); the writer runs neither and is sent
neither.

- When the holder reports that `main` moved and the check's `hint` names a
  rebase, rebase the topic branch onto `main` and give the holder the
  rebased tip; the integration command keeps naming the reviewed SHA
  (`references/reviewer.md` "Reviewer: the verdict block").
  `CARRY_OVER_REFUSED` sends that tip to the reviewer for a fresh review.
- When the verdict or the holder sends work back, the fix goes in new
  commits, or after a FAIL verdict as "Writer: the step report" allows, and
  in a new step report.

Done when the holder has the rebased tip or the new step report, or nothing
is sent back.

## Claude Code constants

- A session that starts another session for a role starts it fresh, without
  the inherited conversation, so the cold read holds, in the checkout the
  repository's `AGENTS.md` prescribes: its own worktree for a registered
  project, and for the workspace root whatever the root's `AGENTS.md`
  § Changing this repo states.
- A session started for a role is titled `[<task ID>] <topic>` and named
  `<task id lowercased>-<topic>` ([a-z0-9-], at most 24 characters). The
  coordinator gets the ID from `atc task create` before it starts the
  session, and never uses a placeholder.
- A task whose deliverable is a report (a measurement, an investigation)
  commits it as `docs/design/<task ID>.md` or sets `keep: reports` in its
  record; otherwise close-out deletes it from `~/.atc/reports`.
- Search a large file first (`grep -n`), then read the function and its
  callers by line range. A command's output over about 30,000 characters
  returns as a short preview and a file, and each page read back from that
  file is another call.
- On Windows every command that spawns tests (`atc test`,
  `atc integrate --check`, `atc task report`) runs through the PowerShell tool, never the Bash
  tool: Bash-tool child processes leave nonpaged pool allocations behind on
  this platform, root cause not found.
- The harness moves a subagent's command to the background after 180 s,
  whatever its `timeout`, and closes the output file it names with a line
  `[exited with code <n>]`, or `[killed]` when the run was stopped. When a
  reviewer's `atc test` call returns as moved, wait for either line in the
  same turn, `<output>` being that file, with foreground calls of at most
  160 s and `timeout` 180000, then read the run's own last line; `[killed]`
  means the run gave no result. On Windows the call is, through the
  PowerShell tool:
  `$f='<output>'; $n=0; while ($n++ -lt 32 -and -not (Select-String -LiteralPath $f -Pattern '^\[(exited with code|killed)' -Quiet)) { Start-Sleep 5 }; Get-Content -LiteralPath $f -Tail 5`;
  elsewhere, in Bash:
  `f='<output>'; for i in $(seq 32); do grep -qE '^\[(exited with code|killed)' "$f" && break; sleep 5; done; tail -n 5 "$f"`.
  Send one wait call per message: the calls of one message run one after
  another, and several together outlast the 5-minute cache. A short read may
  go beside it. Each wait keeps the cache alive; ending the turn, Monitor
  included, loses the cache and wakes the coordinator. After 12 waits end the
  turn with one line naming the run: its completion wakes you. When the
  output's last line starts with `WAIT host:`, end the turn that way at once:
  the wait may be long, and its polls cost tokens.
- Model and effort per role: the `atc-coordinator` skill's Claude adapter,
  "Model by role".
- On Claude desktop the wrap_up recap and the session's closing message are
  both the one line of "Writer: the step report" step 5; neither adds a
  summary.
- The step report or verdict goes by SendMessage as "Every block you write"
  says, to the receiving session addressed by the exact name ListAgents
  shows. The harness's idle note carries only the first few hundred
  characters; it is a pointer, never the report.
- On session messaging, a step report or a verdict is a file under
  `~/.atc/reports/`, never in the side-session notes folder, where
  `atc task close` does not find it. The notes folder holds hand-overs
  only: a brief revised repeatedly, a template, a question file awaiting the
  Owner's ruling; the message names its absolute path.
- Sessions are archived and scratches removed at close-out (governance
  `DELIVERY.md` § Close-out).
