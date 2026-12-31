# Enforcement generation

`hard-deny.yaml` states what an agent must be technically unable to do. Prose
does not enforce it; each harness's own configuration does. The generator
reads the policy and writes that configuration, deterministically, so a
project commits the output and its CI diffs it. If the generated file and the
policy disagree, the policy wins and the file is regenerated.

A project renders them with `atc policy render ID` (`policy_render.py` on
`generate_enforcement.render`). Golden outputs: `shared/conformance/generate-enforcement/`.

## Outputs

| File | Consumer | Derived from |
| --- | --- | --- |
| `claude-code/settings.json` | a project's `.claude/settings.json`, key `permissions.deny` | `commands.deny`, `filesystem.deny` |
| `codex/hard-deny.rules` | the block between the markers, spliced at the top of `~/.codex/rules/default.rules` | `commands.deny` |
| `git-hooks/pre-commit` | a project's `core.hooksPath` directory, `scripts/git-hooks/` | `filesystem.deny` |

`atc policy render ID [--check] [-v]` renders a project task's
`policies/hard-deny.yaml` into `generated/enforcement/` in the task's
worktree, and updates the copies the project keeps when they exist: the
`permissions.deny` list of `.claude/settings.json`, its other keys and their
order kept, and `scripts/git-hooks/pre-commit`. A copy that does not exist is
not created. The writer runs it in the task and commits the result with the
policy change; `--check` writes nothing and exits 1 with `STOP DRIFT` and
the files, one line each. It prints `RENDERED <n> files` or
`CURRENT enforcement files`, and stops with `POLICY_INVALID` (one line per
problem), `NO_POLICY`, `SETTINGS_INVALID` (a copy that is not a JSON object;
nothing is written), `NO_WORKTREE`, or `ROOT_POLICY` for a task of the
workspace root, whose policy only the hook composes. It is a task-flow
command under the release pin (`shared/conformance/CLI.md` § Release pin).

Capability ids (`capabilities.deny`) have no harness-native form; they bind
through review, project CI and the runtime adapter.

A command entry carrying `with_args`, `unless_args`, `push_targets`,
`background` or `lead_session` is hook-only: none of these outputs renders it,
since a prefix rule would deny more than it means. The PreToolUse hook below enforces it.

## Filesystem rules

A `filesystem.deny` entry is a bare glob, which denies every access mode, or
an object `{glob, modes, reason}` whose `modes` is a non-empty subset of
`read`, `edit` and `write`. A glob appears once; listing it twice is the
policy error `duplicate-glob`. A permission preset re-grants a denied path
only when that path's modes include `edit` or `write`.

Globs are repository-relative, rooted at `~`, or, in a project's policy,
rooted at `${state}/` (§ State token). Any other `${...}` token is refused
with `unresolved-token`, naming the entry, and nothing is written: Claude
Code has no form for the token, so the rule would look like protection
without being any. `atc-maintain policies check` reports the same problem.

## State token

A project's policy names a path under its own state directory as
`${state}/<rest>`: `${state}` is that project's `state` root in
`workspace.yaml`, resolved against `workspace_root`. Only a leading
`${state}/` resolves; the token elsewhere in a glob, or in the workspace
policy, which has no single state root, is `unresolved-token`.

A `${state}/` rule reaches the PreToolUse hook only. The committed outputs
hold no absolute path, so `claude-code/settings.json` leaves the rule out
and `git-hooks/pre-commit` lists it as not git-enforced. The hook resolves it
from the map on every composition, so a map change or a policy change on
`main` takes effect without a merge or an Owner command. A project the map
gives no `state` gets no rule from it, and `atc sync --check` reports the
rule.

Every state root also carries the hook's own edit and write deny
(§ PreToolUse hook, Table, item 3), whatever the project's policy says.

## Mapping

**Claude Code.** In policy order: each command becomes
`Bash(<argv joined by single spaces>:*)` followed by
`PowerShell(<argv joined by single spaces> *)`. On Windows with Git Bash a
`Bash` deny alone silently turns off the PowerShell tool, and the `PowerShell`
rule both keeps that tool on and binds it to the same deny (see "Bash deny
rules also turn off the PowerShell tool" in
<https://code.claude.com/docs/en/tools-reference>). Each filesystem rule becomes one
entry per tool, in the order `Read(<glob>)`, `Edit(<glob>)`: `read` renders
`Read`, and `edit` or `write` renders one `Edit`, not repeated when both are
present. Claude Code checks path rules only for `Read(path)` and `Edit(path)`,
and an `Edit` deny covers `Write` and `NotebookEdit`, so a `Write(<glob>)`
entry would never match (see "Write(path), NotebookEdit(path), and Glob(path)
rules never match" in <https://code.claude.com/docs/en/permissions>).
JSON, two-space indent, trailing newline.

**Codex.** Codex rules are user-global and key on a tokenised argv, so only
commands translate; filesystem rules and their modes do not affect this
output. Each command becomes
`prefix_rule(pattern=<argv as a JSON array>, decision="forbidden")` between
`# BEGIN atc hard-deny` and `# END atc hard-deny`. The header comment above
the block is fixed text. Codex accepts only `allow`, `prompt` and `forbidden`
as decisions, and one rule it cannot parse makes it reject the whole rules
file, so a spliced file is verified with
`codex execpolicy check --rules <file> <argv>`, not by comparing text.

**Git pre-commit.** The hook refuses a staged addition or modification whose
path matches a repository-relative glob denied for `edit` or `write`:

- `**/<name>` with no further slash: a basename alternative. `*` becomes
  `[^/]*`, `?` becomes `[^/]`, everything else is escaped. All basenames join
  into one group `(^|/)(a|b|c)$`.
- `<dir>/**` with no wildcard in `<dir>`: a prefix alternative `^<dir>/`.
- A glob rooted at `~`, a read-only rule, or any other shape is listed in the
  hook's "Not git-enforced here" comment, one per line, followed by
  `[<modes>]` when the rule names fewer than all three, and left to the
  runtime adapter.

The hook is plain POSIX `sh`, uses only `git diff --cached` and `grep -E`,
and exits 1 with the offending paths. With no repository-relative globs it
exits 0 and says so. The generator writes it with mode 0755; an installed
copy must stay executable (commit it with `git update-index --chmod=+x`), or
Git skips it on Linux and macOS.

## PreToolUse hook

One hook binds every Claude Code and Codex session on the machine: the engine
`pretooluse_hook.py` of the installed `atc`, which `atc hook` runs
(`WORKFLOW.md` § Installing a release), standard library only, reading a
table it composes itself from reviewed `main` inputs. The hook sees the text of
a tool call, not what a program does once it runs; it turns a mistaken
command into a refusal with a reason and is not a security boundary.

**Table.** The entry names the workspace map (`--workspace`), the home
directory (`--home`) and the ATC home (`--atc-home`); the hook reads no
environment variable for them. It composes its table from, in order:

1. the workspace policy: on a host whose map sets `governance_checkout`,
   `policies/hard-deny.yaml` at that checkout's `refs/heads/main`; a
   workspace directory that is a governance checkout without it stops at
   `GOVERNANCE_CHECKOUT_UNSET`; elsewhere the workspace's own
   `policies/hard-deny.yaml` file. Its repository-relative globs apply under
   `workspace_root` and `worktrees/root/*`;
2. each registered project's `policies/hard-deny.yaml` at its
   `refs/heads/main`; its repository-relative globs apply under its `repo`
   and its `worktrees/*`, and its `${state}/` globs under its state root
   (§ State token). A project whose `main` holds none adds no policy rule;
3. the workspace map: each `state` root (an edit/write deny), the
   `worktrees` roots, and the write roots: `workspace_root` plus each
   `agent_write_roots` entry, with `%VAR%`, `$VAR` and `~` expanded.
   `atc init` writes the entries `%TEMP%`, `~/.claude` and `~/.atc`; without
   the last one agents cannot save a report or a review under
   `~/.atc/reports/`, and `atc doctor` warns. On Linux and macOS `%TEMP%`
   stands for its own value, that of `TMPDIR` and `/tmp`, each also in its
   resolved form, as they were at the first `atc guard --install` or the last
   `--reset`. A reset takes them from the terminal it runs in. A value that is
   empty or a relative path gives no root, as an unset `TMPDIR` gives an entry
   that names it, and the reset's text output says so.

Edits in a worktree, uncommitted edits and topic branches never reach the
table. Policy files are read from the Git objects of the commit the key names
(`git --no-replace-objects cat-file --batch`), each at most 256 KiB, as YAML
without anchors or aliases. Git runs with an environment built from scratch
(no inherited `GIT_*`, `GIT_CONFIG_NOSYSTEM=1`).

Command rules apply to every session, whatever their source; `~`-rooted globs
apply everywhere. A rule already composed from an earlier source is not
repeated. Paths are stored absolute and long-form, on Windows case-folded.
What refuses is compared without case; a write root is compared as the
system's file names are, so on Linux with case. The engine
files, the state directory `<atc-home>/enforcement/`, the map, a workspace
policy read from a file, and uv's tool environment of the running `atc` (its
`sys.prefix` when it holds `uv-receipt.toml`) are write-protected in every
call.

**State.** Under `<atc-home>/enforcement/`, one set per map, named by the
first 16 hex digits `<m>` of the sha256 of the map's absolute path:

| File | Holds | Written by |
| --- | --- | --- |
| `baseline-<m>.json` | the effective table, which only tightens | `atc guard --install` and `--reset`; the hook writes baseline ⊕ fresh |
| `table-<m>.json` | the key and the effective table, or a failure cached by key (**Failure** below), of the last composition | the hook |
| `compose-<m>.lock` | a one-byte lock | the hook, `--install`, `--reset` |
| `standing-stop-<m>.json` | when standing authorizations were stopped, present while they are (`WORKFLOW.md` § 5); the hook does not read it | `atc standing --stop`; `--resume` removes it |

The key holds the map's sha256, each Git input's `main` SHA, a workspace
policy file's sha256, the values of the variables `agent_write_roots`
names, on Linux and macOS without `TEMP`, `TMP` and `TMPDIR`, and a fingerprint of the composing code (size and mtime of its files),
so a new install, a commit on a `main` or a map change recomposes on the next
call. On a hit the hook reads the refs and stats the files, about 1 ms, without
starting Git. On a miss it takes the lock, rereads the cache, reads the
baseline and composes in a child process; the whole miss stays within 6 s of
the hook's start, so Codex, which runs a call whose hook times out, never
reaches its own timeout. The child process tree is killed at the deadline.

**Ratchet.** A composition never loosens the effective table. On success the
hook writes baseline ⊕ fresh: the union of `commands`, `filesystem`,
`worktrees` and `protected`, and the intersection of `write_roots` (a root is
kept when it lies within a root of the other side). On Linux and macOS the
roots of an entry that names `TEMP`, `TMP` or `TMPDIR` stay those of the
baseline while the map holds the entry: a session's variables neither add nor
remove one. An entry edited in the map takes its roots from the session that
composes first, and only those the baseline already covers; a reset from the
Owner's terminal corrects them. Globs, scopes, `worktrees` and `protected` are
matched without case, command rules exactly. A baseline of 1.0.0 is in lower
case; its write roots take the map's spelling once, at the first composition.
A command rule of the
baseline is left out when a fresh one covers it, that is, denies every call it
does: the same `argv_prefix`, and no condition that lets through a call the old
one denied. What only the baseline
holds is `retained`; `atc doctor` and `atc guard` report it, the rules a
reset drops and the write roots a reset puts in effect in a line each. A failure, a
missing or invalid baseline or a damaged cache never touches the baseline.
Loosening takes the Owner's `atc guard --reset`.

**Command entries.** The schema adds five hook-only fields to a
`commands.deny` entry; all the conditions of one entry hold for it to deny:

| Field | Denies when |
| --- | --- |
| `with_args` | one of these arguments, or `<arg>=...`, follows the prefix |
| `unless_args` | none of these arguments, or `<arg>=...`, follows the prefix |
| `push_targets` | the `git push` may update one of these branches |
| `background` | the command runs in the background |
| `lead_session` | the caller is not shown to be a lead session: a Claude Code session that is no subagent and whose first user message, within the transcript's first 1 MiB, has no line `Task: <ID>` |

The hook reads the transcript (the payload's `transcript_path`) only for a call
whose text holds one of the entry's `with_args`, or for every shell call when
the entry has none. A transcript that is missing, cannot be read or shows no
user message there makes no lead session, and neither does any Codex call.

In a policy the hook reads, which is every one but `standing-integration.yaml`,
a field the installed `atc` does not know is `POLICY_INVALID`, so the hook
denies every call (**Failure**). To use a field a release added, first upgrade
`atc` on every host that reads the policy, then change the policy.

**Matching.** Each Bash or PowerShell call splits into simple commands at
any depth, with the lexers of `shell_words.py`. Before an argv compares, token
by token, with a rule's `argv_prefix`:

- leading assignments, the wrappers of the write targets (**Paths**: `env`,
  `sudo`, `timeout` and the rest of that one list) with their options and those options' values, `xargs`
  with its own, PowerShell's `&` and `.` are dropped;
- a PowerShell assignment (`$x = <command>`, also to a typed, scoped or
  `$env:` variable, a list of them, a member, quoted or not, an index or a static
  property, with any assignment operator) is the command whose output it takes;
- `uv run [options]`, `uvx`, `python -m <module>` (`atc_cli` reads as
  `atc`) and `Start-Process -FilePath ... -ArgumentList ...`, also as PowerShell's
  aliases `saps` and `start`, resolve to the command they launch;
- `cmd [switches] /c` (`/k`, `/r`) resolves to each command of its line, given as
  words or quoted as one string, split at `&`, `&&`, `|` and `||`;
- `atc test --private -- <command>` and `atc run ID ... -- <command>` are
  themselves and `<command>`: each is compared, the command as if it were the
  call;
- redirections are dropped with their targets, wherever they stand: glued to a
  word (`git push origin main>file`, `git push origin main</dev/null`), before
  the command or between its words. Bash has `<`, `<>`, `<&`, `<<`, `<<-`,
  `<<<`, `>`, `>>`, `>|`, `>&`, `&>` and `&>>`, all but the last two also behind
  a file descriptor (`2`, `{fd}`); PowerShell has `>` and `>>`, also behind
  a stream (`2`, `*`), and does not parse a `<` that stands alone;
- `bash -c`, `sh -c`, `pwsh -Command` and `powershell -Command` strings, and
  a decoded `-EncodedCommand`, are lexed again, one level deep; the string
  Bash `eval` or PowerShell `Invoke-Expression`/`iex` runs is too, at any depth;
- a Bash backslash at a line's end joins the next line to it, also inside
  double quotes; a PowerShell backtick there continues the command;
- a Bash heredoc's body is no command. A `<<` inside `((...))`, `$((...))`,
  `$[...]`, `${...}` or the subscript of an assignment is a shift, not a heredoc,
  and a `<` or `>` there redirects nothing. A subscript is one only where Bash
  takes an assignment, before the command's first word: in an argument
  (`echo a[1 > f]=c`) `<`, `>` and `<<` are the operators they are elsewhere;
- a command substitution (`$(...)`, backticks), also inside Bash's double
  quotes, or a PowerShell group (`(...)`, `$(...)`, `@(...)`) is its own command, and the command around it keeps
  its later words; a push refspec that is a substitution reads the
  checked-out branch;
- `argv[0]` compares by basename, case-folded, without `.exe`;
- git's options before the subcommand are dropped; `-C <path>` becomes the
  command's directory.

A push target is the destination of each refspec (after `:`, else the whole
refspec, without `+` and `refs/heads/`); a glob refspec, `--all`, `--mirror`
and `--branches` always match, and `HEAD` or no refspec reads the branch from
the directory's `HEAD` file, counting a directory it cannot resolve as on
a listed branch. A command runs in the background when the call sets
`run_in_background`, when a lone `&` ends its statement (not the `&` of `2>&1`), or when PowerShell starts it
with `Start-Job`, `Start-ThreadJob` or `Start-Process` without `-Wait`, by name or alias, in the
call or in a string it evaluates. The statement a lone `&` ends is every
command joined by `|`, `&&` and `||`, with all that its groups, substitutions,
blocks and compound commands hold: `R=$(atc test ID) &`, `(atc test ID) &`,
`{ atc test ID; } &`, `if ...; then atc test ID; fi &` and
`atc test ID | tail &` each run the test in the background. A statement before
it, ended by `;` or a new line, is none of it, and neither is the body of a
function defined there (`f() { ...; } &`, `f() ( ... ) &`,
`function f { ...; } &`). In PowerShell a `&` behind the block of an `if`, a
loop, a `try` or a definition calls the next command and ends nothing.

A Codex `Bash` call carries no shell name, so it is read both as Bash and as
PowerShell, and a write target either reading refuses refuses the call. A reading
whose shell rejects the text (Bash: a `&` with nothing before it, as in
`atc test ID | & foo`; PowerShell: a `<`, or `f() ...`) lets a lone `&` take no
more than the command next to it. So does the PowerShell reading of a text that
Bash accepts and that escapes a quote or an operator with a backslash
(`atc test ID | grep a\&b`), and `&>` ends no statement there
(`atc test ID | foo &> o`). Codex `apply_patch` targets come from its `*** Add File:`,
`*** Update File:`, `*** Delete File:` and `*** Move to:` lines.

**Paths.** A file tool's path, an `apply_patch` target, and each write target
of a shell call is refused when it lies in a protected path, matches a
filesystem rule denying `edit` or `write`, or lies outside every write root.

**Reads.** In Claude Code, the path a `Read` call names (`file_path`), the
`path` of a `Grep` or `Glob` call, and the literal directory an absolute or
`path`-relative `Glob` pattern starts with are refused when they match a
filesystem rule denying `read`. Reads take no write root and no protected
path. A path the hook cannot resolve is let through.

The shell check guards against accidental writes outside the roots by
ordinary commands; it is not a sandbox against deliberate evasion. It reads
the call's text statically, which cannot be complete for a shell, so what it
does not model either refuses (the forms below) or is a known limit listed
at the end of this section. The write targets of a shell call
(`write_targets.py`) are:

- redirections outside quotes: Bash `>`, `>>`, `>|`, `2>`, `&>`, `&>>`,
  `>& file` and `<>`, which creates its file;
  PowerShell `>`, `>>`, `2>`, `3>` and `*>`, also glued to a quoted word
  (`"a">file`); `cmd /c` redirections. `>&2` and `2>&1` duplicate a stream.
  They are read for every command of a call, one that assigns, changes directory
  or runs a shell string (`bash -c "..." > file`, `iex '...' > file`) included;
- Bash `mkdir`, `rm`, `rmdir`, `touch`, `tee`, `truncate`, `unlink`,
  `shred`, every operand of `mv` and `install -d`, the destination of `cp`,
  `ln`, `install`, `rsync` and `scp` (`-t`/`--target-directory` included),
  the files of `sed -i` and `perl -i`, `curl -o`/`--output`/`--output-dir`,
  `wget -O`/`-P`, `tar -C`, `unzip -d`, `dd of=`, every path of `ln` (a
  link pointing outside the roots opens them to every later write),
  `find -delete`, `-fprint` and the writes of its `-exec` commands. These
  verbs' short options also count bundled or glued to their value
  (`cp -rt dir`, `cp -t/dir`, `curl -sSo/file`). Git, in both shells: the
  directory of `git clone`, `git init` and `git worktree add`, and the
  `-C`, `--work-tree` or `--git-dir` directory of any subcommand that is not
  read-only (`status`, `log`, `diff`, `show`, `rev-parse` and the like, and the
  listing forms of the table below). The
  wrappers `env`, `sudo`, `doas`, `nice`,
  `ionice`, `timeout`, `stdbuf`, `nohup`, `time`, `command`, `exec`,
  `builtin`, `setsid`, `chrt`, `taskset` and `flock` are looked through; `xargs`
  running a writing command is refused, since its operands come from input.
  The command behind `atc test --private --` or `atc run ... --` is read the same
  way, in both shells as a program's argv;
- PowerShell `New-Item` (joined with `-Name`, and the `-Target`/`-Value` of
  a `SymbolicLink`, `Junction` or `HardLink`), `Remove-Item`, `Clear-Content`
  and their aliases on every path; `Set-Content`, `Add-Content`, `Out-File`,
  `Tee-Object`, `Export-Csv`, `Export-Clixml`, `Rename-Item` and
  `Start-Transcript` on their path; `Copy-Item`, `Move-Item`,
  `Expand-Archive` and `Compress-Archive` on the destination (the working
  directory when none is named) and, for a move, the source; `-OutFile`,
  `-RedirectStandardOutput` and `-RedirectStandardError` on any command.
  A parameter matches by any prefix of three characters or more, the dash
  included; a comma list (`-Path "a", "b"`, `a,b`) counts every item. A
  module-qualified name (`Microsoft.PowerShell.Management\Set-Content`) and
  the dot-source and call operators count as the cmdlet; an alias the call
  defines from literals with `Set-Alias`/`New-Alias` counts as its command,
  and any other alias definition, or a command name held in a group or in a
  variable whose value the call does not tell (`& ('Set-' + 'Content')`), is
  refused;
- .NET writes: `[IO.File]` and `[IO.Directory]` methods by the arguments
  they write (`Copy` its destination, `Move` both, `WriteAll*`, `AppendAll*`,
  `Create*`, `Open*`, `Delete` the first), `[IO.StreamWriter]::new`,
  `[IO.FileStream]::new` and `New-Object` of either, `.Save()`, `.CopyTo()`
  and `.MoveTo()` on their argument, and `.Delete()` on its object. A type
  held in a variable, `.Invoke`, a method named by a variable and
  `[IO.FileInfo]` objects are not matched; .NET coverage is this fixed list;
- native `robocopy` and `xcopy` on their destination, in any shell; `cmd`
  verbs (`rmdir`, `del`, `mkdir`, `copy`, `move`, and both paths of
  `mklink`) after `/c`, `/k`
  or `/r`, with any switches before it; pytest `--basetemp`;
- the command whose output a PowerShell assignment takes, read as the same
  command standing alone: what it writes, and the directory, alias or variable
  it changes;
- code the call evaluates from a literal string, read again with the call's
  state: Bash `eval`, `bash -c`/`sh -c`, PowerShell `Invoke-Expression`/`iex`,
  `pwsh`/`powershell` `-Command` (and its prefixes and `/` spelling, and the
  positional command of Windows PowerShell), `-EncodedCommand`, and
  `Start-Process` of a shell or `cmd` with its `-ArgumentList`, also as one
  string. A relative target of a `cmd` string is unresolved under
  `-WorkingDirectory`, `-Verb` or splatted parameters, and when the string
  changes directory or drive. The string itself is refused when it holds `%`, `^`,
  `!`, `@`, a parenthesis or a line break, when a command in it starts with `;`,
  `,` or `=` or is `if`, `for`, `call`, `start`, `set`, `ren`, `subst`, `forfiles`
  or another shell, and when a built-in command has its argument glued to it
  (`del/q`). Code the text does not spell out (a shell reading stdin, `bash <<<`, `| bash`, `iex $s`, an
  encoded command that does not decode) is refused.

These Git subcommands only read in the forms below, and only without `-c`,
`--config-env` and `--exec-path`, in a call that names no `GIT_*` variable, reads
no file into its shell (`source`) and writes to no environment variable it does
not name:

| Subcommand | Operands | Options |
| --- | --- | --- |
| `branch` | none; patterns behind one of the first group | first group: `--list` `-l` `--show-current` `--contains` `--no-contains` `--merged` `--no-merged` `--points-at`; also `-a` `--all` `-r` `--remotes` `-v` `-vv` `--verbose` `--format` `--sort` `--color` `--no-color` `--column` `--no-column` `-i` `--ignore-case` `--abbrev` `--no-abbrev` |
| `tag` | none; patterns behind one of the first group | first group: `-l` `--list` `--contains` `--no-contains` `--merged` `--no-merged` `--points-at`; also `-n[N]` `--format` `--sort` `--color` `--column` `--no-column` `-i` `--ignore-case` |
| `config` | after `get` or `list`; behind `--get` `--get-all` `--get-regexp` `--list` `-l`; else exactly one key | those; also `--local` `--global` `--system` `--worktree` `--show-origin` `--show-scope` `--show-names` `--name-only` `-z` `--null` `--type=T` `--bool` `--int` `--path` `--includes` `--default=V`; after `get` also `--all` `--regexp` |
| `symbolic-ref` | exactly one | `-q` `--quiet` `--short` `--no-recurse` `--recurse` |
| `remote` | none | `-v` `--verbose` |
| `remote get-url` | any without `::` | `--push` `--all` |
| `remote show` | any without `::` | `-n` |
| `worktree list` | none | `--porcelain` `-z` `-v` `--verbose` |
| `ls-remote` | any without `::` | `-h` `--heads` `-b` `--branches` `-t` `--tags` `--refs` `-q` `--quiet` `--exit-code` `--get-url` `--sort` `--symref` |
| `stash list`, `stash show`, `range-diff`, `cherry`, `diff-tree`, `diff-index`, `diff-files` | any | any that is not `--o` and does not start with `--ou` |

An option outside its row, an abbreviated one included, makes the subcommand one
that writes. So does an argument that starts with an unresolved part, which may
be an option, and any word after `git` that may be more than one: in Bash an
expansion outside quotes that is unresolved or holds white space or a glob, a
glob, a brace, `"$@"` and `"${a[@]}"`; in PowerShell `@name`, a comma list, a
variable given one or given a command's output, and a value holding a double
quote; and the arguments `xargs` and `find -exec` add. In Bash so does an argument
other than a quoted `-C` value that holds a variable which is not sure (below).

A target substitutes the variables assigned earlier in the same call from a
string, another variable or `Join-Path` of those; environment variables
(`$NAME` in Bash, `$env:NAME` in PowerShell, `%NAME%`); `$HOME`, `$PWD`,
`$TMPDIR` (on Windows its temporary directory, as Git Bash sets it) and a
`Join-Path` group. On Linux and macOS an unset variable, `$TMPDIR`, `$TEMP`,
`$TMP` and `$HOME` included, is unknown, so a target that needs it is refused: the
shell puts nothing in its place, and `rm -rf "$TEMP"/*` would name the root. A
PowerShell `env:` name counts there only in the case the call gave it. A PowerShell backtick at a line's end continues the
command on the next line. Bash variables follow subshell scope; a nested shell
does not see the calling shell's assignments. On Linux and macOS it does not
see either what its wrappers take away: a name given to `env -u` or assigned
before the shell is unknown in it, and every environment variable is behind
`env -i`, `exec -c`, `sudo`, `doas` and an option of `env` the hook does not
know. A target that names PowerShell's `Temp:` drive is unknown there with
`TMPDIR`. What the nested code assigns itself stays known. A variable becomes
unknown when the call rebinds it any other way: a scope-qualified or compound assignment, a
`for`/`foreach`/`read`/`mapfile`/`printf -v` variable,
`Set-Variable`/`New-Variable`/`Clear-Variable`/`Remove-Variable`, or
`-OutVariable`, `-PipelineVariable`, `-ErrorVariable`, `Tee-Object -Variable`
and their kin. An indirect rebinding (`[ref]`, `Get-Variable`, `.PSVariable`,
`$ExecutionContext`, a write to the `variable:` drive, `${name} = ...`,
`declare -n`, `source`) makes every variable unknown for the rest of the call.
`Remove-Item env:NAME` makes that environment variable unknown; any other
write to the `env:` drive and `SetEnvironmentVariable` make all of them
unknown, in nested shells too.

In PowerShell a value assigned in a `{...}` block holds to the end of that
block. A name that a block or one inside it rebinds is unknown after its end
and, when the block may run again, at its start; a parameter of a function or `param` is unknown in its
body, and so is a value a block assigns as a part of a `&&` chain. A name assigned
inside `(...)` is unknown in the whole call.

A Bash `for NAME in ...` and a PowerShell `foreach ($x in ...)` whose values are
literals, known variables or, in PowerShell, an integer range are read once
per value. A Bash value with a glob, a brace or an unquoted expansion that may
split is not such a value. After the loop its variable is unknown. A call reads at most
4096 commands again this way; past that the loop variable is unknown.

In Bash the values of such a loop and of a substitution below stand in a command
only when plain statements settle all that the command depends on. Otherwise
the command is read without them, so a target that needs one is refused, and
one that does not is read by its variables' last assignments. They stand when

- every variable of the command is **sure**: its last assignment is a plain
  statement, whose own variables are sure;
- every `cd` before the command names its directory with sure variables, and no
  loop that changes directory holds the command or ended before it;
- no variable or value outside quotes holds white space or a glob.

The code of a nested shell, also behind a wrapper, `atc test --private --`
or `atc run ... --`, gets such values of its own only when the calling shell
expands nothing in the words that start it (no variable, known or not, no
command's output, no expression),
its location is settled, and it starts plainly: with no option but those that
leave the directory and the profile's choice alone (`-c`, `-l`, `-NoProfile`,
`-ExecutionPolicy` and the like), not behind `env -u`, not after an assignment of
a variable the shell reads itself, and in `Start-Process` without
`-WorkingDirectory` or another parameter that changes what it starts.

A plain statement stands at the top level of the call, of a subshell or of a
loop's body, with `;` or a new line before it, and with `;`, a new line, `&&` or
`||` after it. What `if`, `case` or `{ ...; }` holds, what stands behind `&&` or
`||`, a part of a pipeline and a background job are none; nor is, in a call where
a lone `&` runs anything in the background, a statement with `&&` or `||` after
it. A loop makes each name its body gives not sure, at its start and again at
its end. Assignments before a shell (`D=x bash -c ...`) make those names unknown
in its code.

**No value** comes from a loop, a substitution or a program held in a variable,
no Git subcommand of the table counts as reading, no location change is
certain, and in PowerShell a value assigned in a block is unknown, in a call
that changes what its commands mean or when they run:

- in Bash with a function or `coproc`; with a builtin that is not plain (`eval`,
  `source`, `alias`, `trap`, `let`, `getopts`, `enable`, `shopt`, `hash`, `readonly`,
  `bind` and the like, and `set` or `wait` but in their plain forms); with `declare`
  or its kin and an option other than `-g`, `-x` and `-p`; with a wrapper that
  enters another directory or environment (`env -C`, `sudo -D`); with a command
  name that holds a backslash; with an assignment of a variable the shell itself
  sets or reads (`CDPATH`, `HOME`, `IFS`, `PWD`, `REPLY`, `BASH*` and the like), or
  `CDPATH` in the environment; with an assignment in `((...))` or an expansion
  (`${D:=x}`), an assigned subscript or a variable name the call computes;
- in PowerShell with a function, a class, a `trap`, a `data` section, a block stored
  in a variable or a dot-sourced command; with a name of a cmdlet's form
  (`Verb-Noun`), or an alias of one, that is not among the plain ones
  (`write_targets.py`, `PWSH_PLAIN_VERBS` and `PWSH_PLAIN`), such as `Set-Alias`,
  `Import-Module` or `Enter-PSSession`; with a variable given an `-Option`, any type
  or attribute before it but `[string]`, or by a parameter such as
  `-SessionVariable`, or an assignment of one PowerShell sets or keeps itself
  (`$home`, `$pwd`, `$_`, `$args`, `$matches` and the like); with the `function:` or
  `alias:` drive or .NET's current directory; or with `Invoke-Expression` or an
  indirect rebinding inside a block.

A relative target is checked against every directory the call may be in: `cd`,
`pushd`, `Set-Location`, `sl`, `chdir` and `Push-Location` to a literal path,
and PowerShell's `cd..`, `cd\` and `cd~`, add a directory; a change the text
does not tell (`cd -`, a variable, a PowerShell drive alone (`D:`) but in a call
on that drive only, an unmatched `popd`, `source`) makes later relative targets
unresolved. A change that is certain to happen replaces the directories instead.
It is certain when

- nothing stands before it, in this shell or the one that calls it, but plain
  assignments and other certain changes. An assignment of `CDPATH`, `IFS`,
  `HOME`, `$PSDefaultParameterValues` or `$WhatIfPreference` is not plain, and `CDPATH` in the
  session's environment makes every Bash change uncertain;
- it stands at the top level, behind no wrapper and in no evaluated string,
  with `;`, a new line or the end after it, or with `&&` or `||` in a call where
  no lone `&` runs anything in the background;
- it has one operand and no redirection. The operand holds no glob and no `..`
  but at its start, and does not start at the root of an unnamed drive; on
  Linux and macOS it does not start with `//` or `\`, and in Bash holds no `\`;
- it names a directory that exists and that no link leads to, and on Linux and
  macOS one that may be entered.

After such a change, a loop that may run again and changes directory itself
brings the replaced directories back.

In PowerShell every block has the call's one location. From the start of a block
that may run again and changes it, or that a loop's condition or another group
may move, to the end of the call, a value given in a block or by a loop is
known only when it is a path with its drive (`C:\x`, `\\x\y`), and a nested shell
gets no value from a loop or a substitution. Every block may run again but
those of `if`, `try` and `&` and that of a `foreach` read once per value, whose
readings follow each change.

A relative .NET path is also checked against the call's first directory, where
.NET resolves it.

In Bash a substitution that holds one command gives a value in two cases.
`$(cygpath <-w, -m, -u, -a or -l> <absolute path>)` is that path.
`$(git rev-parse HEAD)`, with `-C`, `--short`, `--verify`, `-q`, `~N` or `^N` or
with an object ID for `HEAD`, and `$(date +FORMAT)` with only `%Y %m %d %H %M %S
%s %j`, letters, digits, `_`, `.` and `-`, are a name of unknown text: a target
may hold it inside a longer file name, and is checked with a name there and
with nothing.

A PowerShell variable assigned from `uv python find` names the program `python`,
and one from `(Get-Command NAME).Source` or `.Path` the command `NAME`; `& $x` is
then read as that command. A PowerShell command whose name a variable gives is
compared with the command rules under that name, with its known variables
substituted, in each directory the call may be in; an argument the call does not
tell counts as whatever a rule names. Where a program path or a loop gives the
name, an argument that may be several words is refused.

A target that still holds anything else (a variable assigned from another
command, a member such as `$f.FullName`, any other command substitution or
`(...)` group, splatted parameters, pipeline input to a writing cmdlet) is
refused, since the hook cannot tell where it lands.

`$null`, `NUL`, `/dev/null` and `\\.\` devices write nothing; `\\?\` paths are
checked without the prefix; a `FileSystem::` provider path is checked as its
file path, `Temp:` as the temporary directory, and the `Env:`, `Variable:`,
`Function:`, `Alias:`, `Cert:`, `WSMan:` and registry drives, and any provider
but `FileSystem::`, hold no files, so a target that starts with one literally
is no write target, whatever follows it (`Remove-Item "env:$($_.Name)"`). Any
other multi-letter drive is refused.

Known limits, which the hook allows:

- A search rooted above a read-denied directory (`Grep` over a parent) is
  checked at its own path, not at the directories it descends into. Reads
  by a shell command (`cat`, `Get-Content`) are not read, and Codex has no
  read tool to check.

- Paths are compared lexically: a write through a symbolic link or junction
  that already exists under a root is checked at the link's path.
- Files a program names in its own options or writes on its own (`git diff
  --output`, `git format-patch -o`, `git archive -o`, `sort -o`, `split`,
  `patch -o`, `tar -c`, `zip`, `7z -o`, `pip --target`, `npm --prefix`,
  `python -m venv`, `python -c`, `powershell -File`, a script file run by
  path) are not read; neither are `awk -i inplace`, `chmod` and `chown`.
- Not compared with the command rules: a substitution in a heredoc's body or
  inside PowerShell's double quotes (`"$(git push ...)"`), the later branches of a
  `case` in a substitution, a command behind `find -exec`, `env -S`,
  `flock <file> -c` or PowerShell `return`, or as a hashtable's value
  (`@{a = git push ...}`), and one behind `call`, `start`, `if`, `for`, `@` or `(`
  in a `cmd` line. The operands `xargs` adds from its input are not known.
  Nor are compared: a command behind Bash `coproc`, behind an assigned
  subscript (`a[0]=1 git push ...`), behind a wrapper's long option cut short
  with its value apart (`timeout --sig KILL 60 ...`), or behind Windows' `sudo run`;
  one spelled with `^` escapes in a `cmd` line; and the string of an `eval` held
  in a variable (`eval "$X"`), which is refused only when the call does not
  spell the variable out.
  Nor is the quoted script of a `bash -c` that `Start-Process` starts
  (`-ArgumentList '-c','"git push ..."'`).
- What a shell or `cmd` writes when `saps` or `start` starts it
  (`start pwsh -ArgumentList '-c','rm ...'`): the write targets read
  `Start-Process` by its full name alone, so `start pwsh` and `start cmd` pass.
- A program behind a parameter of `Start-Process` cut short with its value apart
  (`-Wi Hidden atc ...`) or glued to its own (`-FilePath:atc`), and the arguments of
  one given as `@(...)` or, without `-ArgumentList`, as a list that starts with a dash.
- Not read as a start in the background: Bash `start`; in a call with a `case` inside a
  subshell or a substitution, with a bare `{` as an argument or with a `"` inside
  `${...}`, and in PowerShell with a `"` inside a `$(...)` of a `"` string, any
  command but the one right before the lone `&`; a `for` without `do`
  (`for f in a; { atc test ID; } &`); a function whose body holds the command
  (`f() { atc test ID; }; f &`); `setsid -f`; a Bash process substitution
  (`<(atc test ID)`) without a `&`; `-AsJob` of a cmdlet; and a job cmdlet
  whose name a variable or an alias of the call gives.
- An escaped quote inside Bash `$'...'` (`$'it\'s'`) ends the string for the
  hook, which may then read the lines after it as quoted text.
- A Bash heredoc ends at the first line equal to its delimiter, also where a
  backslash at the end of the line before joins the two.
- A location change inside a string `eval` or `iex` runs is no worktree cd.
- A directory that another program removes between the hook's check and the
  call's `cd` leaves the call where it was.
- A function that rebinds a caller's variable between the assignment and the
  target, a branch or a second round of a loop that leaves the variable another
  value, and a value that splits outside quotes, where no loop value and no
  substitution stands in the command. So also a second round of a loop that
  starts in another directory.
- An expansion without a known value inside the single quotes of a nested shell's
  text (`bash -c "touch '$X'/a"`, `'${X:-b}'`, `'$(cat f)'`), which the hook reads as
  that text's own, where the text takes no value from a loop or a substitution.
- A command that runs its own code, or its relative targets, in another
  directory or in a way of its own: `Start-Job -WorkingDirectory`,
  `find -execdir`, `mapfile -C`, `$PSDefaultParameterValues`.
- The code of a shell behind `env -S`, `xargs`, `find -exec`, `su -c` or
  `runuser`, and in PowerShell behind `env` or `sudo`: what it writes is not read.
- `Set-Location Temp:/` is read as a folder of the directory the call is in, so a
  relative target after it is checked there, also where the drive is unknown.
- `~` in a shell behind `sudo`, `doas` or `env HOME=...` is read as the home
  directory of the user who runs the call.
- On Linux too, a path whose first folder has a name of one letter (`/c/Work`) is
  read as one on that drive, so its case does not count: with `/c/Work` a write
  root, a write to `/c/work/x` passes.
- A program or a function of the profile that changes the shell's directory, its
  commands or its variables under a name of its own.
- A `cd` inside a `cmd /c` line, or `-WorkingDirectory` beside a list of
  arguments, does not move the line's relative targets.
- A PowerShell command on the line of a `param(...)` block, behind it.
- .NET APIs outside the fixed list (`Net.WebClient.DownloadFile`,
  `Microsoft.VisualBasic.FileIO.FileSystem`, `Add-Type` code), a .NET type
  or member that is not literal (`$t::`, `([IO.File])::`, `::$m`,
  `.Invoke`), and `[IO.Directory]::SetCurrentDirectory` or
  `[Environment]::CurrentDirectory` before a relative .NET path.
- Deliberate evasion: variables rebound through `$variable:a`; script blocks built or run from a string
  (`[scriptblock]::Create` followed by `&`, `.Invoke`, `InvokeScript`,
  `[PowerShell]::Create().AddScript`); aliases from `Set-Item alias:` or
  `Import-Alias`; `$PSDefaultParameterValues`; `Start-Process` of a native
  writer such as `robocopy`; Bash command names escaped, computed or held in
  a variable (`r\m`, `$c`, `$(echo rm)`), `function` and `alias` bodies,
  `CDPATH`, and wrappers outside the list above (`winpty`, `busybox`,
  `parallel`, `watch`, `command -p`).

- What `lead_session` cannot see, so that the call passes: a writer's or a
  reviewer's session started by hand without a brief, or whose brief was pasted
  after another first message, a fork of a coordinator's session, which inherits
  its first message, and a transcript an agent edited on purpose. In Codex no payload shows a role, so a coordinator there is refused
  too.

**Worktree cd.** In Claude Code, a top-level Bash `cd`/`pushd`, or any
PowerShell location change, into a worktrees root is refused when it stays
with the session: later calls would start in the worktree and keep it busy.
A relative target is held against every directory the call may be in
(**Paths**). The change passes in

- a subagent's or teammate's call (the payload has `agent_id`), which Claude
  Code never carries over;
- a session whose directory is already in that worktree;
- a session with `CLAUDE_BASH_MAINTAIN_PROJECT_WORKING_DIR` set to `1`, `true`,
  `yes` or `on` in its environment, where Claude Code returns to the session's
  directory after every call.

A call that passes is also compared with the command rules as if it ran in
the worktree, its commands named by a variable included. Codex starts each
command in the session's `cwd`.

**Failure.** The payload is read as UTF-8 bytes, whatever the console code
page; one that is not UTF-8, not JSON or not an object prints a deny naming
that cause. When the table cannot be composed the hook denies every call,
in both harnesses, with `Refused: the PreToolUse hook cannot compose its
table: <TOKEN>: <detail>` and the Owner's next step, `atc doctor`:

| Token | Cause | Cached by key |
| --- | --- | --- |
| `MAP_INVALID` | the map cannot be read, or is not a valid map | yes |
| `POLICY_INVALID` | a policy fails its schema, contradicts itself or uses a YAML alias; names `<label> <repo>@<sha>` | yes |
| `POLICY_TOO_LARGE` | a policy file over 256 KiB | yes |
| `NOT_INITIALIZED`, `NOT_A_REPOSITORY`, `GOVERNANCE_CHECKOUT_INVALID`, `NO_MAIN`, `GIT_FAILED` | a source's folder is missing, is no checkout, has no `main`, or Git refuses it | no |
| `MAIN_UNREADABLE` | Git reads `refs/heads/main` and the hook cannot | yes |
| `MAIN_UNREADABLE` | `git cat-file` failing on the commit `main` names | no |
| `GOVERNANCE_CHECKOUT_UNSET` | the workspace directory is a governance checkout the map does not declare | yes |
| `COMPOSE_TIMEOUT`, `COMPOSE_FAILED` | composing took past the deadline, or its process exited without a result | no |
| `COMPOSE_BUSY` | another process held the lock past the deadline | no |
| `BASELINE_MISSING`, `BASELINE_INVALID` | no baseline, or one that cannot be read; the Owner runs `atc guard --reset` | no |
| `USAGE` | an entry with both `--workspace` and `--table`, or with neither | no |

A failure cached by key follows from the key's inputs alone, so it denies at
once until an input changes. A timeout, a killed composing process, a
source's folder that is missing, no checkout, refused by Git or without `main`,
or a failing `git cat-file` is never cached: the next call composes again within
the deadline and denies again if it fails again. A `main` that `git
rev-parse` fails to read is cached with no SHA in its key, which every call
recomputes, so the next call that reads `main` composes again. Any other
error of the engine prints a deny naming the error and `atc doctor`. The
Claude Code entry also sets
`"onFailure": "block"` (Claude Code 2.1.295 or later) and `"timeout": 10`,
so a hook that cannot start, crashes or stalls blocks the call. Codex offers
no such option: there a hook that cannot start lets the call run.

**Installation.** `atc guard --install`, run once per host by the Owner,
composes the table in the Owner's terminal, refuses on the checks of
`--reset` below (replace refs, alternates, a `main` behind or diverged), writes the
baseline (the old baseline ⊕ fresh, with the two settings files below as
protected paths), deletes the map's cache, and replaces, in Claude Code's
`settings.json` and Codex's `hooks.json`, every PreToolUse entry running the
engine with the entry below, at the place of the first one, so that the user's
hooks keep theirs. Each is written where the host has the harness:
`CLAUDE_CONFIG_DIR` or `CODEX_HOME` is set, `~/.claude` or `~/.codex` is a
folder, or `claude` or `codex` is on PATH. For one it has not, nothing is
written, `atc guard` reads its entry as `absent`, which is no fault, and
after installing it the Owner runs `atc guard --install` again. With neither,
`atc guard` and `atc doctor` warn.

| Harness | Matcher | Command |
| --- | --- | --- |
| Claude Code | `Bash\|PowerShell\|Edit\|Write\|NotebookEdit\|Read\|Grep\|Glob` | `atc hook --harness claude --workspace "<map>" --home "<home>" --atc-home "<atc-home>"` |
| Codex | `Bash\|apply_patch` | `atc hook --harness codex --workspace "<map>" --home "<home>" --atc-home "<atc-home>"` |

In Claude Code's file it also adds `CLAUDE_BASH_MAINTAIN_PROJECT_WORKING_DIR=1`
under `env`, unless `env` already names it: a `cd` of a session then lasts for
one call (**Worktree cd**). An entry without that setting is current; `atc
guard` and `atc doctor` warn that it is missing.

The files are in `~/.claude` and `~/.codex`, or in the folder
`CLAUDE_CONFIG_DIR` or `CODEX_HOME` names in the Owner's terminal, and every
call that writes to them is refused. After either variable changes, the Owner
runs `atc guard --install` again; `atc guard` and `atc doctor` check the files
the variables name where they run.

`<home>` is the Owner's home directory and `<atc-home>` is `<home>/.atc`. An entry whose values differ from those the Owner's terminal
resolves is outdated. `atc hook` runs the engine of whatever `atc` is
installed and composes from `main`, so a new install, a policy change on
`main` or `atc add` needs no new entry; an entry that runs an engine by path,
or without `--workspace`, is a managed entry `--install` replaces. The harness finds `atc`
on its own PATH, so the entry checks a call only where `atc` is on that PATH.
When the harness cannot run `atc`, because it is not on PATH or because
`uv tool install` is replacing the environment, the Claude Code entry asks to
block the call (`onFailure: block`), while Codex blocks only on exit 2 and
runs the call unchecked. A deny the hook cannot write to stdout goes to stderr
and exits 2, whether or not stderr can be written. So the Owner installs when no session runs and checks
that `atc` resolves in the shell each harness starts from. Codex runs it only
once the Owner trusts it (**Trust in Codex**). `atc hook --table FILE`
reads a static table instead; `--workspace` with `--table`, or neither of
them, is a `USAGE` deny.

**Trust in Codex.** Codex runs a hook only after the Owner trusted it in
`/hooks`. An interactive start says "Hooks need review"; `codex exec` skips an
untrusted hook without a word. Codex records the trust in `config.toml`, in the
folder of `hooks.json`, under that file's path and the hook's place in it, with
a hash of the entry, so it asks again after the entry's text, its place or
`CODEX_HOME` changes. A new `atc` release, a policy change and `atc add` change
none of them. `atc guard`, `atc guard --install` and `atc doctor` read that file
and warn when it holds no trust for the entry, trust for another text of it, or
the hook or all hooks switched off, and when it cannot tell. They compare by the
rule of Codex 0.153, so a recorded trust is no proof that a later Codex runs the
hook, and they see no setting from a profile, a command line or an
administrator. Where `~/.codex` is a link and `CODEX_HOME` is not set, they may
say that they cannot tell although the hook is trusted. `/hooks` is what counts.

**Reset.** `atc guard --reset`, from the Owner's terminal, is the one way to
loosen the table. It refuses unless each entry is current or `absent`; refuses on
`refs/replace/*` (`REPLACE_REFS_PRESENT`), `objects/info/alternates`
(`ALTERNATES_PRESENT`) or a `main` that does not descend from
`refs/remotes/origin/main` (`MAIN_BEHIND_ORIGIN` when it is only behind, with
the fast-forward as the hint, else `MAIN_DIVERGED_FROM_ORIGIN`; nothing is
fetched, so this check informs and does not prove); prints each input as `<label>
<repo>@<sha>` and the rules and write roots the baseline would drop (against
the cache, labelled `no baseline: compared with ...`, when there is no
baseline); asks `[y/N]`, or takes `--yes` (`--json` writes only with
`--yes`); then, under the lock, writes the baseline as the fresh table
with the two settings files as protected paths and deletes the cache.

**Removal.** `atc guard --uninstall`, from the Owner's terminal, takes the
managed entries out of both settings files and leaves the user's own hooks and
every other key. It reads neither the map nor the baseline, so it runs without
a workspace and off `main`, and it reads both files before it writes one: a
file it cannot read stops it with `SETTINGS_INVALID` and neither changes. The
baseline and `CLAUDE_BASH_MAINTAIN_PROJECT_WORKING_DIR` stay, and it names
them (`WORKFLOW.md` § Leaving). Codex keeps trust by place, so the user's hooks
behind the entry have to be trusted again; the command says how many.

**Agents.** The workspace policy denies agents `atc guard --install`,
`--reset` and `--uninstall`, `atc hook --workspace`, `atc init --force` and `uv tool
install`/`upgrade`/`uninstall`, so they run from the Owner's terminal, which
no hook sees. `atc guard` without an option reports the entries, the
baseline, whether the table composes, what is retained, a missing working
directory setting on a host with Claude Code, a Codex entry without
recorded trust and a host with neither tool, and writes nothing;
`atc doctor` prints the same lines.

**Matching uv.** uv's options before the subcommand are dropped, with the
value of those that take one, so `uv --quiet tool install x` matches
`[uv, tool, install]`.

## Drift

`atc policy render ID --check` compares `generated/enforcement/` and the
copies with the policy's render, after line-ending normalisation, and for
`.claude/settings.json` only its `permissions.deny` list. A consuming project
runs the same comparison in CI against its committed copy.

`atc-maintain guard --check`, with `--workspace`, composes the table and
compares installed hook entries with the rendered ones:

| Option | Compares |
| --- | --- |
| `--live-claude-hooks PATH` | the PreToolUse entries of a Claude settings file that run the engine: exactly the rendered entry |
| `--live-codex-hooks PATH` | the same for a Codex `hooks.json` |

`--check` compares content only, never file modes. `atc sync --check` fails
a project whose `generated/enforcement/` or kept copies differ from its
`policies/hard-deny.yaml`, so the enforcement surface changes only through a
reviewed diff of the policy. It also reports, without failing or writing, a
`${state}/` rule of a project the map gives no `state`, and a hook entry
that is not current, a baseline that cannot be read or a table that does not
compose, as a `pretooluse hook` line; `atc guard` stops with the same
refusal, and `atc doctor` lists it under its `pretooluse entries`,
`pretooluse baseline` and `pretooluse table` checks.
