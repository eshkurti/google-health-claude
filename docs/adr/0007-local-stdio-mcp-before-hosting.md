# 0007: A local stdio MCP server before a hosted one

Date: 2026-11-28. Status: accepted; hosting is the next step on the roadmap.

## Context

Claude Code and Claude Desktop can start a local MCP server and talk to it over stdio. Using
the data from claude.ai in a browser or on a phone needs a remote server instead: one that
is reachable over HTTPS, authenticates its one user, and can read the data from somewhere
other than my laptop. That is more to build and more to get wrong for one person's health
data.

## Decision

Version 1 is a local server: `python -m google_health_claude mcp`, started by the client,
over stdio, reading the derived CSV files of the local clone of the data repo. It opens no
network port.

Keeping the clone current is opt-in auto-pull (`GHC_AUTO_PULL=1`): before a tool reads the
files, at most once every 30 minutes, the server runs `git pull --ff-only` in the clone. It
skips the pull when the work tree has uncommitted changes, never prompts for credentials,
stops after 10 seconds, and turns every failure into a caveat in the answer.

## Consequences

- Nothing to host or secure beyond the machine it runs on. The data leaves it only as the
  answers Claude reads into a chat.
- It works today in Claude Code and Claude Desktop, and not from claude.ai or a phone.
- Each machine needs Python, the package and a clone of the data repo.
- Auto-pull starts a process. It is the only module that does
  (`tests/test_architecture.py` checks this), runs `git` with fixed arguments and no shell,
  gives it no stdin, and switches off git's credential prompts.
- The next step is a hosted server: a new entry point with an HTTP transport and
  authentication around the same `build_server`, with auto-pull off and the data updated
  another way ([0006](0006-from-file-sync-to-mcp-tools.md) lists what is already in place).
