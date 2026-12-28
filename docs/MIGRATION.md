# Migrating from 0.x to 1.0.0

1.0.0 drops the formats and spellings in the table below. The table starts
at 0.19.0; from an older release, read the `## Breaking` sections in between
first (<https://github.com/yulinnliu/agent-traffic-control/releases>). A few
rarer states whose answer changed are in the release notes of 1.0.0,
`## Breaking` (<https://github.com/yulinnliu/agent-traffic-control/releases/tag/v1.0.0>).

## Upgrade

1. In each project, under the installed 0.x: bring what the table marks with
   **first** to its new form, on `main`. What belongs to an open task is
   changed elsewhere: its record in the task's worktree, committed on the
   task's branch; its lock and its branch as their rows say. § Finding the
   first rows says where to look; `atc doctor` of 0.19.0 reports none of them.
2. With no session running, the Owner brings the workspace to the release, then
   installs 1.0.0 (`WORKFLOW.md` § Installing a release). When `workspace.yaml`
   has `governance_checkout`, run this in the checkout it names, clean and on
   `main` (`.` is the workspace directory itself); without that key there is
   nothing to bring, since `atc sync` fetches the release:

   ```text
   git fetch origin --tags
   git merge --ff-only v1.0.0
   ```

3. `atc guard`; when it reports an entry as missing or outdated, or warns that a
   `cd` stays, `atc guard --install`. It sets
   `CLAUDE_BASH_MAINTAIN_PROJECT_WORKING_DIR=1` for Claude Code, with which a `cd`
   is good for one call: each call writes the path it needs. When `atc doctor`
   warns that agents cannot write `~/.atc/reports`, copy the `agent_write_roots`
   block of `workspace.yaml.example` into `workspace.yaml`, then run
   `atc guard --reset`: it lists what changes and asks. The block takes effect
   only with the reset.
4. `atc sync`. Until then a project's task commands stop with
   `RELEASE_MISMATCH`. When `atc sync` refuses a project with
   `TESTKIT_CONTRACT_FAILED`, a row marked **first** is still open there. Its
   task commands keep stopping with `RELEASE_MISMATCH`, and running `atc sync`
   again cannot help: take § Way back, finish the rows, then upgrade again.
5. Change old command spellings in the project's scripts and CI, then push each
   project with `atc push <project> ...`, or all with `atc push --all`, which
   asks y/N for each repository. A bare `atc push` only lists what it would
   push, and exits 0.

## Finding the first rows

- Testkit: the wheel's version in `vendor/`, and `lint_scope` in
  `pyproject.toml`.
- Reports and digests, only in a project with its own verifier: search it for
  `atc-verification-report/` and for the code that fills `dependency_inputs`.
- Decisions: in `.atc/tasks/`, on `main` and on the branch of each open task, a
  `decisions:` followed by `key:` lines in place of `- ` lines, or by a `- `
  line that holds a colon and a space and has no quotes.
- Branches and locks: `git worktree list --porcelain` in the project prints
  both for each worktree.

§ Check does not report an old report schema, a digest, a branch or a lock.

## Old and new

An old command or option is a usage error, exit 2.

| 0.19.0 | 1.0.0 |
| --- | --- |
| `atc test --list [ID]` | `atc scratch list [ID]`; its `--json` rows are under `scratches`, not `items` |
| `atc test ID --clean` | `atc scratch clean ID`; it exits 3, not 1, when it deleted a scratch and was refused another |
| `atc sync`, `push`, `add` and `guard --install` exit 1 or 2 when they stopped after a change | they exit 3; their 1 and 2 mean that nothing changed |
| `atc integrate --json` with a `refusal`: `verdict` is `FF`, `NO_FF` or `RECOVERED` when the stop came after the preflight | `verdict` is `refusal.verdict`; `preflight.verdict` of `--check` keeps `FF` and `NO_FF` |
| `atc integrate --json` and `atc test ID --candidate --json` at exit 3: `refusal.verdict` is `STOP` | `PARTIAL`; the stderr line stays `STOP <TOKEN>` |
| `atc integrate --json` at exit 9: `verdict` and `refusal.verdict` are `STOP` | `REFUSED`, as `atc test ID --candidate --json` prints it; the stderr line stays `STOP <TOKEN>` |
| `atc checkout` refused by `atc-testkit`, as for an unsuitable `ATC_TMP` or a scratch of another task: exit 2, `ERROR <TOKEN> <detail>` | exit 9, `STOP <TOKEN>: <detail>`; its `--json` verdict is `REFUSED` |
| `atc test --json` without `--candidate` or `--timings` | a usage error; a run ignored it |
| `atc hook` without `--workspace` or `--table` | denied with `USAGE` |
| `PROJECT_UNKNOWN`; `UNKNOWN_PROJECT` of `atc checkout`, exit 1 | `UNKNOWN_PROJECT`, exit 2 |
| `WORKSPACE_MISSING`, exit 1; `SYNC` for a bad `workspace.yaml`; `MAP_INVALID` of `atc checkout`, exit 1; `CONTENT_SOURCE_UNKNOWN` of `atc add`, exit 1, where `workspace.yaml` is missing; the hook's and `atc guard`'s `WORKSPACE_MISSING`, `WORKSPACE_INVALID` | `MAP_INVALID`, exit 2; the hook denies with it |
| `SYNC` for another fault | `RUNTIME`, exit 2 |
| `TASK_NOT_FOUND`, exit 2, or `NO_COST_RECORD` or `NO_PASS_REVIEW`, exit 1, for an ID without a record | `UNKNOWN_TASK`, exit 2; `TASK_NOT_FOUND`, exit 1, is a reviewed commit without the record |
| `UNKNOWN_TASK` of `atc integrate` for a word that is no task ID | `TASK_INVALID`, exit 2 |
| `REVIEWED_SHA_INVALID`, exit 1; a usage error of `atc sync --revision` | `SHA_INVALID`, exit 2 |
| `REVIEWED_SHA_UNKNOWN`; `NOT_ON_MAIN`, `NOT_ON_TASK` or `REVISION_NOT_ON_MAIN` for a SHA that names no commit | `SHA_NOT_FOUND`, exit 1 |
| `REVISION_NOT_ON_MAIN` for a commit off `main` | `NOT_ON_MAIN` |
| `ATC_NOT_ON_MAIN` in `atc doctor` | `RELEASE_NOT_ON_MAIN` |
| `GIT`, exit 2; `GIT_FAILED` of `atc sync`, exit 1 | `GIT_FAILED`, exit 2 |
| `GIT`, `EXPORT_FAILED`, `atc push`'s `GIT_FAILED`, or `REVISION_NOT_ON_MAIN` or `RELEASE_NOT_ON_MAIN` of `atc sync`, for a repository without `main` | `NO_MAIN`, exit 2 |
| `NOT_FOUND` of `atc task resume` and `close`; of `atc task report` | `NO_WORKTREE`; `NO_BRANCH` |
| `NO_BRANCH_AT_REVIEWED` when the record's branch does not exist | `NO_BRANCH` |
| `MAIN_DIVERGED`; `BEHIND_ORIGIN` | each is `MAIN_BEHIND_ORIGIN` when `main` is only behind, and `MAIN_DIVERGED_FROM_ORIGIN` when it diverged |
| `CHECKOUT_NOT_MAIN`, exit 2; `ROOT_NOT_MAIN`, `NOT_MAIN` | `CHECKOUT_NOT_ON_MAIN`, exit 1 |
| `ROOT_DIRTY`; `DIRTY`; `UNMERGED` | `CHECKOUT_DIRTY`; `WORKTREE_DIRTY`; `NOT_MERGED` |
| `PROJECT_NOT_A_REPOSITORY`; `REPO_NOT_TOP`, exit 2 | `NOT_A_REPOSITORY`, exit 1 |
| `SCRATCH_REFUSED`; `WARNING INVALID_RECORD` | `ITEM_REFUSED`; `WARNING RECORD_INVALID` |
| `atc task list ID` and `atc test --timings --project NAME` of an unknown one print nothing, exit 0 | `UNKNOWN_TASK`, `UNKNOWN_PROJECT`, exit 2 |
| `atc integrate ID --check` without a PASS review: `STOP NO_PASS_REVIEW`, exit 1 | judges the branch's tip and exits as that check does, with `WARNING NO_PASS_REVIEW`: exit 0 no longer means reviewed |
| a command given a registered project, or a task of it, whose folder is missing, is no repository or has no `main`: a token that differs by command, or exit 0 (`atc sync NAME`) | `NOT_INITIALIZED` or `NOT_A_REPOSITORY`, exit 1; `NO_MAIN`, exit 2; an ID that only such a project could declare gets it in place of `UNKNOWN_TASK` |
| `MAIN_UNREADABLE`, exit 1, of `atc guard` and `atc add` while any registered project's folder is missing, is no repository, has no `main` or is refused by Git; the hook denies with it | `NOT_INITIALIZED` or `NOT_A_REPOSITORY`, exit 1; `NO_MAIN` or `GIT_FAILED`, exit 2; the hook denies with the same token |
| bare `atc push` and `atc push --all` with a project whose folder is missing: `ERROR GIT_FAILED`, exit 2 | `SKIPPED <name>` with `WARNING NOT_INITIALIZED`, and the exit code of the others |
| `atc task list --all` with a project that has no `main`: `ERROR NO_MAIN`, exit 2, nothing listed | a `WARNING` with the token, the other projects' tasks, exit 0 |
| `atc sync --check` exits 0 for a project that `atc sync` would stop on | exit 1 with that stop, 2 when it is an `ERROR` |
| `atc sync` over every project with one that has no `main` or that Git refuses: exit 1, or 0 under `--check` | `ERROR NO_MAIN` or `ERROR GIT_FAILED` for that project, exit 2 |
| `SHA_NOT_FOUND` of `atc test ID --sha`, exit 9 | exit 1 |
| `atc init --force` with a project registered, or on a `workspace.yaml` that cannot be read, rewrites it | stops with `PROJECTS_REGISTERED`, exit 1, or `MAP_INVALID`, exit 2, and changes nothing |
| `atc task create` in the workspace root, without `--project`, opens a task of the root | `UNKNOWN_PROJECT`, exit 2; `--project root` opens it |
| `atc test --list` where `workspace.yaml` is missing or cannot be used lists, exit 0 | `MAP_INVALID`, exit 2 |
| `atc --root DIR` is refused with `MAP_INVALID` while `ATC_ROOT` names another directory, except by `sync` | `--root` wins in every command |
| `USAGE` of `atc integrate` for an ID that a records-only range does not change, exit 2 | `AUTHORITY_REFERENCE_REFUSED`, exit 1 |
| `atc test --list` and `atc test ID --clean` take any word as ID; `--since` any text; `atc test ID --sha` any revision | `TASK_INVALID`; a usage error; `SHA_INVALID` below 7 hex characters or for a name such as `HEAD` |
| `atc task list ID` and `atc task cost ID` ignore `--project` | `PROJECT_MISMATCH`, exit 2, when the ID is no task of that project |
| `atc test --private` ignores `--sha`, `--all`, `--project`, `--since`, `-v` | a usage error |
| `atc push --all NAME` and `atc guard --yes` under `--json` print an object | a usage error, as text |
| `atc task create` with a `--file` that has no `# title` and no TITLE, with an empty TITLE, or with TITLE and a `# title` in `--file`, prints `ERROR USAGE`, and an object under `--json` | a usage error, as text |
| `atc integrate` with an unknown option prints `ERROR USAGE`, exit 2; without an ID, or with `--sha` without a value, a traceback, exit 1 | a usage error, as text |
| `atc-maintain guard --check --live-hook-table` | `--live-claude-hooks FILE`, `--live-codex-hooks FILE` |
| `atc doctor` exits 1 on a NOTE | exits 1 on an ERROR alone |
| `atc doctor` is `READY`, exit 0, with a project that has no `main`, or that holds a managed file its release no longer has | an ERROR, exit 1 |
| `atc add` registers a checkout that has uncommitted changes, is off `main` or is behind `origin/main`, exit 0; stopped by sync or validation it leaves the project registered | registers nothing: `NOT_ADDED`, exit 1, or 2 when sync met an `ERROR`; `PROJECT_PROBLEMS`, exit 1 |
| **first**: `atc-testkit` older than 0.22.0 | the testkit of 1.0.0, which its release notes name, vendored under 0.x from step 2 of `TESTKIT.md` § Upgrading a project's testkit |
| **first**: `[tool.atc-testkit]` `lint_scope` | no key |
| **first**: reports `atc-verification-report/1`, `/2` | `/3` (`shared/conformance/verification-evidence/README.md` § Report); another one gives `REPORT_SCHEMA_UNSUPPORTED` and no record |
| **first**: a digest of raw bytes in `dependency_inputs` | the SHA-256 of the bytes without carriage returns |
| **first**: a task record's `decisions` as an object | a list of text lines; quote a line that holds a colon and a space (`- "storage: keep dates as integers"`), since YAML reads it as an object otherwise. `atc sync --check` reports such a line on `main`, and an integration that changes only task records stops on it with `VERIFICATION_FAILED` |
| **first**: an open task's lock other than `<harness>:<ID>` | that lock: in the project, `git worktree unlock <worktree>`, then `git worktree lock --reason <harness>:<ID> <worktree>`; until then the close is `IDENTITY_MISMATCH`, for most such locks under 0.19.0 too |
| **first**: an open task on a branch `worktree-<harness>+<ID>` | closed, once its lock is right: `atc task close <ID>` after its integration, or with `--abandon`; later it is `IDENTITY_MISMATCH` |
| evidence `atc-verification-evidence/2` | `/3` alone |
| `~/.atc/enforcement/pretooluse.json` | read by nothing; delete it |
| lines without `project` in `~/.atc/run/timings.jsonl` | skipped |
| four-column lines in `<tmp>/scratch-dirs.tsv` | no registered scratch |
| `atc_testkit.stages.worker_memory` | `worker_memory_source`, whose first value it is |

## Old and new JSON fields

A script that reads one of these changes with the upgrade. A field in no row
keeps its name; `atc task list` keeps `tasks[].task_id` and `tasks[].status`.
`shared/conformance/CLI.md` § JSON fields lists the fields 1.0.0 promises.

| Command | 0.19.0 | 1.0.0 |
| --- | --- | --- |
| `task resume` | `worktree`, relative to the workspace | absolute |
| `task list` | `overlaps[].tasks` | `overlaps[].task_ids` |
| `task list -v` | `tasks[].worktree_state.path`, relative | `tasks[].worktree_state.worktree`, absolute |
| `task list -v` | `tasks[].worktree_state.code` | `tasks[].worktree_state.reason` |
| `task report` | `check` | `check_line` |
| `task close` | `task` | `task_id` |
| `task close` | `items[].outcome`, `items[].why` | `items[].verdict`, `items[].detail` |
| `task cost` | `tasks[].task` | `tasks[].task_id` |
| `integrate --check`, `test --candidate` | `resolved.project`, `resolved.reviewed`, `resolved.warnings` | `project`, `reviewed_sha`, `warnings` |
| `integrate --check`, `test --candidate` | `resolved.binding.tasks`, `.authority`, `.records_only` | `task_ids`, with `task_id` for a single task; `authority`; `records_only` |
| `integrate` | `check`, under `--check` alone | `check`, `true` or `false`, in every result |
| `integrate` | `task`, `tasks`, `reviewed` | `task_id`, `task_ids`, `reviewed_sha` |
| `integrate` | `source_before` | `topic_tip` |
| `integrate` | `evidence` | `evidence_record` |
| `integrate` | `verification_reused` | `candidate_record` |
| `integrate`, `test --candidate` | `carried_over.rebased` | gone; it is `reviewed_sha` |
| `integrate`, `test --candidate` | `carried_over.commits` | `carried_over.commit_count` |
| `integrate --check`, `test --candidate` | `resolved.carried_from` | `resolved.carried_over_from` |
| `integrate`, `test --candidate` | `preflight.command` | gone |
| `integrate`, `test --candidate` | `preflight.next` | `preflight.hint` |
| `integrate`, `test --candidate` | `preflight.evidence.main_advanced_by` | `preflight.evidence.behind_main` |
| `test --candidate` | `merge` | gone; it is `preflight.verdict` |
| `integrate` | `push.commits[].sha`, `.integration`, `.reviewed`, `.task`, `.tasks` | `push.commits[].commit`, `.candidate_sha`, `.reviewed_sha`, `.task_id`, `.task_ids` |
| `integrate` | `recovered_candidates[].tasks` | `recovered_candidates[].task_ids` |
| `integrate` | `recovered_candidates[].candidate_refs`, a list of one | `recovered_candidates[].candidate_ref` |
| `integrate` | `stale_candidate_refs[].ref`, `.sha` | `stale_candidate_refs[].candidate_ref`, `.candidate_sha` |
| `push` | `repositories[].name`, `.commits` | `repositories[].project`, `.commit_count` |
| `policy render --check` | `drift` | `files` |
| `sync` | `mode`, `check` or `sync` | `check`, `true` or `false` |
| `sync` | `checkouts[].path`, `.readiness` | `checkouts[].repo`, `.status` |
| `sync` | `checkouts[].mode` | gone; it is `check` |
| `doctor` | `worker_pool.token`, `verifier_turn.token` | `worker_pool.reason`, `verifier_turn.reason` |
| `doctor` | `task` and `candidate` of `verifier_turn.holder` and `verifier_turn.waiters[]` | `task_id`, `candidate_sha` |
| `doctor` | `why` in each list of `leftovers` | `detail` |
| `guard` | `table.token` | `table.reason` |
| `guard` | `legacy` | gone |
| `guard --install` | `baseline` | `baseline_path` |
| `guard --install` | `installed`, a list of paths | `settings`, the path of each harness |
| `guard --reset` | `drops` | `drops_rules` |
| `checkout` | `path` | `tree`; after `--remove --no-git` the `tree` of the removed scratch, not the scratch |
| `checkout` | `task` | `task_id` |
| `scratch list`, before `test --list` | `items[].scratch`, `items[].task` | `scratches[].path`, `scratches[].task_id` |
| `doctor` | `errors`, `notes`, `not_initialized` | `error_count`, `note_count`, `not_initialized_count` |
| `doctor`, `workspace.yaml` cannot be used | `leftovers`, an object | `null` |
| `doctor`, a check reports ERROR | `verdict` `NOT_READY` | `STOP`; `refusal.reason` is `NOT_READY` |
| `task close`, an item refused | `verdict` `REFUSED` | `STOP` or `PARTIAL`; `refusal.reason` is `ITEM_REFUSED` |
| `policy render --check`, drift | `verdict` `DRIFT` | `STOP`; `refusal.reason` is `DRIFT` |
| `guard --reset` without `--yes` | `verdict` `PLANNED` | `STOP`; `refusal.reason` is `DECLINED` |
| `integrate --check` | `verdict` `OK` | `CHECK` |
| `integrate`, `test --candidate`, the verifier failed | `verification` `NOT_RUN`, `log` `null` | `FAIL`, the log's path |
| `task update` | `changed[]` `"decisions +1"` | `"decisions"` |
| `scratch list`, before `test --list` | `""` for no value | `null` |
| `test --timings` | `groups[].atc`, `groups[].testkit` | `groups[].atc_version`, `groups[].testkit_version` |

## Check

`atc --version` prints `atc 1.0.0`, `atc doctor` prints `READY` and exits 0, and
`atc sync --check` exits 0 with `current` for each project that is checked out.

## Way back

With no session running, the Owner installs v0.19.0 again and runs
`atc sync --revision 7d03cc6e6b87239f7242d4deaa82cff569e88a99`, the commit of
v0.19.0; push the commits it makes in the projects as in step 5
(`atc push <project> ...` or `atc push --all`). Scripts and CI take the old
spellings again; the rows marked **first** stay, since 0.19.0 accepts their new
form. While `main` asks for 1.0.0, `atc doctor` of 0.19.0 reports
`ATC_BELOW_MIN`, prints `NOT_READY` and exits 1; task commands work all the
same.
