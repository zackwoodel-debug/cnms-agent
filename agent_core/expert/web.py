"""HTTP side of Expert mode, shared by web_ui.py and ModalFit's server.py."""
import json
import re
from pathlib import Path

from .. import config
from . import checks, workflow

VIEW_JS = Path(__file__).with_name("view.js")


def _strings(d, keys, what):
    if not isinstance(d, dict) or not set(d) <= set(keys):
        raise ValueError(f"{what} may only contain: {', '.join(sorted(keys))}")
    for k, v in d.items():
        ok = isinstance(v, (str, int, float)) and not isinstance(v, bool)
        if k in ("assumptions", "columns") and isinstance(v, list):
            ok = len(v) <= 10 and all(isinstance(x, str) and len(x) <= 200 for x in v)
        if not ok or (isinstance(v, str) and not (v.strip() and len(v) <= 200)):
            raise ValueError(f"{what}.{k} must be short text or a number")
    return d


def parse(body):
    """{"question", "model"?, "request"?, "inputs"?, "mode"?} -> workflow.run arguments, or ValueError."""
    body = body if isinstance(body, dict) else {}
    if body.get("mode", "expert") != "expert":
        raise ValueError("mode must be expert")
    q = body.get("question")
    q = re.sub(r"[\x00-\x1f\x7f]+", " ", q) if isinstance(q, str) else q
    if not isinstance(q, str) or not q.strip() or len(q) > 2000:
        raise ValueError("question must be 1 to 2000 characters")
    model, allowed = body.get("model") or None, config.CFG["llm"]["allowed_models"]
    if model and model not in allowed:
        raise ValueError(f"model must be one of {allowed}")
    request = _strings(body.get("request", {}), workflow.REQUEST_KEYS, "request")
    if any(not isinstance(v, str) for k, v in request.items() if k != "assumptions") or \
            not isinstance(request.get("assumptions", []), list):
        raise ValueError("request values must be text; assumptions must be a list")
    if request.get("technique") and request["technique"] not in workflow._TECHNIQUES:
        raise ValueError(f"technique must be one of {list(workflow._TECHNIQUES)}")
    return {"question": q.strip(), "model": model, "request": request,
            "inputs": _strings(body.get("inputs", {}), checks.INPUT_KEYS, "inputs")}


def events(args):
    """Workflow events as NDJSON lines; never raises mid-stream."""
    try:
        for ev in workflow.run(**args):
            yield json.dumps(ev) + "\n"
    except Exception as exc:
        yield json.dumps({"type": "error", "message": f"{type(exc).__name__}: {exc}"}) + "\n"
