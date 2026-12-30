# Briefs

Two skeletons, one per session the coordinator starts; `atc-review` points
here. Scope and authority come from the task record, rules from the
project's `AGENTS.md` and the skills, so a brief restates neither; the
fixed-text fields below, with the lines the coordinator's tool adapter adds
to them, are the only rules a brief carries. A brief is ready to send once
every field holds its real value. The line under each field says what it
holds.

## Writer brief

```text
Task: <task ID>
  The task record's ID; its scope and authority are the writer's contract.
  Keep this line: the hook knows a writer or reviewer session by it.
Worktree: <worktree path>
  The absolute path of the managed worktree, or the checkout the project's
  AGENTS.md prescribes.
Plan: <plan section>
  The spec or plan section the task implements, by path and section.
Rulings: <the Owner's special rulings>
  Present only when the Owner gave any.
Integration: none. The Owner or the coordinator runs it after the reviewer's
  PASS; your work ends at the PASS unless the coordinator sends a rebase or
  the verdict sends work back (atc-review "Writer: after a PASS").
  Fixed text; it replaces any "do not integrate".
Read first: <the files to read before starting>
  The worktree's AGENTS.md, the atc-review skill, and any skill the task's
  writing needs.
Work rules:
  Fixed text, one line each, in this order:
  - Reply in the Owner's language, role terms in English.
  - Run the tests the task's level names: `atc test <ID>` for the related
    tests (`atc test -h` for the other forms; atc-review "Writer: the step
    report"); never the full suite: the reviewer's `atc test <ID> --candidate`
    is the one full run. Under `strict`, no mutant: the step report lists the
    guards (`file:line` and what each blocks) for the reviewer's mutants.
  - Before each review, fold fixes and updates into the open commits they
    correct; what corrects a frozen commit is a new commit (governance
    GIT_WORKFLOW.md § Before formal review).
  - No background shells but `atc run`, no polling (governance DELIVERY.md
    § Background work).
  - No version bump unless shared/conformance/CLI.md requires it.
  - Commands for the Owner are plain `atc ...` lines, one per command, with
    no environment prefix (governance GIT_WORKFLOW.md § Owner-run commands).
  - Ad-hoc probe files (scripts, plugins, measurement output) go in your
    session's own scratchpad, never in the worktree and never in a
    directory made by hand under `<tmp>` (atc-review "Scratches and
    .venv").
  - Finish as atc-review "Writer: the step report" step 5: one line, the
    report's path and the tip's full 40-character SHA. The report file is
    `~/.atc/reports/<ID>-<full 40-character SHA>.md`, never the notes
    folder.
Hard rules:
  Fixed text, the Owner's: no change to authorization files,
  system or security settings; no `atc integrate` except `--check`; no push;
  no deletion of a worktree, scratch or branch.
```

## Reviewer brief

```text
Task: <task ID>
  The task record's ID. Keep this line: the hook knows a writer or reviewer
  session by it.
SHA: <full tip SHA>
  The exact tip SHA the step report names. When the coordinator's own
  `atc task update` commits lie on top of it, the new tip, with one line
  naming the reported SHA and saying that only those commits follow it.
Report: <report path>
  The step report's path, relayed verbatim.
Verdict: ~/.atc/reports/<task ID>-<full SHA>-review.md
  The reviewer, subagent or session, writes this file itself, its first
  line the verdict token; its reply's first line is the conclusion plus
  this path.
Budget: mutant runs total at most 30 minutes; judge a survivor by reading
  the code first; past the 30 minutes, or before any extra run to judge a
  survivor, stop and report to the coordinator.
  Fixed text, the Owner's.
```
