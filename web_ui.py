#!/usr/bin/env python3
"""Quark-style collaborator dashboard:  python web_ui.py  ->  http://localhost:8501

Threaded agent chat plus one-click instrument / database actions.
Binds 127.0.0.1 by default: the page can drive the NanoVNA, so only expose it
(--host 0.0.0.0) on a trusted lab network.
"""
import argparse
import json
import time
import urllib.request

from flask import Flask, Response, jsonify, request, send_file, send_from_directory

from agent_core import config, guard, tools, web
from agent_core.expert import web as expert_web

app = Flask(__name__, static_folder=None)
WEB_DIR = config.ROOT / "web"


@app.before_request
def same_origin_only():
    """Every POST here can reach an instrument or private documents."""
    why = request.method == "POST" and guard.refuse(request)
    if why:
        return jsonify({"ok": False, "error": why}), 403


@app.get("/")
def index():
    return send_from_directory(WEB_DIR, "index.html")


@app.get("/static/<path:name>")
def static_file(name):
    return send_from_directory(WEB_DIR, name)


_ollama = {"t": 0.0, "ok": False}


@app.get("/api/status")
def status():
    llm = config.CFG["llm"]
    if time.time() - _ollama["t"] > 10:     # cheap enough, but not on every poll
        try:
            base = llm["base_url"].rsplit("/v1", 1)[0]
            urllib.request.urlopen(base + "/api/tags", timeout=1.5).read()
            _ollama["ok"] = True
        except OSError:
            _ollama["ok"] = False
        _ollama["t"] = time.time()
    cal = tools.calibration_status()
    return jsonify({"model": llm["model"], "models": llm["allowed_models"],
                    "runtime": llm["base_url"].split("//", 1)[-1].rsplit("/v1", 1)[0],
                    "ollama": _ollama["ok"], "data_root": str(config.data_root()),
                    "calibration": cal.get("summary") or cal.get("error"),
                    "calibrating": tools.guided_sol_calibration(step="status").get("active", False)})


@app.post("/api/tool")
def tool():
    body = request.get_json(silent=True)             # JSON content type only: no cross-site form posts
    body = body if isinstance(body, dict) else {}
    name, args = body.get("name"), body.get("args") or {}
    if name not in tools.TOOLS or not isinstance(args, dict):
        return jsonify({"ok": False, "error": "unknown tool or bad args"}), 400
    result = tools.run_tool(name, args)
    return Response(json.dumps(tools._shrink(result), default=str), mimetype="application/json")


@app.post("/api/chat")
def chat():
    try:
        history, model = web.parse_chat(request.get_json(silent=True) or {})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return Response(web.ndjson_events(history, model), mimetype="application/x-ndjson",
                    headers={"Cache-Control": "no-cache"})


@app.post("/api/expert")
def expert():
    try:
        args = expert_web.parse(request.get_json(silent=True))    # JSON content type only: no cross-site form posts
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return Response(expert_web.events(args), mimetype="application/x-ndjson", headers={"Cache-Control": "no-cache"})


@app.get("/api/expert/view.js")
def expert_view():
    return send_file(expert_web.VIEW_JS)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8501)
    a = ap.parse_args()
    print(f"CNMS lab dashboard on http://{'localhost' if a.host == '127.0.0.1' else a.host}:{a.port}")
    app.run(host=a.host, port=a.port, threaded=True)
