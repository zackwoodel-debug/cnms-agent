"""Instrument expert MCP server (SPEC 4): envelope, parameter checks, tool list. No hardware, no LLM.
    python tests/test_instrument_server.py
"""
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent_core import instrument_server as I  # noqa: E402

ok, fail = [0], [0]


def check(name, cond, info=""):
    (ok if cond else fail)[0] += 1
    print(("  ok    " if cond else "  FAIL  ") + name + ("" if cond else f"  {str(info)[:300]}"))


def env(name, args):
    r = asyncio.run(I.server.call_tool(name, args))
    return json.loads(r.content[0].text)


tools = {t.name for t in asyncio.run(I.server.list_tools())}
check("tools listed: four technique agents, no hardware tool", tools == {
    "ask_se", "ask_xrr", "ask_nr", "ask_qcm", "ask_instrument_rag", "validate_instrument_params", "fit_qcm_growth",
    "build_slab_model"}, tools)

from agent_core.expert import workflow  # noqa: E402
seen = []
def fake_run(question, request=None, **kw):
    seen.append((request or {}).get("technique"))
    yield {"type": "expert", "result": {"state": "answered", "answer": [{"text": "x"}], "citations": [], "retrieval": {}}}
real, workflow.run = workflow.run, fake_run
for name, tech in (("ask_se", "SE"), ("ask_xrr", "XRR"), ("ask_nr", "NR"), ("ask_qcm", "QCM")):
    e = env(name, {"query": "what limits the fit?"})
    check(f"{name} pins the technique to {tech}", seen[-1] == tech and e["status"] == "ok"
          and e["provenance"].get("technique") == tech, (seen[-1:], e))
env("ask_instrument_rag", {"query": "XRR and NR on the same film?"})
check("ask_instrument_rag leaves the technique to detection", seen[-1] is None, seen[-1:])
workflow.run = real
e = env("validate_instrument_params", {"check": "specular_q", "params": {
    "angle_deg": 1.0, "convention": "theta", "wavelength_angstrom": 1.5406}})
check("specular_q: Q computed for theta=1 deg, Cu K-alpha", e["status"] == "ok" and
      abs(float(e["data"]["values"]["q_inv_angstrom"]) - 0.14234) < 1e-3, e)
e = env("validate_instrument_params", {"check": "specular_q", "params": {"angle_deg": 1.0, "wavelength_angstrom": 1.5406}})
check("specular_q: missing convention is flagged, not guessed", e["status"] != "ok" and "convention" in json.dumps(e), e)
e = env("validate_instrument_params", {"check": "qcm_sauerbrey", "params": {"delta_f_hz": -50}})
check("sauerbrey: missing calibration/medium is insufficient evidence", e["status"] != "ok" and e["data"]["status"]
      == "insufficient_evidence", e)
e = env("validate_instrument_params", {"check": "made_up", "params": {}})
check("unknown check refused with the list of checks", e["status"] == "error" and "specular_q" in e["summary"], e)
e = env("fit_qcm_growth", {"file_path": "/etc/passwd", "film": "Al2O3", "substrate": "Si"})
check("fit refuses a non-.SE file", e["status"] == "error", e)
print("%d passed, %d failed" % (ok[0], fail[0]))
sys.exit(1 if fail[0] else 0)
