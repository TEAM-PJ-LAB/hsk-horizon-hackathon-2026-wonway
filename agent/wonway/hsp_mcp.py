"""Thin synchronous wrapper around the MCP SDK for the HSP Agentic Payment server.

Requires `pip install "mcp>=1.2"` and an IP address on HSP's QA allowlist.
Not exercised by the test suite: it can only run against the live QA server.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any


async def _with_session(url: str, work):
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async with streamablehttp_client(url) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            return await work(session)


def list_tools(url: str) -> list[dict[str, Any]]:
    """Names, descriptions and input schemas of the tools the server exposes."""

    async def work(session):
        result = await session.list_tools()
        return [
            {"name": tool.name, "description": tool.description, "inputSchema": tool.inputSchema}
            for tool in result.tools
        ]

    return asyncio.run(_with_session(url, work))


def call_tool(url: str, name: str, arguments: dict[str, Any]) -> Any:
    """Call one tool and return its JSON payload (or text when it is not JSON)."""

    async def work(session):
        result = await session.call_tool(name, arguments)
        text = "".join(getattr(block, "text", "") for block in result.content)
        if result.isError:
            raise RuntimeError(f"{name} failed: {text}")
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return text

    return asyncio.run(_with_session(url, work))
