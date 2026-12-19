# atc-testkit

This document describes `atc-testkit` 0.22.0; update it with every version bump.

Development-only Python package shared by the projects of a workspace. It holds
the pytest plugin and marker contract, policy-driven test selection, Git gate
helpers, verification evidence reuse, temporary locations, stages and their
logging, the isolated environment, the pre-push gate and integration verifier
skeletons, child processes, the private desktop, the CI runner and the
`atc test` command. Production packages have no dependency on it.

`docs/TESTKIT.md` and `docs/ATC_HOME.md` specify the execution behaviour and the
locations; this document defines the category meanings, the marker rules and the
selection behaviour.

`markers` validates one semantic category and an orthogonal `slow` attribute. The
plugin registers every marker and calls validation when a run collects its tests.

- `unit`: exercises one production unit with fake dependencies or temporary paths
  and crosses no CLI, persistent-store or subprocess boundary.
- `integration`: composes multiple production components or crosses a CLI,
  persistent-store or subprocess boundary.
- `render`: validates a page, report or visualization output contract.
- `statistical`: validates a statistical property with synthetic samples,
  permutation, bootstrap or resampling.
- `slow`: a runtime attribute for tests unsuitable for the fast development loop;
  it is not a category and needs exactly one semantic marker.

`serial` and `interactive_desktop` place a test in a stage (`docs/TESTKIT.md`
§ Stages); they are neither categories nor attributes of the runtime.

A test with more than one semantic marker, a `slow` test without one, and an
unmarked definition outside the baseline are violations. Each consumer owns its
legacy unmarked baseline (one nodeid per line, `#` comments allowed), named by
`unmarked_baseline`, which shrinks as tests acquire categories. All parameters of one test definition share
its definition nodeid, so the baseline lists the definition once. A consumer that
sets pytest `strict_markers` also fails collection on an unregistered marker.

`plugin` is what a project's root `conftest.py` registers with
`pytest_plugins = ("atc_testkit.plugin",)`. It moves a run's temporary directory
below the ATC home, enforces the marker contract, ends the child processes a test
started through `children`, and fails a run that leaves one alive
(`CHILD_PROCESSES_ALIVE`). On Windows it opts its process out of
execution-speed throttling and lowers its priority from `Normal` to
`BelowNormal` (`docs/TESTKIT.md` § Processor use). On the interactive Windows
desktop it refuses a Tk window for a test not marked `interactive_desktop`
(`INTERACTIVE_DESKTOP_WINDOW`; `docs/TESTKIT.md` § Private desktop).

`selection` takes a repository-owned `SelectionPolicy`: dependencies, ordered test
paths, shared inputs, special package inputs and fixture consumers. A file ATC
manages (`managed`: `.atc/` outside `.atc/tasks/`, a task record, a skill copy whose
`SKILL.md` carries `managed-by: agent-traffic-control` in `SelectionPolicy.root`)
selects only the tests that name it, before every other rule. Unknown paths
select the default suite. Unknown configured consumers or selected test groups
raise an error that blocks the repository gate. `Selection.pytest_paths()` returns `None` for no test
inputs, `[]` for the full default suite, and an ordered list for a partial run.

`SelectionPolicy.baseline_files` names the consumer's unmarked-test baselines. They
are not full-suite inputs: a push that only removes baseline entries selects the
test file of each removed entry, a push that adds an entry selects the full default
suite, and a baseline whose change cannot be read selects the full default suite.
`git.baseline_deltas` computes the per-file `BaselineDelta` from the pushed ranges
and is passed to `classify`; a consumer that omits it gets the full suite. Comment
and blank-line changes count as neither.

`git.changed_paths` accepts an explicit `missing_remote` policy: `full` returns
an unknown range for unfetched remote commits; `merge-base` compares them against
the common ancestor of `origin/main`. `verify_push_checkout` enforces clean-tree
and pushed-commit identity when a consumer's gate requires it.

`evidence` lets a pre-push gate reuse a passed `atc integrate` candidate
verification in place of its test stage; the formats and the reuse table are
`shared/conformance/verification-evidence/README.md` at the bound governance
revision. It reads records of `atc-verification-evidence/3`, and writes
reports of `atc-verification-report/3`, which record the time slack and the
run's input set (`inputs`), so a record serves every commit with the same
inputs.

- The project's integration verifier calls `write_report(os.environ, root,
  selection.pytest_paths(), stages, inputs=...)` once its checks pass; the
  verifier skeleton (`atc_testkit.verifier`) passes `inputs.summary` of the
  candidate. It writes the report
  to the path in `ATC_VERIFICATION_REPORT` and returns `None` when the variable
  is unset. A `Stage` holds what decides which tests run: the marker expression
  and ignored paths, without worker counts, temporary directories or verbosity.
- The gate calls `check(git, root, pushed_sha, selection.pytest_paths(), stages,
  argv_file, bases=...)` after its static checks and before its test stage, with
  the same `Stage` values the verifier reports and as `bases` the commits the
  push ranges ending at `pushed_sha` start from, and prints `describe(decision)`:
  `pre-push: tests REUSED (...)` or `pre-push: tests RUN (evidence: <reason>)`.
  It skips the test stage only when `decision.reuse` is true.
- Reuse needs the record of exactly the pushed commit and its tree, a clean
  candidate, the same platform, digests of the toolchain's dependency files
  (`uv.lock` and `.python-version` for `python`), verifier argv file, testkit
  version, stages and time slack, and a recorded selection
  that covers the gate's own: the full suite covers everything, a directory
  covers the files below it. The Python version is recorded and not compared.
- When only the selection falls short, the records of a chain of integrations
  from one of `bases` to the pushed commit cover the push together
  (`shared/conformance/verification-evidence/README.md` § Reuse); without
  `bases` no chain starts.
- A missing, unreadable or mismatched record, and any error while checking,
  leaves `decision.reuse` false. `check` reads only; `atc integrate` writes and
  expires records.

`__version__` is the selector version a report carries and equals the package
version.

## Execution

The package owns execution commands, parallelism, platform initialization and
diagnostics. A project supplies data.

- `gate.main` and `verifier.main` take a `project.Project`: the repository root,
  the verifier argv file, the selection function, static checks as `StaticCheck`
  values, and the data below. A `Project` with no selection function is the form
  of the workspace root, in which the rows a consumer's data feeds are absent.
- `ci` is the runner a CI job calls: `python -m atc_testkit.ci --stages` runs the
  stages, `--slow` the slow tests, and any other arguments go to pytest. A project
  adds failure context, hints and initialization through `ci.main`.
- `atc test ID`, `atc test ID --sha SHA`, `atc test ID --all`,
  `atc test ID --mutants FILE`, `atc test ID --candidate`, `atc test ID --clean`,
  `atc test --list` and `atc test --private -- COMMAND` run a test tree under a
  scratch directory on a private desktop, in the task's worktree or an export of
  a commit, kill mutants of a committed tree, run the integration verifier on the
  candidate, manage the scratch registry, and run one command on a private
  desktop. `-h` prints the help and exits 0. A refusal token goes to stderr; the
  per-scratch lines `DELETED`, `SKIPPED`, `REFUSED`, `ANOMALY` and `LEFT` are the
  normal output of `atc test ID --clean` on stdout.
- `atc test ID --mutants FILE` counts `KILLED` only for pytest exit 1 with a `FAILED` line;
  a mutant's `kill_rule: assertion` also requires every failure to be an assertion, read
  from a junit report. Every other ending of a mutated run (a setup `ERROR`
  alone, exits 2 to 5, a timeout, a failure the kill rule does not count)
  prints `INCONCLUSIVE` with the reason, ends the run with exit 1 after
  restoring the files, and leaves the remaining mutants unrun; the last line
  then reads `done: N of M mutants`, where `N` counts the mutants that printed a
  result line. An exception while applying or running a
  mutant ends the run the same way, with its name on stderr.
- `toolchain` holds the seam between the neutral stages and a test runner, and
  `python_toolchain` the one toolchain: pytest, uv and `.venv`, and the one
  builder of pytest's options (`docs/TESTKIT.md` § Toolchain).
- `timing` resolves `ATC_TEST_TIME_SLACK`, 0 to 30 seconds, 2 by default
  (`docs/TESTKIT.md` § Time slack).
- `docs` checks the relative links of Markdown, run by the lint stage's hook
  (`docs/TESTKIT.md` § Documentation check).
- `lint` holds the lint stage's pre-commit commands: the verifier's range and
  the run over a set of paths, an export included (`docs/TESTKIT.md`
  § Lint stage).

## Distribution

Build a universal wheel and release record with
`uv run --locked python scripts/build_testkit_release.py` from the workspace.
The builder copies canonical metadata and Python sources into a clean temporary
source tree, fixes archive timestamps, and checks the complete wheel payload
against that snapshot. It refuses to replace changed release content. Use a fresh
`--output-dir` for each subsequent version. `__version__` in
`src/atc_testkit/__init__.py` is the one place that sets the version.

Each consumer commits the exact wheel under `vendor/`, pins
`atc-testkit==0.22.0` in its development dependencies and records the local
artifact in `uv.lock`. Standalone clones and CI install their committed artifact
without a workspace checkout or credentials. Released versions are immutable;
source changes require a new version and explicit consumer upgrades.

The release record `vendor/atc-testkit.json` names the canonical source, source
digest, wheel digest and files. Consumer tests compare installed modules against
their committed wheel. Full-suite timing and evidence reuse follow the bound
governance and each project's stricter rules.

## Consumer checks

`python -m atc_testkit.check --installed` validates the committed release,
development pin, uv lock artifact, required test directories, supplied data, local
gate and an unconditional CI check after dependency sync. `--hooks` also checks the
effective installed pre-push hook; clone setup invokes it after dependencies are
installed. The CLI reads files and Git configuration without changing them. It
judges a consumer by the contract of the release its record names
(`docs/TESTKIT.md` § Adoption), so a newer `atc` keeps accepting a project on an
older testkit.

Consumers opt in through `[tool.atc-testkit]` and a workspace-owned release record.
The rows down to `product_module_prefixes` are required; the others are optional.

| Key | Holds |
| --- | --- |
| `gate`, `hook`, `workflow`, `ci_job` | the pre-push gate script, the hook, the CI workflow and the job that runs the check |
| `unmarked_baseline` | the file of the legacy unmarked tests |
| `slow_ci_job` | the job that runs the slow tests |
| `product_module_prefixes` | the module prefixes the verifier checks are imported from the candidate |
| `credential_variables` | further variables the isolated environment removes |
| `data_root_variables` | the variables that get one data directory per stage |
| `automation_markdown_prefixes` | Markdown paths that are not documentation; files ATC manages there (a skill copy whose `SKILL.md` carries `managed-by: agent-traffic-control`) still count as documentation-only (`docs/TESTKIT.md` § Integration verifier) |
| `hook_uv_options` | the options the hook's `uv run --frozen` carries |
| `ci_platforms` | the platforms the CI job covers |
| `ci_init` | the `module:function` the CI runner calls first |
| `ignore` | the test paths each stage ignores, under `nt` and `posix` |
| `selector` | the command `atc test ID` runs to pick the related test paths |
| `toolchain` | the toolchain's name, `python` when absent |
| `worker_memory_mib` | the memory one test worker is counted to need, an integer from 1 to 65536 (`docs/TESTKIT.md` § Stages) |

The selection policy and the static checks stay in the project's gate script.
The workspace validator, doctor and `atc sync` inspect opted-in projects.
`atc sync --check` reports drift, and `atc sync` preserves project-owned
settings. CI executes the check
directly and requires no skill.

`SelectionPolicy.critical_prefixes` reserves important inputs for conservative
verification instead of relying on literal filename matching. Required test
directories must exist and contain test modules; missing or empty groups fail
the gate. Ordinary unreferenced prose can still have a recorded skip reason.
