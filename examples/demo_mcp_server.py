"""Tiny MCP server (Streamable HTTP) for trying the gateway locally.

uv run python examples/demo_mcp_server.py   # serves http://127.0.0.1:8091/mcp
"""

import asyncio
from datetime import UTC, datetime

from mcp.server.mcpserver import MCPServer

mcp = MCPServer("demo")


@mcp.tool()
def add(a: int, b: int) -> str:
    """Add two integers."""
    return str(a + b)


@mcp.tool()
def utc_now() -> str:
    """Current UTC time (ISO 8601)."""
    return datetime.now(UTC).isoformat()


if __name__ == "__main__":
    asyncio.run(mcp.run_streamable_http_async(host="127.0.0.1", port=8091))
