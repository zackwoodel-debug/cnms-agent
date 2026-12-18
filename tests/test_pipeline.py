#!/usr/bin/env python3
"""run_verified_fit_pipeline and the compute_qcm references, no Ollama (experts off).

    python tests/test_pipeline.py          # needs the materials database
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "modalfit_chat"))
from agent_core import tools as T, pipeline as PL     # noqa: E402

ok, fail = [0], [0]


def check(label, cond, detail=""):
    (ok if cond else fail)[0] += 1
    print(("  PASS  " if cond else "  FAIL  ") + label + ("" if cond else f"  {detail}"))


def run(**kw):
    return T.run_tool("run_verified_fit_pipeline", {"ask_experts": False, **kw})


ref = {c["check"]: c for c in PL.qcm_reference()}
check("Sauerbrey: 100 A at 1000 kg/m3 -> -56.8 Hz", ref["qcm_sauerbrey_reference"]["ok"]
      and -57.5 < ref["qcm_sauerbrey_reference"]["value"] < -56.0, ref)
check("Kanazawa: water at 5 MHz -> -715 Hz", ref["qcm_kanazawa_reference"]["ok"]
      and -725 < ref["qcm_kanazawa_reference"]["value"] < -705, ref)

r = run(substrate_key="Silicon", layers_json='[{"material":"SiO2","thickness_nm":100}]', techniques="SE")
check("SE: SiO2 thickness recovered from a 15% wrong start", r.get("ok") and not r["failed_checks"]
      and abs(r["parameters"][0]["fit"] - 1000) < 1 and r["parameters"][0]["start"] in (850, 1150), r.get("summary"))
check("result is plain JSON", bool(json.dumps(r)))
check("LLM never sees the model payload", '"ui"' not in T.compact(r, 100000) and "ui" in r)
check("ui carries model, free keys and report", r["ui"]["action"] == "load_stack" and r["ui"]["vary"] == ["SiO2:thick"]
      and r["ui"]["model"]["stack"] and r["ui"]["report"]["checks"])

r = run(substrate_key="Silicon", layers_json='[{"material":"Gold","thickness_nm":10}]', techniques="QCM",
        fit_params="Au:thick,Au:density")
check("QCM alone: thickness-density degeneracy flagged", r.get("ok") and any(
    c["check"] == "parameter_degeneracy" and c["value"] and abs(c["value"][0]["r"]) > 0.95 for c in r["failed_checks"]), r)

r = run(substrate_key="Silicon", layers_json='[{"material":"SiO2","thickness_nm":50,"density_kg_m3":2000}]',
        techniques="QCM,XRR")
check("QCM+XRR: recovered, mass balance checked", r.get("ok") and not r["failed_checks"]
      and "dry_mass_le_wet_mass" in r["passed_checks"], r.get("failed_checks") or r.get("error"))
check("density override reaches the model",
      r["ui"]["model"]["stack"][1]["viscoelastic"]["density"]["value"] == 2000.0)

import time                                     # noqa: E402
PL.EXPERTS["SE"] = lambda q: time.sleep(5) or {"state": "answered", "answer": [], "citations": []}
t0 = time.monotonic()
r = run(substrate_key="Silicon", layers_json='[{"material":"SiO2","thickness_nm":100}]', ask_experts=True,
        expert_timeout_s=1)
check("slow expert times out without holding the result", r.get("ok") and r["experts"]["SE"]["state"] == "timeout"
      and time.monotonic() - t0 < 4.5, (r.get("experts"), time.monotonic() - t0))

for label, kw, want in (
        ("zero thickness refused", dict(layers_json='[{"material":"SiO2","thickness_nm":0}]'), "thickness must be > 0"),
        ("negative k refused", dict(layers_json='[{"material":"SiO2","thickness_nm":5,"k":-0.1}]'), "k must be >= 0"),
        ("SPR refused with a reason", dict(layers_json='[{"material":"SiO2","thickness_nm":5}]', techniques="SPR"), "SPR"),
        ("XRR on an optics-only substrate explained",
         dict(substrate_key="quartz_at_cut", layers_json='[{"material":"SiO2","thickness_nm":50}]', techniques="XRR"),
         "QCM works on any substrate")):
    r = run(**{"substrate_key": "Silicon", **kw})
    check(label, r.get("ok") is False and want in r.get("error", ""), r.get("error"))

print("%d passed, %d failed" % (ok[0], fail[0]))
sys.exit(1 if fail[0] else 0)
