# Verification evidence

The contract between a verifier, `atc integrate` and a project's pre-push
gate for reusing a passed candidate verification (`VERIFICATION.md` § Testing,
`GIT_WORKFLOW.md` § Integrate), and between the runs that reuse a passed
test file (§ Input evidence). Every file it defines is a UTF-8 JSON object.

## Report

The verifier may write a report to the path in `ATC_VERIFICATION_REPORT`
before it exits zero. The path lies outside the candidate checkout.

```text
schema              "atc-verification-report/3"
selector            {"name": str, "version": str}
selection           {"full": bool, "paths": [str, ...]}
stages              [{"name": str, "marker": str, "ignore": [str, ...]}, ...]
dependency_inputs   {<repo-relative path>: <sha256 hex, or "absent">, ...}
time_slack          number: the seconds of ATC_TEST_TIME_SLACK the stages ran with
inputs              {"ran_on": str, "digest": str, "excluded": [str, ...]} | null
```

- `selection` is what the verifier executed: `full` for the project's default
  suite, otherwise the test paths in the project's own order, with `/`
  separators. No tests is `{"full": false, "paths": []}`.
- `stages` lists what decides which tests a stage runs: its category
  expression (category names joined by `and`, `or` and `not`) and ignored
  paths. Worker counts, temporary directories and verbosity are
  not part of a stage.
- `dependency_inputs` holds the digest of each file that fixes the dependency
  environment, such as the lock file and the interpreter version file, by its
  path from the repository root. A project whose toolchain lives in a
  subdirectory names those files with that directory, as the workspace root
  names `adapters/python/uv.lock`. The digest is the SHA-256 of the file's
  bytes without carriage returns, so an LF and a CRLF copy have one digest. A
  report of an earlier testkit holds the digest of the raw bytes.
- `time_slack` is the slack the stages ran with, the default when the
  variable was unset (`docs/TESTKIT.md` § Time slack).
- `inputs` names the run's input set (§ Input set): `ran_on` is the commit
  the verifier ran against, `excluded` the paths of that commit's tree outside
  the input set, sorted, and `digest` the input digest of that tree with
  `excluded` left out. `null`, or a `/2` or `/1` report, records a run no
  other commit can reuse.
- Further keys (`python`, `classification`, `checks`, `durations`) are
  recorded and never compared.

## Input set

A run's inputs are the files of the commit it ran against, less the paths
the project classifies as outside every test's input: for the workspace root
the documentation-only ranges (`docs/development/TESTING.md` § The workspace
root's verifier), for a consumer its managed files and Markdown. The **input digest**
of a tree is the SHA-256 hex digest of its `git ls-tree -r -z --full-tree`
entries outside the excluded paths, each written as the string
`<mode> <blob> <path>`, the strings sorted and joined by `\n`, encoded in
UTF-8.

A reader decides that a commit has a run's inputs by computing the digest of
the commit's tree with the run's `excluded` left out and comparing it with
the run's `digest`. It needs neither the project's classification nor its
code. A path the commit adds outside the input set is not in the run's
`excluded` list, so the reader counts it as an input and the digests differ:
the comparison errs toward running the tests.

## Input evidence

A passed test file is recorded against the inputs it ran on (§ Input set),
so a later run on the same inputs takes the record in place of running the
file again (`docs/TESTKIT.md` § Input evidence).

- **Record.** `<git-common-dir>/atc/verification-evidence/inputs/<name>-<key>.json`,
  schema `atc-input-evidence/1`, written once and never changed:
  `key` (the same value as `<key>` in the file name), `identity`, `inputs`
  (the digest), `excluded` (the SHA-256 of the run's
  excluded list, which is stored once as `inputs/excluded/<hash>.json`),
  `ran_on` (the commit), `result` `PASS` and `recorded_at`. `<name>` is a
  hash of the identity and `<key>` a hash of the identity and the digest.
- **Identity.** `{"kind": "test-file", "file", "marker", "selector",
  "platform", "time_slack", "dependency_inputs"}`: the test file by its path
  from the repository's top, the category expression it ran under, and what
  else decides its outcome. The verifier argv is not part of it, so a run of
  `atc test` and a verifier's stage share records.
- **Lookup.** A reader lists the records of the identity's name and takes
  the newest whose digest equals the digest of its own commit's tree with
  that record's excluded list left out.
- **Coverage.** A record under the expression `R` serves a run under `W`
  when every test `W` selects, `R` selects too. The verifier looks for
  records under `""` (no expression), the private desktop's exclusion
  (`docs/TESTKIT.md` § Private desktop) and the stage's own expression.
- **Retention.** Every write deletes records and excluded lists older than
  14 days. A failure while reading or writing evidence never changes a
  verdict: the files run.
- **Changed identity.** A record holds the identity of the run that wrote it
  and is never rewritten. After a change to an identity field, such as another
  testkit version or another digest of a dependency file, no lookup finds it,
  the files run once and write new records, and the old one is deleted by
  age.

## Record

After `verification=PASS`, with `main` updated and read back, the adapter
writes `<git-common-dir>/atc/verification-evidence/<candidate_sha>.json`:

```text
schema               "atc-verification-evidence/3"
candidate_sha        full commit ID the verifier ran against, for audit
tree                 tree ID of that commit, for audit
clean                true: candidate HEAD unchanged and status empty after the verifier
expected_main        main before the integration
reviewed             reviewed source SHA; the rebased tip of a carried-over approval
carried_over_from    present only for a carried-over approval: the reviewed SHA it came from
verdict              "FF" | "NO_FF"
tasks                every task the integration names, as in its integrations.jsonl lines
task                 the one entry of tasks, or null when tasks holds several
authority            {"kind": "record", "task_id": str} | {"kind": "owner_words", "quote": str}
                     | {"kind": "unclassified"}, which readers accept and no adapter writes
verify_argv          the verifier argv that ran
platform             {"system": str, "machine": str}
verified_at          UTC timestamp, ISO 8601
duration_seconds     verifier wall clock
report               the report above, verbatim
reused               present only when the integration reused a candidate record in place of
                     the verifier: {"record": path, "candidate_sha": str, "verified_at": str,
                     "reused_from": {"ran_on": str, "inputs": str}}, where reused_from names
                     the run's commit and input digest; verified_at, duration_seconds and
                     report then come from that record
```

The adapter also wraps an `atc-verification-report/2` or `/1` report, the
report of a project on an earlier testkit: `/1` has no `time_slack`, and
neither has `inputs`. Such a record's `schema` is
`atc-verification-evidence/2`, the format that testkit's gate reads, and it
holds the fields above without `reused`, since no reuse takes a report
without `inputs`. The gate of a testkit that writes `/2` reports reuses it
under its own rows (`schema` `/2` or `/1`, `report.schema` `/2`, then the
commit, tree, platform, dependency, argv, selector, stage, slack and
selection rows); no reader of `/3` records does. The adapter
writes no record when the report is missing (`NO_REPORT`), is not a valid
report (`INVALID_REPORT`), or the file cannot be written
(`WRITE_FAILED`); integration succeeds regardless. A recovered integration
writes none (`RECOVERED`). The result names the record path, or `NONE` with
one of these reasons. After each write the adapter deletes records older than
14 days. Readers never write or delete.

## Reuse

A gate about to run tests for a pushed commit reads the record for that
commit, or when there is none, the newest record (by `verified_at`) that
passes the schema row and whose run's inputs equal the pushed commit's. The
input digest suffices here because the record replaces only the gate's test
stage: the gate's static checks still run. It
reuses the record in place of its test stage only when every row holds,
checked in this order. The first row that fails gives the verdict
`RUN: <reason>`; all rows holding gives `REUSE`, and the gate's line names
the run's commit (`reused_from ran_on <sha>`).

| Check | Reason |
| --- | --- |
| A record exists | `NO_RECORD` |
| It is readable JSON holding an object | `UNREADABLE` |
| `schema` is `atc-verification-evidence/3`, `report.schema` is `atc-verification-report/3` with `inputs` set, and every field the reuse checks read has its type | `SCHEMA_MISMATCH` |
| The pushed commit has the run's inputs (§ Input set) | `INPUTS_MISMATCH` |
| `clean` is `true` | `NOT_CLEAN` |
| `platform` equals the gate's platform | `PLATFORM_MISMATCH` |
| `report.dependency_inputs` equals the digests of the gate's dependency files in its checkout | `DEPENDENCY_MISMATCH` |
| `verify_argv` equals the project's verifier argv file | `ARGV_MISMATCH` |
| `report.selector` equals the gate's selector name and version | `SELECTOR_MISMATCH` |
| `report.stages` equals the gate's stages | `STAGES_MISMATCH` |
| `report.time_slack` equals the gate's time slack | `TIME_SLACK_MISMATCH` |
| `report.selection` covers the gate's own selection | `SELECTION_NOT_COVERED` |

A recorded selection covers the gate's selection when it is `full`, or when
the gate's selection is not `full` and each of its paths equals a recorded
path or lies below a recorded directory. Any failure while checking gives
`RUN: CHECK_FAILED`. Static checks run under either verdict, and the gate
prints the verdict.

When only the selection row fails and the record is the one named for the
pushed commit, the push may be a chain of integrations: one push of several
integrations, each verified on its own range. The gate follows the record's
`expected_main` to the record named for that commit, and so on, until an
`expected_main` is the commit a push range ending at the pushed commit starts
from (the remote's tip, or the merge base of a new branch). Each earlier record
must name its own commit as `candidate_sha` and hold every row above the
selection row, its inputs compared with that commit's tree. The records'
selections together then cover the gate's selection when one of them is
`full`, or when the gate's selection is not `full` and one of them covers
each of its paths. A chain
that covers gives `REUSE`, and the gate's line adds
`chain of <n> integrations from <base>`. A chain that breaks or does not cover
leaves the verdict `RUN: SELECTION_NOT_COVERED`. A record found by its inputs
alone starts no chain.

## Candidate record

`atc test ID --candidate` builds the candidate `atc integrate ID` would build and runs the
same verifier. It writes the outcome to
`<git-common-dir>/atc/verification-evidence/verify/<verdict>-<expected_main>-<reviewed>.json`.
The key holds the first 12 characters of each SHA. It names the base, the
reviewed SHA and the topology rather than the candidate SHA, because a NO_FF
merge gets a new SHA each time it is built. The record has the fields of an
integration record plus:

```text
kind                 "verify"
result               "PASS" | "FAIL"
timeout              the verifier timeout in seconds
```

A `PASS` record holds the report. A `FAIL` record, written on
`VERIFICATION_FAILED`, `VERIFICATION_TIMEOUT` or `CANDIDATE_CHANGED`, holds
`report: null` and `clean: false` and replaces the record under the same key,
so only a latest `PASS` counts. A fresh `atc integrate` whose verifier fails
writes the same `FAIL` record. No candidate record is written when a passing
run leaves no valid report, nor for a records-only range. `atc test ID --candidate` takes
the integrate command's target arguments, `--sha` included. It only
resolves the target and checks no authority, so the record names `task` and
`tasks` for audit and no check compares them. Writes are atomic, and the
14-day cutoff covers this directory too. The pre-push gate never reads it.

## Integration reuse

Within the active slot, after the pre-checks, authority and the main read-back,
`atc integrate` reads the candidate record under its own key, or when there is
none, the newest passed `verify` record (by `verified_at`) with a valid report
that ran on the candidate tree itself. The candidate tree is the reviewed
tree for FF and the `git merge-tree --write-tree` result for NO_FF. A reuse
stands in for the whole verifier, whose lint and reference rows read the
paths outside the input set as well, so it needs the record's own tree; a
candidate that differs only outside the input set runs the verifier, whose
test stages then reuse each file by its inputs (§ Input evidence).
It reuses the record in place of running the verifier only when every row
holds, checked in this order. The first row that fails gives the reason, and
the verifier runs.

| Check | Reason |
| --- | --- |
| A record exists | `NO_RECORD` |
| It is readable JSON holding an object | `UNREADABLE` |
| `schema` is `atc-verification-evidence/3`, `kind` is `verify`, and every field the checks read has its type | `SCHEMA_MISMATCH` |
| `result` is `PASS` | `NOT_PASS` |
| `report` is a valid report | `SCHEMA_MISMATCH` |
| `clean` is `true` | `NOT_CLEAN` |
| The candidate tree has the run's inputs (§ Input set); a report without `inputs` never does | `INPUTS_MISMATCH` |
| `tree` equals the candidate tree | `TREE_MISMATCH` |
| `verify_argv` equals the resolved verifier argv | `ARGV_MISMATCH` |
| `timeout` equals the resolved timeout | `TIMEOUT_MISMATCH` |
| `platform` equals the integrating host's platform | `PLATFORM_MISMATCH` |
| Each digest in `report.dependency_inputs` is the one of that file as a checkout of the candidate tree writes it, without carriage returns or of the raw bytes; `absent` for a missing one | `DEPENDENCY_MISMATCH` |
| When the candidate tree holds `vendor/atc-testkit.json`, `report.selector.version` equals its version | `SELECTOR_MISMATCH` |
| `report.time_slack` equals the integrating process's time slack | `TIME_SLACK_MISMATCH` |

On reuse an FF integration builds no candidate worktree. A NO_FF integration
builds the merge and stops with `CANDIDATE_CHANGED` when its tree differs
from the candidate tree the check compared. The integration record then carries `reused`. Its
`integrations.jsonl` line carries `verification_evidence`, which is the same
note, or `null` when the verifier ran. The result reports
`verification_reuse`, which is `REUSED` or the reason, and on reuse
`verification_reused`, the record path. The progress line on stderr reads
`verify: candidate <sha> REUSED <path> (verified <at>)` or
`verify: candidate <sha> RUN (evidence: <reason>) ...`.

`atc integrate --check` runs the same checks against the slot-free main tip
it reads, writes nothing, and reports the outcome as `verification_reuse`
in its JSON object and `reuse=<value>` at the end of its `CHECK` line:
`REUSED`, the reason the verifier would run, or `RECORDS_ONLY` for a
records-only range, which runs the record check. It computes the time slack
in its own process, so a run from another environment can differ.
