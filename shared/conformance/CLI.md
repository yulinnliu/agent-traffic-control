# CLI conventions

The rules every `atc` command follows, in any implementation. The Python
reference implementation checks them in `adapters/python/tests/test_cli_conventions.py`.

## Root resolution

The workspace directory a command acts on is, in order: `--root DIR`,
`$ATC_ROOT`, else the nearest parent of the working directory (itself
included) that holds `workspace.yaml`. Nothing else is required of it, and
there is no fallback: with none of the three, a command stops with
`STOP WORKSPACE_NOT_FOUND`, except `init`, which creates the workspace in the
working directory, `doctor`, which reports on it, `guard --uninstall`, which
reads none, and `--help`.
`--root` is one global flag and may stand before or after the command
(`atc --root DIR doctor` and `atc doctor --root DIR` are the same call);
everything after a `--` belongs to the command, and `atc test` and `atc sync`
take the global `--root DIR` only before the command.

`atc-maintain` acts on the ATC checkout that holds the working directory, which
in a linked worktree has no `workspace.yaml`; `atc-maintain sync --root`
renders it. A command that names a repository takes `--project`, resolved in
that root's `workspace.yaml`; `root` names the governance repository: its
`governance_checkout`, else the workspace directory.

## Canonical checkout guard

When the workspace directory a command acts on is itself the governance
checkout (`workspace.yaml` names `governance_checkout: .`, or the directory
is a Git top level holding `atc-manifest.yaml`) and a canonical
checkout (no linked worktree), every command but `doctor`,
`guard --uninstall`, `--help` and `--version` stops with `STOP CHECKOUT_NOT_ON_MAIN` while that
checkout is off `main`, stops with `ERROR CHECKOUT_UNREADABLE` when its Git
state cannot be read, and warns with `WARNING CHECKOUT_DIRTY` while it has
tracked modifications: `atc` and every session read it as the workspace.
`atc-maintain` stops with `ERROR CHECKOUT_CANONICAL` when the checkout
it would act on, or the one it runs from, is the canonical one, or when it is
not an editable install of an ATC checkout (the installed `atc`). A module
the installed `atc` lacks stops the command with `ERROR MISSING_DEPENDENCY`
and the reinstall command.

## Release pin

An `atc` installed from a release tag, whose `direct_url.json` (PEP 610)
records the installed commit, or from PyPI, whose version names the tag
`v<version>` in the content repository, stops a task-flow command
(`task create|update|resume|report|close`, `test` without `--timings` or
`--private`, `policy render`, `integrate`, `push`, with or without `--check`) on a registered
project whose `.atc/atc.lock` does not pin that release's commit, with
`STOP RELEASE_MISMATCH` and a hint: `atc sync <project>`, which then targets
the installed release and moves the pin to it even when no synced file
changes, when the pin is behind it or missing; the Owner's `uv tool install`
of the pinned release when the pin is ahead of it. The
workspace root is never compared, and an install that records no commit
(an editable development install) compares nothing (`docs/WORKFLOW.md`
§ Installing a release). `atc run` and `atc host` compare nothing: they read
no project contract.

## Command groups

| Group | Commands |
| --- | --- |
| Task lifecycle | `task` (`create`, `update`, `list`, `resume`, `report`, `close`, `cost`), `test`, `run`, `policy` (`render`), `integrate`, `push` |
| Workspace | `init`, `add`, `remove`, `sync`, `doctor`, `host`, `standing`, `guard`, `checkout`, `scratch` (`list`, `clean`), `hook` |

`atc hook` is the command a PreToolUse hook entry runs: it reads no
workspace, so it runs before root resolution and the canonical checkout
guard.

`atc --help` lists them by group, one line each; `atc --version` prints the
`atc` and `atc-testkit` versions. The maintainer commands (`atc-maintain sync
--root`, `validate`, `policies`, `task check`, `guard`, `release`) run from an
ATC worktree and are not part of `atc`.

## Help

`atc <command> [<subcommand>] --help` prints, in this order:

1. the usage line;
2. one sentence saying what the command does;
3. at most a short paragraph on what it reads and writes;
4. every subcommand with a one-line summary, or every option and positional
   with help text;
5. `Exit:` with the codes the command uses, as § Exit codes defines them;
6. `See:` with the document and section that specify the command.

Implementation detail, CI notes and dependencies stay out of help. A value an
option takes is named by its type in capitals:

| Metavar | Value |
| --- | --- |
| `NAME`, `NAME,...` | a project's or a skill's name; several, with commas |
| `ID` | a task ID |
| `SHA` | a commit: full, or a unique prefix where the help says so |
| `DIR`, `FILE` | a directory, a file |
| `DATE` | a UTC date or time, `YYYY-MM-DD` or longer |
| `HH:MM` | a local time of day, the next one |
| `PORT` | a TCP port of this host, 1 to 65535 |
| `GIB` | a size in GiB, above 0, one decimal at most |
| `N` | a whole number from 1 |
| `TEXT` | free text |
| `TITLE` | a task's title |
| `TEST`, `PYTEST_ARG` | a test path, an argument for pytest |
| `COMMAND` | a subcommand, or a command to run |
| `MAP` | a `workspace.yaml` |
| `URL`, `OWNER/REPO` | as named |

An option with fixed choices shows the choices instead.

An argument error prints the usage line and the error, and a `hint:` line when
another command does what the call asked for or has a name close to the
mistyped one, and exits 2.

## Exit codes

| Exit | Name | Meaning |
| --- | --- | --- |
| 0 | OK | Done; a check found nothing; or a verdict was printed (`integrate --check` CHECK FF or CHECK NO_FF) |
| 1 | STOP | A valid call was refused by the state it found, before it changed anything; or a check or validation found problems or drift |
| 2 | ERROR | A usage error, invalid input, or a Git or runtime fault |
| 3 | PARTIAL | Stopped after the action began: `integrate` and `test ID --candidate` after their candidate exists, a wait for the host's test workers (`WORKER_WAIT_TIMEOUT`) or for the verification's own start (`VERIFIER_TURN_TIMEOUT`) past its limit included, the second before the candidate exists, `task close` and `scratch clean` after an item was deleted, `sync` after it changed a project or the workspace's own adapters, `push` after it pushed a repository, `add` after its clone or sync commit, `guard --install` after it wrote the baseline, `guard --uninstall` after it wrote one of the two settings files |
| 8 | GUARD | An `atc-testkit` guard refused (`docs/TESTKIT.md`) |
| 9 | REFUSED | `atc-testkit` refused before its run |
| 124 | TIMEOUT | The run hit its time limit, its wait for host test workers passed its limit (`WORKER_WAIT_TIMEOUT`, `docs/TESTKIT.md` § Host worker budget), or a stage stalled (`STALL`, `docs/TESTKIT.md` § Running and logging) |
| 130 | INTERRUPTED | The run was interrupted |

`sync`, `push`, `add`, `guard --install` and `guard --uninstall` exit 3 in
place of 1 and 2 once the action row 3 names for them has happened. A registered scratch is no change of a project or a setting:
`atc test ID --sha` and `atc checkout --no-git` keep their codes after one.
`atc test ID` exits with pytest's own code (0 to 5), which is why the
`atc-testkit` refusals take 8 and 9; `atc test --private` exits with its
command's code, and so does `atc run`, whose own refusals come before the
command starts: the `END` line on stderr says that a code is the command's. Codes 4 to 7 are reserved. The first stderr line of a refusal
is `STOP <TOKEN>: <detail>` for 1 and 3 and `ERROR <TOKEN> <detail>` for 2. For
an `atc-testkit` refusal it is `STOP <TOKEN>: <detail>` when the command prints
it, as `integrate`, `test ID --candidate`, `task`, `checkout` and `scratch` do, and
`<TOKEN> <detail>` when the test run that `test ID` started prints it. A `STOP` or `ERROR` line is
followed by `hint: <concrete fix>`; `atc integrate` adds the lines of
governance `GIT_WORKFLOW.md` § Command results. What that test run prints has no
`hint:` line: a refusal names its fix, where it knows one, in the detail, and
`STOP LINT_FAILED` stands below the failed hooks' findings.

`sync` and `push` over several projects go on past a project's own stop, print it
as `STOP` or `ERROR`, the word its token has when that project is named, and exit
with the highest code of these stops, or 3 as above. Apart from that:

- Without names, a project whose folder is missing sets no code: `sync` prints
  its `NOT_INITIALIZED` line, `push` prints `SKIPPED` with a `WARNING`.
- A named project whose repository no command can work in, a missing folder
  included, refuses the whole call before any project is handled.
- A `RUNTIME` fault ends a `sync` at the project it met, and the later ones are not reached.
- `task list --all` only reads: a repository it cannot read gives a `WARNING`
  with the token and leaves the exit code 0.

## Output

A success prints one verdict line; `-v` adds the detail lines, and detail that
is long sits in a log file whose path the command prints. A `STOP` or `ERROR`
line on stderr is followed by `hint: <concrete fix>`, but for those of a test run
(§ Exit codes). A command in a line `atc`
prints ends at the end of the line, at a punctuation mark or before `again`, so
it can be copied; what it is for stands before it. Every command that
prints a verdict or a report takes `--json` and then prints one JSON object on
stdout:

```json
{"command": "atc task close", "verdict": "CLOSED", "exit_code": 0, "hint": null, "...": "the command's own fields"}
```

- `command` is `atc <command>` plus the subcommand.
- `verdict` is the command's verdict token; a command without one gives the
  exit code's name. Beside a `refusal` it is `refusal.verdict`, the exit
  code's name: `STOP` for 1, `ERROR` for 2, `PARTIAL` for 3, `REFUSED` for 9.
- `hint` is the next step as text, for a refusal the concrete fix, or `null`.
- A result that is a list sits under a named key (`tasks`, `scratches`,
  `items`).

Human lines stay on stderr, and `--json` never changes the exit code. A usage
error is always text. A command that asks a question asks it on stderr under
`--json` and reads the answer from stdin; `atc remove`, `atc push --all` and
`atc guard --reset` take `--yes` in place of the answer. `atc guard --reset
--json` asks none, and writes only with `--yes`. A command that goes on past a refused item says on
that item why it was refused.

These commands take no `--json`:

| Command | Why |
| --- | --- |
| `atc hook` | it speaks the protocol of the harness that calls it |
| `atc test`, except with `--candidate` or `--timings` | a run leaves its evidence record and its log for machines; `--private` passes its command's output through |
| `atc run` | it passes its command's output through; `run/host.jsonl` keeps the figures |

## JSON fields

The promise of § Versions and compatibility covers `command`, `verdict`,
`exit_code` and `hint` of every result, `refusal.verdict`, `refusal.reason`,
`refusal.detail` and `refusal.hint` of every refusal, and the fields of this
table. `a[].b` is the field `b` of each element of the list `a`. A listed
field is there whenever its row applies, `null` when it has no value. A
refusal can come before a command knows its fields and then lacks them.

| Result | Fields |
| --- | --- |
| `task create` | `task_id`, `worktree` |
| `task update` | `task_id`, `changed` |
| `task list` | `tasks[].project`, `tasks[].task_id`, `tasks[].status`, `tasks[].branch`, `tasks[].title`, `tasks[].tests`, `tasks[].conflict`, `overlaps[].project`, `overlaps[].task_ids`, `overlaps[].files`, `warnings` |
| `task resume` | `task_id`, `worktree`, `behind_main` |
| `task report` | `path`, `check_verdict`, `check_reason`, `warnings` |
| `task close` | `task_id`, `check`, `items[].verdict`, `items[].path`, `items[].detail`, `left` |
| `task close`, without `--check` | `left.worktree`, `left.branch`, `left.scratches`, `left.runs`, `left.reports`, `left.unregistered` |
| `task cost` | `tasks[].task_id`, `tasks[].total`, `tasks[].signals` |
| `policy render` | `files` |
| `policy render`, refused with `POLICY_INVALID` | `problems` |
| `integrate`, integrated or `RECOVERED` | `project`, `check`, `task_id`, `task_ids`, `reviewed_sha`, `main_before`, `main_after`, `candidate_sha`, `verification`, `warnings` |
| `integrate`, refused after its verifier ran | `verification`, `log` |
| `integrate --check`, it would proceed | `project`, `check`, `task_id`, `task_ids`, `reviewed_sha`, `preflight.verdict`, `preflight.reason`, `preflight.detail`, `verification_reuse`, `warnings` |
| `integrate` or `test --candidate`, the review carried over | `carried_over.carried_over_from`, `carried_over.main_between` |
| `test --candidate`, a candidate was verified | `project`, `task_id`, `task_ids`, `reviewed_sha`, `preflight.verdict`, `preflight.reason`, `preflight.detail`, `candidate_sha`, `verification`, `log`, `warnings` |
| `push` | `repositories[].project`, `repositories[].repo`, `repositories[].verdict`, `repositories[].commit_count`, `repositories[].main_tip` |
| `push`, a refused or skipped repository | `repositories[].reason`, `repositories[].detail`, `repositories[].hint` |
| `init` | `workspace`, `governance_source`, `install` |
| `add` | `project`, `repo`, `worktrees`, `state` |
| `add`, refused with `PROJECT_PROBLEMS` | `problems` |
| `remove` | `project`, `drops`, `removes`, `keeps` |
| `sync` | `check`, `changed`, `target.revision`, `target.tag`, `checkouts[].project`, `checkouts[].repo` |
| `sync --check` | `problems` |
| `sync`, a checkout with changes | `checkouts[].items[].action`, `checkouts[].items[].path` |
| `sync`, a committed checkout | `checkouts[].commit` |
| `sync`, a stopped checkout | `checkouts[].stops[].verdict`, `checkouts[].stops[].reason`, `checkouts[].stops[].detail`, `checkouts[].stops[].hint` |
| `sync`, an absent checkout | `checkouts[].status` |
| `doctor` | `error_count`, `warning_count`, `note_count`, `not_initialized_count`, `checks[].name`, `checks[].status`, `checks[].detail` |
| `standing` | `stopped`, `projects[].project`, `projects[].kinds`, `projects[].detail` |
| `guard` | `entries`, `baseline.status`, `table.composes` |
| `guard --install` | `baseline_path`, `settings` |
| `guard --reset` | `drops_rules`, `drops_write_roots`, `adds_write_roots` |
| `guard --uninstall` | `settings`, `keeps` |
| `checkout` | `project`, `commit`, `tree`, `task_id` |
| `scratch list` | `scratches[].project`, `scratches[].path`, `scratches[].tree`, `scratches[].created_utc`, `scratches[].task_id`, `scratches[].commit`, `scratches[].size` |
| `scratch clean` | `task_id`, `items[].verdict`, `items[].path`, `items[].detail` |

`verification` is `PASS`, `FAIL` (the verifier or the record check failed,
timed out or changed the candidate) or `NOT_RUN`. `check_verdict` is how the
check of `task report` ended, `CHECK`, `STOP` or `ERROR`, and `check_reason`
its token, `null` for `CHECK`; both are `null` where no check ran.

The text of `problems[]`, `warnings[]`, `keeps[]`, `drops[]`,
`tasks[].signals`, `items[].detail`, `checks[].name`, `checks[].detail`,
`projects[].detail`, `hint` and `refusal.detail` is free; a token that starts
it is not.

Every other field is a diagnostic: a person or this repository's own tools
read it, and any version may change it. Among them:

| Result | Left out | Why |
| --- | --- | --- |
| `doctor` | `worker_pool`, `host`, `memory`, `leftovers`, `checks[].follows` | readings of the host, whose checks carry their conclusion |
| `host` | `running`, `waiting`, `first`, `pace` | readings of the host |
| `test --timings` | `groups` | figures for a person |
| `task cost`, `task close` | `tasks[].roles`, `mean`, `cost`, `cost_lines` | the lines of the cost store as stored, and figures from them |
| `task close` | `counts` | counts of `items` |
| `task list -v`, `task report` | `tasks[].worktree_state`, `findings`, `check_line`, `test_lines` | detail lines |
| `integrate`, `test --candidate` | `resolved`, `preflight.evidence`, `push`, `authority`, `records_only`, `reason`, the candidate's parents and message, the paths of records, the recovery fields | how the verdict came about |
| `sync` | `target.named`, `target.stops`, `checkouts[].summary`, `checkouts[].items[].detail`, `checkouts[].items[].hint` | text, or a repeat of `refusal` |
| `guard` | `settings` of the check, `table` and `baseline` but the two fields above, `write_roots`, `retained`, `inputs`, `against` | the table's sources |
| `guard`, `guard --install` | `working_directory`, `environment` | the working directory setting of Claude Code's file |
| `guard`, `guard --install`, `guard --uninstall` | `codex_trust`, `moved_hooks` | read from Codex's own files, whose format Codex may change |
| `scratch list` | `scratches[].source` | the checkout a tree was copied from |

## Tokens

The promise of § Versions and compatibility covers these tokens of `atc`: none
is renamed or removed before 2.0, and a later version may add some. The line
that prints a token says what it met and, for a refusal, the fix; the document
that specifies a command says when it refuses. Tokens that `atc-testkit` gives
(`docs/TESTKIT.md`, `docs/ATC_HOME.md`), also where `atc` prints them, follow
its own version, and those of `atc-maintain` follow none.

| Where | Tokens |
| --- | --- |
| Names of exit codes | `OK`, `STOP`, `ERROR`, `PARTIAL`, `GUARD`, `REFUSED`, `TIMEOUT`, `INTERRUPTED` |
| Verdicts of a command or of one item | `ABSENT`, `ADDED`, `CHECK`, `CHECKOUT`, `CLEAN`, `CLOSED`, `CONSENT`, `CREATED`, `CURRENT`, `DELETE`, `DELETED`, `INITIALIZED`, `INSTALLED`, `KEPT`, `PUSHED`, `READY`, `RECOVERED`, `REMOVED`, `RENDERED`, `RESET`, `RESUMED`, `SKIPPED`, `UNINSTALLED`, `UPDATED`, `WROTE` |
| Any command: the workspace, the project, the task, the commit | `AMBIGUOUS_SHA`, `CHECKOUT_DIRTY`, `CHECKOUT_NOT_ON_MAIN`, `CHECKOUT_UNREADABLE`, `DECLINED`, `GIT_FAILED`, `GOVERNANCE_CHECKOUT_INVALID`, `ITEM_REFUSED`, `MAP_INVALID`, `MISSING_DEPENDENCY`, `NOT_A_REPOSITORY`, `NOT_INITIALIZED`, `NOT_ON_MAIN`, `NO_BRANCH`, `NO_MAIN`, `NO_WORKTREE`, `PROJECT_MISMATCH`, `RECORD_INVALID`, `RELEASE_MISMATCH`, `RUNTIME`, `SHA_INVALID`, `SHA_NOT_FOUND`, `TASK_INVALID`, `UNKNOWN_PROJECT`, `UNKNOWN_TASK`, `WORKSPACE_NOT_FOUND`, `WORKTREE_DIRTY`, `WRITE_FAILED` |
| `init`, `add`, `remove` | `CLONE_FAILED`, `GOVERNANCE_SOURCE_INVALID`, `GOVERNANCE_SOURCE_UNKNOWN`, `NOT_ADDED`, `PROJECTS_REGISTERED`, `PROJECT_EXISTS`, `PROJECT_NAME_INVALID`, `PROJECT_NAME_RESERVED`, `PROJECT_PROBLEMS`, `SKILL_UNKNOWN`, `URL_INVALID`, `WORKSPACE_EXISTS`, `WORKTREES_PRESENT` |
| `sync`, and the content it reads | `CHECKOUTS_STOPPED`, `CONTENT_CACHE_MISSING`, `CONTENT_FETCH_FAILED`, `CONTENT_SOURCE_UNKNOWN`, `DRIFT`, `EXPORT_FAILED`, `GIT_IDENTITY_MISSING`, `GOVERNANCE_CHECKOUT_UNSET`, `IGNORED_OUTPUT`, `INTEGRATION_BUSY`, `MANIFEST_INVALID`, `MANIFEST_SOURCE_MISSING`, `MANIFEST_TOO_NEW`, `NO_MANIFEST`, `NO_RELEASE_TAG`, `RELEASE_NOT_ON_MAIN`, `ROOT_ADAPTER_DRIFT`, `TESTKIT_CONTRACT_FAILED`, `UNMANAGED_CHANGE` |
| `task` | `ALREADY_EXISTS`, `ARCHIVE_MISMATCH`, `CANDIDATE_IN_USE`, `CANDIDATE_LEFTOVER`, `COST_STORE`, `FILE_INVALID`, `FILE_UNREADABLE`, `HARNESS_UNKNOWN`, `IDENTITY_AMBIGUOUS`, `IDENTITY_MISMATCH`, `NOTHING_TO_UPDATE`, `NOT_INTEGRATED`, `NOT_MERGED`, `NO_COST_RECORD`, `NO_DECLARATION`, `NO_GOVERNANCE_BINDING`, `PATH_UNSAFE`, `PERMISSION_DENIED`, `RECORD_DIRTY`, `REPORT_EXISTS`, `REPORT_TOO_LONG`, `TASK_IDS_EXHAUSTED`, `TESTS_NONE_UNDECIDED`, `TESTS_UNAVAILABLE`, `UNSUPPORTED_ENVIRONMENT` |
| Signals of `task cost` | `CONTEXT`, `HIGH`, `REWRITE`, `SIGNAL` |
| `test`, `checkout` | `NOT_ON_TASK`, `NO_TESTKIT`, `NO_TESTS`, `PATH_OCCUPIED`, `REMOVE_FAILED`, `SYNC_FAILED`, `TEST_PATH_NOT_FOUND` |
| `run`, `host`, and a verification's start | `COMMAND_NOT_FOUND`, `HOST_NESTED`, `HOST_SERVER_NOT_FOUND`, `HOST_TOO_LATE`, `HOST_WAIT_TIMEOUT` |
| `integrate`, `test --candidate`: refusals | `AUTHORITY_REFERENCE_REFUSED`, `BRANCH_AMBIGUOUS`, `CANDIDATE_CHANGED`, `CANDIDATE_MERGE_FAILED`, `CANDIDATE_NOT_CREATED`, `CANDIDATE_REF_FAILED`, `CARRY_OVER_REFUSED`, `CONFLICT`, `FETCH_FAILED`, `LEDGER_WRITE_FAILED`, `MAIN_BEHIND_ORIGIN`, `MAIN_DIVERGED_FROM_ORIGIN`, `NO_BRANCH_AT_REVIEWED`, `NOT_PREAUTHORIZED`, `NOT_VERIFIED`, `NO_PASS_REVIEW`, `NO_REVIEWED_SHA`, `OVERLAP`, `REBASE_REQUIRED`, `RECOVERY_REQUIRED`, `REF_DRIFT`, `REPO_LINKED_WORKTREE`, `REVIEW_REWRITTEN`, `STANDING_STOPPED`, `TASK_AUTHORITY_CHANGED`, `TASK_BRANCH_MISMATCH`, `TASK_ID_TAKEN`, `TASK_NOT_FOUND`, `UNREVIEWED_COMMITS`, `VERIFICATION_FAILED`, `VERIFICATION_SECTION_MISSING`, `VERIFICATION_TIMEOUT`, `VERIFIER_ARGV_INVALID`, `VERIFIER_NOT_FOUND`, `VERIFIER_NOT_STARTED`, `VERIFIER_TURN_TIMEOUT`, `VERIFY_TIMEOUT_INVALID`, `WORKER_WAIT_TIMEOUT` |
| `integrate`, `test --candidate`: outcomes and their reasons | `ALREADY_MERGED`, `CANDIDATE_ALREADY_ON_MAIN`, `COMPATIBLE`, `CONSISTENT`, `DIFF_CHECK`, `FAIL`, `FAST_FORWARD`, `FF`, `NOT_RUN`, `NO_FF`, `PASS`, `PRESENT`, `RECORDS_ONLY`, `REQUIRES_MANUAL_RECONCILIATION`, `REUSED`, `WRITTEN` |
| Why evidence was not reused | `ARGV_MISMATCH`, `DEPENDENCY_MISMATCH`, `INPUTS_MISMATCH`, `INVALID_REPORT`, `NOT_CLEAN`, `NOT_PASS`, `NO_RECORD`, `NO_REPORT`, `PLATFORM_MISMATCH`, `REPORT_SCHEMA_UNSUPPORTED`, `SCHEMA_MISMATCH`, `SELECTOR_MISMATCH`, `TIMEOUT_MISMATCH`, `TIME_SLACK_MISMATCH`, `TREE_MISMATCH`, `UNREADABLE` |
| `push` | `GATE_FAILED`, `NO_ORIGIN_MAIN`, `PUSH`, `PUSH_FAILED`, `PUSH_LISTED`, `REMOTE_MISMATCH`, `UNRECORDED_COMMITS` |
| `guard`, the hook, `policy render` | `ALTERNATES_PRESENT`, `BASELINE_INVALID`, `BASELINE_MISSING`, `COMPOSE_BUSY`, `COMPOSE_FAILED`, `COMPOSE_TIMEOUT`, `ENTRY_MISSING`, `ENTRY_OUTDATED`, `INSTALL_FAILED`, `MAIN_UNREADABLE`, `NO_POLICY`, `POLICY_INVALID`, `POLICY_TOO_LARGE`, `REPLACE_REFS_PRESENT`, `ROOT_POLICY`, `SETTINGS_INVALID`, `USAGE` |
| `doctor` | `ATC_BEHIND_MAIN`, `ATC_BEHIND_RELEASE`, `ATC_BELOW_MIN`, `ATC_ENV_IN_USE`, `ATC_SKEW_UNKNOWN`, `NOTE`, `NOT_READY`, `WARN` |
| The worktree audit of `task list -v` | `KEEP`, `MAIN_CHECKOUT`, `NOT_A_WORKTREE`, `REMOVABLE`, `SAFE_TO_REMOVE` |
| First words of a line beside the verdict | `END`, `FAILED`, `PACE`, `PROBLEM`, `START`, `STEP`, `WAIT`, `WARNING` |

## Flags and names

- `--check` rehearses the command's write: it writes nothing, takes no lock and
  builds no candidate, and answers whether the gate would pass: exit 0 when
  it would (the files are current, or the integration would proceed), 1 when
  it would not, each reason on its own line. One gate is left out: `atc
  integrate ID --check` without a PASS review checks the branch's tip, exits as
  the check of that tip does and prints a `WARNING` starting `NO_PASS_REVIEW`,
  while `atc integrate ID` stops with that token. With `--standing --check` the
  two conditions on the review, its verdict and its last line, are left out in
  the same way when there is no review or the newest one names another SHA;
  every other condition is checked.
- `--project NAME` names a project. Five commands take it by position instead:
  `atc sync [NAME...]`, where none means every registered project, `atc push
  NAME...`, `atc add NAME`, `atc remove NAME` and `atc checkout NAME SHA`. Every
  other positional is a task ID, but for the title of `atc task create` and the
  tests and arguments after `atc test ID`.
- `atc task close` is the task-lifecycle step that cleans one integrated task;
  `task close --check` lists what it would delete, skip and refuse. `atc
  scratch clean ID` deletes a task's scratches; `sync` prunes orphaned managed
  adapters on every run.
- `sync` is the one command that converges projects' ATC-owned files.

## Versions and compatibility

`atc` (the Python adapter, `adapters/python/pyproject.toml`) and
`atc-testkit` (`adapters/python/atc-testkit/`) carry separate versions. A
GitHub Release is named for the `atc` version (tag `v<version>`), and its
notes give the `atc-testkit` version released with it, every breaking change
and every changed governance or skill rule.

From 1.0.0 on `atc` follows Semantic Versioning: a breaking change lands only
in a major version, an addition in a minor one, and a patch version only
fixes. A **breaking change** removes or renames one of these, changes its
meaning, or refuses a value it accepted:

- a command, subcommand, option or positional of the CLI;
- an exit code, or a token § Tokens lists;
- a `--json` field that § JSON fields lists;
- a file format a workspace, a project or its own tools read or write:
  `workspace.yaml`, `atc-manifest.yaml`, `atc.lock`, task records, policies,
  verification reports and evidence, and the integration ledger, whose lines
  written by any release stay readable;
- a conformance fixture's `args.json` or `expected/`;
- the oldest `atc-testkit` a project may vendor.

These are not breaking: a new command, option, token, `--json` field or
optional file field; a `--json` field § JSON fields does not list; help text and the words after a token; the hook reading
a denied command in one more spelling; a file only ATC reads and can rebuild;
the adapter's internal modules and script paths; `atc-maintain`, which serves
this repository's maintainers.

An older `atc` refuses a policy field that a later release added. In
`standing-integration.yaml` that stops the pre-authorized integrations; in any
other policy it makes the hook deny every call (`docs/ENFORCEMENT.md`
§ PreToolUse hook, **Command entries**). Upgrade `atc` on every host first, then
change the policy.

A change to the text of `shared/governance/` or `shared/skills/` is not by
itself breaking, also when it changes a rule: a project takes it by
`atc sync`, at a revision it pins. The release notes list it under
`## Governance and skills`. When it changes one of the items above too, it is
breaking for that item. Governance text also goes through
`shared/governance/GOVERNANCE_CHANGES.md`.

A removed or renamed command, subcommand or option keeps no alias: the old
spelling fails as a usage error.

`atc-testkit` stays on 0.x: a breaking change to its API, its
`[tool.atc-testkit]` keys or its tokens lands in a minor version, and a patch
version only fixes.
