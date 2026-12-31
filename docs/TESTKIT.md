# atc-testkit

What `atc-testkit` gives every project that carries it, so that the projects
classify, select, isolate, run and verify tests the same way. A project
supplies data (§ What a project supplies); the behaviour below is the
testkit's. Temporary and cache locations are in `ATC_HOME.md`; evidence
formats are in `shared/conformance/verification-evidence/README.md`.

The package's own `README.md` is the contract `VERIFICATION.md` § Testing
names: it defines the category meanings, the marker rules and the selection
behaviour for the version it describes, and this document repeats none of
them. This document states the capabilities that README describes from the
release that carries them, in which the package, not each repository, owns
execution commands, parallelism, platform initialization and diagnostics.

## Adoption

- A project vendors one released `atc-testkit` wheel under `vendor/`, with
  its release record `vendor/atc-testkit.json` beside it; all projects of a
  workspace carry the same version.
- The project's root `conftest.py` registers the testkit's pytest plugin and
  nothing else of its own for the concerns below. The plugin registers the
  markers, enforces the marker contract, moves the temporary directory
  (`ATC_HOME.md` § Resolving the locations), ends child processes
  (§ Child processes), makes Python's private directories readable in a sandbox
  (§ Isolated environment) and, on Windows, sets how its process uses the
  processor (§ Processor use).
- `[tool.atc-testkit]` in `pyproject.toml` holds the project's data under the
  keys listed in § What a project supplies. The selection policy and the
  static checks stay in the project's Python file.
- A project keeps no script of its own for a targeted isolated run;
  `atc test ID` against the task's worktree is that run.
- `atc_testkit.check` states one contract, for a vendored testkit from
  0.22.0 on, the version read as the `version` of
  `vendor/atc-testkit.json` (`MAJOR.MINOR.PATCH`). An older one is one
  problem that names both versions. `lint_scope` is no key, and a repository
  with `.pre-commit-config.yaml` has `pre-commit` in its development
  dependencies. A record that is unreadable, lacks `version`, or
  holds a version that is not `MAJOR.MINOR.PATCH` is the one problem
  `testkit contract unavailable: <error>`, so `atc sync`
  (`TESTKIT_CONTRACT_FAILED`), `atc doctor` and the verifier's contract row
  refuse the project. `atc sync` and
  `atc doctor` judge only a project that holds the record: one without it
  has not adopted the testkit. `python -m atc_testkit.check` refuses a
  missing record the same way.
- A project moves to a newer testkit by § Upgrading a project's testkit.

## A minimal project

`shared/templates/project/` is the smallest project `atc test`,
`atc integrate` and the pre-push gate work on: one module, one test, and the
files that connect them to the testkit.

| File | Is |
| --- | --- |
| `pyproject.toml` | the testkit pin and its wheel, pytest's paths, `[tool.atc-testkit]` |
| `conftest.py` | registers the testkit's plugin |
| `scripts/gate.py` | the test selection and the pre-push gate |
| `scripts/verify.py`, `scripts/integration-verify.json` | the integration verifier and its argv |
| `.githooks/pre-push`, `.github/workflows/ci.yml` | the hook and the CI job; `atc_testkit.check` requires both |
| `tests/unmarked-baseline.txt` | the legacy unmarked tests: none |
| `AGENTS.md` | `## Integration verification` and `## Task records` |
| `src/my_project/`, `tests/test_dates.py` | the module and its test |

It has no lint stage, so runs print `LINT_NOT_CONFIGURED`, which is not a failure;
step 7 of § Upgrading a project's testkit adds one.

A new project needs a repository first: create an empty one on your Git host and
`git clone` it. In the clone, `git branch --show-current` prints `main`; when it
prints another name, run `git switch -c main`.

Set a project up before `atc add`, in the project's own checkout and from your
own terminal:

1. Copy the files from your clone of this repository, `<atc>` below. In macOS,
   Linux or Git Bash:

   ```sh
   cp -Rn "<atc>/shared/templates/project/." .
   ```

   In PowerShell, where an exit code below 8 is success:

   ```powershell
   robocopy "<atc>\shared\templates\project" . /E /XC /XN /XO
   ```

   Neither replaces a file the project already has; some versions of `cp` exit 1
   when they keep one. Compare each file you had with the template's and add
   what is missing by hand: the two sections of
   `AGENTS.md`, the tables of `pyproject.toml`, the lines of `.gitignore`. Then
   name your package in `product_module_prefixes` and your own prefix, which no
   other project of the workspace uses, in `## Task records`.

   In a project that has code and tests of its own, delete the copied
   `src/my_project/` and `tests/test_dates.py`. Every test needs one semantic
   marker; list those without one, a line each as `<file>::<test>`, in
   `tests/unmarked-baseline.txt`, or mark them. Without that the first run
   stops with `unmarked test is not in the legacy baseline`.

2. Download the testkit's wheel and its record from the release (in PowerShell
   on Windows, write `curl.exe` for `curl`):

   ```sh
   curl -fL --create-dirs --output-dir vendor -O https://github.com/yulinnliu/agent-traffic-control/releases/download/v1.0.0/atc-testkit.json -O https://github.com/yulinnliu/agent-traffic-control/releases/download/v1.0.0/atc_testkit-0.25.0-py3-none-any.whl
   ```

3. Lock, install, set the hook and check:

   ```sh
   uv lock
   uv sync --locked
   git config core.hooksPath .githooks
   uv run python -m atc_testkit.check --installed --hooks
   ```

   The last command prints `testkit contract: PASS`, or one line per problem.
4. Commit everything on `main`, `uv.lock` and `vendor/` included, and push it.
   The second line keeps the hook executable in a commit made on Windows:

   ```sh
   git add --all
   git add --chmod=+x .githooks/pre-push
   git commit -m "Set up atc-testkit"
   git push origin main
   ```

   Then run `atc add` (`README.md` § Installation).

A project without pytest needs only `AGENTS.md` and the argv file of its own
check; its tasks take the level `none`.

## Upgrading a project's testkit

A project upgrades its vendored `atc-testkit` by these steps, in this order.
A release's notes list only what that version changes for a project and
point here.

1. **Re-sync first.** `atc sync <project>` moves the project's
   `.atc/atc.lock` to the installed release; until then the task flow stops
   with `STOP RELEASE_MISMATCH`. Sync refuses a project whose vendored
   testkit is older than the oldest accepted (§ Adoption); that project
   upgrades first, from step 2 on, under the `atc` release its
   `.atc/atc.lock` pins, to the testkit of the release it moves to.
2. **Collect the deltas.** Read the `atc-testkit` table and § Breaking of
   every release note from the vendored version to the target one
   (each version's GitHub Release,
   <https://github.com/yulinnliu/agent-traffic-control/releases>): keys removed from `[tool.atc-testkit]`, removed
   tokens and API names, and new requirements.
3. **Vendor the wheel**, in a task of the project. Download the wheel and its
   release record from the target release into `vendor/`, with that release's
   `atc` version for `<atc>` and the `atc-testkit` version its notes name for
   `<testkit>` (in PowerShell on Windows, write `curl.exe` for `curl`):

   ```sh
   curl -fL --output-dir vendor -O https://github.com/yulinnliu/agent-traffic-control/releases/download/v<atc>/atc-testkit.json -O https://github.com/yulinnliu/agent-traffic-control/releases/download/v<atc>/atc_testkit-<testkit>-py3-none-any.whl
   ```

   Delete the old wheel, write `<testkit>` in the `atc-testkit==` pin of the
   development dependencies and in the wheel's path under `[tool.uv.sources]`,
   and run `uv lock`.
4. **Meet the vendored version's contract.** Run
   `python -m atc_testkit.check --installed` in the project and fix every
   problem it names (§ Adoption).
5. **Replace the removed names** step 2 listed in the project's gate, CI,
   verifier and scripts.
6. **Hand ATC-managed paths to the testkit.** Pass `root` to the project's
   `SelectionPolicy` and remove the project's own list of files ATC writes
   (§ ATC-managed paths). `<gate> --paths` for the paths of a sync commit
   then prints `ATC-managed` for each.
7. **Adopt the lint stage**, optional, in a commit of its own: copy
   `shared/templates/pre-commit-config.yaml` to `.pre-commit-config.yaml`,
   add `pre-commit` to the development dependencies, extend the shared
   rules (`extend = ".atc/lint/ruff.toml"` in the ruff settings,
   `"config": {"extends": ".atc/lint/markdownlint.jsonc"}` in
   `.markdownlint-cli2.jsonc`), run `atc test ID --lint` and fix its
   findings (§ Lint stage).
8. **Move file-reading tests to the lint stage** (governance
   `VERIFICATION.md` § Testing, the three layers). First list every test
   that reads a file's text or structure and runs no product code. Then
   replace each, one for one, by a lint rule proven to bite: the rule fails
   on a file seeded with the violation before the test is deleted. The task's
   report lists each removed test beside the rule that replaces it.
9. **Expect the first run's cost.** The first lint run on a host builds the
   hook environments (§ Lint stage). The upgrade changes the dependency
   inputs, so no earlier evidence covers the first verifier or gate run
   after it, and their test stages run in full once (§ Input evidence).
10. **Verify.** `atc test ID` for the related tests; the reviewer's
    `atc test ID --candidate` is the one full run.

## Markers

The plugin registers every marker with one description, so a project's
`pyproject.toml` lists none. Beside the semantic categories and `slow`, which
the README defines, the contract has two markers that place a test in a
stage:

| Marker | Meaning |
| --- | --- |
| `serial` | sensitive to parallel load; runs without xdist workers |
| `interactive_desktop` | needs the interactive Windows desktop (§ Private desktop) |

A collection that breaks the marker contract stops the run as a usage error
(pytest's exit 4) that names each such test, on xdist workers as without them.

## Stages

A test run of the gate or the verifier is the same three stages in this
order. Each is one pytest invocation over the selected paths.

| Stage | Category expression | Workers | Desktop |
| --- | --- | --- | --- |
| `parallel` | `not slow and not serial and not interactive_desktop` | `-n <workers> --dist loadgroup` | private |
| `serial` | `serial and not slow and not interactive_desktop` | `-n 0` | private |
| `interactive` | `interactive_desktop and not slow` | `-n 0` | interactive |

- Every stage passes its worker option explicitly, so a project's `addopts`
  cannot change it.
- A Python stage, the CI runner's `slow` invocation and the pytest run of
  `atc test ID` pass
  `-o faulthandler_timeout=<S/2>`, `S` being the stall limit (§ Running and
  logging), 300 seconds by default: a test still running after that dumps
  every thread's stack into the stage log, from a worker too, before the stall
  limit ends the stage. `-o` overrides a project's own value. With the
  watchdog off (`S` = 0) no such option is passed.
- Under `loadgroup` a test spreads to any worker unless it carries
  `xdist_group`. The plugin marks, at collection, every test that uses a
  fixture of wider scope with a group: its module for a module-scoped
  fixture, its `module::Class` for a class-scoped one, its package for a
  package-scoped one, so such a fixture is built once as under
  `loadscope`. A test that already carries `xdist_group` keeps its own.
- `<workers>` is, in order: the `--workers N` of the command that starts the
  stages (the CI runner's `--stages`, the gate's `--run`); 1 in a run nested
  in one that holds host workers (§ Host worker budget), when `CI` is not
  set, so `CI` outranks `ATC_TEST_WORKERS_HELD` and an ancestor's tokens;
  `test_workers` in
  the host file `~/.atc/config.toml` (`ATC_HOME.md` § Host settings), read
  only when `CI` is not set; the default. In the host pool the default asks
  for the pool size, and memory cuts it only when the stage takes its tokens
  (§ Host worker budget); outside it (CI, `test_worker_pool = 0`) the default
  is `min(logical CPU count, memory ceiling)`. Before the parallel stage of a
  pooled Python run takes its tokens it collects its tests with
  `--collect-only -q`, and the default asks for at most one worker per 8
  collected tests, at least 2; a flag and the host file's count are not cut
  by it. The verifier takes no flag, so the host file is its override. A
  count is an integer: ASCII digits on the flag, from 1 to the larger of 8
  and the logical CPU count (a runner of fewer CPUs may oversubscribe up to
  8, since the tests are largely subprocess- and timer-bound); a TOML integer
  in the key, from 1 to the logical CPU count. A bad flag stops with `USAGE`,
  a host file that cannot be read or decoded as UTF-8 or a bad key with
  `ATC_CONFIG_INVALID` (exit 9), before any check or stage runs.
- The memory ceiling is the workers available physical memory holds after a
  1 GiB reserve, at least 1, each worker counted at, in order: the project's
  `worker_memory_mib` (§ What a project supplies); the project's recorded
  cost, the largest of its last 10 recorded runs times 1.25 and at least
  128 MiB (`docs/development/TESTKIT_INTERNALS.md` § Host worker pool), read only when `CI` is not set; 256 MiB.
  The available memory is read on Windows and on Linux, where a cgroup v2
  limit lowers it; elsewhere it is unknown and nothing is cut. The ceiling
  cuts the flag and the default, on CI as elsewhere; the CPU count never cuts
  a flag, and the host file's count is not cut.
- The parallel stage prints its count once it holds its tokens, and writes
  the same line into its log's header:
  `workers: <n>[ of <pool>] (<source>[ <asked>][, <cut>][; <limit>])`, the
  source being `flag`, `~/.atc/config.toml`, `default` or `nested in a
  budgeted run`, `of <pool>` naming the host pool's size when the run is in
  it. A count that was cut names the count asked for and what cut it:
  `workers: 6 (flag 8, memory ceiling: 7.0 GiB available, 256 MiB/worker
  default)`, the per-worker cost's source being `pyproject`, `recorded` or
  `default`; `workers: 4 of 18 (default 18, 31 tests collected, 8 per
  worker)`. One that memory or the host pool cut, delayed or shares when it
  took its tokens adds that part, `workers: 6 of 18 (default 18; host
  budget: 6 of 18 free, 2 runs active)`. With `--jobserver-auth` in
  `MAKEFLAGS` the line adds `make jobserver present, not joined`: the
  testkit is no jobserver client, and make's tokens and the host pool's are
  counted apart. The evidence record holds no count, so a record covers a
  push whatever count ran it. A project that carries the testkit has
  `pytest-xdist` installed.
- A stage that collects no test passes. A run in which every stage collects
  no test is refused with `NO_TESTS_COLLECTED`.
- A project may append `--ignore` arguments to a stage, for a platform for
  example, and nothing else. A stage's evidence record is its name, category
  expression and ignored paths, as the evidence format defines.
- Each stage has its own data root (§ Isolated environment).
- CI runs the same stages through the same runner and passes its own worker
  count or takes the default; it uses no host pool.
- The three stages exclude `slow`, so neither the gate nor the verifier runs a
  `slow` test. `atc test ID` and its `--mutants` do not exclude them: they run
  the `slow` tests of the files they select. CI runs `slow` tests as one
  further invocation through the same runner with the marker expression `slow`
  and `-n 0`, whatever other markers a test carries. The `interactive` stage excludes `slow`, so this
  invocation is CI's one run of a test that is both `slow` and
  `interactive_desktop`; it therefore runs on the desktop the CI job starts
  it from, with no private desktop, and the runner sets
  `ATC_DESKTOP_GUARD=0` for it unless the caller set the variable (§ Private
  desktop). It passes when it collects no test. The project decides which CI
  job holds it.
- No project has a test that is both `slow` and `interactive_desktop`, so no
  run has shown that a hosted Windows CI runner's job desktop serves one. The
  first such test's first CI run of this invocation shows it.

## Host worker budget

The runs on one host share a pool of worker tokens, so concurrent full
suites do not add up to more workers than the host holds. CI runs (`CI`
set) use no pool.

- The pool is `~/.atc/run/workers.lock` of the user the entry point runs
  as, `ATC_WORKER_POOL_DIR` when that names an absolute directory. It holds
  `test_worker_pool` tokens (`ATC_HOME.md` § Host settings), three quarters
  of the logical CPUs rounded up by default; `0` turns the pool off. A token
  is a lock on one byte of the file, so the operating system frees it when
  the process holding it ends, however it ends. A pool directory that is a
  link or not a directory stops the run with `WORKER_POOL_UNSUITABLE`, one
  the run cannot open or lock with `WORKER_POOL_UNAVAILABLE` (exit 9, before
  any stage).
- A run of stages (the integration verifier, the pre-push gate, the CI
  runner's `--stages` on a host) takes tokens before the first stage it runs:
  for the parallel stage its count, down to a floor of 2, or the whole
  count of a flag; for a serial or interactive stage one. A stage that ends
  gives back all but one token, and the next stage runs on that one, so a
  run waits once. The last stage the run has, or one that fails, gives back
  all; a stage whose every file a record covers (§ Input evidence) is none
  the run has.
- `atc test ID` takes its pytest `-n K` (cut by the memory ceiling and the
  pool size and rewritten when cut), one token for `-n 0`, and otherwise the
  default count down to 2 (§ Commands), its `-n` becoming the granted count;
  `atc test ID --mutants FILE` takes what `atc test ID` takes for its
  baseline's tests, whether it runs or reuses that baseline, and after the
  baseline only gives tokens back: before each mutant those that neither it
  nor a later one uses. Static checks take none. A flag
  above the pool size runs the pool size, and its line names the pool,
  `workers: 2 (flag 8, host pool: 2)`; on CI, outside the pool, only the
  memory ceiling cuts a flag.
- A run takes the tokens free when it asks, never more than memory holds at
  that moment, counting the runs granted in the last 60 seconds at their
  full size. Fewer free than its floor, it waits: it holds the pool's
  turnstile and no token until its floor is free, and no later run takes a
  token meanwhile. A run that holds a token never asks for more, so no two
  runs wait for each other. It prints
  `WAIT host workers: <stage> needs <floor> (wants <n>), <free> of <size> free; <k> runs active, oldest <label> pid <pid> for <time>`
  when it starts waiting and every 30 seconds after. The `<time>` of a run of
  stages, here, in the `SHARED` line and in `atc doctor -v`, counts from the
  start of its current stage, and `oldest` is the run with the longest.
- A run granted fewer than it asked for while other runs hold tokens prints,
  before its `workers:` line,
  `SHARED host workers: <stage> got <n> of <asked> (<cut>); held by <label> pid <pid> <k> tokens for <time>[, ...]`,
  `<cut>` being what memory or the pool cut (the `workers:` line's own
  wording): the parallel stage, `atc test ID` and the baseline of
  `atc test ID --mutants`.
- A run that holds tokens sets `ATC_TEST_WORKERS_HELD` for its stages. A run
  started with it set, a test's gate or verifier for example, takes no token
  and never waits, and its parallel stage takes one worker unless a flag
  names a count. A run is nested the same way when a live ledger row of its
  pool that holds tokens belongs to the run's own process or one of its
  ancestors, which covers a caller that passes its own environment or
  starts the run with a cleaned one: such a run waiting on the pool would
  wait on its ancestor's tokens forever. On Windows the ancestor walk stops
  at a parent created after its child, whose process ID was reused.
- The wait is not part of any timeout: the test timeout and the
  mutant timeout start once the tokens are held, and the verifier writes its
  total wait to `ATC_WORKER_WAIT_FILE`, which `atc integrate` and `atc test
  ID --candidate` add to its clock, by at most the verifier timeout. The total wait
  of a run has its own limit: `ATC_WORKER_MAX_WAIT` (which `atc integrate`
  sets to the verifier timeout), else the run's own timeout (the test dir's `timeout`, 900 seconds for `atc test
  ID --mutants`), else
  `test_worker_max_wait`, else 1800 seconds. A run past it stops with
  `WORKER_WAIT_TIMEOUT`, the time it waited, the runs it waited behind and
  `hint: atc doctor`: exit 124 from the gate, the CI runner, `atc test ID`
  and `atc test ID --mutants`; the verifier refuses with it (§ Integration
  verifier), and `atc integrate` stops with it without judging the
  candidate.
  Waits are wall time at every pace. At a `low` pace the test, mutant and
  verifier timeouts count a quarter of the time a run is slowed; the queued
  time the verifier reports is taken out second for second, up to its timeout.
- `atc doctor -v` lists the pool's free tokens, the runs holding tokens and the
  runs waiting (`--json`: the `worker_pool` field), or `not read:` and the
  refusal when the host file or the pool is unusable; it removes nothing. A run
  shows the tokens it holds now. One `doctor` run reads the pool, the
  registered work, memory and the leftovers (`ATC_HOME.md` § Leftovers) once
  each: a `--json` field is the reading its check lines were built from. The
  registered work is in the `host` field; one `doctor` cannot read gives a
  `WARN` line that leaves the exit code alone.
- Registered work, a verification or `atc run` (`docs/WORKFLOW.md` § Sharing
  the host), writes its row into the same directory. A run counts the memory
  that work has claimed and not yet taken as used, but for the verification it
  runs inside. An `atc run` of 3 processors or more, and a verification of a
  project in `host_outside_pool`, holds a token for each of its processors. A
  run inside `atc run` is refused with `HOST_NESTED` (exit 9).
- A run that has not taken its tokens pauses while registered work whose place
  is kept lacks memory or free tokens that a pause can give it, unless it runs
  inside a verification. It gives the turnstile back while it pauses, the pause
  counts as its wait, and its `WAIT host workers` line names that work.
  It does not pause for work that keeps nothing from the others
  (`docs/WORKFLOW.md` § Sharing the host): graphics work while another program
  uses the card, and at a `low` pace an `atc run` that lacks memory.
- Inside a window of `host_quiet` (`ATC_HOME.md` § Host settings) `atc test
  ID`, its `--mutants` and the CI runner's `--stages` take at most the
  window's workers, else `host_quiet_workers`, a flag's count included, and
  the `workers:` line names the window. In a window of 0 workers they wait for
  its end, hold nothing meanwhile, and the wait counts toward no limit:
  `WAIT host workers: <stage> waits for the quiet window to end at <HH:MM>; no test run starts in it`.
  The integration verifier, the pre-push gate and a run inside a verification
  are not cut by a window's count.
- While the host's pace is `low` (`WORKFLOW.md` § Sharing the host) every run
  takes at most as many workers as that pace has processors, a flag's count
  included, and the `workers:` line says `pace low`. The count stays when the
  pace rises.
- `test_worker_pool = 0` turns all of this off for test runs, the cut in a quiet
  window included, but for `HOST_NESTED`; registered work still queues among
  itself.
- The pool's rows, the process trees that end with their holder and the recorded
  memory cost are `docs/development/TESTKIT_INTERNALS.md` § Host worker pool.
- On Windows `atc doctor -v` reports the physical memory available and the
  kernel nonpaged pool: `READY memory: 17.4 of 31.8 GiB available; kernel
  nonpaged pool 1.0 GiB`. A nonpaged pool above `max(4 GiB, physical
  memory / 8)`, or `nonpaged_pool_warn_gib` of the host file (`ATC_HOME.md`
  § Host settings), is a driver leaking kernel memory and gives a `WARN`
  line, as does less memory available than the reserve and 2 workers at
  256 MiB. `WARN` leaves the exit code alone; `--json` carries the figures
  in its `memory` field.

## Toolchain

A toolchain is how a tree's tests are prepared, selected and run. The stages,
the isolation, the gate, the verifier, the CI runner and the commands go
through it; `[tool.atc-testkit]` `toolchain` names it, and `python`, the one
toolchain, is the default. Any other name stops the gate, the verifier and
`atc test ID --sha SHA` with `TOOLCHAIN_UNKNOWN` (exit 9).

| The toolchain supplies | `python` |
| --- | --- |
| The runner of a stage, given the category expression, the workers and the ignored paths | pytest through `python -m atc_testkit.ci`: `-q -m <expression>`, `-n <workers> --dist loadgroup` or `-n 0`, `--ignore=<path>` |
| The exit code of a run that collects no test | 5 |
| The dependency files whose digests, carriage returns ignored, evidence compares | `uv.lock`, `.python-version` |
| The lock check of the verifier | `uv lock --check` |
| The repository-wide collection of the verifier | `python -m pytest -q -n 0 --collect-only` |
| The variable pointed at the run's bytecode directory | `PYTHONPYCACHEPREFIX` |
| The environment `atc test ID --sha SHA` prepares in an export, and its interpreter | `uv sync --locked` into `.venv` |
| The search path the verifier's import check uses, and the test paths that make a range a collection change | `pythonpath` and `testpaths` of `[tool.pytest.ini_options]` |
| A stage's log name in the verifier's working directory | `pytest-<stage>.log` |
| The `<tmp>/systmp` entries its runner expires itself, which the scratch pruning leaves | `pytest-of-*` |

A stage's marker is a category expression over the § Markers names with
`and`, `or`, `not` and parentheses; the toolchain turns it into its runner's
selection, and every toolchain selects the same tests for it. One function of
the `python` toolchain builds every pytest command line, always in the order
above.

## Isolated environment

The gate and the verifier first remove every `HAMI_*` variable from their own
process. Every process they start for a static check or a stage then gets an
environment built from the caller's by these rules:

- Removed: every `GIT_*` and `HAMI_*` variable, and every credential variable:
  one whose name ends in `_API_KEY`, `_API_SECRET`, `_SECRET`, `_TOKEN` or
  `_PASSWORD`, or that the project names; and `ATC_FILE_OUTCOMES`, so a run
  nested under one that records input evidence never writes into the outer
  run's outcomes file (§ Input evidence). Names compare case-insensitively.
- Pointed into the run's working directory: `HOME`, `USERPROFILE`, `APPDATA`,
  `LOCALAPPDATA`, `XDG_CACHE_HOME`, `XDG_CONFIG_HOME`, `XDG_DATA_HOME`,
  the toolchain's bytecode variable, pytest's `cache_dir`, and each
  data-root variable the project names, one directory per stage.
- Shared across runs: `UV_CACHE_DIR`, `UV_PYTHON_INSTALL_DIR`,
  `RUFF_CACHE_DIR` and `PRE_COMMIT_HOME`, under `~/.atc/cache`. These stores are content-addressed
  and safe to share.
- `TEMP`, `TMP`, `TMPDIR` and `ATC_TMP` carry the values the entry point
  resolved before it redirected the profile, and `ATC_TEST_TIME_SLACK`
  passes through (§ Time slack).
- Set: `PYTHONIOENCODING=utf-8`, whatever the caller's value, so a Python
  child writes UTF-8 to its pipes and files; output read back is decoded
  as UTF-8 with replacement. `atc` sets the same value for every child it
  starts.
- Set unless the caller gives a value to `OPENBLAS_NUM_THREADS`,
  `GOTO_NUM_THREADS` or `OMP_NUM_THREADS`, the variables OpenBLAS reads for
  its thread count: `OPENBLAS_NUM_THREADS=1`. The OpenBLAS that numpy and
  scipy each bundle starts a thread per logical CPU when it loads, each
  committing a buffer (about 0.75 GiB per copy on a 24-CPU host), and the
  pools of parallel workers oversubscribe the CPUs. A project whose tests
  want threaded BLAS sets one of the three in the caller's environment.
  Python children inherit the value.
- Written into the directory `HOME` and `USERPROFILE` name: a `.gitconfig`
  with a test identity (`user.name`, `user.email`) and
  `core.longpaths=true`. Git finds it through the profile, so it also holds
  for a Git process a test starts with every `GIT_*` variable removed
  (`GIT_WORKFLOW.md` § Git environment in hooks and tests), and it is the
  only global configuration a stage reads.

The run's working directory is created under `<tmp>/systmp`, removed after a
passing run, and kept with its path printed after a failing one. Every
stage's pytest base directory lies in it (`ATC_HOME.md` § Integration and
the pre-push gate).

In a Windows sandbox that restricts the process's token, such as Codex's, a
directory Python makes with mode `0o700` cannot be read by the process that
made it, and pytest makes all its temporary directories so. There the plugin
creates them with an ACL of SYSTEM, Administrators, the user and the sandbox's
own SIDs; no other user gets access. A Python program that a test starts is not
covered.

## Git Bash's /tmp

On Windows, Git Bash's `/tmp` is one mapping for all of the user's processes
of that Git installation. The first of them sets it from its own `TEMP`, and
it holds until the last one ends. So that a bash started with a run's
directory as `TEMP` never moves `/tmp` of the host's other sessions there:

- The call that makes a directory below `<tmp>` the temporary directory
  (`ATC_HOME.md` § Resolving the locations) first starts one idle process of
  the Git Bash installation the `git` on `PATH` lies in, and waits until it
  has set the mapping. Every entry point makes that call before it starts a
  child with the new `TEMP`, so this covers `atc test` in each form, the
  mutant runs, the pre-push gate, the integration verifier and
  `atc integrate`.
- That process gets the `TEMP` of a new logon of the user, not the caller's,
  so a run nested in another one sets the same directory. A mapping that
  other processes already hold stays as it is.
- It ends with the process that started it, also when that one is killed. It
  works in the Git installation and holds no directory of the run open, so it
  is no leftover child (§ Child processes).
- A bash the run starts sees the user's directory as `/tmp` too; `TEMP`,
  `TMP` and `TMPDIR` still name the run's.
- Without Git Bash, on other platforms, and when the process cannot start or
  does not answer within 10 seconds, the run continues without it.

## Time slack

`ATC_TEST_TIME_SLACK` is the seconds a project's timing tests may add to
their limits on a slow host: a number from 0 to 30, 2 when unset or empty.
Any other value stops the gate, the verifier, the CI runner and
`atc test ID` with `TIME_SLACK_INVALID` (exit 9) before any check or test.

- The isolation passes it to every stage; a project's own variable for the
  same purpose is a project setting the isolation removes with the rest.
- The log header shows `time slack: <seconds> (<ATC_TEST_TIME_SLACK|default>)`
  after the command line, and the parallel stage prints the same line after
  its workers line.
- The verification report records it, and evidence made with another slack
  covers nothing (`TIME_SLACK_MISMATCH`).

## Running and logging

The output rule every `atc` command follows is governance `GIT_WORKFLOW.md`
§ Command results.

- A command's output is shown live and written to a log. The log starts with
  a header: time, platform, Python, working directory, desktop, command and
  time slack.
- The gate keeps the latest run's logs in the checkout's ignored `.tmp/`
  directory, one file per static check and per stage, and the CI runner's
  `--stages` writes its stage logs there. A `.tmp` that is a link or anything
  else that is not a directory stops the gate's `--run` and the runner's
  `--stages` with `LOG_DIRECTORY_UNSUITABLE` (exit 9) before either reads,
  writes or deletes anything in it. The verifier keeps its logs in the run's
  working directory.
- `atc integrate` and `atc test ID --candidate` write the verifier's log
  `<candidate>.verify.log` beside the candidate from the start: the header,
  then the verifier's stdout as it prints it. Each complete stdout line is
  also echoed to stderr with the prefix `  verify: ` within a second. When
  the verifier ends, the log is rewritten as the header, `--- stdout ---`,
  the stdout, `--- stderr ---`, the stderr and `exit: <code>` last.
- A failure names the log and repeats its last twenty `FAILED` or `ERROR`
  lines.
- The verifier prints `logs: <working directory>` as soon as it creates it,
  and each stage prints `<stage>: log <path>` before it starts, so both
  follow `STEP verify ... START` on `atc integrate`'s stderr within seconds.
- Output is read as it arrives, not by line: progress dots reach the log and
  the console before their line ends, and a line the runner prints itself
  starts a line.
- **Stall.** A stage, a static check or the pytest run of `atc test ID` that
  writes no byte for the stall limit `S` is stalled. The runner prints
  `STALL <stage>: no output for <n>s; pids <root> <pid>...; log <path>` and
  the log's last twenty lines, then ends the whole tree: on Windows through
  its Job, which also ends what started after the listing; on POSIX every
  listed process is stopped before any is killed, so a parent cannot start a
  replacement, and a second listing ends what they left behind. The stages
  of the verifier, the gate and the CI runner stay in their caller's process
  group, so a signal to that group still reaches them; `atc test ID` runs in
  its own session, which the runner ends first. Then:
  the verifier refuses with `STALL` (§ Integration verifier); the gate and
  the CI runner's `--stages` exit 124 with `STALL`; `atc test ID` prints the
  summary `STALL <label>: no output for <n>s; log: <path>` and exits 124;
  the stage-time record's result is `STALL`.
- `S` is `ATC_TEST_STALL_SECONDS`, else `test_stall_seconds` in the host
  file (`ATC_HOME.md` § Host settings, not read with `CI` set), else 600
  seconds; 0 turns the watchdog and the faulthandler option off. A value is 0
  or an integer from 60 to 86400. A bad variable stops the entry point with
  `STALL_SECONDS_INVALID`, a bad key with `ATC_CONFIG_INVALID` (exit 9,
  before any check). The entry point (the verifier, the gate, the CI
  runner's `--stages` and `--slow`, `atc test ID` and
  `atc test ID --mutants`) resolves it once and exports it as
  `ATC_TEST_STALL_SECONDS` to every process it starts, so a nested run uses
  the outer value; `atc integrate` passes its own environment to the
  verifier.
- A stuck pytest test is ended between `S` and `1.5 S` after it starts: the
  dump at `S/2` is output. A single test that is silent for more than
  `1.5 S` while no other worker prints, in the serial stage or as a parallel
  run's last test, stalls; such a project sets `ATC_TEST_STALL_SECONDS`. A
  stage that is not pytest gets no dump, so its limit is `S`. The CI
  runner's repeated dump of threads still alive after pytest (§ CI runner)
  is output too, so a run hanging there is ended by the CI job's own
  timeout, its stacks already in the log.
  While a run is slowed, `S` counts a quarter of the time. The dump does not,
  since pytest times it: at the default, a stuck test is ended after 45
  minutes at most.
- `atc test ID --mutants` keeps its own 900-second limit per mutant, where a
  hang is `INCONCLUSIVE`, and no watchdog; its pytest runs carry the
  faulthandler option at `S/2`, whose dump stays in their captured output.

## Stage times

`atc test ID`, each run of `atc test ID --mutants`, the integration
verifier and the pre-push gate time each stage they run and report it in one
place.

- A stage is timed from its host worker tokens held to its end, so a wait
  for tokens is not part of it. Its line is
  `ELAPSED <stage> <seconds>s workers <n> <result>[ slowed <n>s]`, the seconds
  with one decimal, the last part when the stage was slowed for a minute or
  more.
- The stages:

  | Command | Stage | Workers | Result |
  | --- | --- | --- | --- |
  | `atc test ID` | its log label, `related`, `all` or `explicit` | the pytest `-n` it ran, 1 in process | the summary line's first word |
  | `atc test ID --mutants` | `baseline` (none when reused), then `mutant:<label>` per mutant | the `-n` the run ran, 1 in process | `PASS` or `FAIL` for the baseline, the mutant's verdict |
  | the verifier, through `atc test ID --candidate` and `atc integrate` | `inputs` (the classification of the input set, § Input evidence), `checks` (every static check before the stages, or up to the first that fails), then each stage of § Stages | 1 for `inputs` and `checks`, the granted count for `parallel`, 1 for the others | `PASS`, `FAIL`, `NO_TESTS`, `TIMEOUT` or `STALL`; `REUSED` for a stage whose every file a record covered; `inputs` is `FAIL` when the input set cannot be read, which leaves the verdict alone: the stages run every file |
  | the verifier through `atc integrate`, when a candidate record is reused | `reused`, 0 seconds | 0 | `REUSED` |
  | the pre-push gate | `checks` (the static checks together), then each stage it runs, or `reused` when evidence covers the push | as for the verifier | as for the verifier |

- `atc test ID` times its tests alone. Its own classification of the input set
  and the comparison of the environments (§ Input evidence) run before them
  and have no line and no record; the `EVIDENCE` or `NOTE input evidence` line
  follows the tests.
- `atc test ID` prints its line just before the summary line. A mutant run
  prints its line just before the verdict line. The verifier prints its
  lines on its stdout, which `atc integrate` and
  `atc test ID --candidate` echo once as they land (§ Running and logging).
- Each line is also one JSON record appended to `timings.jsonl` in the host
  pool directory (`ATC_HOME.md` § Layout). A record has these fields:
  - `time` (UTC), `task`, `sha`, `command` (`test`, `mutants`, `verify` or
    `prepush`), `stage`, `seconds`, `workers` and `result`.
  - `slowed_seconds`, the seconds of it at a `low` pace.
  - `project`, `atc_version` and `testkit_version`.
  - `passed`, `failed` and `skipped`, from the stage's pytest summary line,
    or `null` where the stage has none. Errors count as failed.
  - `selection` (`full`, `related`, `explicit`, `none` or
    `documentation-only`) and `selection_reason`: for `full`, the first
    path reason that widened it, with `(+<n> more)`; for `related`,
    `<n> changed paths`, and `<n> changed paths, <d> declared` when `atc test ID`
    printed `<d>` `DECLARED` lines; for `explicit`, what named the tests.
  - `reused_files` and `run_files` on a stage that input evidence split
    (§ Input evidence), else `null`.
  - `sha` is the commit tested: for `atc test ID`, the export's commit, else
    the tree's `HEAD`.
  - The verifier and the gate take `task` from the optional input
    `ATC_TASK`, the tasks of the run joined by `,`; `project` from
    `ATC_PROJECT`, else the name of the directory holding the tree's main
    checkout; `atc_version` from `ATC_VERSION`. `atc test`, `atc integrate`
    and `atc test ID --candidate` set all three for their task, and
    `atc push` sets them in the hook's environment for the tasks of the
    integrations it pushes.
  - An empty string is a value no input gave.
  - A record that cannot be written is skipped. A reader skips a line that is
    not a JSON object. Nothing deletes the file or reads it to decide
    anything.
- `atc test --timings [--project NAME] [--since DATE] [--json]` reports the
  file, one row per project, atc version and testkit version, with these
  columns:
  - `runs`: distinct command, task and commit.
  - `tests`, `test-s` and `s/test`: the counted tests and the seconds of
    the stages that counted them.
  - `full` and `full-s`: the runs with a `full` selection and their seconds.
  - `reuse`: the files reused out of those evidence split.
  - `reused-runs`: the runs a covering record replaced whole.

  Under each row is one line per command. A record without `project` is
  skipped; an empty project or version shows as `-`.
- No evidence record or report carries a stage time.

## Pre-push gate

`<gate> --run` reads the pushed refs from stdin; `<gate> --paths <path>...`
prints the selection for those paths and runs nothing.

1. Set aside each `refs/tags/*` line whose commit a remote-tracking ref
   already contains, printing `pre-push: <ref> skipped`: it brings no new
   commit. A push of such lines only finishes here. Then check that the
   pushed commits of the other lines are what the checkout holds.
2. Select tests from the changed paths with the project's selection policy
   and print the selection. A selection failure aborts the push (exit 2).
3. Run the project's static checks that the changed paths select.
4. For each pushed commit, decide whether an `atc integrate` evidence record
   of a run on the same inputs covers this push's selection and stages
   (§ Input evidence). The records of a chain of integrations from the
   push range's base to the pushed commit cover it together
   (`shared/conformance/verification-evidence/README.md` § Reuse). When every
   pushed commit is covered, print `tests REUSED` for each and finish.
5. Otherwise print `tests RUN` with the reason and run the stages.

Steps 3 to 5 write stage-time records with the command `prepush`
(§ Stage times).

A record covers a push only when its selector name and stage list are the
gate's own. A record written by a testkit version that differs in either
covers nothing, and a push with no other record runs the stages.

The hook is one line: `exec uv run --frozen <project's uv options> python
<gate> --run`.

## ATC-managed paths

`atc_testkit.managed` tells the files ATC manages in a project from what
`atc sync` writes there, never from a list of a release's files:

- a file under `.atc/` outside `.atc/tasks/`: sync's by path, since every
  `owned` target of the manifest lies there (`docs/LAYOUT.md`
  § The manifest);
- `.atc/tasks/<name>.yaml`: a task record;
- a file of `<dir>/skills/<name>/`, any harness directory, when that
  directory's `SKILL.md` frontmatter carries
  `managed-by: agent-traffic-control`: a skill copy sync renders. A copy the
  range deletes is read at the range's base, or before the commit that
  deleted it.

A file a later release adds under `.atc/`, or a new shared skill, is
managed with no testkit upgrade. A file sync creates once and then leaves to
the project (`create-only`, the pointer line in `AGENTS.md`) is the
project's.

The shared selector classifies a managed path before every other rule: it
selects the tests that name the file and no other, since no product code
reads it. `SelectionPolicy.root` names the repository whose skill copies are
read; without it only the path rules apply, and a skill copy follows the
project's rules. The verifier counts a managed path as documentation-only
(governance `VERIFICATION.md` § Documentation-only verification).

## Declared dependents

A test that reads a file without importing it (a glob over scripts, a
file's text, a directory listing, a child process) sits on no import edge,
so the project declares it in the optional `[tool.atc-testkit.dependents]`
table of the test directory's `pyproject.toml`:

```toml
[tool.atc-testkit.dependents]
"scripts/tests/test_mutation_targets.py" = ["scripts/verify_*_mutations.py", "packages/*/src/**/*.py"]
```

- A key is a `test_*.py` file or a directory holding one, relative to the
  test directory, as pytest receives it. Its value is a non-empty list of
  path patterns relative to the repository top, as the changed paths of
  `atc test ID` step 2 are: the files that test reads.
- A pattern is `/`-separated and case-sensitive. `*` is any run of
  characters within a segment, `?` one character, and a `**` segment any
  number of segments. A pattern with neither `*` nor `?` names itself and
  everything below it. A pattern is not empty, does not start with `/`, and
  holds no `\`, `[`, `]`, no drive, no empty, `.` or `..` segment, and no
  `**` inside a longer segment.
- A key one of whose patterns matches a changed path is selected. A
  declaration adds no closure: a declared test brings in no test that
  imports it. A selected path below another selected directory is dropped.
- The declaration is checked before any test runs. Each problem below stops
  `atc test ID` (every form), the gate and the verifier with
  `ATC_CONFIG_INVALID` (exit 9), naming the first problem and how many
  more. The testkit contract check (`atc_testkit.check`) reports each one:
  - `dependents: <key>: not a list of path patterns`
  - `dependents: <key>: no such test file or directory`
  - `dependents: <key>: <pattern>: invalid pattern`
  - `dependents: <key>: <pattern>: matches no file`, for a pattern no file
    or directory under the repository top matches, so a rename that leaves
    a declaration behind stops the next run.
- `atc test ID` adds the declared tests to its related run (§ Commands).
  Every `select` a `Project` carries adds them to its selection, so the
  pre-push gate and the verifier run them, after the paths the project's
  own selection gives, once a `Selection` subclass has rewritten its groups;
  a full-suite selection is unchanged. Each adds the reason
  `<path>: declared dependent <key>`. The mutant selection of
  `atc test ID --mutants` does not read them: a declared test that reads a
  file's text would fail on every edit and count as the mutant's killer.

## Default import edge

A test directory whose `[tool.atc-testkit]` has no `selector` key gets the
import edge from the testkit itself, for `atc test ID`'s related run and the
mutant selection of `atc test ID --mutants` (§ Commands). It reads files with
`ast` and imports no project code. Paths are those of `atc test ID` step 2
less the test directory's prefix; a path outside it adds nothing.

- **Modules.** A changed `.py` path names a module under the deepest root that
  holds it: the test directory's `packages/*/src` and `src`, and the
  directories its `[tool.pytest.ini_options]` `pythonpath` lists inside it.
  `__init__.py` names its package. A removed file names its module too. A
  changed `.py` file in a directory that holds a `test_*.py`, a test file
  included, is also a helper module: in a directory with no `__init__.py` it
  is named by its stem, for the test files of that directory alone, else by
  its package name; and in both by its path from the test directory, where
  pytest runs, as in `tests.test_a`. Other files name none; declared
  dependents cover them (§ Declared dependents). A helper module is a module
  whose deepest root is neither a `packages/*/src` nor `src`, a file of a test
  directory, or a `test_*.py` wherever it lies, which other test files may
  import; a `conftest.py` is none.
- **Test files.** Every `test_*.py` of the test directory, outside
  directories whose names start with `.` or `_` and `node_modules`, at any
  depth. Every import counts, inside functions too: `import a.b.c` and
  `from a.b import c` give `a`, `a.b` and `a.b.c`. A relative import is
  resolved when the file's directory holds `__init__.py`. `from P import X`
  also gives the module `P/__init__.py` takes `X` from by `from .m import X`
  or `from P.m import X`, one hop, explicit names only. A test file that does
  not parse under the testkit's interpreter is selected with the line
  `UNPARSED <test path>`.
- **Selection.** The changed test files, and the test files that import a
  changed module directly or through a chain of helper modules: the walk
  follows each helper module's imports, read as a test file's are, and stops
  at a module of `packages/*/src` or `src` that is no test file. When the paths name a changed
  module, every helper module that does not parse is taken to reach it, with
  the line `UNPARSED <path>` once per such module. A changed `conftest.py`
  below the test directory selects its directory, and a selected path below
  it is dropped; a module a `conftest.py` reaches, by an import or a
  `pytest_plugins` name and then through helper modules, counts as that
  `conftest.py`. A changed `conftest.py` at
  the test directory itself runs the full suite: pytest gets no path, as
  under `--all`, with the line `FULL conftest.py at the tree root`, and the
  `RELATED` line reads `all test paths`.
- **Limits.** Two importers of a test file or helper module are missed: a file
  of another directory that imports it by its stem alone, where `pythonpath`
  does not list that directory, and, in a tree with a `selector`, the
  importers of a deleted test file. The verifier's full run catches both.
- The run prints `SELECTOR default import edge` before these lines. A
  declared `selector` takes precedence; one that fails gives the changed test
  files and their importers (§ Commands). The mutant selection takes the test paths alone: a mutant whose
  edits select the full suite gets no test from the edge.

## Lint stage

The lint stage runs the repository's `.pre-commit-config.yaml` through
pre-commit before any test: the static rules that read files and syntax
trees and run no product code. One list serves every entry, and every entry
but the commit hook runs it over every file of the tree, so a rule that
changed, in a topic or by `atc sync`, checks the files it did not touch at
the next run:

- the commit hook pre-commit installs, over the staged files;
- `atc test ID`, before its tests, and `atc test ID --lint` alone
  (§ Commands), over every file of the tree, untracked ones included;
- the integration verifier (`pre-commit run --all-files` in the
  candidate), with the token `LINT_FAILED` (§ Integration verifier);
- the CI job.

Its rules:

- A repository adopts the lint stage by holding `.pre-commit-config.yaml` at
  its root. Without it, `atc test ID`, `atc test ID --lint` and the
  verifier print `LINT_NOT_CONFIGURED: no .pre-commit-config.yaml at
  <root>; the lint stage is not adopted and does not run` and go on, with
  no lint row and no `LINT_FAILED`.
- pre-commit runs as `python -m pre_commit` with the interpreter the tests
  run with, so a repository with the config pins `pre-commit` in its
  development dependencies (`atc_testkit.check`). With the config, a stage
  that cannot run, pre-commit missing or a hook environment that fails to
  build, is `LINT_FAILED`.
  Hook environments live in `PRE_COMMIT_HOME`, `~/.atc/cache/pre-commit`
  (`ATC_HOME.md` § Cache).
- Vale runs as the `vale` hook of its own repository, pinned by `rev`, with
  `language: golang`: pre-commit downloads the Go its `language_version`
  pins and builds Vale from source, so a host needs no Go of its own. The
  first run on a host downloads that Go and Vale's modules and builds the
  binary, about 35 seconds and 300 MB in the hook cache on the workspace's
  Windows host; later runs reuse the environment. A new `rev` or
  `language_version` builds again. The build reports `vale version master`,
  since `go install` sets no version; the `rev` is the version.
- Vale reads `shared/lint/vale.ini` (in a project `.atc/lint/vale.ini`),
  whose `ATC` style holds the role-term rule (`error`: a role term written
  in another language) and two that only report (`warning`): `the owner`
  in lower case, and wording that may narrate a change (`previously`,
  `used to be`, `no longer`).
- A failure ends the run before pytest. `atc test` prints each failed hook as
  `FAILED <name> (<id>)` with its first ten findings, 40 lines in all, or
  pre-commit's last lines when no hook failed, then `STOP LINT_FAILED: pre-commit exited <code>; log <path>`, and
  exits 1; the log is `<scratch>/runs/<UTC time>-lint.log`. The integration
  verifier and the pre-push gate print the same lines. A pass prints
  `LINT PASS every file; log <path>`.
- In a task's worktree, `--all-files` reads the files an index names, and
  the worktree's own index omits its untracked files. The run copies that
  index to `<scratch>/lint.index`, adds every file to the copy with
  `git add -A`, which hashes only the files that differ from it, and runs
  pre-commit with `GIT_INDEX_FILE` naming the copy; it deletes the copy when
  pre-commit ends. The worktree's own index is never written. Every hook
  inherits `GIT_INDEX_FILE`, so a hook that reads the index through Git sees
  the copy, untracked files included; a hook that removes the `GIT_*`
  variables, such as the link check `atc_testkit.docs --tracked`, reads the
  worktree's own index and skips them until they are added.
- An export (`--sha`) is no Git working tree, and pre-commit runs only in one:
  the run gives the export a temporary Git directory
  (`docs/development/TESTKIT_INTERNALS.md` § Lint stage of an export).
- After `atc sync` delivers stricter rules, every topic of that project
  whose tree still holds a file they reject fails the lint stage, at
  `atc test` and at the verifier, until a commit on `main` fixes the file;
  the lint stage has no bypass.
- `atc sync` delivers the shared rules to a project's `.atc/lint/`
  (`ruff.toml`, `markdownlint.jsonc`, `vale.ini` with `vale/ATC/`) and
  keeps them current; the project's
  ruff settings extend them with `extend = ".atc/lint/ruff.toml"`, its
  `.markdownlint-cli2.jsonc` with
  `"config": {"extends": ".atc/lint/markdownlint.jsonc"}`. Files in
  `.atc/lint/` run nothing by themselves.
- A project adopts the lint stage in one commit of its own
  (§ Upgrading a project's testkit, step 7). pre-commit has no include, so
  the project owns its `.pre-commit-config.yaml` from then on. Sync never
  creates it, so a re-sync adopts nothing (`docs/LAYOUT.md` § The
  manifest).

## Integration verifier

The verifier runs with the candidate tree as its working directory. It
refuses by printing a token as the first stderr line, a summary after it, and
exiting 1, or exiting 9 for `ATC_TMP_UNSUITABLE`; any unexpected fault refuses
with `VERIFIER_ERROR`. Its `PACE` and `WARNING` lines go to stdout, so that the
token stays first. Checks run in this order:

| Check | Token |
| --- | --- |
| The four `ATC_*` inputs are present | `VERIFY_ENV_MISSING` |
| Each `*_SHA` input is a full object ID | `VERIFY_ENV_INVALID` |
| The verifier's tree, its working directory and `ATC_CANDIDATE_DIR` are one directory | `CANDIDATE_DIR_MISMATCH` |
| `HEAD` is `ATC_INTEGRATION_SHA` | `CANDIDATE_HEAD_MISMATCH` |
| `ATC_EXPECTED_MAIN_SHA` is an ancestor of the candidate | `EXPECTED_MAIN_NOT_IN_CANDIDATE` |
| `ATC_REVIEWED_SOURCE_SHA` is an ancestor of the candidate | `REVIEWED_SOURCE_NOT_IN_CANDIDATE` |
| Every product module the tree defines, and every one the search path offers under the project's prefixes, imports from inside the candidate, on pytest's search path | `CANDIDATE_IMPORT_MISMATCH` |
| Every source root of a product namespace package that the tree holds is among the locations that namespace imports from | `CANDIDATE_IMPORT_MISMATCH` |
| The expected-main to candidate range changes at least one path | `EMPTY_INTEGRATION_DIFF` |
| The selection for that range can be computed | `SELECTION_FAILED` |
| The project's static checks that run first | the project's tokens |
| The toolchain's lock check, `uv lock --check` | `UV_LOCK_CHECK_FAILED` |
| The lint stage over every file, when the candidate holds `.pre-commit-config.yaml` (§ Lint stage) | `LINT_FAILED` |
| `python -m atc_testkit.check --installed` | `TESTKIT_CONTRACT_FAILED` |
| Repository-wide collection, when the range changes a test, test helper, fixture or `conftest.py` | `COLLECTION_FAILED` |
| The project's other static checks | the project's tokens |
| The stages | `TESTS_FAILED`, `NO_TESTS_COLLECTED`, `WORKER_WAIT_TIMEOUT` (§ Host worker budget), `STALL` (§ Running and logging) |
| `HEAD` is still `ATC_INTEGRATION_SHA` | `CANDIDATE_HEAD_MOVED` |
| The tree is clean, untracked files included | `CANDIDATE_DIRTY` |

- A project static check keeps its own condition on the changed paths and
  says whether it runs before the shared checks.
- A stage or a static check that stalls refuses with `STALL`: the second
  stderr line is `<stage> stage stalled: no output for <n>s; log <path>`, the
  log's last twenty lines follow, and the last line is
  `hint: read the end of <log>; a test that hangs is a test failure`.
  `atc integrate` stops with `VERIFICATION_FAILED` quoting the first two
  lines, and writes the candidate's FAIL record, as for any failure; for
  another refusal it quotes the token and the last line, which names the
  failing test.
- The optional inputs `ATC_TASK`, `ATC_PROJECT` and `ATC_VERSION` name the
  tasks, project and atc version the stage-time records carry
  (§ Stage times). The verifier needs only the four other inputs.
- A range is documentation-only when the selection names no test and every
  changed path is either Markdown that is not automation Markdown
  (`AGENTS.md`, `CLAUDE.md`, or a file under a prefix the project names) or a
  path ATC manages: a task record `.atc/tasks/*.yaml`, `.atc/atc.lock`,
  `.atc/README.md`, a file under `.atc/governance/`, or a file of a skill
  copy under `.claude/skills/<name>/`, `.agents/skills/<name>/` or
  `.dsh/skills/<name>/` whose `SKILL.md` carries
  `managed-by: agent-traffic-control` (read at the range's base when the
  range deletes it). A skill copy without that line is the project's own
  and stays automation Markdown. Such a range ends after the lint stage,
  which holds the link check (§ Documentation check).
- After a pass the verifier writes the verification report to the path in
  `ATC_VERIFICATION_REPORT`. A report that cannot be written leaves the
  verdict a pass.
- The gate and the verifier of a project share one selection policy and one
  stage definition, which is what lets a record of one be reused by the other.
- The workspace root's own verifier, which builds the testkit rather than
  vendoring it, is `docs/development/TESTING.md`.

## Input evidence

A passed test file is recorded against the inputs it ran on, so a later run
on the same inputs takes the record in place of running the file again.
A run's input set and input digest are
`shared/conformance/verification-evidence/README.md` § Input set: the
commit's files less the paths the project's verifier classifies as no
check's input (for the workspace root its documentation-only paths, for a
consumer its managed files and the Markdown the selection maps to no test).
The candidate and gate records of that README carry the same digest
(`report.inputs`).

The classification calls the project's `select` once for each managed or
non-automation Markdown path of the commit, hundreds of times in one process,
because `select` may be any function of the whole list of paths: its answer
for a list does not give its answer for each path.
`atc_testkit.selection.test_sources` parses each distinct test source once
per process and reads the files on every call; a `select` that parses or
scans files in its own code must keep the result between its calls.

- A record, schema `atc-input-evidence/1`, lies in the repository's Git
  common directory and stands for one test file that passed under one
  category expression, selector, platform, time slack and set of dependency
  inputs; a run reuses it only where all of them match and the record's
  expression selects every test the run's expression selects. Its format and
  lookup are `shared/conformance/verification-evidence/README.md` § Input
  evidence.
- The installed `atc` and a project's vendored testkit may have different
  versions. `atc test` files its records for the vendored one, back to the
  oldest version whose `atc test` starts pytest in the same way; the worker
  options and the report file do not count. For a project outside that range
  the evidence line says that it does not reuse the records.
- Records older than 14 days are deleted. A failure while reading or writing
  evidence never changes a verdict: the files run.

The integration verifier runs, in each pytest stage of a candidate, only
the files no record covers. It reads the records for every stage before the
first one starts, printing `<stage>: REUSED <n> files, RUN <m> files` for each;
a stage every file of which is covered does not run. After the final-state
rows pass it records each file the stages ran whose every test passed. A
non-Python toolchain reads no input set: it runs its stages whole after
printing `input evidence: not used by the <toolchain> toolchain`, and its
verification report's `inputs` is `null`.

`atc test ID` records too, when it runs the related tests or `--all`, not an
explicit run of pytest arguments, and the tree equals its commit before and
after the run: the worktree with that commit at `HEAD` and a clean status, or an
export still equal to its commit.

Before the tests, the tree's own verifier argv file runs with
`ATC_INPUTS_OF=<commit>`, for an export as well: it classifies the commit's
input set, and it builds the environment the verifier would have, at
`<scratch>/reference` (`UV_PROJECT_ENVIRONMENT`), which is removed again. The
run is recorded only when its own environment has the same interpreter
version, the same distributions and the same import path, and when every
module of the source roots, those in directories without `__init__.py`
included, is found at its own file there without `PYTHONPATH`; none is
imported for that. The import path is read outside pytest, so a project that
puts a source root on it by pytest's `pythonpath` alone is told that the run
needs `PYTHONPATH` and gets no record. When something differs, the argv first
runs once in the tree, so uv can complete the tree's `.venv`; a `.venv` left
without an interpreter ends the command with `VENV_MISSING`. The argv gets the
caller's environment without the variables § Isolated environment removes. No
code runs in the source checkout; an export that already holds a `.git`
records nothing, and neither does a run whose classification takes more than
600 seconds.

The run records each file whose every test passed, none skipped, under the
expression it used, and prints `EVIDENCE <n> test files recorded for <sha12>
(inputs <digest12>, testkit <version>)` or `NOTE input evidence: not recorded:
<reason>`. The tests run and count either way.

## Documentation check

`atc_testkit.docs` checks the relative links of Markdown, one rule set for
every project.

- A link target outside code (inline links, images and reference
  definitions; fenced blocks and inline code are skipped) without a URL
  scheme must name an existing path. A path starting with `/` is read from
  the repository root; a `?query` is ignored and `%XX` is decoded.
- A link that leaves the repository is a problem, `relative link escapes
  the tree`, unless the caller allows links out, to a sibling repository
  for example.
- A Markdown file that is missing, not UTF-8 or empty is a problem.
- With anchors, a `#fragment` must name a heading, as GitHub numbers a
  repeated one, or an HTML `id` or `name` of the Markdown file it points
  into.
- A project can exclude Markdown files it must never change, frozen
  records for example: an excluded file is never read as a link source, in
  any mode, while links from other files into it still resolve and still
  have their anchors checked. A glob matches the repository-relative POSIX
  path with `fnmatch` rules, case-sensitive, `*` also matching `/`, so a
  broad glob such as `*.md` excludes every file and turns the check off:
  name the exact files or the narrowest directory pattern. A glob that
  matches no file is not an error, so a stale one stays in the project's
  lint hook until a reader removes it.
- `python -m atc_testkit.docs --tracked` checks every Markdown file Git
  tracks, so a deleted or renamed target breaks its links in any file;
  paths in place of `--tracked` check those files. It prints one
  `path:line: message` per problem and exits 1 on any; `--anchors` and
  `--allow-outside` turn on the two options, and each repeatable
  `--exclude GLOB` excludes the files it matches.
- The lint stage runs it as a `local` hook of the repository's
  `.pre-commit-config.yaml` with `--tracked`, `pass_filenames: false` and
  `always_run: true`; the hook's `entry` carries the project's
  `--allow-outside`, `--anchors` and excludes, for example:

  ```yaml
  - id: markdown-links
    name: Markdown relative links and anchors
    entry: uv run --frozen python -m atc_testkit.docs --anchors --tracked --exclude "docs/archive/A00[1-6]_*.md"
    language: system
    pass_filenames: false
    always_run: true
  ```

## Child processes

A test starts a child process through the testkit's `start` or `run`.

- The child and everything it starts belong to one Windows Job (a process
  group on other platforms). The teardown of the test that started it ends
  the whole tree and waits for it; `run` does so when it returns, also on a
  timeout.
- A child opens no console window. On Windows the testkit starts it on a
  windowless console (`CREATE_NO_WINDOW`), which the processes it starts
  inherit. A venv `python.exe` is a redirector that passes its console to
  the interpreter it starts; started without a console (`DETACHED_PROCESS`)
  it has none to pass, and the interpreter allocates a new visible one.
- A test whose subject is a detached or new-console launch passes its own
  creation flags through `start`. A new console starts hidden
  (`CREATE_NEW_CONSOLE` with `STARTF_USESHOWWINDOW` and `SW_HIDE`). A launch
  that still shows a window carries `interactive_desktop`.
- At the end of a session the controlling process lists every live process
  whose command line names that session's pytest base directory, excluding
  itself and its ancestors, and fails the run with `CHILD_PROCESSES_ALIVE`
  when one is still listed after up to 10 seconds, or the shorter window the
  ini option `atc_testkit_reap_seconds` gives (above 0 and up to 10; any other
  value stops the run as a usage error, `REAP_SECONDS_INVALID`). A process that a test ended
  itself, for example through a kill-on-close Job of its own, leaves the
  testkit's Job before its teardown finishes, and that wait covers the rest of
  it. Sessions with different base directories never fail one
  another; two runs given the same scratch at the same time share one and are
  not supported.
- The testkit reads the process list and command lines itself, through the
  standard library and the tools the operating system ships (`ps` outside
  Windows). It imports no product code and no third-party package for it.

## Processor use

On Windows every pytest process that loads the plugin, the xdist workers
included, declares that its execution speed is not to be throttled, so
Windows does not hold it to a hybrid processor's efficiency cores, and
lowers its own priority from `Normal` to `BelowNormal`, so the desktop goes
first. A pytest process at another priority keeps it: `Idle` and
`BelowNormal` reach it from its caller, while a virtual environment's
interpreter starts at `Normal` under a caller above that and is lowered.

The processes a run starts are declared too, since the declaration is not
inherited:

- Every process the stage Job holds (`atc test ID`, its `--mutants` runs,
  `atc run`, the gate's and the verifier's stages), and every process of a
  verifier run that `atc integrate` starts, is declared as soon as Windows
  reports to the Job that it started. The report comes after the start, so
  its first moments may pass undeclared. Windows does not guarantee each
  report; the Job's processes are therefore also listed every half second,
  and one that was missed is declared then. Each keeps the priority it
  inherited.
- The process that holds the Job (`atc`, the gate) declares itself, and
  keeps its priority.
- A process a test starts through `atc_testkit.children.start` is declared
  before it runs.
- A process that cannot be opened or refuses the call runs as it would
  otherwise; the run goes on.

While the host's pace is `low`, the process that holds the Job sets the Job's
processor affinity to the efficiency cores, and sets it back to all processors
when the pace rises. Every process of the Job moves at once, nested Jobs
included. The declaration above stays in force. `atc run` starts its command
at `BelowNormal` when `atc` itself runs at `Normal`.

No system setting and no other program changes. Where Windows lacks the call
nothing changes, and where it refuses the call only the priority does; the
tests run either way. Other systems are unaffected.

## Private desktop

How a run keeps the windows it opens off the desktop the user is working on.
Windows only; on other platforms a stage starts normally.

- The testkit starts a command on a new Windows desktop created for it. The
  command and every process it starts open their windows there. Its stdout
  and stderr arrive merged, stdin is empty, and waiting for it returns the
  exit code and releases the desktop.
- The desktop holds the windows a process creates itself, Tk windows among
  them, and xdist workers run on it. A console window is created by the
  console host, and a visible one appears on the interactive desktop
  whatever desktop the process that allocated it runs on.
  Consoles stay hidden through the launch flags: § Child processes for the
  children a test starts, and the product's own flags for the processes
  product code starts.
- When the desktop or the process cannot be created, the stage runs on the
  interactive desktop and one line says so. The log header records `private`
  or `interactive`.
- A test that needs the interactive desktop (native tray icons are the
  known case) carries `interactive_desktop` and runs in the
  `interactive` stage, which still shows windows.
- `atc test ID` and `atc test ID --mutants` run on a private desktop and
  exclude `interactive_desktop` tests, saying so in one line:
  `NOTE private desktop: interactive_desktop tests are excluded; ATC_PRIVATE_DESKTOP=0 runs on the interactive desktop with them`.
  `ATC_PRIVATE_DESKTOP=0` runs on the interactive desktop with those tests
  included. Unset and `1` are private; any other value is refused with
  `PRIVATE_DESKTOP_INVALID` (exit 9) before any test runs.
- `atc test --private -- <command> [args...]` runs one command on a private
  desktop (§ Commands); `atc_testkit.desktop.run(command, cwd=, env=)` does
  the same for a Python caller. A project script that starts pytest itself
  goes through one of them.
- A pytest run started directly, outside these, runs on the desktop it was
  started from. On that desktop the plugin's guard refuses a Tk window:
  - The guard is on when the session's own desktop is `WinSta0\Default`.
    `ATC_DESKTOP_GUARD` overrides the detection: `0` off, `1` on, unset
    automatic; any other value stops the run as a usage error
    (`DESKTOP_GUARD_INVALID`, exit 4).
  - A Tk root created for a test not marked `interactive_desktop` is refused
    before Tcl creates the window: `tkinter.Tk()` with `useTk` true and
    `Tk.loadtk` raise `INTERACTIVE_DESKTOP_WINDOW` naming the test and the two
    ways out, `atc test ID` or the marker. The test's report is failed at
    teardown as well, so code that catches the exception does not hide it.
  - A fixture's setup and teardown count as part of the test being set up or
    torn down, so a module- or session-scoped Tk fixture set up for a marked
    test passes. A root created at collection, or at session start before
    any test, is refused and stops the run.
  - `tkinter.Tcl()` opens no window and passes. The plugin imports `tkinter`
    only when the guard is on; a Python without it has nothing to guard.
  - A window opened by a child process a test starts is outside the guard;
    the private desktop, which the child inherits, is what covers it.

## CI runner

CI starts pytest through the testkit's runner, which adds to pytest's own
output, for each failing test: one line of context as JSON, one line per
exception of the cause chain with the root cause first, and the last 4000
characters of the report. At interpreter shutdown it lists the non-daemon
threads still alive. A project may add fields to the context line and hints
to the summary, and may name one initialization function, which the runner
calls before pytest starts, for preparation only that project needs.

The runner gives its own process the BLAS thread default of § Isolated
environment before anything else, so its pytest and every stage it starts
get it. OpenBLAS reads the variable when it loads: a project's own runner
script that imports numpy or scipy, directly or through its modules, before
it calls the runner's `main` gets no default.

## Commands

The test commands a review or a developer runs are forms of `atc test`, one
implementation on every platform. A machine that runs them has `atc`
installed (`uv tool install` of a tag, `WORKFLOW.md` § Installing a release), as
integration already requires. Every variable ATC itself defines starts with `ATC_`.

No run has confirmed this on a cloud writer host, a clone with no
`workspace.yaml`: installing `atc` from a clone there and running
`atc test ID` against a project clone is untried, and what such a host runs
when it has no `atc` is not decided.

`atc <command> [<subcommand>] --help` prints a usage line that starts with
`usage: atc <command> [<subcommand>]` and exits 0; output the console cannot
encode is written as backslash escapes. A wrong form prints the usage on
stderr and exits 2, and no option is matched by an abbreviation. A command
that imports a module the installed `atc` lacks stops with
`ERROR MISSING_DEPENDENCY` (exit 2) naming the module and the reinstall
command of the root's `AGENTS.md`.

### `atc test ID [--sha SHA] [--all] [-v] [-- PYTEST_ARG...]`

One isolated pytest run for the task `ID` after the lint stage
(§ Lint stage), its output kept in a log. By default it runs the related tests, the test files changed since the record's
`base_sha`, the test files that reach a changed module directly or through
helper modules (§ Default import edge), and the declared dependents of the changed paths
(§ Declared dependents), in the task's worktree, in the scratch `<ID>`
(`ATC_HOME.md` § Test scratch). `--sha SHA` runs them in an export of `SHA`,
in the scratch `<ID>-<sha7>`, whose environment is built once; `--all` runs
the full suite. Pytest arguments after `--` make an explicit run: pytest gets
exactly those, with no related selection, with or without `--all` (step 2).
The test directory is the shallowest directory, at most two
levels below the repository root, whose `pyproject.toml` has
`[tool.atc-testkit]`; the run's timeout is that table's `timeout`. A project
with no such directory refuses with `NO_TESTKIT`, and its tasks use
`tests: none`. `-v` streams pytest's output. Every run first prunes stale
scratch entries. In order:

1. Before the run, each refusal exits 9 and runs no test. `ID` has the task
   form `ATC-0008`; another form stops with `TASK_INVALID`. The scratch is
   checked without creating it: `SCRATCH_OUTSIDE_TMP`,
   `SCRATCH_PATH_TOO_LONG`, `SCRATCH_NOT_RESOLVED`, and
   `SCRATCH_NOT_CREATED` for a path that holds a file. The tree is the
   task's worktree or the export: `TREE_NOT_FOUND`. The interpreter is that
   of the tree's environment (§ Toolchain); without one, `VENV_MISSING`,
   whose hint names `uv sync --locked` and the project's `AGENTS.md`
   preparation, and never another Python. Only then does the scratch get its registry line
   (`ATC_HOME.md` § Scratch registry) with the task, and after that its
   directory and `qdr`; a scratch whose line names another task stops with
   `SCRATCH_TASK_MISMATCH`, and one that cannot be made with
   `SCRATCH_NOT_CREATED`. Then the tree's `[tool.atc-testkit.dependents]` is
   checked, in every form: `ATC_CONFIG_INVALID` (§ Declared dependents). So a
   refusal before the line leaves no directory, and a later one leaves the
   scratch registered.
2. Unless `--all` or pytest arguments are given, the related tests come
   from the tree's `[tool.atc-testkit]` `selector`, a list of strings: the
   argv of a command that takes changed paths as arguments and, with `--direct` after them,
   prints the changed test files and the test files that reach a changed
   module by the rule of § Default import edge as a JSON array on its last line. It runs with the run's Python and
   the tree as its working directory. The changed paths are
   `git diff --name-only <base_sha>` and the untracked files of the tree's
   working tree, relative to its top; for an export, the diff from
   `<base_sha>` to the exported commit. The
   test files that import a test file it printed, directly or through helper
   modules, are added to its answer; a printed directory stands for the test
   files below it. A selector that fails with `--direct` gives the changed
   test files of the tree and the test files that import them; a tree with no `selector` key
   gets the testkit's default import edge and its lines
   (§ Default import edge). The declared dependents the
   changed paths select join them (§ Declared dependents), each one the
   selector did not print with the line
   `DECLARED <test path> <- <first changed path it matched>`, plus
   ` (+<m> more)` when it matched more. The line
   `RELATED <base>: <n> changed paths, <k> test paths` follows; with
   none selected, `NO_TESTS no test selected` ends the command with exit 0.
   Pytest arguments after `--` select nothing: pytest gets exactly those
   arguments, and the run's stage-time record has `selection` `explicit`,
   `selection_reason` `pytest arguments` (§ Stage times). The run's label,
   which names its log and its stage, is `explicit` for such a run, `all`
   under `--all` alone, else `related`.

3. Remove every `HAMI_*` variable. Point each data-root variable the tree's
   `[tool.atc-testkit]` names, and `QUANT_DATA_ROOT` when it names none, at
   `<scratch>/qdr`. Point the toolchain's bytecode variable,
   `PYTHONPYCACHEPREFIX`, at `<scratch>/pyc`, so no child of the run (the
   guard, the selector, pytest) writes bytecode into the tree. Make the
   scratch the temporary directory. `ATC_TEST_TIME_SLACK` passes through
   and is checked first: `TIME_SLACK_INVALID` (§ Time slack). Git Bash's
   `/tmp` stays the user's own directory (§ Git Bash's /tmp).
4. Set `PYTHONPATH` to the tree's `packages/*/src` and `src` directories. One
   that is absent after entering the tree is refused with
   `PYTHONPATH_MISSING` (exit 8).
5. Import every regular package under those directories, descending through
   namespace directories, and require each to load from inside the tree.
   Then locate, without running it, every regular package of each other
   project in the tree, a `src` directory beside a `pyproject.toml` up to
   three directory levels below the tree (directories named `src`, `tests`,
   `test` or `node_modules`, or starting with `.` or `_`, are not entered),
   and require each the interpreter's environment resolves to lie inside the
   tree; one it does not resolve is not used and passes. Either failure is
   `COPY_IMPORT_MISMATCH` (exit 8), whose last line names the copy's own
   environment as the next step. This guard is what proves the copy, not an
   installed checkout, is what runs: an environment built from another
   checkout installs that checkout's packages, and the guard names them.
   Every process the run starts after the guard (the selector, pytest) gets
   the verifier's environment, § Isolated environment, built from the one
   steps 3 and 4 made, with the scratch as the run's working directory: so
   `HOME` and `USERPROFILE` name `<scratch>/home`, the uv, Python and ruff
   caches are those under `~/.atc/cache`, and the project's credential
   variables are removed. The data-root variables keep `<scratch>/qdr`.
   The lint stage then runs over every file of the tree (§ Lint stage); a
   failure ends the command with exit 1 before any test.
6. Run pytest with `PYTHONUNBUFFERED=1`, `-q`, `-p no:cacheprovider`,
   `--basetemp <scratch>/bt` (`<scratch>/bts` in a sandbox that restricts the
   process's token, § Isolated environment) and, when xdist is installed, the
   run's worker option, its output written as it arrives to
   `<scratch>/runs/<UTC time>-<label>.log` after the § Running and logging
   header. With xdist installed, pytest arguments without `-n` run the
   default count of § Stages, as `-n auto` and `-n logical` do: in the host
   pool up to the pool size, at most one worker per 8 collected tests, down
   to 2 workers, and a grant of 1 runs in-process as `-n 0`. `-n 0` runs
   serially, and `-n K` runs K, cut by memory and the pool (§ Host worker
   budget). A project's own `-n` in `addopts` comes before the run's option,
   so the run's option wins. A run of two workers or more adds
   `--dist loadgroup`, as the parallel stage does (§ Stages): pytest-xdist's
   default hands out tests in blocks, so a block of slow neighbouring tests
   can keep one worker busy after the others are done, and the groups of
   § Stages have no effect. It outranks a `--dist` in `addopts`; one among the
   pytest arguments is kept. The console shows `LOG <path>` first, then the
   private desktop's exclusion line (§ Private desktop), the `workers:` line
   of a parallel run (§ Stages), and, with `-v`, the output too.
   A run without `-n` is parallel under this testkit; `-n 0` keeps it
   serial.
7. A run that may record input evidence prints its evidence line
   (§ Input evidence). The run's stage-time line (§ Stage times; none after an interrupt), then one summary line, ends the command: `PASS`, `FAIL`, `NO_TESTS`,
   `INTERRUPTED` or `ERROR exit <code>`, pytest's counts, the failed and
   errored tests by node ID, without the `@<group>` that `loadgroup` appends,
   and the log path, before it `slowed <n>m of <m>m` for a run slowed for a
   minute or more. A run that the timeout ends
   prints the log's last fifteen lines and `TIMEOUT` (exit 124); one the
   caller interrupts prints them and `INTERRUPTED` (exit 130). A run that
   stalls prints its `STALL` line with the log's last twenty lines and the
   summary `STALL` (exit 124, § Running and logging). None ever reports a
   pass. Otherwise the exit code is pytest's.

Before step 6 the run takes its host worker tokens, and the timeout counts
from then; a wait past its limit stops it with `WORKER_WAIT_TIMEOUT` (exit
124) before pytest starts, and an interrupt during the wait stops it with
`INTERRUPTED` (exit 130) before pytest starts (§ Host worker budget).

### `atc test ID --lint [--sha SHA]`

The lint stage alone (§ Lint stage), in the task's worktree or with `--sha`
in the export of `SHA`, over every file of the tree: steps 1 to 5 of the
run above, which end with the lint stage, and no test.
It takes no tests and no `--all`. Exit 0 when it passes or prints `LINT_NOT_CONFIGURED`, 1 on
`LINT_FAILED`. A reviewer runs it before reading the diff (atc-review
skill, `references/reviewer.md`).

### `atc test ID --mutants FILE [--sha SHA] [-- TEST...]`

Applies each mutant of `FILE` alone to the export of `SHA` (the branch tip
when `--sha` is absent) in the scratch `<ID>-<sha7>`, through the isolation of
`atc test ID`. The judging tests are the `TEST...` after `--`, which judge
every mutant. Without them, each mutant is judged by the tests the tree's
`selector` picks with `--direct` for the paths its edits name, or the
default import edge without one (§ Commands, `atc test ID` step 2;
§ Default import edge), without the declared dependents
(§ Declared dependents), followed by its own `tests`; a mutant that gets none
stops the command with `NO_TESTS` before the baseline. That list goes to
`<scratch>/mutants-selected.json` with each mutant's `tests` filled in and
`selected: true` on a mutant that named no `tests` of its own, and
the baseline runs their union, never the task's related tests. Each run is pytest with `-x` and a
900-second timeout, its tests naming each path once: a path or node ID equal
to or below another among them is left out, since pytest given a directory
and a path in it collects only the narrower; an option and the value of an
option that takes one stay in place. An option takes a value unless it
carries it (after `=`, or after its letter in a group of short options, as
`-kfoo`) or it is one of the options of pytest and pytest-xdist that take
none (`-x`, `-q`, `-v`, `-s`, `-l`, `--lf`, `--ff`, `--sw`, `--pdb` and the
like); a group of short options takes one when its first letter that is
not such an option ends it (`-xk`). Any other option, another plugin's or a
conftest's, counts as taking a value. Every item after a bare `--` is a
test path, as pytest reads it. Before the baseline the command takes the host worker
tokens `atc test ID` takes for those tests (§ Commands, `atc test ID` step
6: the default count, at most one worker per 8 collected tests and at
least 2, or an `-n K` among them as a flag), also when it reuses the
baseline. A wait past 900 seconds stops the command with
`WORKER_WAIT_TIMEOUT` (exit 124) before the baseline, and an interrupt during the wait stops it with
`INTERRUPTED` (exit 130) (§ Host worker budget). Each mutant runs on
those tokens with `-n W --dist loadgroup`, `W` being one worker per 8 node
IDs its line record names, up to the grant, or the whole grant for
file-level tests; a `W` of 1 runs in process. An `-n K` among a mutant's
own tests decides its workers instead, outside the memory clamp and also
past the grant; it counts as `K` tokens, up to the grant, and an `-n auto` or
`-n logical` as the whole grant. The mutants no test runs come first: they use
no token. The others run in the order of the tokens they use, the most first
and in the file's order among equals, and before each the command gives back
for good the tokens above that mutant's, so one large mutant of a list does
not hold the pool for the small ones.

- `ID` is checked as `atc test ID` checks it: `TASK_INVALID`. `SHA` must name
  a commit of the project's repository: `SHA_NOT_FOUND` (exit 1 from
  `atc test`, 9 from `python -m atc_testkit.mutant_run`) before the scratch is
  touched, then `PYTHON_NOT_FOUND`, the scratch refusals of `atc test ID`, `VENV_MISSING`, `TREE_NOT_FOUND`,
  `SCRATCH_TASK_MISMATCH`, `TIME_SLACK_INVALID` and `PRIVATE_DESKTOP_INVALID`
  (exit 9). The private desktop's exclusion line comes first when the runs
  are private.
- The runs use the copy's own environment, the `.venv` interpreter of the
  directory the scratch's registry line names inside the scratch, else of
  `<scratch>/tree`; without one, `VENV_MISSING`. After every refusal of
  this list but `SCRATCH_NOT_CREATED` has passed, the scratch gets its
  registry line with the task, before anything is created in it. The import
  guard of `atc test ID` runs before each run on `<scratch>/tree`, so an
  interpreter whose environment installs the tree's packages from another
  checkout stops the command with `COPY_IMPORT_MISMATCH` (exit 8).

- A mutant is a label, a list of edits `{path, old, new}` and optional
  `tests`, the pytest arguments that judge it in place of `--tests`, and
  `kill_rule`; edit paths and tests are relative to the repository root. A
  run's pytest starts at the export's root, so the `TEST...` after `--` and
  a mutant's `tests` are written from there (`adapters/python/tests/...`
  where the tests live in `adapters/python`), unlike the `TEST...` of `atc
  test ID --`, which run in the test directory. Under the scratch's lock,
  before the selection and the baseline, the file part (before `::`) of each
  of them that is no option, no value of an option that takes one (as the
  run's tests read them, above) and no `@argfile` must name a file or directory of the export: one that does
  not stops the command with `STOP TEST_PATH_NOT_FOUND: <path> (after --)
  names no file or directory of the export of <sha7>`, or `(in the tests of
  the mutant <label>)` (exit 9), whose `hint:` writes the argument from the root when it names a
  path of the test directory. A
  file that cannot be read, is not JSON or breaks that shape stops the
  command with `STOP MUTANTS_INVALID` and a `hint:` showing the shape, before
  the export or the scratch is touched. An `old` that does not occur exactly
  once in its file aborts the run. Edits follow the file's line endings.
- One `--mutants` run uses a scratch at a time. After the scratch's
  registry line, before the export's mutants list is written and before
  any other check, the command locks `<scratch>/mutants.lock` and holds it
  to its last line; a scratch another run holds stops the command at once
  with `MUTANTS_RUNNING` and that run's pid and start time (exit 9), and
  `atc scratch clean ID` refuses such a scratch whole. Then every edit path
  of the mutants and every path an earlier run of the scratch mutated
  (`<scratch>/mutants-touched.txt`, appended before each mutant is
  applied) must equal its Git object at `SHA`, carriage returns ignored:
  a file that differs stops the command with
  `TREE_NOT_PRISTINE <path> differs from <sha7>` (exit 9) before any
  baseline; `atc scratch clean ID` and a new run export the tree anew.
- The tests run once unmutated first, `--tests` together with every
  mutant's own `tests`, as one pytest run on the granted workers with
  `--dist loadgroup` (`-n 0` in process on a grant of 1). As in `atc test
  ID`, `serial` tests run in that one parallel run, unlike the stages'
  `serial` stage; one that fails under that load gives `BASELINE-RED`, and a
  rerun settles it, never a wrong verdict. A failing baseline prints
  `BASELINE-RED <first FAILED line>; failed: <node ID>, ...`, naming every
  failed and errored test, and exits 1 before any mutant is applied.
- A passed baseline is kept in `<scratch>/baseline.json`. A later run whose
  commit has the same inputs, with equal test arguments, recording, recorder,
  testkit package, interpreter and privacy, reuses it, from this scratch or
  another one of the task; so an amend that changes only paths outside the input
  set runs no baseline. A reuse prints no stage-time line and `BASELINE-OK
  reused <time> (<seconds>s, workers <n>) <summary>`, or `BASELINE-OK reused
  from <scratch> ...`. A record that differs prints `NOTE baseline: not reused:
  <field>` first. A failed, timed-out or interrupted baseline leaves no record.
  A hand edit of the export outside the edit paths is not part of the key. The
  record's fields and how another scratch's is taken are
  `docs/development/TESTKIT_INTERNALS.md` § Baseline record.
- Without `TEST...`, the baseline also records the lines each test executes
  in the `.py` files the mutants edit, in the pytest process and in every
  Python process it starts with the recorder's variables: through
  `PYTHONPATH` (a nested testkit run keeps the recorder), and under `-I`
  or `-E` through a boot file the baseline puts in its interpreter's
  `site-packages` when that lies inside the scratch, removed after the
  baseline. Outside the scratch it prints `NOTE lines: children started
  with -I or -E are not recorded: <python>'s site-packages lies outside
  the scratch`. The baseline counts as recorded only when every pytest process
  of it, the xdist controller and every worker, started its recorder. Only
  the baseline records, together with each test's seconds from its setup
  to its teardown. The tests of a mutant are then the tests that executed a line it changes, ordered to reach a kill soonest under `-x` (`docs/development/TESTKIT_INTERNALS.md` § Choosing a mutant's tests). A file or directory among its file-level tests narrows
  to those tests; a node ID, an option and an option's value stay among
  them, unchanged. Which item is a test path and which is an option's value
  follows the rule the run's tests are read by (above): a path after an
  option that takes no value (`-x tests/test_a.py`) and every item after a
  bare `--` is a test path, which narrows, and a node ID there is named. A mutant that names no `tests` of its own (none in
  its entry, or `selected: true`) also gets every recorded test that executed
  a line it changes from outside those files and directories: a test that
  reaches the edited module only through a helper, which the import edge
  leaves out, still judges it when the baseline ran it. `<scratch>/mutants-covered.json` lists each mutant's lines,
  tests and how it is judged.
- A mutant that no recorded test executes, with no node ID among its tests
  and no test among its file-level tests that started a Python process the
  recorder cannot reach, prints `NOT_COVERED <label> -> no baseline test
  runs <path>:<lines>` without a run and counts as a survivor. A mutant keeps its file-level
  tests, after `NOTE <label>: <why>; judged by its file-level tests`, when
  an edit is in a file that is not Python or cannot be read, that no
  recorded process loaded (no row at all), whose `old` does not occur
  exactly once before the run, or whose changed lines also ran outside a
  test (at import). A recorder that did not start in the pytest process
  (no `sys.monitoring`, no free tool id) prints `NOTE lines: not recorded;
  every mutant is judged by its file-level tests`. Past 30 000 characters
  a mutant's tests go to pytest in an `@argfile`. A test that starts a
  Python process the recorder cannot reach (with `-S`, without the
  recorder's variables, or with `-I` or `-E` on an interpreter without the
  boot) stays among the tests of every mutant whose file-level tests hold
  it; the run prints `NOTE lines: <n> tests started a Python process the
  recorder cannot reach; each stays among its file's mutants' tests
  (mutants-unreached.json)` and lists each with its reason in
  `<scratch>/mutants-unreached.json`. A copy of an edited file run from
  another path, a process started other than through `subprocess` or `os`,
  and a test that reads the source instead of executing it are not
  recorded, so a mutant only they would kill shows as `SURVIVED` or
  `NOT_COVERED`.
- Each mutant prints one verdict line, preceded by its stage-time line
  (§ Stage times; none for `NOT_COVERED`, which runs nothing). Its files are restored whether or not the run completes. A run that exits 0 prints `SURVIVED` with the summary.
- The kill rule decides a failed run. `failure`, the default: a run that
  exits 1 with a `FAILED` line prints `KILLED` with that line; on workers,
  where pytest-xdist ends a run at `-x`'s first failure as an interrupt, an
  exit 2 with its `xdist.dsession.Interrupted: stopping after N failures`
  line counts as that exit 1.
  `assertion`: pytest also writes a junit report to
  `<scratch>/junit/<NNN>-<label>.xml`, and the run kills only when every
  failure's message starts with `AssertionError`, `assert ` or
  `Failed: DID NOT RAISE` and no test errored; a failure by any other
  exception, `pytest.fail` among them, is `INCONCLUSIVE`.
- Any other ending of a mutated run, an `ERROR` line alone, exits 2 to 5, a
  timeout or a failure the kill rule does not count, prints
  `INCONCLUSIVE <label> -> <reason>` and aborts the run with exit 1. An
  import-guard refusal aborts the run with its exit code, and an exception
  while applying or running a mutant with exit 1, each with its token or
  name on stderr. The remaining mutants of an aborted run stay unrun.
- At the end every touched file is compared with its Git object at `<sha>`,
  carriage returns ignored: `restored-ok` or `RESTORE-MISMATCH` per file,
  exit 1 on any mismatch. The last line counts the mutants and names the
  survivors: `done: M mutants, S survived <labels>`, or
  `done: N of M mutants, S survived <labels>` after any abort, also one on the
  last mutant, where `N` counts the mutants that printed a `KILLED`,
  `SURVIVED`, `NOT_COVERED` or `INCONCLUSIVE` line; `S` and the labels
  include the `NOT_COVERED` mutants. A survivor exits 1.

### `atc test ID --candidate [--sha SHA]`

Runs the integration verifier on the candidate `atc integrate ID` would
build, from `--sha`, or else from the tip of the task's branch, moving no ref.
It writes the candidate record that `atc integrate` reuses
(`shared/conformance/verification-evidence/README.md` § Candidate record). The
last line is `PASS candidate <sha> FF|NO_FF`, or the verifier's refusal token.

The run is registered work: it waits for its start before the candidate is
built, by the rules of `docs/WORKFLOW.md` § Sharing the host, and its wait is
outside the verifier's timeout.

### `atc scratch clean ID`, `atc scratch list [ID]`

`clean` deletes the task's scratches, after the registry's safety checks;
`list` lists the registered scratches, those of `ID` when given
(`ATC_HOME.md` § Checkout, § Scratch registry, § Deleting).

### `atc test --private -- COMMAND [ARG...]`

Runs `COMMAND` on a private desktop from the current directory with the
current environment. It prints `desktop: private`, or `desktop: interactive`
with the line § Private desktop names when no desktop can be created, then
streams the command's merged output, and exits with its code. Without a
command it prints its usage (exit 2).

`atc doctor -v` lists the host's worker pool, as § Host worker budget
describes.

## What a project supplies

In the project's Python file:

- The selection policy: package dependencies, path prefixes, full-suite
  files, how a missing remote baseline is read, and `root`, the repository
  whose ATC-managed skill copies the selector reads (§ ATC-managed paths).
- Its static checks with their tokens, path conditions and position.

In `[tool.atc-testkit]`; the first seven keys are required:

| Key | Holds |
| --- | --- |
| `gate` | the gate script's path |
| `hook` | the pre-push hook's path |
| `workflow` | the CI workflow's path |
| `ci_job` | the CI job that runs `atc_testkit.check` |
| `unmarked_baseline` | the unmarked-baseline file's path |
| `slow_ci_job` | the CI job that runs `slow` tests |
| `product_module_prefixes` | product module prefixes for the import check |
| `credential_variables` | extra credential variable names |
| `data_root_variables` | data-root variable names |
| `automation_markdown_prefixes` | automation-Markdown path prefixes |
| `hook_uv_options` | `uv` options for the hook |
| `ci_platforms` | the CI platform matrix |
| `ci_init` | the CI runner's initialization function, as `module:function` |
| `ignore` | `--ignore` paths appended to a stage, under `nt` and `posix` |
| `selector` | the argv of the command the related-test selection of `atc test ID` runs; with `--direct` after the changed paths it prints only the changed test files and the test files that reach a changed module by the rule of § Default import edge, which `atc test ID` runs with the declared dependents (§ Commands); without it the testkit's default import edge serves (§ Default import edge) |
| `dependents` | a table of test files or directories, each with the path patterns of the files it reads without importing them (§ Declared dependents) |
| `toolchain` | the toolchain's name, `python` when absent (§ Toolchain) |
| `worker_memory_mib` | the memory one test worker is counted to need, an integer from 1 to 65536; when absent, the project's recorded cost on a host, else 256 (§ Stages); any other value stops a run with `ATC_CONFIG_INVALID` (exit 9) |

Elsewhere in the project:

- To adopt the lint stage, `.pre-commit-config.yaml` at the repository
  root, the lint stage's list (§ Lint stage), and `pre-commit` pinned in
  the development dependencies; without the config the stage does not run.
- Test paths and pytest's search path, as `testpaths` and `pythonpath` in
  `[tool.pytest.ini_options]`.
- The verifier argv file, which is a project file and carries the `uv`
  options the project's verifier needs, an interpreter version for example.
