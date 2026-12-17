"""What every expert MCP server shares: one answer shape so the orchestrator can chain tools.

    {"status": "ok" | "warn" | "error", "summary": str, "data": ..., "provenance": {...}, "warnings": [str]}

Register a plain function with @expert_tool(server, summary=..., provenance=...): MCP clients get the envelope,
Python callers (agent_core.tools, tests) still get the function's own return value.
"""
import functools
import inspect
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def env(name, default):
    """A setting from the environment (.env via manage_experts.sh), else the default."""
    return os.environ.get(name) or str(default)


def envelope(status, summary, data=None, provenance=None, warnings=()):
    return {"status": status, "summary": summary, "data": data, "provenance": provenance or {},
            "warnings": list(warnings)}


def expert_tool(server, summary, provenance=lambda r: {}):
    """Decorator: register fn as an MCP tool that answers the envelope; fn itself is returned unchanged.

    A ValueError from fn (bad input) becomes status error with its message; a dict result with ok False or an
    error key is status error; a result with warnings is status warn."""
    def register(fn):
        @functools.wraps(fn)
        def tool(*a, **k):
            try:
                r = fn(*a, **k)
            except ValueError as exc:
                return envelope("error", str(exc))
            d = r if isinstance(r, dict) else {}
            warns = list(d.get("warnings") or [])
            bad = d.get("ok") is False or "error" in d
            status = "error" if bad else "warn" if warns else "ok"
            return envelope(status, str(d.get("error") or summary(r)) if bad else summary(r), r, provenance(r), warns)
        del tool.__wrapped__   # the MCP schema must describe the envelope, not fn's own return type
        tool.__signature__ = inspect.signature(fn).replace(return_annotation=dict)
        tool.__annotations__ = {**fn.__annotations__, "return": dict}
        server.tool()(tool)
        return fn
    return register


def ask_corpus(index, query, top_k):
    """Cited excerpts from one expert's document index (hybrid: words + Ollama embeddings, words only if Ollama is off)."""
    from .expert.corpus import MAX_HITS, Corpus, embed_input
    from .expert.ollama import Ollama, OllamaError
    from . import config
    name, vector, warn = config.CFG["expert"]["embed_model"], None, []
    try:
        vector = Ollama().embed(name, [embed_input(name, "query", query)])[0]
    except OllamaError as exc:
        warn.append(f"Meaning-based search is off, exact words only: {exc}")
    corpus = Corpus(index)
    try:
        hits, info = corpus.search(query, [s["id"] for s in corpus.sources], vector)
    finally:
        corpus.close()
    keep = ("title", "software_package", "software_version", "revision", "source_id", "locator", "text")
    return {"excerpts": [{k: h.get(k) for k in keep} for h in hits[:max(1, min(int(top_k), MAX_HITS))]],
            "mode": info["mode"], "warnings": warn + info["warnings"]}
