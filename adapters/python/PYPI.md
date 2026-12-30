# Agent Traffic Control

Agent Traffic Control (`atc`) is a human-in-the-loop workflow for multi-agent
coding: many agents, one published `main`, and nothing reaches it without
your clearance. Each change passes a reviewer session's verdict on one exact
commit and your project's check on the result `main` would get, and the
agent's own tool refuses a forbidden command before it runs.

```sh
uv tool install --python 3.12.14 agent-traffic-control
```

This needs uv 0.12.5 or later. `--python 3.12.14` is there because `atc` runs on
Python 3.12 only, and the exact patch keeps uv off its `3.12` directory link,
which on Windows loses kernel memory at each start by a desktop agent's hook or
shell tool.

The command is `atc`. The PyPI project named `atc` is an unrelated package.

- [What it is for, and how to set up a workspace](https://github.com/yulinnliu/agent-traffic-control#readme)
- [Documentation](https://yulinnliu.github.io/agent-traffic-control/)
- [Release notes](https://github.com/yulinnliu/agent-traffic-control/releases)

Each version is the build of the tag `v<version>` of the repository.
