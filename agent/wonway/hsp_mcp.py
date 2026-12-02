"""Minimal MCP client for the HSP Agentic Payment server (streamable HTTP, JSON-RPC 2.0).

It speaks the three requests WonWay needs (initialize, tools/list, tools/call) directly over
HTTP, so it does not depend on the MCP SDK, whose client API changed between 1.x and 2.x.
Requires `requests` (installed with web3) and an IP address on HSP's QA allowlist.
"""

from __future__ import annotations

import json
from typing import Any

PROTOCOL_VERSION = "2025-03-26"
USER_AGENT = "wonway-agent/0.1 (+https://github.com/TEAM-PJ-LAB/hsk-horizon-hackathon-2026-wonway)"


class McpError(RuntimeError):
    pass


class McpHttpClient:
    def __init__(self, url: str, http: Any = None, timeout: float = 30.0) -> None:
        if http is None:
            import requests

            http = requests.Session()
        self.url = url
        self.http = http
        self.timeout = timeout
        self.session_id: str | None = None
        self._next_id = 0
        self._ready = False

    def list_tools(self) -> list[dict[str, Any]]:
        result = self._request("tools/list", {})
        return [
            {"name": t.get("name"), "description": t.get("description"), "inputSchema": t.get("inputSchema")}
            for t in result.get("tools", [])
        ]

    def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        result = self._request("tools/call", {"name": name, "arguments": arguments})
        text = "".join(block.get("text", "") for block in result.get("content", []) if isinstance(block, dict))
        if result.get("isError"):
            raise McpError(f"{name} failed: {text}")
        if "structuredContent" in result and not text:
            return result["structuredContent"]
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return text

    # ------------------------------------------------------------------ transport

    def _request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if not self._ready:
            self._initialize()
        return self._rpc(method, params)

    def _initialize(self) -> None:
        self._rpc("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "wonway", "version": "0.1"},
        })
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self._ready = True

    def _rpc(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self._next_id += 1
        request_id = self._next_id
        reply = self._post({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        message = _pick(reply, request_id)
        if message is None:
            raise McpError(f"no reply to {method}")
        if "error" in message:
            error = message["error"]
            raise McpError(f"{method}: {error.get('message', error)}")
        return message.get("result") or {}

    def _post(self, payload: dict[str, Any]) -> Any:
        headers = {
            "content-type": "application/json",
            "accept": "application/json, text/event-stream",
            "user-agent": USER_AGENT,
        }
        if self.session_id:
            headers["mcp-session-id"] = self.session_id
        response = self.http.post(self.url, data=json.dumps(payload), headers=headers, timeout=self.timeout)
        # Decode as UTF-8 ourselves: for text/event-stream without a charset, requests falls back to
        # ISO-8859-1, which turns the server's Chinese text into mojibake with stray line breaks.
        raw = getattr(response, "content", None)
        body = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else (response.text or "")
        if response.status_code == 403 and ("cloudflare" in body.lower() or "attention required" in body.lower()):
            raise McpError("blocked by the gateway firewall (HTTP 403): is this machine's public IP on HSP's QA allowlist?")
        if response.status_code >= 400:
            raise McpError(f"HTTP {response.status_code}: {body[:200]}")
        session_id = response.headers.get("mcp-session-id")
        if session_id:
            self.session_id = session_id
        if not body.strip():
            return None
        if "text/event-stream" in (response.headers.get("content-type") or ""):
            return sse_messages(body)
        return json.loads(body)


def sse_messages(body: str) -> list[Any]:
    """Parse a server-sent-events body into its JSON messages.

    Events end at a blank line and may carry several `data:` lines. Lines are split on
    newlines only: `str.splitlines()` would also split on characters such as U+2028 that
    may appear unescaped inside JSON strings (HSP's tool descriptions contain them).
    """
    messages: list[Any] = []
    data: list[str] = []
    for line in body.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line == "":
            if data:
                messages.append(json.loads("\n".join(data)))
                data = []
        elif line.startswith("data:"):
            value = line[5:]
            data.append(value[1:] if value.startswith(" ") else value)
    if data:
        messages.append(json.loads("\n".join(data)))
    return messages


def _pick(reply: Any, request_id: int) -> dict[str, Any] | None:
    messages = reply if isinstance(reply, list) else [reply]
    for message in messages:
        if isinstance(message, dict) and message.get("id") == request_id:
            return message
    return None


_clients: dict[str, McpHttpClient] = {}


def _client(url: str) -> McpHttpClient:
    if url not in _clients:
        _clients[url] = McpHttpClient(url)
    return _clients[url]


def list_tools(url: str) -> list[dict[str, Any]]:
    """Names, descriptions and input schemas of the tools the server exposes."""
    return _client(url).list_tools()


def call_tool(url: str, name: str, arguments: dict[str, Any]) -> Any:
    """Call one tool and return its JSON payload (or text when it is not JSON)."""
    return _client(url).call_tool(name, arguments)
