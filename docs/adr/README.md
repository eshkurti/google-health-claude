# Architecture decision records

Short records of the decisions that shape this project: the context, what was decided,
and what follows from it, good and bad. Dates are when the decision was made.

| # | Decision | Date |
|---|---|---|
| [0001](0001-raw-and-derived-data.md) | Store raw API objects; derive tables from them offline | 2026-11-26 |
| [0002](0002-plain-files-in-git.md) | Plain files in a private git repo as the only storage | 2026-11-26 |
| [0003](0003-rules-in-code-not-prompts.md) | Deduplication, days and weeks are computed in code, not in prompts | 2026-11-26 |
| [0004](0004-no-coordinates-in-derived-output.md) | No coordinates in any derived output | 2026-11-26 |
| [0005](0005-tag-pinned-consumer-repo.md) | The data repo runs a pinned tag of this code | 2026-11-27 |
| [0006](0006-from-file-sync-to-mcp-tools.md) | From syncing files into a claude.ai Project to MCP tools that return computed answers | 2026-11-28 |
| [0007](0007-local-stdio-mcp-before-hosting.md) | A local stdio MCP server before a hosted one | 2026-11-28 |
