# Paths the Owner always integrates

The Owner integrates every change to these paths. A `policies/standing-
integration.yaml` of this repository carries them as its `owner` list.

```yaml
owner:
  # Governance, policies and skills, with their rendered copies.
  - path: "shared/governance/**"
  - path: "shared/policies/**"
  - path: "shared/skills/**"
  - path: ".claude/**"
  - path: ".agents/**"
  - path: ".dsh/**"
  # The hook, its table and its report.
  - path: "adapters/python/src/atc_cli/__init__.py"
  - path: "adapters/python/src/atc_cli/schemas/**"
  - path: "adapters/python/src/atc_cli/scripts/pretooluse_hook.py"
  - path: "adapters/python/src/atc_cli/scripts/shell_words.py"
  - path: "adapters/python/src/atc_cli/scripts/write_targets.py"
  - path: "adapters/python/src/atc_cli/scripts/globs.py"
  - path: "adapters/python/src/atc_cli/scripts/hook_state.py"
  - path: "adapters/python/src/atc_cli/scripts/hook_report.py"
  - path: "adapters/python/src/atc_cli/scripts/compose_child.py"
  - path: "adapters/python/src/atc_cli/scripts/session_brief.py"
  - path: "adapters/python/src/atc_cli/scripts/generate_enforcement.py"
  - path: "adapters/python/src/atc_cli/scripts/policies.py"
  - path: "adapters/python/src/atc_cli/scripts/policy_render.py"
  - path: "adapters/python/src/atc_cli/scripts/guard.py"
  # What decides or performs an integration or a push.
  - path: "adapters/python/src/atc_cli/scripts/standing.py"
  - path: "adapters/python/src/atc_cli/scripts/git_integrate.py"
  - path: "adapters/python/src/atc_cli/scripts/integration_target.py"
  - path: "adapters/python/src/atc_cli/scripts/integration_stop.py"
  - path: "adapters/python/src/atc_cli/scripts/integration_slot.py"
  - path: "adapters/python/src/atc_cli/scripts/integration_evidence.py"
  - path: "adapters/python/src/atc_cli/scripts/integration_candidate.py"
  - path: "adapters/python/src/atc_cli/scripts/verification_section.py"
  - path: "adapters/python/src/atc_cli/scripts/verification_start.py"
  - path: "adapters/python/src/atc_cli/scripts/verifier_run.py"
  - path: "adapters/python/src/atc_cli/scripts/task_authority.py"
  - path: "adapters/python/src/atc_cli/scripts/task_records.py"
  - path: "adapters/python/src/atc_cli/scripts/task_section.py"
  - path: "adapters/python/src/atc_cli/scripts/close_out.py"
  - path: "adapters/python/src/atc_cli/scripts/git_preflight.py"
  - path: "adapters/python/src/atc_cli/scripts/push.py"
  # Releases.
  - path: "docs/releases/**"
  - path: "adapters/python/pyproject.toml"
  - path: "adapters/python/uv.lock"
  - path: "adapters/python/atc-testkit/pyproject.toml"
  - path: "adapters/python/atc-testkit/src/atc_testkit/__init__.py"
```

`atc_cli/__init__.py` is there because its `hook()` is what the harness entry
`atc hook` runs.

Two groups are out. The shared helpers these modules import (`cli_conventions`,
`content`, `manifest`, `managed_worktree`, `task_costs`, `workspace_files`)
print, read the workspace map or write files for every command. The verifier's
own program and `atc-testkit` run the tests. In both, a change that alters a
guard is `strict` and goes to the Owner by its level, which the reviewer
checks.
