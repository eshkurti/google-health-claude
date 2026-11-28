"""A local, read-only MCP server over the derived tables (docs/mcp-spec.md).

Needs the optional dependencies: pip install -e ".[mcp]". Imports only query
(tests/test_architecture.py checks this); only cli imports this package.
"""

from .server import build_server, run_stdio

__all__ = ["build_server", "run_stdio"]
