# atc-testkit internals

How `atc-testkit` is built inside: what a maintainer changing the package
needs and a user never runs or sees. The behaviour users rely on is
`docs/TESTKIT.md`, the evidence formats
`shared/conformance/verification-evidence/README.md`, and the package's API
its own `adapters/python/atc-testkit/README.md`.

## Packaging

`atc test` is implemented in `atc-testkit`. The adapter depends on the
package by its path in the tree (`adapters/python/README.md`), and `atc`
dispatches to it; `atc integrate` takes the location rule
(`docs/ATC_HOME.md` § Resolving the locations) from the same package.

`adapters/python/scripts/build_testkit_release.py` builds the wheel and its
release record. Without `--output-dir` it writes them to
`.tooling/testkit-dist/` in the workspace, which Git ignores; a project's
upgrade passes a fresh directory instead (`docs/TESTKIT.md` § Upgrading a
project's testkit).

## Input evidence

The record format, its lookup and its coverage are
`shared/conformance/verification-evidence/README.md` § Input evidence; what
a run reuses and prints is `docs/TESTKIT.md` § Input evidence. Between the
processes of a run:

- The integration verifier, before the first pytest stage of a candidate,
  collects every stage, each into its own file that `ATC_COLLECTED_FILES`
  names, where the plugin writes the selected tests' files. Each stage then
  runs only the files no record covers.
- It sets `ATC_FILE_OUTCOMES` only for the stages whose evidence it records,
  and the plugin writes each test file's outcome there. The isolated
  environment removes the caller's value (`docs/TESTKIT.md` § Isolated
  environment), so a run nested under one that records never writes into
  the outer run's outcomes file.
- `atc test ID` asks the project's verifier for the commit's input set by
  running the tree's own verifier argv file with `ATC_INPUTS_OF=<commit>` in
  that tree, before the tests. The verifier prints
  `{"commit", "excluded", "dependency_files"}` and runs no check.
- `atc_testkit.evidence.SAME_RUN_SINCE` is the oldest testkit whose `atc test`
  starts pytest as this one does; records are filed for a project that carries
  that version or a later one. A change to an option, a variable, the working
  directory, the desktop, standard input, the console, a creation flag or a
  limit of the stage's Job sets it to the next minor version after
  `__version__` and adds an entry to `RUNS` in
  `tests/test_testkit_run_rules.py`. Later changes before that release edit
  the entry; after it the entry is final. The worker count, `--dist loadgroup`
  and `--junitxml` do not count.
- The run compares its environment with a new one from the verifier argv
  (`atc_testkit.verifier_environment`). Skipped tests come from the junit
  report, whose cases carry the node ID; the outcomes file is written by the
  project's own plugin, which counts a skipped test as passed.
- An export is no Git checkout, so for the classification it gets a Git
  directory beside it, `<scratch>/classify.git`, that reads the source
  repository's objects through `objects/info/alternates`, with `HEAD` and the
  index at the commit, removed with its `.git` pointer file afterwards.

## Line recorder

The recorder behind the mutant baseline's line records
(`docs/TESTKIT.md` § `atc test ID --mutants FILE`):

- The recorder is a `sys.monitoring` tool the command writes to
  `<scratch>/lines/hook`: a `sitecustomize` that hands over to the one it
  shadows, and a pytest plugin that gives each test its own context, passed
  to its child processes in `ATC_LINES_CONTEXT`.
- The baseline writes `atc_lines_boot.pth` into its interpreter's
  `site-packages` when that lies inside the scratch, and removes it after
  the baseline. In a process with `ATC_LINES_DIR` and `ATC_LINES_HOOK`
  set, the boot loads the hook's recorder by its path and starts it,
  leaving `sys.path` unchanged; elsewhere it does nothing. It reaches the
  children `-I` or `-E` keeps from `PYTHONPATH`. The run passes the
  booted interpreter in `ATC_LINES_BOOT`.
- Each recorder watches, through an audit hook, the Python processes a
  test starts. One it does not reach (`docs/TESTKIT.md` § `atc test ID
  --mutants FILE`) is written with the test's context and the reason to
  `unreached-<pid>`.
- A test's context and its collected name are its node ID as collected,
  without the `@<group>` that pytest-xdist's `loadgroup` appends in a
  worker.
- Each process appends its rows to its own file in `<scratch>/lines/data`,
  which every baseline starts empty.
- Each pytest process that loads the plugin, the xdist controller and every
  worker, marks that it loaded it and, when its recorder started, that it
  started; each that collects writes the collected tests in order.
- The records of all processes are merged; the baseline counts as recorded
  only when every process that loaded the plugin started its recorder, and
  its order is the collection order, the order a single-process baseline
  runs.
- Each process writes the seconds of its tests to `durations-<pid>`; a name
  two processes recorded keeps the longer time.

## Processor use

`atc_testkit/cores.py` makes both calls, from the plugin's
`pytest_configure`. The declaration is
`SetProcessInformation(ProcessPowerThrottling)` and is not inherited, so
each pytest process makes it. A virtual environment's `python.exe` starts
the interpreter as its child, so a declaration set on the launcher's handle
would not reach it.

`cores.Sweeper` declares the other processes of a run, in one daemon thread;
its `start` first declares the process that holds the Job, whose priority
stays.
The Job reports each new process to a completion port
(`JobObjectAssociateCompletionPortInformation`), and the thread declares it
at once. Every half second the thread also lists the Job's members
(`JobObjectBasicProcessIdList`) and declares those not yet seen, keyed by
process ID and creation time, because Windows does not guarantee the
delivery of a report. Without a port only the listing remains. A process is
declared only while it is in the Job, since its ID may have been reused. In
nested Jobs every Job of the chain gets the report.

Its owner holds the Job handle and stops the sweeper before closing it:
`workers.StageJob.close` and `verifier_run._ProcessTree.close`, whose
sweeper starts only once the verifier's process is in the Job. The first
listing follows the association with the port, so it covers what joined
before. `children.start` calls `opt_out` on the suspended child before
resuming it.

## Host worker pool

What a user sees of the pool is `docs/TESTKIT.md` § Host worker budget.

- Each process keeps one row in `~/.atc/run/workers/`, locked for its life: its
  label, stage, tokens and wait, and while a stage or run holds tokens its log
  and its `workers:` line. Only the locks decide who holds a token; a row nobody
  holds is stale, whatever process now has its PID, and the next run that reads
  it removes it.
- A run that gives back part of its tokens unlocks their bytes and rewrites its
  row: the tokens left, their memory reservation, and no log or `workers:` line
  of the stage that ended. A stage that starts on the token a run kept sets the
  row's grant time anew, so for 60 seconds the memory ceiling of other runs
  counts its worker, whose memory is not yet in use.
- On Windows every stage's process tree, a static check's included, is in a
  kill-on-close Job of the process that runs it, so the tree ends with that
  process and its tokens, and what is left of it when the stage ends ends with
  it. Elsewhere a stage's process group outlives a killed holder until it exits.
- A pooled stage of 4 workers or more, the baseline of a mutant run included and
  its mutants not, records its memory cost per worker in
  `~/.atc/run/memory/<project>.json`, `<project>` being the `[project]` name of
  the tested tree's `pyproject.toml`, else its directory name: on Windows the
  Job's committed peak (`PeakJobMemoryUsed`) divided by its workers, elsewhere
  the largest child's peak resident size. The file keeps the last 10 values; the
  memory ceiling counts a worker at their largest times 1.25, at least 128 MiB,
  unless the project declares `worker_memory_mib` (`docs/TESTKIT.md` § Stages).
  The Windows value is committed memory, which the memory ceiling counts against
  available physical memory: for private memory it is an upper bound of the RAM
  a worker uses, so memory committed and never written makes the ceiling grant
  fewer workers. File-mapped pages use RAM without commit; they are reclaimable.
- Registered work (`docs/WORKFLOW.md` § Sharing the host) keeps its row in the
  same directory, with `kind` (`run` or `verification`; a row without it is a
  test run), `project`, `task`, `memory` and `used` in bytes, `processors`,
  `pooled` (true for a verification whose own testkit takes the tokens),
  `gpu_memory`, `server`, `minutes`, `finish_by`, for waiting graphics work
  `card`, and `blocks`, what test runs leave alone for its kept place: `memory`,
  `tokens`. With `granted_at` set it
  runs.
- One byte of `workers.lock` far above the tokens is the decision byte. A
  waiter holds it while it reads the registry, decides and writes its start, so
  two never start on the same room. Who cannot get it decides nothing in that
  pass.
- A registered row's `reserved` is 0. The testkit inside a verification
  subtracts every other row's `reserved` for 60 seconds, so anything else would
  cut a verification's workers by its own claim, in every vendored version.
- `used` is the sum of the working sets of the tree's processes, rewritten every
  5 seconds: on Windows of the Job's processes, on Linux of the process group,
  null elsewhere. Committed memory is not used, because graphics drivers commit
  memory that is never resident, and the claim would look taken when it is not.
- A named server's growth is taken for each process that listens on the port,
  with its descendants, above the least it held since the work started, and not
  above its start: a server that first drops an old model and then loads a new
  one has taken the new one whole. One that starts to listen later has a least
  of 0.
- A test run that pauses for a kept place gives the turnstile back. Else a
  verification that runs could not get tokens for its own tests, and the place
  would wait for a verification that waits for the pause.
- Each process that runs or waits for work looks for itself every 5 seconds at
  what sets the pace; nothing is shared but the hand file.
- Setting a Job's limits replaces all its flags, so `cores.confine` reads them
  first: without `KILL_ON_JOB_CLOSE` the tree would outlive its holder. The way
  back sets the full mask, since a running process keeps the old one when the
  limit is removed.
- The card is read as a whole and not by process, because compute work does not
  show as an engine of its own. A waiting drawing reads it for itself and puts
  the state into its row as `card`, by which every waiter judges it. Readings
  made while registered graphics work runs are dropped: they show that work's
  own use.

## Lint stage of an export

An export (`--sha`) is no Git working tree, and pre-commit runs only in one: the
run gives the export a Git directory `<scratch>/lint.git` holding an index of
its files, and removes it with the export's `.git` pointer file when pre-commit
ends, so the tree is again the export of its commit.

## Baseline record

The record of a passed mutant baseline; what a run prints about it is
`docs/TESTKIT.md` § `atc test ID --mutants FILE`.

- A passed baseline writes `<scratch>/baseline.json`: the export's commit
  (`sha`), its inputs, the baseline's test arguments, whether it recorded lines,
  which files and whether the boot was in place, the digest of the recorder's files, the digest of the running
  atc-testkit package's `.py` sources, the interpreter (by its path from the
  scratch when it lies inside it) and whether the runs are private, with its
  time, summary, seconds and workers. `inputs` is `{"digest", "excluded"}`, the
  commit's input digest and the paths outside its input set, as the export's own
  verifier argv file classifies them in the export (`docs/TESTKIT.md` § Input
  evidence); without a classification it is `commit <sha>`.
- A later run reuses the record when its commit has those inputs
  (`shared/conformance/verification-evidence/README.md` § Input set; a `commit
  <sha>` record only its own commit), its test arguments (in order), recording,
  recorder, package, interpreter and privacy are equal, and the recorded files
  include those it would record. It runs no baseline, prints no stage-time line
  for it, prints `BASELINE-OK reused <time> (<seconds>s, workers <n>) <summary>`
  and judges the mutants by the lines the baseline recorded. A record that
  differs prints `NOTE baseline: not reused: <field>` first.
- A scratch with no matching record of its own takes the newest matching record
  of another scratch registered to the task, so an amend that changes only
  excluded paths, under a new `<ID>-<sha7>`, runs no baseline: it copies that
  scratch's line records with each recorded path moved to its own tree, keeps
  the record as its own with its own `sha` and `reused_from {scratch, sha}`, and
  prints `BASELINE-OK reused from <scratch> ...`. A record whose line records do
  not read back, or which changed during the copy, is not taken, and the
  baseline runs. Every baseline deletes the record before it starts and writes
  it only after it passed, so a failed, timed-out or interrupted baseline leaves
  none.

## Choosing a mutant's tests

From the baseline's line records (§ Line recorder):

- The tests of a mutant are then the tests that executed a line it changes,
  ordered to reach a kill soonest under `-x`: the node IDs named among its own
  tests first (a node ID that is an option's value is not named), then the others fastest first, in collection order among equal
  times and with a test without a time last, then its other items in place.
  For a mutant that names its own `tests` they are only those inside the
  files and directories of its file-level tests; for one that names none
  (`mutant_run.names_no_tests`) every recorded test that executed such a
  line, wherever it lies.
- A test that started a Python process the recorder did not reach counts
  as having run every line of the mutants whose file-level tests hold it,
  for a mutant that names its own tests and for one that names none
  alike; it is never added from outside those files and directories.
- The changed lines are the lines where `old` and `new` differ, each widened to
  its innermost statement, a compound statement by its header alone; a line of a
  compound statement in none of its children (an `else:` or `finally:`, which
  runs no line event) also stands for the first statement of its clause.
- Every edit and restore moves the file's modification time to a later whole
  second than its last, so a bytecode cache, which records that second and the
  size, never stands in for the source the run is meant to see.
