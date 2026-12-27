# AGENTS.md

Bootstrap and safety guidance for this repository: the governance and routing
layer above the independent project repositories under `projects/`. Directory
layout lives in `docs/LAYOUT.md`.

## Governance bootloader

Resolve governance in this order: exact source/revision from task authority (a task record here binds this repository's `main` at task start; a SHA the Owner names counts as one); otherwise approved project/task pin; otherwise the `governance_source` recorded in `workspace.yaml`, at its latest release tag on `main` resolved once and frozen as its SHA; otherwise stop.

Then read `shared/governance/INDEX.md` and `CORE.md` from that exact same revision, followed only by routed modules. A project repository reads its own vendored copy under `.atc/governance/` instead; this checkout's location is never part of governance identity.

## Where things live

- Normative governance lives only under `shared/governance/`. Changing it routes through `GOVERNANCE_CHANGES.md`.
- Policy shapes live in `shared/policies/schemas/`; `shared/policies/examples/` are illustrations, never a project's real policy.
- A shared skill's single source is `shared/skills/<name>/SKILL.md` plus optional per-tool overlays in `adapters/<tool>.md`; `.claude/skills/`, `.agents/skills/` and `.dsh/skills/` hold managed copies rendered from them by `atc-maintain sync --root`, never edited by hand. A canonical skill never names this checkout by path or environment variable.
- `CLAUDE.md` here is what sync copies verbatim into every registered project, so it stays the `@AGENTS.md` import with one sentence, which reads correctly from any repo. Guidance belongs in this file or `docs/`.
- `scripts/` holds POSIX sh entry points that need no runtime (install and check adapters); tool implementations live under `adapters/<language>/`; the contract they implement is `shared/conformance/`, not their own tests.

## Changing this repo

- Read by default; editing this repo requires explicit task authority.
- The installed `atc` is the Owner's `uv tool install` of a release tag (`docs/WORKFLOW.md` § Installing a release), never this checkout's working tree. This checkout is still what `atc` and every session read as the workspace (records, policies, governance, skills), so it stays on `main` with no tracked modification: off `main` every `atc` command but `doctor` and `guard --uninstall` refuses, and `atc-maintain` refuses to run here.
- Authorized changes use a managed worktree under `worktrees/root/` from `atc task create --project root`; the Owner's `atc integrate <ID>` fast-forwards `main` here (`docs/WORKFLOW.md`).
- A pull request from outside enters through a task and is never merged on GitHub (`docs/WORKFLOW.md` § A pull request from outside).
- Integration, publication and deployment are separately governed actions.
- Pushes: batched (skill `atc-coordinator` step 7).
- Never aim destructive project/worktree tooling at this checkout itself. Do not run `git clean -fdx` here or recursively delete `projects/`, `worktrees/`, or `state/` from above.
- Read back changes, then validate from the topic worktree's `adapters/python/`, entered in a subshell `( cd <worktree>/adapters/python && ... )`, with the maintainer commands `uv run --locked atc-maintain`, which run only in a worktree (bare `atc` runs the installed release): `sync --root` followed by `validate` after touching a shared skill or overlay, `policies check ../../shared/policies/examples` after touching a schema or example, `policies check ../../policies` after touching the workspace hard-deny policy, `task check` after touching a task record, `release check` after touching a version pin or release notes, and `uv run --locked pytest` (reads `shared/conformance/`) after touching a tool or fixture.
- A release follows `docs/development/RELEASING.md`: `atc-maintain release prepare` writes the version pins and the notes' scaffold, and the Owner tags, installs and re-syncs after integration.

## Task records

- Task prefix: ATC
- Closed records: removed

Records live in `.atc/tasks/`; `docs/TASKS.md` specifies them and `atc task`.
Tasks here are identified by record (governance `CORE.md` § Task identity).
The working tree holds the current specification and the records of tasks
in progress; a closed task's record and design leave it at the next
`atc task create` or `release prepare`, and earlier release notes at the latter
(`docs/TASKS.md` § Closed records). Specs, code and tests cite the spec
section that states a behaviour, never a design or a task.

## Integration verification

`atc integrate` runs this verifier in its candidate checkout (governance
`GIT_WORKFLOW.md` § Integration verifier source).

- Verifier argv file: adapters/python/scripts/integration-verify.json
- Verifier timeout: 1800
  (the test budget, governance `VERIFICATION.md` § Verifier test budget)

What the verifier checks, which ranges it treats as documentation-only and
where the full suite runs: `docs/development/TESTING.md` § The workspace root's verifier.
Integrating changes nothing a host runs: the Owner tags a release and installs
it on each host with `uv tool install` from that tag (`docs/WORKFLOW.md`
§ Installing a release).
