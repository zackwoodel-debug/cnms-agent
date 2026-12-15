#!/usr/bin/env python3
"""Run one real Rigaku XRR scan through ModalFit's and Expert mode's own routes.

    python tests/accept_xrr.py FILE                     import, Q of one row, Expert checks
    python tests/accept_xrr.py FILE --fit --plot P.png  also SiO2-on-Si lookup, prediction and thickness fit

Needs real data, so it is not part of the test suite. The scan is read, never changed; ModalFit's upload
copy goes to a temporary folder that is deleted. --fit needs the materials database and is only right for
a sample that really is one SiO2 film on silicon. No model or network is used.
"""
import argparse
import hashlib
import json
import math
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ap = argparse.ArgumentParser()
ap.add_argument("file", type=Path)
ap.add_argument("--fit", action="store_true")
ap.add_argument("--row", type=int, default=200)
ap.add_argument("--plot", type=Path)
ap.add_argument("--q", type=float, nargs=2, default=(0.045, 0.30), metavar=("MIN", "MAX"))
ap.add_argument("--thickness", type=float, nargs=2, default=(200.0, 1200.0), metavar=("MIN", "MAX"))
args = ap.parse_args()
digest = lambda: hashlib.sha256(args.file.read_bytes()).hexdigest()
before = digest()
tmp = tempfile.TemporaryDirectory()
os.environ["MODALFIT_DATA_DIR"] = tmp.name
os.environ.setdefault("MODALFIT_MATERIALS_DB", str(next((ROOT / "database").glob("materials-db-*.sqlite"), "")))
sys.path[:0] = [str(ROOT / "modalfit_chat"), str(ROOT)]
import loaders          # noqa: E402
import server           # noqa: E402

web = server.app.test_client()


def call(path, body=None, **kw):
    r = web.post(path, json=body, **kw) if body is not None or kw else web.get(path)
    data = r.get_json()
    if r.status_code != 200 or "error" in data:
        sys.exit(f"STOP {path}: {data}")
    return data


print("== import through /api/data/upload")
with open(args.file, "rb") as f:
    meta = call("/api/data/upload", data={"technique": "XRR", "files": (f, args.file.name)})["meta"]
for k in ("filename", "n_points", "scan_axis", "wavelength_A", "wavelength_source", "intensity_unit", "R_err_source"):
    print(f"  {k}: {meta.get(k)}")

df, header = loaders.sniff_and_load(args.file, "XRR")
row = df.iloc[args.row]
two_theta, wl = float(row["angle (deg)"]), header["wavelength_A"]
q = 4 * math.pi * math.sin(math.radians(two_theta / 2)) / wl
print(f"== Q of row {args.row}: recorded 2theta {two_theta:g} deg, theta {two_theta / 2:g} deg, wavelength {wl} A, "
      f"intensity {row['intensity']:g} {header['intensity_unit']}\n  by hand {q:.8f} 1/A, ModalFit {meta['plot']['Q'][args.row]:.8f} 1/A")
assert math.isclose(q, meta["plot"]["Q"][args.row], rel_tol=1e-9, abs_tol=1e-12)

print("== Expert mode, same row (built-in check, no model)")
for text in (f"What is Q for XRR at 2theta={two_theta:g}° with wavelength {wl} Å?", f"What is Q for XRR at {two_theta:g}° with wavelength {wl} Å?"):
    lines = [json.loads(l) for l in web.post("/api/expert", json={"question": text}).get_data(as_text=True).splitlines()]
    result = next((l["result"] for l in lines if "result" in l), None)
    if not result:
        sys.exit(f"STOP /api/expert: {lines}")
    finding = result["checker"]["findings"][0]
    print(f"  {text}\n    {result['state']}, {finding['status']}, {finding['values']}")
    if "2theta" in text:
        assert math.isclose(finding["values"]["q_inv_angstrom"], q, rel_tol=1e-6)
    else:
        assert finding["values"] == {} and finding["status"] == "insufficient_evidence"

if args.fit:
    print("== materials database")
    for name in ("SiO2", "Silicon"):
        print(" ", name, [(m["material_id"], m["display"]) for m in call(f"/api/materials/search?q={name}")["results"][:3]])
    film = {"material": "Silicon dioxide (fused silica)", "label": "SiO2", "thickness_a": sum(args.thickness) / 2, "roughness_a": 4.0,
            "thickness_min": args.thickness[0], "thickness_max": args.thickness[1], "roughness_min": 0.0, "roughness_max": 20.0}
    call("/api/materials/build_stack", {"layers": [film], "substrate": "Silicon", "substrate_roughness_a": 4.0})
    call("/api/technique/settings", {"technique": "XRR", "settings": {"fit_q_min": args.q[0], "fit_q_max": args.q[1]}})
    call("/api/technique/active", {"technique": "XRR", "active": True})
    state = call("/api/model/state")
    substrate_rough = [p["key"] for p in state["params"] if p["key"].endswith(":rough") and p["key"] != "SiO2:rough"]
    vary = {"SiO2:thick": args.thickness, "SiO2:rough": (0, 20), **{k: (0, 20) for k in substrate_rough},
            "__scale_xrr__": (0.2, 5), "__log_bkg_xrr__": (-12, -6)}
    call("/api/params/update", {"updates": [{"key": k, "lo": lo, "hi": hi, "vary": True} for k, (lo, hi) in vary.items()]})
    predict = lambda: call("/api/predict", {})
    first = predict()
    started = time.time()
    call("/api/fit/start", {"algorithm": "Differential Evolution"})
    while (status := call("/api/fit/status"))["running"]:
        time.sleep(1)
    print(f"== fit finished in {time.time() - started:.0f} s; last log line: {status['log'][-1] if status['log'] else ''}")
    for p in [p for p in status["params"] if "neutron" not in p["key"] and not p["key"].endswith(("_nr__", "_spr__")) and "spr" not in p["key"]]:
        print(f"  {'fitted' if p['vary'] else 'fixed '} {p['key']} = {p['value']:.5g}  bounds {p['lo']:g} to {p['hi']:g}" + (" LOCKED" if p.get("locked") else ""))
    print("  settings", {k: v for k, v in status["tech_settings"]["XRR"].items() if k in (
        "wavelength_A", "dtheta_deg", "sample_length", "beam_height", "sigma_theta_deg", "err_floor_pct", "fit_q_min", "fit_q_max", "log_scale")})
    last = predict()
    pick = lambda r: r.get("XRR") or r.get("results", {}).get("XRR")
    print("  reduced chi2 before", pick(first).get("chi2"), "after", pick(last).get("chi2"))
    import numpy as np
    x = pick(last)
    Q, R, M = np.array(x["data"]["Q"]), np.array(x["data"]["R"]), np.array(x["R"])
    used = np.array(x["data"]["in_fit"]) & (R > 0)
    res = np.log10(M[used]) - np.log10(R[used])
    print(f"  rms residual in log10(R): {np.sqrt(np.mean(res ** 2)):.4f} over {used.sum()} points")
    if args.plot:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        fig, (a, b) = plt.subplots(2, 1, figsize=(9, 7), sharex=True, height_ratios=(3, 1))
        a.semilogy(Q[R > 0], R[R > 0], ".", ms=2, label="measured / first point"), a.semilogy(Q, M, lw=1, label="model")
        a.axvspan(*args.q, alpha=.07), a.legend(), a.set_ylabel("R (relative)"), b.plot(Q[used], res, lw=.7), b.axhline(0, color="k", lw=.5)
        b.set_ylabel("log10 model/data"), b.set_xlabel("Q (1/Å)"), fig.tight_layout(), fig.savefig(args.plot, dpi=90)

tmp.cleanup()
assert digest() == before, "the original file changed"
print("== original file unchanged, sha256", before[:16])
