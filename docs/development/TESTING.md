# Testing this repository

How a maintainer's change to this repository is verified: the integration
verifier of the workspace root, the test of a published install, and the
scripts that run the adapter's own suite. The commands that select and run the suite, and the rules of the
selection, are `adapters/python/README.md` § Selected tests. A project's
verifier and the testkit's behaviour are the user-facing `docs/TESTKIT.md`.

## The workspace root's verifier

The workspace root builds the testkit and vendors no wheel. Root `AGENTS.md`
§ Integration verification names its argv file, which runs
`adapters/python/scripts/integration_verify.py` in the candidate's own
`adapters/python/.venv/` built from `uv.lock`. That script supplies the
root's data to the same skeleton (`docs/TESTKIT.md` § Integration verifier),
imported from the tree, with the rows a consumer's data feeds absent: no
selection hook, lock, contract or collection row. `docs/TESTKIT.md`
§ Isolated environment, § Running and logging and the working-directory
rules bind it as they bind a project's verifier.

- Its own rows carry its own tokens: after the ancestry rows it reads the
  range, and a range Git cannot read refuses with `RANGE_UNREADABLE`; its
  static checks follow, then the stages.
- Static checks: the lint stage over every file of the candidate. The root's
  `.pre-commit-config.yaml` holds its workspace checks as `local` hooks
  (`atc-maintain validate`, `atc-maintain policies check`), with the drift
  checks and the link check; the `python-adapter` job in
  `.github/workflows/validate.yml` runs the same list.
- Selection: in place of the job's full run of the stages, `test_paths`
  maps the range through `select_tests.py` (`adapters/python/README.md`
  § Selected tests) to the pytest paths the stages run in `tests_dir`: `[]`
  for the full suite, where the selector's rules widen to it, and `None` for
  none, which skips the stages. A failure of it refuses with
  `SELECTION_FAILED`.
- Documentation-only (governance `VERIFICATION.md` § Documentation-only
  verification), decided by consumers: a range is documentation-only, and
  skips the selection and the stages, when every path is Markdown under
  `docs/`, a task record under `.atc/tasks/`, or Markdown the selection maps
  to no test file. Markdown a test reads or a tool renders (the guidance,
  skills and their managed copies, the root's top-level Markdown) selects its
  readers and is not documentation-only. The caller never chooses the
  exception. The log line `classification: full` names every range that is
  not documentation-only; the selector's lines after it say which tests ran.
- The candidate has no `workspace.yaml`, `projects/`, `worktrees/` or
  `state/`, so the checks read the committed tree only, as CI does.
- A pass writes the verification report, as a consumer's does
  (`shared/conformance/verification-evidence/README.md` § Report), so
  `atc integrate` reuses the reviewer's `atc test ID --candidate` record of a
  run on the same tree in place of running the verifier again
  (`shared/conformance/verification-evidence/README.md` § Integration reuse).
  Its `dependency_inputs` are the adapter toolchain's dependency files,
  named from the root (`adapters/python/uv.lock`,
  `adapters/python/.python-version`); its `classification` is
  `documentation-only` or `impact-selected`.
- The full suite, and with it the check that fails a session whose tests
  read the root's guidance undeclared (`ROOT_READ_UNDECLARED`), runs only in
  `.github/workflows/validate.yml` (governance `VERIFICATION.md` § Full
  regression timing and evidence reuse): in a run the Owner starts, by
  dispatch or by pushing a release tag, and in a pull request's run, a
  fork's only after the Owner approves it. A pull request's run tests that
  pull request merged into `main` as it then was, so it is no evidence for
  `main`.

## The published install

`.github/workflows/published-install.yml` tests a release as a new user meets
it, on GitHub's Linux and macOS machines. The Owner starts it by hand with the
version, after PyPI holds it (`docs/development/RELEASING.md` § After
integration); nothing else starts it. Its token is read-only and it holds no
secret.

- It runs `adapters/python/scripts/published_install.py` of the selected
  branch. The commands come from `README.md`, `docs/TESTKIT.md` § A minimal
  project and `docs/WORKFLOW.md` § Leaving at the tag of the version, so a
  wrong or missing command there fails its step, and so does a command of the
  README's installation or first task that the script does not run.
- The path: clone and install, `atc init`, `atc guard --install`, the minimal
  project with a bare repository on the same machine as its remote, `atc add`,
  `atc doctor`, one task from `atc task create` to `atc push`, then the
  leaving steps.
- The hook gets tool calls of Claude Code and Codex on standard input, by the
  command the agent's settings file holds. No agent runs: a session needs a
  login.
- A command gets a home directory of its own and no variable of the CI
  service, so `atc` runs as on a user's machine. `atc` reads the agent from the
  environment, so an agent's command gets that agent's variables and the
  Owner's none.
- Each step has a time limit, their sum below the job's, and prints one
  `RESULT` line. A failed step skips only the steps that need it; the job's
  summary lists them all, with a line for each thing done otherwise than the
  documents say.
- The input `build` tests the selected branch before its release: the job builds
  both wheels as a release does, and `--wheels <dir>` installs them by the
  README's command, with the `atc` wheel in place of the name and the testkit's
  by `--with`. The documents and the workspace's `main` are then the branch's
  commit, and `version` is the one its `atc` has. The minimal project still
  vendors the published testkit its document names.
- `--atc <program>` tries a change of the script on any machine: it takes an
  `atc` already present and leaves the install and its removal out. The folder
  is new or empty, with a short path, outside every repository.

A pass on macOS is a result for that version; CI does not run the test suite there.

## check.ps1

`adapters/python/check.ps1` runs the adapter's checks and suite in one
command (`adapters/python/README.md`). It is an entry point of
`docs/ATC_HOME.md` § Resolving the locations and applies that rule in
shell, with `<tmp>/systmp` as its temporary directory, since uv needs the
values before any Python runs; `tests/test_check_ps1.py` compares it with
`atc_testkit/locations.py`.

- It sets `UV_CACHE_DIR` to `~/.atc/cache/uv` and `UV_PYTHON_INSTALL_DIR`
  to `~/.atc/cache/python` when the caller has not set them
  (`docs/ATC_HOME.md` § Cache).
- The adapter's own test suite and `check.ps1` follow the rule of
  `docs/ATC_HOME.md` § pytest without a scratch and pass no `--basetemp` of
  their own.
