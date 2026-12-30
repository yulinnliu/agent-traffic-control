# Conformance fixtures

Language-neutral test cases for every tool in the contract. The conventions
every `atc` command follows (help, exit codes, output, `--json`, naming and
versions) are in `CLI.md`. A conforming
implementation, in any language, passes all of them; the Python reference
implementation under `adapters/python/` runs them as its own test suite
(`tests/test_conformance.py`).

Each case is a directory:

```text
<tool>/<case-name>/
  input/        files the tool reads: a repo skeleton, a policy file, an adapter
  args.json     command-line arguments as a JSON array
  expected/
    result.json {"exit_code": int, "output_contains": [str, ...]}, optionally "output_lacks"
                and "produced_in"
    ...         any files the tool must produce, compared after line-ending normalisation
```

The runner copies `input/` to a fresh directory, runs the tool from inside
that copy with `ATC_ROOT` unset, and
substitutes three placeholders in `args.json`: `{input}` (the copy),
`{out}` (an empty directory for produced files) and `{root}` (the checkout
holding `shared/`). Every string in `output_contains` must occur in the
combined stdout and stderr, and no string in `output_lacks` may. Every file
under `expected/` other than `result.json` must be produced at the same
relative path under `{out}`, or under `{input}` when `produced_in` is
`"input"` (a tool that writes into the tree it renders).
Cases never depend on absolute paths, the host operating system or network
access.

| Tool | Directory | Verdict vocabulary |
| --- | --- | --- |
| adapter validation | `validate-adapters/` | `all checks passed`, or one line per failure |
| policy loading | `load-policies/` | `OK <kinds>`, `PROBLEMS N found`, `schema-violation`, `preset-regrants-hard-deny`, `approval-overlaps-hard-deny`, `duplicate-glob`, `duplicate-kind`, `unresolved-token` (a `${state}/` glob passes outside the workspace policy) |
| enforcement rendering | `generate-enforcement/` | the tree form of `atc policy render` (`policy_render.py DIR [--check] [-v]`): `RENDERED N files`, `CURRENT enforcement files`, `DRIFT N files` with one line per file, `STOP POLICY_INVALID` with `unresolved-token`, plus golden files under `generated/enforcement/` and the copies |
| PreToolUse hook | `pretooluse-hook/` | a deny decision (`"permissionDecision": "deny"`) naming the rule, the refused path, the write target `the hook cannot resolve`, or `the PreToolUse hook could not decide`, or no decision (`output_lacks`); the payload is `input/payload.json`, passed as `--payload` |
| task record check | `task-records/` | `OK <dir>`, `invalid-yaml`, `schema-violation`, `id-mismatch`, `no-declaration`, `no-prefix-line`, `invalid-prefix`, `tests-none-undecided` |
| root resolution | `root-resolution/` | `STOP WORKSPACE_NOT_FOUND` outside any workspace; a directory holding only `workspace.yaml` is one (`CLI.md` § Root resolution) |

Merge preflight (`FF`, `NO_FF`, `STOP`), push check (`PUSH`, `STOP`) and
worktree identity (`CREATED`, `RESUMED`, `IDENTITY_MISMATCH`,
`IDENTITY_AMBIGUOUS`, `ALREADY_EXISTS`, `REMOVABLE`) and task records
(`atc task create` and `list`) need live git
repositories, and so does `atc sync` (prune by default, `skill_harnesses`, the
minimal `AGENTS.md`, the sync commit, the content repository, the `NO_MANIFEST`
refusal of a revision without `atc-manifest.yaml`, and the root-adapter check
that renders from the Git objects of `main`), whose cases are `tests/test_sync_prune.py`,
`tests/test_sync_commit.py` and `tests/test_manifest_content.py`. Their cases are the Python suites `tests/test_git_preflight.py`,
`tests/test_integrate_moving_main.py`, `tests/test_managed_worktree.py` and
`tests/test_task_records.py`, which build
each repository in code; a second implementation ports those suites until
fixtures with an `init.json` repository description exist here.

The host worker budget (`docs/TESTKIT.md` § Host worker budget: two runs
sharing a pool, a killed holder's tokens coming back, a stale row, the
floor and the turnstile, the wait limit, nested runs, the memory ceiling on
CI and elsewhere) needs live processes holding locks. Its cases are
`tests/test_testkit_workers.py` and `tests/test_integrate_worker_wait.py`,
which a second implementation ports. Registered work (`docs/WORKFLOW.md`
§ Sharing the host) is the same: its cases are `tests/test_host_rules.py`,
`tests/test_host_claim.py`, `tests/test_servers.py`,
`tests/test_run_command.py` and `tests/test_verification_start.py`.

Verification evidence (the report a verifier hands to `atc integrate`, the
record the adapter writes, and the reuse verdicts `REUSE` and `RUN: <reason>`)
is specified in `verification-evidence/README.md`. Writing needs a live
integration and reading needs a live repository, so its cases are the Python
suites `tests/test_git_integrate.py` and `tests/test_testkit_evidence.py`.
