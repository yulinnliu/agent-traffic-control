# Glossary

Terms as the rules in `shared/governance/` use them. The air-traffic words
are a reading aid for humans; the rules themselves use the literal terms.

**Task authority.** The person or delegating process whose latest explicit
instruction defines the task. Authority is evaluated at the time of action; a
later instruction narrows or revokes an earlier grant immediately.

**Capability versus authority.** Having a credential or a tool is capability.
Being allowed to use it for this action is authority. An action needs both,
plus governance and project policy that permit it. In tower terms: a clearance.

**Effective authority.** The intersection of what the task grants, what
governance allows and what the project's own policy allows. The strictest
layer wins.

**Governance source and revision.** The repository holding the rules, and the
exact commit of it bound to a task before its first mutation. Resolved by
authority, never chosen for convenience, and never mixed across modules.

**Workspace map.** `workspace.yaml`: the machine-local file resolving a
logical project name to its repository, worktree and state directories.
The `atc` command finds it in the working directory or the
nearest directory above it; `--root` and `ATC_ROOT` are optional overrides. Project
repositories never need to know where it is.

**Persistent state.** A project's accumulated data under `state/`, produced
by running the project and often impossible to regenerate. Valuable data,
never a cache.

**Bound branch.** The one topic branch a task writes to, fixed before the
first mutation and reported in delivery.

**Writer ownership.** The right to mutate a bound branch. One active writer at
a time; transfer is explicit and carries no publication, integration or
deployment authority. One aircraft per runway.

**Worktree identity.** `<harness>+<ID>` as directory and branch name, plus
`<harness>:<ID>` as the git worktree lock reason. Any tool reads it from
git; a mismatch stops the resume.

**Owner.** The person who holds a task's authority. Only the Owner approves an
integration, by running its command, or beforehand for kinds of work
(governance `GIT_WORKFLOW.md` § Standing authorization).

**Harness.** The agent tool a session runs in, such as Claude Code or Codex.
A task's worktree and branch names carry it as `claude`, `codex` or `dsh`.

**Subagent.** An agent spawned by a session inside the same harness. Not a
writer: it inherits the parent's bound branch and authority, never publishes,
and its output is the parent's intermediate result, not a handoff.

**Handoff.** Work changing hands. *Session handoff* is a note for whichever
session resumes on the same machine; it is local and never committed.
*Delivery* is the governed form, see below. Git outranks any handoff
narrative.

**Revision Delivery.** A formal handoff of an authoritative git revision:
task, repository, base SHA, branch, target SHA, scope, validation, risks and
authority used. Once declared, the published ref is frozen.

**Step report.** What the writer hands over at the end of a step: the exact
commit, the test results and what is open. `atc task report` writes it under
`~/.atc/reports/`, and the review starts from it.

**Frozen.** Of a commit: no longer amended, squashed or rebased, so a
correction is a new commit on top. A step report sent for review freezes its
commits until the verdict: a FAIL opens them again, a PASS keeps them frozen.
Publication freezes a commit too (governance `GIT_WORKFLOW.md` § Before formal
review).

**WIP checkpoint.** A labelled non-final git-ref handoff of unfinished work.
Not a Revision Delivery; the receiver rechecks the ref before touching it.

**Change-set handoff.** Delivery for an executor without a materialised
checkout, carrying the change as a set rather than a ref.

**Candidate.** The commit `main` would get from integrating a reviewed one,
checked out in a worktree of its own. `main` moves to it only after its check
passes.

**Verifier.** The command a project names under `## Integration verification`
in its `AGENTS.md`. It decides whether a candidate passes.

**Scratch.** A disposable directory outside the repository for a test run or
an exported tree, registered to its task. `atc task close` deletes it.

**FF, NO_FF, STOP.** The three integration verdicts: fast-forward, merge
commit, or stop because the mainline moved or conflicts appeared.

**Hard deny.** A capability, path or command an agent must be technically
unable to use. A preset can never grant it back; a conforming loader rejects
the attempt.

**Approval required.** An action that is allowed, but only after a human
says yes for this instance.

**Permission preset.** A named additive grant set over an implicit deny-all,
mapped by each harness adapter to its own mechanism.

**Escalation gate.** The rule classifying a delegated change LOW (ready for a
human fast-forward) or HIGH (independent review first) from the changed
paths and the first review's severity.

**Canonical skill.** The single source of a skill under `shared/skills/`,
with optional per-tool overlays in `adapters/<tool>.md` beside it.
**Adapter** (skill). The managed copy under `.claude/`, `.agents/` or `.dsh/`
rendered from the canonical skill: its name, description, body and this
tool's overlay, plus the ownership fields. It is complete on its own and
never points back at the checkout. **Adapter** (language). A tool
implementation such as `adapters/python/`.

**Vendored governance.** A repository's own copy of `shared/governance/`
under `.atc/governance/`, byte-equal to the revision recorded in
`.atc/atc.lock`.

**ATC lock.** `.atc/atc.lock`, the TOML record of which ATC revision a
repository's synced files come from: `version`, `source` and `revision`. Its
source and revision are the repository's governance identity.

**Bootloader.** `.atc/README.md`, the entry a project's `AGENTS.md` pointer
line sends every session to: how the governance revision is resolved and
which modules to read first.

**managed-by.** The frontmatter marker proving a rendered skill copy was
installed by this layer and may be re-synchronised. It is needed where a
directory also holds project-owned files: the skill directories under
`.claude/`, `.agents/` and `.dsh/`. A file there without it is project-owned
and never rewritten. The files sync writes under `.atc/` are sync output by
their path and carry no marker. The value is `agent-traffic-control`. There is no per-file
format version: a managed file is either byte-equal to the current render or
stale, and sync re-renders it.

**Baseline adoption.** A canonical skill every registered project must carry
adapters for.

**Conformance fixture.** A language-neutral test case under
`shared/conformance/` with inputs and expected results that any tool
implementation must satisfy.

**Friction.** A recurring workspace or governance failure that could affect
an unrelated future task, logged as evidence. Ordinary bugs are not friction.

**Truth order.** When sources disagree: runtime evidence, then git and files,
then frozen design records, then handoff notes, then a tool's private memory.
