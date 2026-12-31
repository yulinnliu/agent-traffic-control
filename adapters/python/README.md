# Python reference implementation

One adapter among several: the contracts these tools implement live under
`shared/` and are defined by their schemas and the conformance fixtures, not
by this code. Python 3.12 (`requires-python = ">=3.12,<3.13"`), provisioned
by `uv` from the `pyproject.toml` and `uv.lock` here. Run everything from this
directory.

One command fronts the scripts: `uv run atc <command>` here, or the
installed `atc` on PATH, which is how the skills call it. The distribution is
`agent-traffic-control`; its console script is `atc`.
`atc` resolves the workspace from `--root`, `ATC_ROOT` or the nearest
`workspace.yaml` above the working directory, in that order, and stops with
`WORKSPACE_NOT_FOUND` without one.

The installed `atc` is the Owner's `uv tool install` of a release tag: uv
builds the wheel at the tag into its own tool environment and records the
commit in `direct_url.json`. Integrating into `main` changes nothing a host
runs until the Owner installs the next tag (`docs/WORKFLOW.md` § Installing a
release). The host whose workspace is the ATC checkout installs from it, any
other host from GitHub. Each line needs uv 0.12.5 or later and names an exact
Python patch, which keeps uv off its `3.12` directory link: on Windows that link
loses kernel memory at each start by a desktop agent's hook or shell tool.

```sh
uv tool install --force --python 3.12.14 "git+file:///<checkout>@vX.Y.Z#subdirectory=adapters/python"
uv tool install --force --python 3.12.14 "git+https://github.com/yulinnliu/agent-traffic-control@vX.Y.Z#subdirectory=adapters/python"
uv tool install --force --python 3.12.14 "agent-traffic-control==X.Y.Z"
```

From PyPI the release is the tag `vX.Y.Z` the version names.

## Commands

`atc --help` lists the commands and `atc <command> --help` gives the flags.
Exit codes, `--json`, output and naming: `shared/conformance/CLI.md`.

| `atc` command | Script | Does | Reference |
| --- | --- | --- | --- |
| `task` | `task_command.py` | `create [TITLE] [--scope TEXT] [--tests none\|standard\|strict] [--file FILE]` opens a task: worktree, branch, lock reason and record in one commit; `update`, `list [-v]`, `resume`: task records under `.atc/tasks/` and their worktrees; `--project NAME` selects the repository, `root` this checkout's own topics under `worktrees/root/`; human output names `<project>/<worktree>`, `--json` the path | `docs/TASKS.md` |
| `task report` | `task_report.py` | `ID [--done TEXT] [--deviation TEXT]... [--open TEXT]... [--guard TEXT]... [--next TEXT]`: runs `atc integrate ID --check` on the branch's tip and writes the step report under `~/.atc/reports/` | `docs/TASKS.md` § Step report |
| `task close` | `close_out.py` | `ID [--check] [--abandon] [-v]`: after integration removes the task's worktree, branch, registered scratches and reports; consent items are listed, never deleted; `--abandon` closes an unintegrated task and keeps its tip as tag `archive/<ID>` | `docs/TASKS.md` § Close-out |
| `task cost` | `task_costs.py` | `[ID] [--project NAME] [--since DATE]`: what closed tasks cost in tokens, per role, from `~/.atc/run/costs.jsonl` | `docs/TASKS.md` § Cost |
| `test` | `task_tests.py` | `ID [--sha SHA] [--all] [-v] [-- PYTEST_ARG...]`: the related tests in the task's worktree, in an export of SHA, or the full suite; `ID --lint`: the lint stage alone; `ID --mutants FILE`: one guard mutant at a time; `ID --candidate`: the integration verifier on the candidate `atc integrate` would build, recorded for reuse; `--timings [--project NAME] [--since DATE]`: test efficiency from the stage-time records; `--private -- COMMAND` | `docs/TESTKIT.md` § Commands |
| `run` | `run_command.py` | `ID --memory GIB --minutes N [--processors N] [--gpu-memory GIB] [--server PORT] [--finish-by HH:MM] -- COMMAND [ARG...]`: runs a command for a task when the host has room for it, ends every process it started and exits with its code | `docs/WORKFLOW.md` § Sharing the host |
| `policy render` | `policy_render.py` | `ID [--check] [-v]`: renders `generated/enforcement/` from `policies/hard-deny.yaml` in a project task's worktree, and the copies the project keeps (`.claude/settings.json` `permissions.deny`, `scripts/git-hooks/pre-commit`) | `docs/ENFORCEMENT.md` § Outputs |
| `integrate` | `git_integrate.py` | `ID [--sha SHA] [--check] [--standing]`: Owner-run, or with `--standing` by a coordinator for pre-authorized work; fast-forwards `main` to the reviewed SHA (the newest PASS review report, or `--sha`) after the verifier passes on the candidate; a range that changes only `.atc/tasks/` runs the record check in place of the verifier; a passing `atc test ID --candidate` record of the same candidate replaces the verifier run when every check of `shared/conformance/verification-evidence/README.md` § Integration reuse holds; does not close the task | `docs/WORKFLOW.md`, governance `GIT_WORKFLOW.md` |
| `push` | `push.py` | `NAME... \| --all [--yes] [--check] [-v]`: Owner-run; pushes `main` when every commit in `origin/main..main` comes from a recorded integration or sync | `docs/WORKFLOW.md` |
| `init` | `bootstrap.py` | `[--governance-source OWNER/REPO] [--force]`: writes `workspace.yaml` and `projects/`, `worktrees/`, `state/` | root `README.md` § Installation |
| `add` | `bootstrap.py` | `NAME [--url URL] [--skills NAME,...] [-v]`: clone or adopt, commit the project's ATC files on its `main` as `sync` does, validate, register | root `README.md` § Installation |
| `remove` | `bootstrap.py` | `NAME [--check \| --yes]`: Owner-run; drops the project's `workspace.yaml` entry and its `skill_harnesses` entry, never its checkout | `docs/LAYOUT.md` |
| `scratch` | `scratch_command.py` | `list [ID]`: the registered scratches, or the task's; `clean ID`: deletes the task's, after the registry's safety checks | `docs/ATC_HOME.md` § Scratch registry, § Deleting |
| `checkout` | `build_checkout.py` | `NAME SHA [--no-git [--task ID]] [--remove]`: a build tree of a project at a commit on its `main`, as a detached worktree or an export | `docs/WORKFLOW.md` § Build trees |
| `sync` | `sync_project.py` | `[NAME...] [--check] [--revision SHA] [-v]`: write and commit, or with `--check` only list and validate, the managed files of the named projects or of every registered project, rendered from the SHA the Owner names with `--revision`, else the installed release when `atc` has one (`direct_url.json`, or the version of an install from PyPI; `STOP RELEASE_NOT_ON_MAIN` when it is not on `main`), else the latest `vMAJOR.MINOR.PATCH` tag on `main`; a project locked ahead of that release is skipped; managed adapters with no canonical skill or in a harness directory the project's `skill_harnesses` does not select are deleted in the same commit; a project with no `AGENTS.md` gets a minimal one; never touches project-owned files. The sync commit's subject names the target with its release tag: `sync from <source> v0.4.0 (c91d318)` at a tagged revision, `<sha> (after v0.4.0)` past one, the bare SHA before any; the ledger's sync line adds `source_tag` and `source_after`, and `--json` a top-level `target`. The tags are the ATC checkout's local ones, so an unfetched newer tag is not seen | `docs/LAYOUT.md` |
| `doctor` | `doctor.py` | `[-v]`: local readiness verdict `READY` or `NOT_READY` plus the non-READY checks, among them the installed release, its copy clean at its tag, and each project's pin against it; `-v` lists every check, the work registered on the host and the host test worker pool's free tokens, holders and waiters; `--json` | `docs/ATC_HOME.md` |
| `host` | `host_command.py` | `[--json]`: what runs and what waits on this host, and its pace; `--first NAME`: a task or project goes first until midnight; `--clear`: the normal order again; `--pace low\|full\|auto [--until HH:MM]`: give way now, take the whole host, or go by the settings again | `docs/WORKFLOW.md` § Sharing the host |
| `standing` | `standing.py` | `[--stop \| --resume]`: shows, stops or resumes the integrations a coordinator runs by itself | `docs/WORKFLOW.md` § 5 |
| `guard` | `guard.py` | `[--install \| --reset [--yes] \| --uninstall]`: checks, or for the Owner installs, resets or removes, the PreToolUse hook table `~/.atc/enforcement` and its entries in `~/.claude/settings.json` on a host with Claude Code and `~/.codex/hooks.json` on a host with Codex, or in the folder `CLAUDE_CONFIG_DIR` or `CODEX_HOME` names; the entries run the engine of the `atc` that installs them | `docs/ENFORCEMENT.md` |
| `hook` | `pretooluse_hook.py` | `--workspace MAP --home DIR --atc-home DIR`: the engine a harness's PreToolUse entry calls | `docs/ENFORCEMENT.md` § PreToolUse hook |
| | `integration_verify.py` | the verifier `atc integrate` runs in a candidate of this checkout (root `AGENTS.md` § Integration verification) | |
| | `build_testkit_release.py` | builds the `atc-testkit` wheel and digest record for consuming projects | |
| | `published_install.py` | `VERSION FOLDER [--atc PROGRAM]`: installs a published release as its README says and takes a first task through it | `docs/development/TESTING.md` § The published install |
| | `select_tests.py` | the test files a change can affect: a count and one reason per path, each file's cause with `--explain`, a JSON array with `--json` (§ Selected tests) | |

### atc-maintain

`uv run --locked atc-maintain <command>` from an ATC worktree's
`adapters/python/` maintains this repository; it runs only as an editable
install of an ATC checkout, refuses in the canonical checkout, and is not
part of the installed `atc`.

| `atc-maintain` command | Script | Does | Reference |
| --- | --- | --- | --- |
| `sync --root` | `sync_project.py` | `[--check] [-v] [--json]`: re-renders this checkout's adapters and commits nothing | `docs/LAYOUT.md` |
| `validate` | `validate_workspace.py` | canonical skills versus rendered adapters, root contract, task records and their declaration; `--json` (§ validate) | `docs/LAYOUT.md`, `docs/ENFORCEMENT.md` § Drift |
| `policies` | `policies.py` | `check DIR`: schema-validate a policy directory, refuse contradictions and unresolved `${...}` tokens | `shared/policies/schemas/` |
| `task check` | `task_records.py` | `[DIR]`: task records and their `## Task records` declaration | `docs/TASKS.md` |
| `guard` | `generate_enforcement.py` | `--hook-out DIR` writes the PreToolUse hook's table as the hook composes it; `--check` with `--live-claude-hooks` or `--live-codex-hooks` compares an installed hook entry with the rendered one | `docs/ENFORCEMENT.md` § PreToolUse hook |
| `release` | `release_check.py` | `prepare VERSION [--testkit VERSION] [--min-atc VERSION]`: version pins and the notes' scaffold; `check [--json]`: pins, `min_atc` and the notes of an untagged version, run by the lint stage | `docs/development/RELEASING.md` |
| | `select_tests.py` | the test files a change can affect: a count and one reason per path, each file's cause with `--explain`, a JSON array with `--json` (§ Selected tests) | |

`src/atc_cli/` holds the dispatchers for `atc` and `atc-maintain`: they resolve `--root`, applies the
canonical checkout guard and wraps every `--json` result in the envelope of
`shared/conformance/CLI.md` § Output; `src/atc_cli/scripts/cli_conventions.py` holds
the exit codes, the shared options and the help form. The scripts stay
runnable directly with `uv run python src/atc_cli/scripts/<name>.py`. `src/atc_cli/scripts/` and `src/atc_cli/schemas/`, a
byte-for-byte copy of `shared/policies/schemas/` that `test_packaged_schemas.py`
holds equal, ship in the `atc` wheel. `scripts/` holds this repository's own
tools, which the wheel leaves out: the integration verifier
(`integration_verify.py` and the argv file `AGENTS.md` names), the test
selector `select_tests.py`, `import_cycles.py`, which the lint stage runs,
`build_testkit_release.py` and `published_install.py`.

### validate

`validate` checks what drifts silently: the shape of `workspace.yaml.example`
and canonical skills against their managed adapters. An adapter is a managed
copy rendered from its canonical skill (`render_adapter`): the same name and
description, the canonical body, the harness's overlay, and the ownership fields
`managed-by` and `canonical`. No adapter is left behind when its canonical
skill goes. The text rules on shipped files (no environment variable naming
this checkout, no `~/Hami` path, no hard-coded governance repository) are
pygrep hooks of the lint stage (`docs/TESTKIT.md` § Lint stage). It also checks the task records under `.atc/tasks/` and
their `## Task records` declaration (`docs/TASKS.md`). By default it covers
this checkout's own `.claude/skills/`, `.agents/skills/` and `.dsh/skills/`,
the ones CI sees; `atc sync --check` validates each project of the machine-local
`workspace.yaml` that exists on disk (its adapters for every
`adoption: baseline` skill, the `AGENTS.md` pointer line, a current `.atc/`,
all tracked, task records, one prefix per repository) and rejects user-level
copies of a canonical skill under `~/.claude/skills`, `~/.agents/skills` or
`~/.dsh/skills`, so it runs locally, never in CI. It needs PyYAML, and jsonschema for the record check, and prints
every failure, not only the first.

`atc-testkit/` is the pytest adapter of the verification contract: marker
classification, change-impact selection, temporary locations, the stages, the
gate and verifier skeletons, and the installed-artifact check a consuming project
runs in CI. This adapter depends on it by in-tree path.

```powershell
uv run --locked python -m atc_testkit.ci --stages       # suite through the testkit's stages, including shared/conformance
uv run --locked python -m atc_testkit.ci --stages --workers 16   # the same with 16 workers in the parallel stage
uv run --locked pytest tests/test_tooling.py -k name    # one test, one invocation
uv run atc-maintain validate                            # this checkout's contract
uv run atc-maintain sync --root                                  # re-render .claude/ .agents/ .dsh/ after a canonical skill change (topic worktree only)
pwsh -File check.ps1 -Projects -Tests                   # one-shot with temporary files and caches under ~/.atc
```

Tests build throwaway repositories under pytest's base directory
(`docs/ATC_HOME.md` § pytest without a scratch) and never touch `projects/`,
`worktrees/` or `state/`. Registering the `atc-testkit` plugin puts the suite
under its marker contract: a new test carries a category, and
`tests/unmarked_baseline.txt` lists the tests that have none yet.

The suite runs through the testkit's stages (`docs/TESTKIT.md` § Stages): the
`parallel` stage on `min(8, cpu count)` workers, then `serial` and
`interactive`, which no test here enters yet. `--workers N` sets the parallel
stage's count for one run, and `test_workers = N` in `~/.atc/config.toml` for
every run on this host outside CI (`docs/ATC_HOME.md` § Host settings). Each
stage logs to `.tmp/ci-<stage>.log`.

The `Verifier timeout` in the root `AGENTS.md` is the test budget, 1800 s
(governance `VERIFICATION.md` § Verifier test budget). A verifier run that
exceeds it stops with `VERIFICATION_TIMEOUT` and "test budget exceeded". The
staged full suite takes about 232 s at 8 workers on this repository's
development host.

## Selected tests

Writers, reviewers and the integration verifier run the tests a change can
affect, the verifier over the range from the expected `main` to the
candidate. The full suite runs in a manually dispatched run of
`.github/workflows/validate.yml`, the safety net for what the selection
misses.

```powershell
uv run --locked python scripts/select_tests.py --run               # select against main, then run the stages on it
uv run --locked python scripts/select_tests.py                     # print the selection only: the count and one reason per path
uv run --locked python scripts/select_tests.py --explain           # also each selected test file with its cause
uv run --locked python scripts/select_tests.py --json --paths A B  # the test files to run as a JSON array, the whole suite spelled out
uv run --locked python scripts/select_tests.py --paths A B         # select for workspace-relative paths
uv run --locked python scripts/select_tests.py --base REF --run -- -x   # another base; pytest arguments after --
uv run --locked python scripts/select_tests.py --run --workers 4   # the worker count for the stages
uv run --locked python scripts/select_tests.py --direct            # the changed test files and the test files that import a changed module directly or through a test helper module, as a JSON array
```

The changed paths run from the merge base of `main` and `HEAD` to the working
tree, untracked files included. The output gives the count, then every path
with its rule; `--explain` also lists each selected test file with the paths
that select it. The rules are in the script's docstring. `conftest.py`, the
pytest plugin and everything they import, inside a function too, both
`pyproject.toml` files (the adapter's and `atc-testkit/`'s), `uv.lock`, the
unmarked baseline and every path no rule maps select the full suite.
`[tool.atc-testkit]` names the `--json --paths` form as the project's
`selector`, which `atc test` runs, adding `--direct` for its related run;
the integration verifier imports the script.

The selection sees imports and names written in strings, not globs: a test
that reads a file without importing it (a glob, a copy, a digest, a script
reading its own checkout) selects nothing through the graph, so it is
declared in `[tool.atc-testkit.dependents]` of `pyproject.toml`, its key the
test file relative to this directory and its value the path patterns,
relative to the workspace root, of what it reads (`docs/TESTKIT.md`
§ Declared dependents). A new such test is added there; a declared test runs
when one of its patterns matches a changed path, and a pattern that matches
no file stops `atc test`, the gate and the verifier with
`ATC_CONFIG_INVALID`.

The root's guidance and skills (`shared/governance/`, `shared/skills/`, the
rendered `.claude/skills/`, `.agents/skills/` and `.dsh/skills/`) and every
Markdown file outside `shared/` and outside a `.venv` environment (the root's
top-level Markdown, `docs/`, this README) are guarded: they select the tests
`[tool.atc-testkit.dependents]` declares as reading them in this checkout,
and a file there other than Markdown also selects the tests whose reach
names it. Guarded Markdown no such test reads selects nothing, and any other
guarded file no such test reads selects the full suite; the guidance and
skills have their own check, `uv run --locked atc-maintain validate`, run
after touching them. Markdown under another `shared/<area>/` selects the
tests that read that area.
`tests/root_reads.py` records each test file's reads of the guarded paths,
and counts a run of this checkout's `scripts/*.sh` as reading what
`SCRIPT_READS` names; a session in which a test
file reads one undeclared fails with `ROOT_READ_UNDECLARED`, naming the
test and the paths, and under `-n` each worker hands its failures to the
controller. Existence checks and what a child Python process opens are not
recorded.
