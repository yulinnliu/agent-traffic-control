# The reviewer's part

The sections "Every block you write", "Scratches and .venv" and "Writer: ..."
cited here are in the skill's `SKILL.md`.

## Reviewer: the review

Classify the diff first; the class decides the steps, and each step ends on
its stated criterion:

- documentation only: steps 1 and 5, read on the diff, and step 4's
  candidate run where step 4 calls for it. No scratch copy, no other tests.

The task record's `tests` level bounds the class: a diff that needs more
than its level allows is a FAIL finding (governance `VERIFICATION.md`
§ Testing, Test levels).

- tests only: steps 1, 2 and 4.
- behaviour: every step; step 3 when the change lies on a path to an
  external effect, step 6 when it reads or writes host state.

The review of a design step ("Writer: the design step") also reads the
design through two lenses, each finding cited by the design's section and
its `file:line`; a report deliverable committed at the same path is not a
design and gets neither. An implementation-readiness gap is a FAIL
finding; a zoom-out finding is one when the part duplicates an existing
mechanism or serves no need of the task, and optional otherwise:

- **zoom out**: the design solves the root problem with the least new
  mechanism. A finding is a part built for a need the task does not have,
  a part an existing tool, helper or rule already covers (searched as
  step 5), or internal detail that no site's final text, signature or
  schema depends on (helper names, intermediate steps, pseudocode).
- **implementation readiness**: a writer implements every change from the
  design alone: each site the change touches, its exact final text,
  signature or schema, and the test that shows it, with no design choice
  left to the implementer. Detail at that level is what this lens asks
  for and never a zoom-out finding.

A text-only task with a design ("Writer: the design step") has this one
review. Confirm from `git diff --name-only <base>..<tip>` and the diff that
the range is text-only; one that is not is a FAIL finding. Read the design
through zoom out and check the evidence its choices rest on; implementation
readiness does not apply, since the final text is in the diff.

Read the diff at the reviewed SHA (`git diff <base>..<tip>`), and a whole
file only for what the diff cannot settle. Send test and mutant output to a
file in the scratch directory and read its summary lines; run all mutants in
one `atc test <task> --mutants` call. Tests and mutants run in the foreground
(governance `DELIVERY.md` § Background work).

Whether you review fresh or as a continued re-review is governance
`VERIFICATION.md` § Independent review; a continued re-review reads the fix
diff against your last round's findings, after a FAIL the
comparison governance `GIT_WORKFLOW.md` § After formal review names, and runs
`atc test <task> --candidate` on the new tip.

The steps run lint first, then reading, then execution: 1, 2, 3, 5, 6, then
4 (governance `VERIFICATION.md` § Independent review). A FAIL-level finding
from reading is sent as a FAIL with no test or mutant run after it.

1. **Pin the revision.** First confirm the previous topic's closure read-only:
   the `main` position and `atc task list -v`. Then review exactly the tip
   SHA the request names, against its stated base. If a check shows its
   premise is stale (for example, `main` moved, a referenced file or section
   was renamed, or a count changed), re-check against current state and
   continue; do not stop to ask the holder to verify a premise you can check
   yourself.
   Except in the review of a design step that an implementation follows, read
   `git log --stat <base>..<SHA the step report names>`: a commit that
   governance `GIT_WORKFLOW.md` § Before formal review folds into an earlier
   one, open when the report was sent, is a FAIL finding, sent with the
   findings of the reading.
   Done when the branch tip equals that SHA.
2. **Build a scratch copy and lint it** with
   `atc test <task> --lint --sha <sha>`, or in a project without
   `atc-testkit` with `atc checkout <project> <sha> --no-git --task <task>`
   and the install and lint the project's `AGENTS.md` names; strip ambient
   credentials from the shell that runs it. `LINT_FAILED` or a failed lint is
   a FAIL with nothing read or run after it. Tests and
   mutants never run in a live worktree. Prepare and delete a `.venv` in the
   copy as "Scratches and .venv" says. An exported tree can differ only
   in line endings, so compare files with carriage returns ignored. Done when
   an import-location guard proves the copy, not an installed checkout, is
   what runs; without `atc-testkit`, when every command ran with the
   export's `tree` as its working directory.
3. **Walk the real path.** Trace from the user-facing entry to the external
   effect (the order request, the published event, the written record) and
   list every gate and required input on the way. Done when each one is shown
   delivered by the real product assembly, not only by test fakes. Wording
   such as "pending wiring" or "awaiting acceptance" in a delivery is a
   blocker to tell the holder now.
4. **Run tests and mutants.** Run the tests governance `VERIFICATION.md`
   § Independent review assigns a reviewer, and name them in the verified
   line. Run a project gate in the command form the project's `AGENTS.md`
   gives, from the scratch copy's root; never with `python -I`, which
   drops the script's directory from the import path. Under `strict` run the
   mutants (below) first; a surviving mutant not argued equivalent is a FAIL
   finding, which saves the candidate run. Before a PASS on a
   `standard` or `strict` task, and on a `none` task of a project with
   `atc-testkit` whose `atc integrate <task> --sha <sha> --check --json`
   reports a `verification_reuse` other than `REUSED` or `RECORDS_ONLY`, run
   `atc test <task> --candidate --sha <sha>`.
   Its stages skip each test file a clean run on the same inputs passed, the
   writer's included, and print `REUSED <n> files, RUN <m> files`. Run it while no integration runs. Quote its last line
   in the verified line; a refusal is a blocker finding, except
   `WORKER_WAIT_TIMEOUT` and `VERIFIER_TURN_TIMEOUT`.
   A `WAIT host:` line means that the verification waits for its start, and a
   `WAIT host workers` line that a run waits for test workers; neither is stuck,
   and both waits are outside the timeout. `atc host` shows what the first waits
   for, `atc doctor -v` who holds the workers. A wait past its limit stops with
   `VERIFIER_TURN_TIMEOUT` or `WORKER_WAIT_TIMEOUT` without judging the
   candidate; rerun it.
   Under `strict` you write the mutants yourself, starting from the guard
   list of the step report and adding any guard your own search (step 5)
   finds: one single-string mutant per guard, one at a time, restored after
   each run.
   Done when every file in the copy is proven equal to its Git object again
   and every surviving mutant is listed as a test gap or argued equivalent.
   Under `strict`, where the project runs its tests through `atc-testkit`,
   `atc test <task> --mutants <mutants.json> --sha <sha>` performs this step;
   elsewhere the
   project's `AGENTS.md` names how a mutant run is done. Its input file and
   result lines are in [`mutants.md`](mutants.md).
5. **Search by behaviour.** Look for a guard by its refusal token or the
   behaviour it produces; a single keyword search misses guards. Also search
   the repo for the same mechanism already solved elsewhere (a sibling script,
   an existing helper, a recent entry under `.agents/handoffs`), and treat a
   second mechanism for one problem as a finding.
   Then check **drift**: a spec describes the code as it is. A spec is a
   README, `AGENTS.md`, a skill the repository owns, a doc of current
   behaviour, and any document the project's `AGENTS.md` names as a spec
   wherever it lives; task designs, plans, release notes, handoffs and
   history are records, and conformance fixtures
   (`shared/conformance/**/input/**`) are test input; neither is checked.
   A managed copy (a file under `.atc/governance/`, or a skill directory
   that `git grep -l -E "^managed-by: agent-traffic-control" -- "*SKILL.md"`
   lists) is checked at its canonical source where this repository holds
   it. Search the Markdown files for the repo-relative path of each file
   the diff changes, each name it renames or removes, and the narrowest
   user-facing name (command, option, field, refusal token, config key)
   whose behaviour, default or value it changes, spelled as specs write it
   (`` `tests` ``, `keep:`); a name it adds is not searched. List the files
   first (`git grep -l -F`), drop records, fixtures and managed copies from
   the list by path, then run `git grep -n -F` on the remaining files.
   Read the section of each hit whose line states what the diff changes,
   and each spec section the diff changes, at the reviewed SHA against the
   code it names. A divergence there about what the diff
   changes is a FAIL finding at the section's `file:line`: a name the
   section gives that the code lacks or spells otherwise, a fixed value
   where it states a rule, or a mechanism other than the one it describes.
   Report divergences only. Done when every such section is read.
6. **Check real state read-only.** Host evidence (scheduled tasks, stores,
   logs) is read without writing; credentials are never read.
7. **Review inline.** Delegate to a subagent only for a search the diff does
   not bound, one at most; its verdict is evidence to check, so spot-check
   its citations before relaying any of it.

## Reviewer: the verdict block

The verdict takes the shape governance `VERIFICATION.md` § Independent review
gives. Deliver it as "Every block you write" says; on session messaging or
as a subagent, you write its file
`~/.atc/reports/<task>-<sha>-review.md` yourself, with the full
40-character SHA. The file's first line is the verdict token, with no title
above it: `atc task close` reads the ledger's verdict from that line alone,
and `atc integrate <task>` takes the reviewed SHA from the newest PASS file.

- The verified line: test counts, mutant results, the last line of
  `atc test <task> --candidate`,
  read-only host evidence.
- On a PASS, when the project's adopted process lets a PASS carry an
  integration instruction, the integration instruction. Unless it carries
  `--standing`, the Owner runs it
  on the exact reviewed SHA, which approves the integration; the holder, a
  coordinator or, in a paste-only setup with no coordinator session, the user
  who counts as one, gives it to the Owner and never to the writer
  (governance `GIT_WORKFLOW.md` § Owner-run commands).
  Before writing it, run `atc integrate <task> --sha <SHA> --check --json`
  (governance `GIT_WORKFLOW.md` § Integrate). The PASS carries the instruction only when the result has no
  `refusal` and its `preflight.verdict` is `FF` or `NO_FF`; quote that verdict
  with `preflight.reason` and every entry of `warnings` in the
  verified line. A `refusal`, such as a missing `## Integration verification`
  section, leaves the PASS without an instruction: give the holder its
  `reason`, `detail` and `hint`. A `refusal` whose `hint` names a rebase (`REBASE_REQUIRED`, or `OVERLAP` or
  `CONFLICT` of an unpublished topic) still carries the instruction, with that
  refusal quoted. In a repository without managed worktrees, a
  `CHECKOUT_NOT_ON_MAIN` refusal naming the topic branch is the expected check
  result: the PASS still carries the instruction, the verified line quotes
  that refusal and every entry of `warnings`, and the writer's run
  after `switch main` assesses a dirty checkout and `FF` or `NO_FF`.

  When `main` has moved, the topic follows governance `GIT_WORKFLOW.md`
  § Integrate and § After formal review, and the integration command still names
  the reviewed SHA, for `NO_FF` and for a rebase whose review carries over
  alike. After such a rebase `atc integrate` takes the rebased tip from the
  task's branch and records it as `reviewed`, with the reviewed SHA as
  `carried_over_from`; a command naming the rebased tip integrates it as a
  direct approval and records no `carried_over_from`.

  The instruction is the verdict's last line, every value filled in:
  `atc integrate <task> --sha <SHA>`, with the task record ID, which names the
  repository, and the full 40-character reviewed SHA (governance
  `GIT_WORKFLOW.md` § Integrate, § Task and authority). The command names no
  branch, verifier or timeout. In a repository without managed worktrees, where
  the topic branch lives in the main checkout,
  `git -C <main checkout> switch main` comes before it.

  When `main` holds `policies/standing-integration.yaml`, run
  `atc integrate <task> --sha <SHA> --standing --check --json` after the
  candidate run. With no `refusal`, or with one that only names a rebase, end
  the verdict with `atc integrate <task> --sha <SHA> --standing` instead,
  unless one of these holds: a rollback would be impossible or conditional; a
  notice, a screen or a step of use changes that the Owner has not seen; a test
  is removed or weakened; the change releases something or touches what the
  project calls critical; the change comes from an outside pull request; a
  finding or an open item needs the Owner's word; or you doubt any of them.
  Then the last line is the command without `--standing`, and the verified line
  names the reason. You never run it without `--check`.

  Cleanup never rides on a PASS: it follows governance `DELIVERY.md`
  § Close-out. A conditional PASS or FAIL carries no integration
  instruction.
- Anything needing the Owner's decision (version numbers, spec semantics,
  risk limits, remote deletes) stops for the Owner.

## Reviewer: after integration

The coordinator removes the task's scratches and report files at close-out (governance `DELIVERY.md` § Close-out).

A failing verifier or gate run leaves its working directory under
`<tmp>/systmp` for inspection; it stays until a later `atc test` prunes it,
seven days after its last change.
