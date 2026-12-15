"""Chat request handling shared by ModalFit's /api/chat and web_ui.py."""
import json

from . import config
from . import agent


def parse_chat(body: dict):
    """Validate a {"messages": [...], "model"?} body -> (history, model).
    Raises ValueError with a message fit for a 400 reply."""
    if (body or {}).get("mode", "chat") != "chat":          # an Expert question must never reach the tools
        raise ValueError("this route is the operational chat; it does not answer Expert requests")
    raw = (body or {}).get("messages")
    if not isinstance(raw, list) or not raw:
        raise ValueError("messages must be a non-empty list")
    history = [{"role": m["role"], "content": m["content"][:8000]}
               for m in raw[-20:]
               if isinstance(m, dict) and m.get("role") in ("user", "assistant")
               and isinstance(m.get("content"), str)]
    if not history or history[-1]["role"] != "user":
        raise ValueError("last message must be from the user")
    model = body.get("model") or None
    allowed = config.CFG["llm"]["allowed_models"]
    if model and model not in allowed:
        raise ValueError(f"model must be one of {allowed}")
    return history, model


def ndjson_events(history, model=None):
    """Agent events as NDJSON lines; never raises mid-stream."""
    try:
        for ev in agent.Agent(model).stream(history):
            yield json.dumps(ev, default=str) + "\n"
    except Exception as exc:
        yield json.dumps({"type": "error", "message": f"{type(exc).__name__}: {exc}"}) + "\n"
