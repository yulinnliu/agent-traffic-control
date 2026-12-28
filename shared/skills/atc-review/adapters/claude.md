## Claude Code constants

- A session that starts another session for a role starts it fresh, without
  the inherited conversation, so the cold read holds, in the checkout the
  repository's `AGENTS.md` prescribes: its own worktree for a registered
  project, and for the workspace root whatever the root's `AGENTS.md`
  § Changing this repo states.
- A session started for a role is titled `[<task ID>] <topic>` and named
  `<task id lowercased>-<topic>` ([a-z0-9-], at most 24 characters). The
  coordinator gets the ID from `atc task create` before it starts the
  session, and never uses a placeholder.
- A task whose deliverable is a report (a measurement, an investigation)
  commits it as `docs/design/<task ID>.md` or sets `keep: reports` in its
  record; otherwise close-out deletes it from `~/.atc/reports`.
- Search a large file first (`grep -n`), then read the function and its
  callers by line range. A command's output over about 30,000 characters
  returns as a short preview and a file, and each page read back from that
  file is another call.
- On Windows every command that spawns tests (`atc test`,
  `atc integrate --check`, `atc task report`) runs through the PowerShell tool, never the Bash
  tool: Bash-tool child processes leave nonpaged pool allocations behind on
  this platform, root cause not found.
- The harness moves a subagent's command to the background after 180 s,
  whatever its `timeout`, and closes the output file it names with a line
  `[exited with code <n>]`, or `[killed]` when the run was stopped. When a
  reviewer's `atc test` call returns as moved, wait for either line in the
  same turn, `<output>` being that file, with foreground calls of at most
  160 s and `timeout` 180000, then read the run's own last line; `[killed]`
  means the run gave no result. On Windows the call is, through the
  PowerShell tool:
  `$f='<output>'; $n=0; while ($n++ -lt 32 -and -not (Select-String -LiteralPath $f -Pattern '^\[(exited with code|killed)' -Quiet)) { Start-Sleep 5 }; Get-Content -LiteralPath $f -Tail 5`;
  elsewhere, in Bash:
  `f='<output>'; for i in $(seq 32); do grep -qE '^\[(exited with code|killed)' "$f" && break; sleep 5; done; tail -n 5 "$f"`.
  Send one wait call per message: the calls of one message run one after
  another, and several together outlast the 5-minute cache. A short read may
  go beside it. Each wait keeps the cache alive; ending the turn, Monitor
  included, loses the cache and wakes the coordinator. After 12 waits end the
  turn with one line naming the run: its completion wakes you. When the
  output's last line starts with `WAIT host:`, end the turn that way at once:
  the wait may be long, and its polls cost tokens.
- Model and effort per role: the `atc-coordinator` skill's Claude adapter,
  "Model by role".
- On Claude desktop the wrap_up recap and the session's closing message are
  both the one line of "Writer: the step report" step 5; neither adds a
  summary.
- The step report or verdict goes by SendMessage as "Every block you write"
  says, to the receiving session addressed by the exact name ListAgents
  shows. The harness's idle note carries only the first few hundred
  characters; it is a pointer, never the report.
- On session messaging, a step report or a verdict is a file under
  `~/.atc/reports/`, never in the side-session notes folder, where
  `atc task close` does not find it. The notes folder holds hand-overs
  only: a brief revised repeatedly, a template, a question file awaiting the
  Owner's ruling; the message names its absolute path.
- Sessions are archived and scratches removed at close-out (governance
  `DELIVERY.md` § Close-out).
