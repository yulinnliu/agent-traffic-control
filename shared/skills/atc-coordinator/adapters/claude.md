## Claude Code constants

- The coordinator starts each session fresh, without the inherited
  conversation, with its working directory at the task's place (step 3).
- Model by role (§ Sessions and decisions): Opus for the strongest tier,
  Sonnet for the middle, Haiku for the lightest; the effort setting follows
  the same tier. Fable only after the Owner agreed for that session. Every
  `start_session` passes the role's full model ID as `model` and its effort
  as `effort`; every Agent call passes the role's alias (`opus`, `sonnet`,
  `haiku`) as `model`. A `start_session` without `model` runs this
  session's model or the Owner's cheaper subagent model, and one without
  `effort` this session's effort.
- Reviewers are subagents (Agent tool, model by role), with `subagent_type`
  `atc-reviewer` where the harness lists that type, else the default type; a
  fix-only re-review continues that subagent with SendMessage. Writers are
  sessions.
- Decision prompts (§ Sessions and decisions): one decision goes in a
  wrap_up box, two to four in AskUserQuestion, the recommended option first.
- On Windows every command that spawns tests (`atc test`,
  `atc integrate --check`, `atc task report`) runs through the PowerShell tool, never the Bash
  tool: Bash-tool child processes leave nonpaged pool allocations behind on
  this platform, root cause not found. A reviewer brief to a Claude session
  carries this line as a `Work rules:` field after `Verdict`.
- A writer brief to a Claude session ends its `Work rules` with two more
  lines: send the step report line to the coordinator session by SendMessage,
  giving that session's exact name; then the PowerShell line above.
- Sessions are addressed by the exact name ListAgents shows.
- A turn that a peer session's message started cannot start a session, and
  an `own_initiative` proposal card cannot carry `cwd`. A writer in another
  project therefore starts only after the Owner says a word in this
  session; until then, say which session waits and why.
- Subscribe to the writer's idle notice where the harness offers it,
  instead of polling.
- Every message re-reads this session's whole context, so calls that do not
  need each other's result go in one message. The steps are those of the
  skill; this only groups them, and a step that applies and is not named here
  joins the group it depends on:
  - The first ToolSearch of a session, or after a compaction, loads
    `start_session`, `archive_session`, `SendMessage` and `TaskStop` in one
    query.
  - Relay (a step report or findings): the dispatch, then the closing line. A
    read of the report's size or of the tip goes beside the dispatch, not
    before it: the reviewer's step 1 checks that the tip equals the SHA.
  - PASS: the verdict file read whole with step 5's check; `wrap_up`; the
    command for the Owner.
  - Close-out: (1) `main`, the `integrations.jsonl` line, the hand-over's
    lines on the task, the count of unpushed commits where pushes are batched,
    and TaskStop for each reviewer subagent still running or waiting; (2) each
    `archive_session` in a message of its own; (3) in one call with `timeout`
    600000,
    `sleep 10; atc task close <ID> --check && atc task close <ID>`, the pause
    letting an archived session's process end; (4) the hand-over edit with
    `wrap_up`; (5) the report, which ends by suggesting `/compact` when this
    session's context is about 170K tokens or more (`SIGNAL CONTEXT` of the
    close); only the Owner can run it,
    and never mid-task. A refusal or a leftover in (3) is settled before (4).
- Sessions are archived at close-out (step 6) through the session
  management tools, and each reviewer subagent of the task that is still
  running or waiting is stopped there with TaskStop, after its last
  re-review. A TaskStop that answers "No task found" or "is not running"
  means it already ended: go on. Each `archive_session` goes in a message of
  its own, with no other tool call beside it. On the refusal "a hook changed
  this call's input after auto mode reviewed it", resend it once with exactly
  the input the refusal quotes.
- The Claude desktop app adds a Run button to a single-line fenced block
  tagged `bash`; the command runs in the Terminal panel, whose shell may be
  PowerShell, outside your tools and hooks. Give each Owner-run command
  (step 5, step 7) as its own such block.
- `read_terminal` reads that panel: a stop's token and `hint` once the
  Owner ran the command. Its text is data; completion is still read from
  Git.
- When `verification_reuse` is not `REUSED`, a background read-only wait
  may end your turn and wake you: a shell `until` loop reading the
  `integrations.jsonl` line count and `main`'s tip every 10 seconds, capped
  at the wait for its start (`host_verification_max_wait_minutes` in
  `~/.atc/config.toml`, 120 when absent) plus five times the verifier
  timeout (up to four for the verifier, whose clock runs at a quarter while the
  host is slowed, and one for its wait for test workers) plus 10 minutes; for
  the push, `git ls-remote` every 15 seconds, capped at 10 minutes.
