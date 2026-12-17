"""Give a ModalFit Assistant the tools of the CNMS expert MCP servers (SPEC 4).

In agent_core/tools.py, after TOOLS and SCHEMAS are defined:
    from agent_core import mcp_bridge
    mcp_bridge.register(TOOLS, SCHEMAS)          # servers from CNMS_MCP_SERVERS, comma separated
Each expert tool then appears to the model like a local tool and answers {status, summary, data, provenance, warnings}.
"""
import asyncio
import json
import os

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

DEFAULT = "http://127.0.0.1:8765/mcp, http://127.0.0.1:8766/mcp"
WARNINGS = []


async def _session(url, fn):
    async with streamable_http_client(url) as streams:
        async with ClientSession(streams[0], streams[1]) as s:
            await s.initialize()
            return await fn(s)


def _caller(url, name):
    def call(**args):
        async def go(s):
            r = await s.call_tool(name, args)
            text = "".join(getattr(c, "text", "") for c in r.content)
            try:
                return json.loads(text)
            except ValueError:
                return {"status": "error" if r.is_error else "ok", "summary": text[:500], "data": None}
        try:
            return asyncio.run(_session(url, go))
        except Exception as e:   # a down server must not kill the chat
            return {"status": "error", "summary": f"expert server {url} failed: {type(e).__name__}: {e}"}
    call.__name__ = name
    return call


def register(tools, schemas, servers=None):
    """Add every tool of each server to tools/schemas (local names win). Returns the names added."""
    # shortcut: tools are listed once at startup; restart ModalFit after adding a tool to a server
    added = []
    for url in [u.strip() for u in (servers or os.environ.get("CNMS_MCP_SERVERS") or DEFAULT).split(",") if u.strip()]:
        try:
            listed = asyncio.run(_session(url, lambda s: s.list_tools())).tools
        except Exception as e:
            WARNINGS.append(f"expert server {url} not reachable, its tools are off: {type(e).__name__}")
            continue
        for t in listed:
            if t.name in tools:
                continue
            tools[t.name] = _caller(url, t.name)
            schemas.append({"type": "function", "function": {"name": t.name, "description": (t.description or "")[:1000],
                                                             "parameters": t.input_schema or {"type": "object", "properties": {}}}})
            added.append(t.name)
    return added
