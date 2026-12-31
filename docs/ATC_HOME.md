# ATC home

The per-user directory where ATC's shared tools keep what they generate on a
machine. Everything in it but `config.toml`,
`notes/` and the reports of open tasks (§ Layout) is either disposable or
regenerable: deleting the rest loses nothing that a tool cannot recreate; the
installed `atc` lives in uv's tool environment, outside it. Persistent state lives elsewhere
(§ Outside the ATC home).

## Location

- The ATC home is `.atc` in the user's home directory (`%USERPROFILE%\.atc` on
  Windows, `$HOME/.atc` elsewhere), written `~/.atc` below.
- The temporary root is `~/.atc/tmp`. `ATC_TMP`, when set to an absolute path,
  replaces it, and a value that is not absolute is refused with
  `ATC_TMP_UNSUITABLE`; this is how one machine places temporary files on a faster or
  shorter volume. The resolved root is written `<tmp>` below.
- No shared tool writes generated files to the system temporary directory, to
  a drive root, or into a repository's tracked tree.
- `<tmp>` lies outside `AppData`, where file metadata calls cost more than
  elsewhere (create 1.6x, stat 7.7x, delete 2.0x), and has no
  ancestor that holds `.git`, because
  product code under test runs Git when one does. Its absolute long-name form
  is at most 40 characters, which leaves a scratch name of at least 23. A
  root that breaks one of these is refused with `ATC_TMP_UNSUITABLE`, the
  property it breaks and what to set (exit 9), before anything is created.
- `<tmp>`, `<tmp>/systmp` and `<tmp>/candidates` are real directories. One
  that is a link or anything else that is not a directory is refused with
  `ATC_TMP_UNSUITABLE`, the property it breaks and what to set (exit 9), before
  anything is created. One that does not exist yet is created on first use. A `<tmp>`
  whose nearest existing ancestor is a link to a missing target is refused in
  the same way: creating it would recreate that target wherever the link
  points.
- CI (`CI` set) keeps the platform's own temporary locations. `<tmp>` is the
  platform's temporary directory, or `ATC_TMP` when that is set and absolute,
  and the properties above are not checked on it. `<tmp>/systmp` and
  `<tmp>/candidates` are still real directories. An entry point that names no
  directory keeps the platform's temporary directory: its call to § Resolving
  the locations returns that directory, creates nothing, checks nothing and
  sets no variable, `ATC_TMP` included. One that names a directory gets the
  call as that section describes it.
- `~/.atc` is unrelated to a repository's tracked `.atc/` directory
  (`LAYOUT.md` § Inside a consuming repository) and is never a governance
  source.

## Layout

```text
~/.atc/
  config.toml                   host settings, written by hand (§ Host settings)
  tmp/                          disposable
    scratch-dirs.tsv            registry of scratch directories
    <scratch>/                  one per isolated test run; the run's temporary directory
      tree/                     exported copy of the tree under review
      bt/                       pytest basetemp
      bts/                      the same for a run in a sandbox that restricts the token
      qdr/                      data root
    systmp/                     stand-in for the system temporary directory
      pytest-of-<user>/         pytest runs started without a scratch
    candidates/                 candidate trees, verifier reports and logs of `atc integrate` and `atc test ID --candidate`
  run/                          the host worker pool (`TESTKIT.md` § Host worker budget); never deleted
    workers.lock                the pool's tokens, one locked byte each
    workers/                    one row per process using the pool or registered on the host, locked for its life
    host-first.json             what `atc host --first` named
    pace-hand.json              what `atc host --pace` set, and until when
    host.jsonl                  one record per piece of registered work (`WORKFLOW.md` § Sharing the host)
    verifications/              memory and length of recent verifications, `<project>.json`
    memory/                     per-project worker memory of recent runs, `<project>.json`
    timings.jsonl               one record per timed stage (`TESTKIT.md` § Stage times)
    costs.jsonl                 one record per closed task and role (`TASKS.md` § Cost)
  reports/                      step reports and verdicts of open tasks; `atc task close` deletes a task's (`TASKS.md` § Close-out)
  notes/                        documents written by hand that belong to no task's close; no ATC command reads or deletes them
  enforcement/                  the PreToolUse hook's state (`ENFORCEMENT.md` § PreToolUse hook); agents cannot write it
    baseline-<m>.json           the effective table of one map; not regenerable: without it every call is denied
                                until the Owner runs atc guard --reset
    table-<m>.json              the keyed cache of the last composition; regenerable
    compose-<m>.lock            the composition lock, one locked byte
    standing-stop-<m>.json      present while standing authorizations are stopped (`atc standing`)
  content/                      regenerable
    <owner>/<repo>.git          bare cache of governance_source, the content repository of a workspace without governance_checkout (`LAYOUT.md` § The manifest)
  cache/                        regenerable
    uv/                         UV_CACHE_DIR
    python/                     UV_PYTHON_INSTALL_DIR
    ruff/                       RUFF_CACHE_DIR
    pre-commit/                 PRE_COMMIT_HOME
```

## Host settings

`~/.atc/config.toml` holds settings of this host, outside every repository,
so none reaches CI or another host. It is a TOML table written by hand; a
missing file or key means the default.

| Key | Meaning |
| --- | --- |
| `test_workers` | the testkit's parallel-stage worker count (`TESTKIT.md` § Stages), a TOML integer from 1 to the logical CPU count (the `--workers` flag takes up to the larger of 8 and that count); the host pool may cut it |
| `test_worker_pool` | the tokens of the host worker pool (`TESTKIT.md` § Host worker budget), a TOML integer from 0 to the logical CPU count; three quarters of the logical CPUs rounded up when absent; `0` turns the pool off |
| `nonpaged_pool_warn_gib` | the kernel nonpaged pool, in GiB, above which `atc doctor` warns of a leaking driver (`TESTKIT.md` § Host worker budget), a TOML integer from 1 to 1024; `max(4, physical memory / 8)` when absent |
| `test_worker_max_wait` | the seconds a run without a timeout of its own may wait for host workers in total, a TOML integer from 1 to 86400; 1800 when absent |
| `test_stall_seconds` | the seconds a test stage may write no output before it is ended as `STALL` (`TESTKIT.md` § Running and logging), a TOML integer 0 or from 60 to 86400; `0` turns the watchdog off; 600 when absent; `ATC_TEST_STALL_SECONDS` overrides it |
| `host_memory_reserve_gib` | the memory, in GiB, kept free beside registered work (`WORKFLOW.md` § Sharing the host), a TOML integer from 0 to 1024; 3 when absent |
| `host_graphics_memory_gib` | the graphics memory, in GiB, that graphics jobs may claim together, a TOML integer from 1 to 1024; one graphics job at a time when absent |
| `host_keep_place_minutes` | the minutes registered work waits before its place is kept, which `atc host --first` does at once, a TOML integer from 1 to 1440; 20 when absent |
| `host_verification_max_wait_minutes` | the minutes a verification waits for its start at most, a TOML integer from 1 to 1440; 120 when absent |
| `host_run_max_wait_minutes` | the same for `atc run`, a TOML integer from 1 to 1440; 480 when absent |
| `host_quiet` | the quiet windows, a TOML array. Each is a local time such as `"03:00-03:30"`, with days before it when it is not for every day, `"Mon-Fri 21:00-21:30"` or `"Sat,Sun 10:00-12:00"` (`Mon` to `Sun`; the day is the one it starts on), or a table with a worker count of its own, `{ time = "Mon 08:45-09:30", workers = 0 }`, from 0 to the logical CPU count; 0 starts no test run in it. Where windows overlap the smallest count holds. One may cross midnight, and some time must be left between them; running work gives way inside one (`WORKFLOW.md` § Sharing the host); none when absent |
| `host_quiet_workers` | the most workers of a test run that starts inside a quiet window without a count of its own (`TESTKIT.md` § Host worker budget), a TOML integer from 1 to the logical CPU count; 2 when absent |
| `host_yield_programs` | the programs for which running work gives way while they run (`WORKFLOW.md` § Sharing the host), a TOML array of file names as Task Manager's details show them, without a folder, such as `["render.exe"]`, compared without case; a program that `atc` itself starts counts too, so `python.exe` or `git.exe` here would keep every run slow; none when absent |
| `host_outside_pool` | the projects whose verifier does not use the worker pool, each with the processors it needs, a TOML table such as `{ my-project = 16 }`, each from 1 to the pool's size; empty when absent. A project whose verifier does use the pool does not belong here: its tests would run on one worker |

With `CI` set the file is not read. An entry point reads it in its own
process, before a run's environment points `HOME` into the run's working
directory, so a child the run starts never reads it.

## Resolving the locations

One rule gives `<tmp>` and `<tmp>/systmp`, and every entry point applies it:

- `atc-testkit` holds the implementation. It returns the two paths,
  creating them on first use, and offers one call that makes a directory
  below `<tmp>` the temporary directory of the current process and of every
  process it starts (`TEMP`, `TMP`, `TMPDIR`, and Python's
  `tempfile`). The directory is `<tmp>/systmp` unless the entry point names
  another. Git Bash's `/tmp` stays the user's own (`TESTKIT.md` § Git Bash's
  /tmp).
- An entry point makes that call before it creates a temporary file or starts
  a child. The entry points are:

  | Entry point | Temporary directory | Owner |
  | --- | --- | --- |
  | `atc test ID`, `atc test ID --mutants FILE` | the scratch, `<tmp>/<scratch>` | ATC |
  | `atc integrate`, `build_testkit_release.py` | `<tmp>/systmp` | ATC |
  | the integration verifier named by a project's verifier argv file | `<tmp>/systmp`, or a working directory it creates there | the project |
  | the pre-push gate | `<tmp>/systmp`, or a working directory it creates there | the project |

- A process started by an entry point inherits the setting, so a verifier or
  test that calls `tempfile` writes there without naming it. A project script
  run on its own, outside every entry point, uses whatever temporary
  directory its caller has.
- The pytest plugin every project registers (`TESTKIT.md` § Adoption) makes
  the call at configure time only when the process's temporary directory is
  not already below `<tmp>`. It changes nothing when `--basetemp` or
  `PYTEST_DEBUG_TEMPROOT` is given.
- An entry point exports the resolved `<tmp>` as `ATC_TMP` to the processes
  it starts, so a child whose home directory is redirected
  (`TESTKIT.md` § Isolated environment) still resolves the same root.

## Test scratch

A scratch is the working directory of one isolated test run made through
`atc test ID` (`TESTKIT.md` § Commands).

- `<scratch>` is a name matching `[A-Za-z0-9._-]+`, the task ID or `<ID>-<sha7>`, resolved to
  `<tmp>/<scratch>`. A path is accepted only when it resolves to a direct
  child of `<tmp>`; anything else is refused with `SCRATCH_OUTSIDE_TMP`
  (exit 9) before anything is created. `systmp` and
  `candidates` are refused as scratch names.
- The absolute long-name form of `<tmp>/<scratch>` is at most 64 characters;
  a longer one is refused with `SCRATCH_PATH_TOO_LONG` (exit 9).
- The scratch is the run's temporary directory. `bt` inside it, or `bts` in a
  sandbox that restricts the process's token, is pytest's basetemp, so state a
  test builds in its temporary path lies below the temporary directory, which
  product code that requires isolated state checks. `qdr` inside it is the data
  root.
- An exported copy of a tree (`git archive <sha>`) that a review runs against
  is placed at `<tmp>/<scratch>/tree`; `atc test ID --sha SHA` makes one
  (§ Checkout).

## Checkout

`atc test ID --sha SHA` prepares a scratch for a review or a run of one commit
of the task `ID`.

1. `SHA`, a full SHA or a unique prefix, is resolved in the project's
   repository; one that names no commit stops with `SHA_NOT_FOUND`, a prefix
   of two commits with `AMBIGUOUS_SHA`. `ID` has the
   task form `ATC-0008`; another form stops with `TASK_INVALID`.
2. The scratch is `<ID>-<first seven characters of the commit>`, resolved as
   § Test scratch says. A `tree` already in it is reused, its environment
   built once.
3. The scratch gets its registry line with its task, the source worktree
   and the full commit, its `project` read from the commit's
   test directory's `pyproject.toml`, and as its `tree` that test directory
   (`TESTKIT.md` § Commands), where `atc test ID --sha SHA` runs. Then `git archive` of
   the commit is unpacked into `<tmp>/<scratch>/tree`; the line prints as
   `CHECKOUT <scratch> <tree> <commit>`.
4. `uv sync --locked` runs in the test directory without `VIRTUAL_ENV` and
   `UV_PROJECT_ENVIRONMENT`, and `SYNCED <environment>` names the `.venv`
   it built. A directory without `uv.lock` stops with `LOCK_MISSING`,
   which names the project's `AGENTS.md` preparation; a failed sync stops
   with `SYNC_FAILED` and the sync's last twenty lines (exit 1).

Refusals exit 9 unless stated. A refusal before step 3 creates nothing; one
from step 3 on, `EXPORT_FAILED` among them, leaves the scratch registered,
so `atc scratch clean ID` and `atc task close` remove it.

## Scratch registry

`<tmp>/scratch-dirs.tsv` lists every scratch that exists, one per line.

- Encoding UTF-8 without BOM, LF line ends, tab-separated, first line the
  header row `project`, `scratch`, `tree`, `created_utc`, `task`, `source`, `commit`.
- `project`: `[project].name` from `<tree>/pyproject.toml`, or from the
  test directory of an export; the directory's name when that file
  or key is absent.
- `scratch`, `tree`: absolute native paths. `created_utc`: `YYYY-MM-DDTHH:MM:SSZ`.
- `task`: the task the scratch belongs to, which `atc task close` reads
  (`TASKS.md` § Close-out). `atc test ID` writes its `ID`, as do its
  `--sha` and `--mutants` forms and `atc checkout NAME SHA --no-git --task ID`.
- `source`, `commit`: the source repository or worktree and the full commit
  of a scratch `atc test ID --sha SHA` or `atc checkout` made; empty for
  other scratches.
- `atc test ID` and `atc test ID --mutants FILE` add the line at the start of a run
  whenever the scratch has none, whether or not the directory already
  exists. An empty task of an existing line is filled; a line that names
  another task refuses the run with `SCRATCH_TASK_MISMATCH` (exit 9), so no
  scratch changes task.
- Every change to the file is made under `<tmp>/scratch-dirs.lock` and
  replaces the file in one step.
- The prune drops a line more than seven days old whose directory is gone
  (§ Deleting).
- `atc scratch list` prints one line per scratch and deletes nothing; it reads
  `workspace.yaml` first, as every command does. A line holds its name,
  its tree relative to the scratch (the full path when the tree lies outside
  it), its age, `missing` when the directory is gone, and its task when the
  row has one; `atc scratch list ID` prints the scratches of one task. A line
  after them counts the missing scratches. Without `ID`, each leftover candidate
  (§ Candidates) then prints `candidates/<id>`, its age, `leftover`, its
  owner's command, task and PID (or `no owner marker`) and its repository (or
  `repository gone`), and a last line counts them.
  `atc scratch list --json` prints the envelope of `shared/conformance/CLI.md`
  § Output with every row under `scratches`: its columns, `scratch` as `path` and
  `task` as `task_id`, plus `size` in bytes (`null` when the directory is missing).

Scratches are classified by the `project` column, never by a directory level,
so classification costs no path length.

## Candidates

`atc integrate` and `atc test ID --candidate` write `<tmp>/candidates/<id>.owner.json`
before they add the candidate worktree `<tmp>/candidates/<id>`, and remove
both when they finish: `pid`, `created` (the process's creation time),
`command`, `repo`, `task` and `started_at`. The candidate is removed with
`git worktree remove -f -f`, so a dirty or locked candidate goes too; when
its directory is already gone, its record under the repository's
`worktrees/` whose `gitdir` names it is removed instead (paths compared
without case). A file another process holds open still makes the removal
fail, which prints the retained-candidate warning.

A candidate is in use while a process with the marker's `pid` and the same
creation time runs; a process whose creation time cannot be read counts as
running. It is left over when that process is gone, or, without a marker,
when the directory was last modified more than an hour ago; a younger
candidate without a marker is neither. An owner counted as running only
because its creation time cannot be read is not confirmed: the seven-day
rule of § Deleting still removes its candidate. `atc scratch list` names the leftovers,
`atc task list -v` reports a candidate Git still lists as
`CANDIDATE_LEFTOVER` or `CANDIDATE_IN_USE`, and only the prune that starts
every `atc test` run removes them (§ Deleting).

## Deleting

`~/.atc/run` is outside `<tmp>`, and no ATC command deletes it: a new
`workers.lock` beside a process still holding the old one would split the
pool. A stale row in `run/workers/` is removed by the next run that reads it.
`run/memory/` is a measurement the next runs rebuild; deleting it by hand
only returns the projects to the default worker memory until they run.
`run/verifications/` is a measurement in the same way: without it a
verification claims 5 GiB and its timeout. `run/host.jsonl` only grows, and
nothing is decided by it. `run/verifier.lock` and `run/verifier-turn/` are left
from atc 1.0.0 and may be deleted.
`run/timings.jsonl` and `run/costs.jsonl` only grow, and no ATC command
deletes, integrates or refuses anything by them. Deleting the first by hand
loses the history of stage times, and a step report written afterwards says
`Tests: MISSING` for the runs before. Deleting the second loses the cost of
every closed task for good, and the `HIGH` signal of `TASKS.md` § Cost starts
again after five more tasks.

`atc scratch clean ID` deletes the scratches registered to the task `ID`,
together with their dependent runs. Every scratch directory passes through
the same checks, and the single recursive delete in ATC's temporary tooling runs only at the end of them.

1. Each `<dir>` is resolved first. One that is not a direct child of `<tmp>`
   through real directories, or that carries a reserved name, prints
   `REFUSED` with the reason, and the command exits 1 before anything is
   deleted.
2. A missing `<dir>` prints `SKIPPED` and loses its registry line.
3. A `<dir>` that is not a directory, or is itself a link, prints `REFUSED`,
   and so does one whose `mutants.lock` an `atc test ID --mutants` run holds
   (`TESTKIT.md` § `atc test ID --mutants FILE`), naming that run, before
   anything in it is deleted.
4. Links found in the tree are sorted. Expected ones are `<dir>\.venv`,
   `<dir>\tree\.venv`, a `.venv` below `<dir>\tree` whose directory holds a
   `pyproject.toml` that is a regular file, such as a whole repository's
   `tree\adapters\python\.venv`, any link inside `<dir>\bt` or
   `<dir>\bts`, on Linux and macOS any link in a virtual environment, a
   directory below `<dir>`, and below its `tree`, that holds the regular file
   `pyvenv.cfg`, and any link whose target, resolved through every link on
   its way, lies inside `<dir>`, such as the junctions a test fixture leaves.
   They are removed as links, deepest first, and never entered, also when their
   target is gone. Any other link prints `ANOMALY` with its path, the `<dir>` prints `REFUSED` and is
   left as it is, every link in it untouched.
5. The tree is scanned again and deleted recursively only when the scan finds
   no link. A link that remains prints `LEFT` and the `<dir>` prints
   `REFUSED`.
6. A deleted `<dir>` prints `DELETED` and loses its registry line.

Each `<dir>` ends on one line on stdout: `DELETED`, `SKIPPED` or `REFUSED`
with the reason; an error while handling a `<dir>` is a `REFUSED` with the
error. The exit code is 0; 1 when a `<dir>` is refused and none was deleted;
3 when one was deleted and another refused. A refusal
also prints `STOP ITEM_REFUSED: <count> refused; ...` on stderr
(`shared/conformance/CLI.md` § Exit codes).

A scratch's dependent runs are the other registered scratches whose `tree`
lies inside it, such as the mutant and test runs made on its export. After
step 1 each one prints `DEPENDENT <run>` and is left. With `--with-runs`
(always in `atc scratch clean ID`) each goes through steps 2 to 6
itself, before the scratch it depends on.

The prune that starts every `atc test` run deletes entries whose last modification is older than seven
days. An entry that is a link prints `REFUSED` and is left. A plain file is
deleted as a file. A directory goes through steps 4 and 5 with no link
expected, except a working directory of the verifier or of the gate.

- Under `<tmp>/systmp` it takes every entry other than the ones a toolchain's
  runner expires itself, `pytest-of-*` (`TESTKIT.md` § Toolchain). This
  includes the working directory a failed verifier or gate run left for
  inspection, named `w` and six lowercase hexadecimal digits. Links inside a
  base directory, `<work>/<stage>/bt`, are the run's own: they are expected,
  removed as links and never entered. `<stage>` is the stage that ran there:
  a stage of `TESTKIT.md` § Stages, or the one stage a repository's own
  verifier names.
- Under `<tmp>/candidates` it removes a candidate tree through
  `git worktree remove -f -f` in the repository that owns it, which the
  tree's own `.git` file names; a tree Git refuses to remove prints
  `REFUSED` with Git's message and is left. A candidate whose owner is
  confirmed to run, its `pid` and creation time matching (§ Candidates), is
  left at any age; one whose owner's creation time cannot be read is left
  until it is older than seven days. A leftover candidate is removed at any
  age, with its marker; a marker whose candidate is gone and whose owner no
  longer runs is deleted after the repository it names forgets the
  candidate. A report file, and a tree Git no longer knows, are handled as
  any other entry.
- Directly under `<tmp>` it removes a directory ATC's own test suite made
  and a killed session left: one beside an owner marker
  `<name>.owner.json` (§ Candidates) whose `command` is `test root` and
  whose owner no longer runs, at any age, then the marker. A link whose
  target lies inside the directory is expected. No other entry there is
  deleted.

The prune runs only inside `atc test`, which discards these lines, so an
entry it cannot delete never disturbs a test run.

It reports registered scratches older than seven days and deletes none; a
line that old whose directory is gone is dropped (`DROPPED`).

## Leftovers

`atc doctor` names, as `WARN` lines that leave its exit code alone, what
nothing accounts for; it deletes nothing, and the Owner decides entry by
entry. While `workspace.yaml` cannot be used, `atc doctor` names that and the
host's own checks alone. `--json` lists every entry under `leftovers`, `null`
when `workspace.yaml` cannot be used, with its `path` and
`detail`, and under `errors` a list that could not be read, from the same reading
as the lines.

- `home`: an entry of `~/.atc` that § Layout does not name and that does not
  hold `<tmp>`.
- `tmp`: an entry directly under `<tmp>`, last modified more than seven days
  ago, that is no registered scratch, no part of § Layout, no owner marker
  and no directory whose marked owner runs.
- `scratches`: a registry line more than seven days old that names neither a
  task nor a source, its directory present.
- `worktrees`: a linked worktree of the root's repository or of a registered
  project that lies outside the project's worktrees root, `<tmp>/candidates`,
  a registered scratch's tree and the worktree roots other tools manage.

With `CI` set it names nothing.

## Integration and the pre-push gate

- `atc integrate` and `atc test ID --candidate` create each candidate tree at
  `<tmp>/candidates/<id>` and name the verifier's report file
  `<tmp>/candidates/<id>.report.json` through
  `ATC_VERIFICATION_REPORT`. `<id>` is twelve random lowercase hexadecimal
  digits, so the tree's absolute path is at most 64 characters, the bound of
  a scratch. They remove both when the run ends. The files that
  capture the verifier's output are under `<tmp>/systmp`; its stdout and
  stderr are then written to `<tmp>/candidates/<id>.verify.log`, which the
  run names and the prune deletes after seven days.
- A project's integration verifier keeps its logs and per-stage data in a
  working directory under `<tmp>/systmp`. It removes the directory after a
  passing run and leaves it, with the path printed, after a failing one.
- A working directory of the verifier or of the gate has a name of at most
  eight characters, so its absolute
  path is at most 56. pytest's base directory of every stage lies in it and
  never in the candidate tree or the checkout, whose own path would leave
  the paths a test builds no room under the Windows path limit.
- The pre-push gate, when it runs tests instead of reusing an evidence record,
  keeps its working files under `<tmp>/systmp` in the same way.
- The evidence record that lets the gate skip its tests is not temporary: it
  stays in the repository's git common directory (§ Outside the ATC home).
  Losing it makes the gate run the tests; it never makes the gate pass.

## pytest without a scratch

pytest's base follows the temporary directory, so a run started directly in a
repository that registers the plugin gets
`<tmp>/systmp/pytest-of-<user>/pytest-<N>/`. pytest removes runs older than
the newest three at each run's start and exit and leaves a run with a live
`.lock` alone.

This base carries the user name and has no length bound of its own. A suite
whose paths need the shorter base runs through `atc test ID`, the gate or
the verifier.

## Cache

- The gate and the verifier give the processes they start `UV_CACHE_DIR` as
  `~/.atc/cache/uv`, `UV_PYTHON_INSTALL_DIR` as `~/.atc/cache/python`,
  `RUFF_CACHE_DIR` as `~/.atc/cache/ruff` and `PRE_COMMIT_HOME` as
  `~/.atc/cache/pre-commit` (`TESTKIT.md` § Isolated environment), and so do
  the runs of `atc test ID`, but for the verifier argv that a run starts
  before its tests, which gets the caller's (`TESTKIT.md` § Input evidence).
  The `uv sync` that builds the environment of its export (§ Checkout) gets
  `UV_CACHE_DIR` alone, so the export has the interpreter the integration's
  verifier takes.
- A cache entry is safe to delete at any time; the next run downloads it again.

## Outside the ATC home

| What | Where | Why |
| --- | --- | --- |
| Workspace map, project checkouts, worktrees, project data | `workspace.yaml`, `projects/`, `worktrees/`, `state/<name>-data/` | bound to one workspace checkout (`LAYOUT.md`) |
| Verification evidence records, the integration ledger, the ledger lines of candidates with a recovery ref, integration slot lock | the repository's git common directory | bound to one repository |
| The latest pre-push gate logs | the checkout's ignored `.tmp/` directory | read next to the checkout after a refused push |
| Installed `atc` command | uv's tool bin directory (`~/.local/bin`), and its environment `<uv tool dir>/agent-traffic-control` | installer convention; the Owner's `uv tool install` of a release tag (`WORKFLOW.md` § Installing a release) |
| A product's runtime files | the product's own locations (`PROJECT_RUNTIME.md`) | product state, not ATC's |
