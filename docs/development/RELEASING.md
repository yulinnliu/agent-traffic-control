# Releasing atc

How a maintainer cuts a release of `atc` and `atc-testkit` from this
repository. A release is a task of this repository like any other (root
`AGENTS.md` § Changing this repo): it is opened, written, reviewed and
integrated, and the Owner tags and installs it afterwards. The user-facing
side, installing a release on a host, is `docs/WORKFLOW.md` § Installing a
release.

`atc-maintain release` holds the mechanical part: `prepare` writes the
version pins and the notes' scaffold, and `check` holds them consistent in the
lint stage. The judgment the notes need is in § Release notes.

## Prepare

The Owner names the versions when the release task opens. In the task's
worktree, from `adapters/python`:

```text
uv run --locked atc-maintain release prepare <atc version> [--testkit <version>] [--min-atc <version>]
```

It changes the working tree and commits nothing:

- **Version pins.** Every place a version is written takes the new one:
  `adapters/python/pyproject.toml` and the `agent-traffic-control` entry of
  `uv.lock`, the Status sections of `README.md` and `README.zh-TW.md`
  (`atc`), and `atc_testkit/__init__.py`, the two pins in the testkit's
  `README.md` and the `atc-testkit==` dependency in
  `adapters/python/pyproject.toml` (`atc-testkit`). The download command of
  `docs/TESTKIT.md` § A minimal project names both versions, and
  `shared/templates/project/pyproject.toml` the testkit's twice. Without
  `--testkit` the testkit keeps its version. `min_atc` in `atc-manifest.yaml` changes only with `--min-atc`.
- **Tasks.** It lists the tasks integrated since the last tag, the highest
  `vX.Y.Z` tag reachable from `HEAD`, from the integration ledger
  (`<git common dir>/atc/integrations.jsonl`), leaving out records-only lines.
  `check` takes the list from the tree, as § Check states, and a `NOTE` names
  each task only one of the two holds: the release's own task, not
  integrated yet, is one, and so is a task integrated on another host.
- **Notes.** It writes `docs/releases/v<atc version>.md` with every required
  section, the task list in place and `TODO(release)` where a sentence of
  judgment goes. It never overwrites notes that exist. It deletes every
  other file under `docs/releases/`: the tree holds the notes of its own
  version, and each earlier version's notes are its GitHub Release body.
- **Closed tasks.** It removes the record and the design of every task that is
  `closed` or `abandoned`, as `atc task create` does (`docs/TASKS.md`
  § Closed records), so a clone at the tag shows a user none of them. The
  release's own task stays: it closes after the tag.

`prepare` leaves the Python patch of the install commands: raise
`release_pin.PYTHON` by hand in a release task when a newer 3.12 patch fixes
something a user of `atc` needs, with each command and the uv version the
documents state.

It refuses a version that is not above the last tag, a `min_atc` above the
new version and notes that exist, and then writes nothing.

## Check

```text
uv run --locked atc-maintain release check
```

The lint stage runs it on every commit (`.pre-commit-config.yaml`, hook
`release`), so the commit hook, `atc test ID`, the integration verifier and
CI all hold to it. It prints one line per problem, `RELEASE_<KIND> <detail>`,
and exits 1 on any.

Always:

- every pin of a package names one version (`RELEASE_VERSION_MISMATCH`), the
  testkit's `pyproject.toml` takes its version from `atc_testkit.__version__`,
  and the notes' first line is `atc X (atc-testkit Y)`;
- `min_atc` is not above the `atc` version (`RELEASE_MIN_ATC`);
- `docs/releases/v<atc version>.md` exists (`RELEASE_NOTES_MISSING`).

While the version has no tag, which is from `prepare` until the Owner tags:

- the version is above the last tag (`RELEASE_NOT_AHEAD`);
- `atc_testkit.evidence.SAME_RUN_SINCE` is found and not above the testkit
  version (`RELEASE_VERSION_MISMATCH`), since a project's verifier would then
  find no record of `atc test` (`TESTKIT_INTERNALS.md` § Input evidence);
- the notes hold `## Breaking`, `## atc-testkit Y` when the testkit version
  differs from the last tag's, `## Governance and skills` when a file under
  `shared/governance/` or `shared/skills/` differs from the last tag,
  `## Tasks`, `## Upgrade` with `### Projects` linking to `docs/TESTKIT.md`
  § Upgrading a project's testkit by its full address at the version's tag
  (`https://github.com/…/blob/v<atc version>/…`), and `## Assets`
  (`RELEASE_SECTION_MISSING`);
- no `TODO(release)` is left (`RELEASE_PLACEHOLDER`), so the scaffold cannot
  be committed until it is written;
- `## Tasks` lists, as `- <ID>: …` lines, exactly the tasks whose record
  `.atc/tasks/<ID>.yaml` a commit since the last tag, or the index, adds
  (`RELEASE_TASK_MISSING`, `RELEASE_TASK_EXTRA`). A task's record reaches
  `main` with its integration, so these are the tasks integrated since the
  tag, the release task among them, also when a later commit removed the
  record. Git history gives the same answer on every host and in CI, which
  have no ledger.

A task integrated after the release task and before the tag fails that check
until the notes list it: the release task updates its notes, or the task
waits for the next release.

A tree without a release tag in its history, such as the export of
`atc test ID --lint --sha`, checks what needs no tag and prints
`NOTE no release tag in this history`.

## Release notes

`docs/releases/v<version>.md` is the GitHub Release body, read by the Owner
installing it and by each project's maintainer. It says what changed for
them, not how it was built. A relative link is broken in that body, so each
link to a file of this repository is its full address at the version's tag.

- **Summary.** One paragraph under the first line: what this release does,
  in the terms a user meets.
- **Breaking.** Complete: every breaking change as
  `shared/conformance/CLI.md` § Versions and compatibility defines it, each
  with its replacement and its task. Removed names keep no alias, so a reader
  who matched an old spelling finds it here.
- **atc-testkit Y.** A project keeps the testkit wheel it vendors until it
  upgrades. One table row per testkit change: where it runs (the installed
  `atc` or the project's vendored testkit) and whether a project upgrade is
  required or skippable, with what a project that skips it loses.
- **Governance and skills.** One line per changed rule of
  `shared/governance/` or `shared/skills/`: the file, what a session does
  differently, and its task. An edit that changes no rule is one line for all
  of them.
- **`min_atc`.** The lowest `atc` that reads what this release writes, such
  as the report and record formats of the new testkit's verifier. The notes
  state why that version, in one sentence.
- **First-run cost.** A new tool or hook environment the first run on a host
  builds: what it downloads or builds, and the time and space recorded in
  `docs/TESTKIT.md`.
- **Tasks.** One line per task, what it changed for a user.
- **Upgrade.** The Owner's steps on each host, in order, one command per
  line. First comes the install precondition: no `atc test`, verifier or other
  `atc` command runs, and `atc doctor` reports `atc environment` READY. Only
  what the installed release must finish itself, because the new one cannot,
  is a step before it.
  While a process runs from the installed environment, `uv tool install
  --force` fails to replace it with os error 5 or `WinError 32` and can leave
  an `atc.exe` that cannot start, which fails every session's PreToolUse hook
  closed until a rerun succeeds. It repeats each step that `docs/WORKFLOW.md`
  § Installing a release gives for an upgrade from the last tag, and for the
  way back.
- **Projects.** Only this version's delta for projects, and a link to
  `docs/TESTKIT.md` § Upgrading a project's testkit for the steps.

## After integration

The Owner's steps, from their own terminal, once the release task is
integrated:

1. Push `main`, then dispatch `.github/workflows/validate.yml` on it and
   wait for the run to pass on Linux and Windows (`docs/LAYOUT.md`):

   ```text
   atc push root
   ```

2. Tag the release commit and push the tag. The tag's run of `validate.yml`
   refuses a tag that is not on `origin/main` and builds the assets, the two
   wheels among them. On Linux and Windows it then installs those wheels by
   `README.md`'s first-install command, with a Python uv downloads, and
   starts `atc --version`. Only when both pass does it draft the GitHub
   Release with the notes as its body:

   ```text
   git tag -a v<version> -m "atc <version>"
   git push origin v<version>
   ```

3. Install on each host as the notes' § Upgrade states, after `atc doctor`
   reports `atc environment` READY (`docs/WORKFLOW.md` § Installing a
   release).
4. Re-sync and check:

   ```text
   atc sync --check
   atc sync
   atc doctor
   ```

5. Publish the drafted GitHub Release. That starts
   `.github/workflows/publish.yml`, which uploads the Release's wheels to
   PyPI: approve its `pypi` deployments on the run's page, `atc-testkit`
   first when its version is new, then `agent-traffic-control`. A PyPI
   upload cannot be replaced or repeated: a wrong one is yanked on PyPI and
   fixed by the next version.
6. Dispatch `.github/workflows/published-install.yml` on `main` with the
   version. It installs the release from PyPI on Linux and macOS as the
   README at its tag says, and takes a first task through it
   (`docs/development/TESTING.md` § The published install). It stops nothing: the release is
   out, and what fails is fixed by a task for the next version.

Each project follows the release through its own task: `atc sync <project>`
moves its pin, and upgrading its vendored testkit is
`docs/TESTKIT.md` § Upgrading a project's testkit.
