"""Deterministic tools the agent (and the CLI / dashboard buttons) call.

Every tool returns a JSON-able dict. Failures come back as
{"ok": False, "error": "..."} with instructions, never as invented data.
"""
import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import importlib.util
import tempfile
import time
import warnings
from pathlib import Path

import numpy as np

from . import config, hardware as hw, kb
from imes_libs import nanovna as N
import materials_service as MS
import physics as P

CAL_START_HZ, CAL_STOP_HZ, CAL_SEG_POINTS, CAL_SEGMENTS = 4.5e6, 88e6, 101, 20
SAUERBREY_NG_CM2_HZ = 17.7          # 5 MHz AT-cut mass sensitivity
TECHNIQUES = ("SE", "SPR", "XRR", "NR", "QCM")


def _err(msg, **extra):
    return {"ok": False, "error": str(msg), **extra}


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


# ── 1. scan_hardware ────────────────────────────────────────────────────────

def calibration_status() -> dict:
    path = Path(N.CAL_FILE)
    if not path.is_file():
        return {"ok": False, "path": str(path),
                "error": "No SOL calibration file. Run guided_sol_calibration."}
    try:
        cal = N.SOLCalibration.from_file(str(path))
    except Exception as e:
        return {"ok": False, "path": str(path), "error": f"Calibration file unreadable: {e}"}
    problems = [f"{s}: {m}" for s in cal.STANDARDS
                if (m := N._validate_standard(s, cal.gm[s], cal.gm["open"] if s == "short" else None))]
    return {"ok": not problems, "path": str(path), "summary": cal.describe(),
            "start_mhz": cal.freqs[0] / 1e6, "stop_mhz": cal.freqs[-1] / 1e6,
            "points": len(cal.freqs), "problems": problems, "sha256": _sha256(path)}


def scan_hardware() -> dict:
    hcfg = config.CFG["hardware"]
    out = {"mode": hcfg.get("mode", "auto"),
           "env_NANOVNA_PORT": os.environ.get("NANOVNA_PORT"),
           "local_ports": hw.list_local_vnas(),
           "tunnel": {"url": hcfg["tunnel_vna_url"],
                      "listening": hw.tcp_listening(hcfg["tunnel_vna_url"])},
           "completeease": {h: hw.tcp_listening(h) for h in hcfg["completeease_hosts"]},
           "calibration": calibration_status()}
    try:
        with hw.vna_session() as (dev, port):
            out["nanovna"] = {"ok": True, "port": port, "firmware": dev.version(),
                              "if_bandwidth_control": dev.has_bandwidth,
                              "pc_calibration_loaded": dev.pc_cal is not None}
    except hw.HardwareError as e:
        out["nanovna"] = {"ok": False, "error": str(e)}
    out["ok"] = out["nanovna"]["ok"]
    if not out["ok"]:
        out["error"] = out["nanovna"]["error"]
    return out


# ── 2. guided_sol_calibration ───────────────────────────────────────────────

_CAL = {}      # live calibration session: dev, port, cal, lock-held flag
_CAL_STEPS = {
    "open": "EMPTY fixture (no crystal, nothing across the contacts)",
    "short": "SHORT: a wire/strip pressed firmly across the contacts",
    "load": "50 ohm LOAD resistor across the contacts",
}


def _cal_close():
    dev = _CAL.pop("dev", None)
    if dev is not None:
        dev.close()
    if _CAL.pop("locked", False):
        hw._LOCK.release()
    _CAL.clear()


def guided_sol_calibration(port=None, step="status") -> dict:
    """Step machine: start -> open -> short -> load -> save (or cancel).
    Each standard step sweeps 4.5-88 MHz after the user has set it up."""
    step = (step or "status").lower().strip()
    if step == "cancel":
        _cal_close()
        return {"ok": True, "message": "Calibration cancelled; existing calibration file untouched."}
    if step == "status":
        if not _CAL:
            return {"ok": True, "active": False, "current_file": calibration_status(),
                    "next": "Call with step='start' to begin."}
        done = list(_CAL["cal"].gm)
        nxt = next((s for s in _CAL_STEPS if s not in done), "save")
        return {"ok": True, "active": True, "port": _CAL["port"], "done": done, "next": nxt}
    if step == "start":
        if _CAL:
            return _err("A calibration is already in progress; continue it or step='cancel'.")
        if not hw._LOCK.acquire(blocking=False):
            return _err("The NanoVNA is busy with a sweep; try again when it finishes.")
        _CAL["locked"] = True
        try:
            dev, used = hw.open_vna(port, use_pc_cal=False)
            dev.cmd("cal off")              # raw data only
        except hw.HardwareError as e:
            _cal_close()
            return _err(e)
        _CAL.update(dev=dev, port=used, cal=N.SOLCalibration())
        return {"ok": True, "port": used, "firmware": dev.version(),
                "range_mhz": [CAL_START_HZ / 1e6, CAL_STOP_HZ / 1e6],
                "next": "open", "instruction": "Set up the " + _CAL_STEPS["open"] +
                ", then run step='open'."}
    if not _CAL:
        return _err("No calibration in progress. Start with step='start'.")
    cal = _CAL["cal"]
    if step in _CAL_STEPS:
        expected = next((s for s in _CAL_STEPS if s not in cal.gm), None)
        if step != expected:
            return _err(f"Next standard is '{expected}', not '{step}' (order: open, short, load).")
        try:
            f, s11 = N._cal_sweep(_CAL["dev"], CAL_START_HZ, CAL_STOP_HZ,
                                  CAL_SEG_POINTS, CAL_SEGMENTS)
        except Exception as e:
            _cal_close()
            return _err(f"Sweep failed, calibration aborted: {e}")
        problem = N._validate_standard(step, s11, cal.gm.get("open"))
        mag = float(np.mean(np.abs(s11)))
        if problem:
            return _err(problem, standard=step, mean_abs_s11=mag,
                        next=step, instruction=f"Fix the {step} and run step='{step}' again.")
        cal.add_standard(step, f, s11)
        nxt = next((s for s in _CAL_STEPS if s not in cal.gm), "save")
        return {"ok": True, "standard": step, "mean_abs_s11": mag, "next": nxt,
                "instruction": ("Set up the " + _CAL_STEPS[nxt] + f", then run step='{nxt}'.")
                if nxt != "save" else "All standards good. Run step='save' to write the file."}
    if step == "save":
        missing = [s for s in _CAL_STEPS if s not in cal.gm]
        if missing:
            return _err(f"Missing standards: {', '.join(missing)}.")
        try:
            cal.compute()
            resid = float(np.max(np.abs(cal.correct(cal.freqs, cal.gm["load"]))))
            if resid > 1e-6:
                raise RuntimeError(f"self-check failed: corrected load |S11| = {resid:.2e}")
            path = Path(N.CAL_FILE)
            backup = None
            if path.is_file():       # never lose a working calibration
                backup = path.with_name(path.stem + time.strftime(".%Y%m%d-%H%M%S.bak.npz"))
                shutil.copy2(path, backup)
            cal.save(str(path))
            N.SOLCalibration.from_file(str(path))          # re-read what was written
        except Exception as e:
            return _err(f"Calibration NOT saved: {e}")
        finally:
            _cal_close()
        return {"ok": True, "saved": str(path), "backup_of_previous": str(backup) if backup else None,
                "load_residual": resid, "summary": cal.describe()}
    return _err(f"Unknown step '{step}'. Use start, open, short, load, save, cancel or status.")


# ── 3. acquire_qcm_sweep ────────────────────────────────────────────────────

class _Val:                      # stands in for the Qt spinboxes measure_band reads
    def __init__(self, v):
        self.v = v

    def value(self):
        return self.v


def _fit_f0_d(spec):
    """f0 and D exactly as nanovna.save_qcm_data extracts them (conductance
    peak, then BVD fit seeded from the FWHM, Xs-offset fallback)."""
    freq, xs = spec[:, 0], spec[:, 2]
    g = N.get_conductance(spec)
    f0 = float(freq[np.argmax(g)])
    gmin, gmax = float(g.min()), float(g.max())
    above = freq[g >= gmin + 0.5 * (gmax - gmin)]
    fstep = float(np.median(np.diff(freq)))
    fwhm_g = max(float(above.max() - above.min()) if len(above) > 1 else 0.0, fstep)
    fwhm_xs = 2 * abs(f0 - float(freq[np.argmax(xs)]))
    for fwhm in (fwhm_g, fwhm_xs):
        try:
            popt, _ = N.perform_bvd_fit(freq, g, np.array([0, 0, gmax, max(fwhm / f0, 1e-7), f0]))
            return float(abs(popt[4])), float(abs(popt[3])), g
        except Exception:
            continue
    return f0, None, g


def _safe_save_dir(save_dir) -> Path:
    """save_dir comes from chat: keep it inside the data root."""
    root = config.data_root().resolve()
    target = (root / (save_dir or time.strftime("%Y%m%d"))).resolve()
    if target != root and root not in target.parents:
        raise ValueError(f"save_dir must be inside {root}")
    return target


def _baseline(save_dir: Path, start_hz, stop_hz):
    """First earlier sweep in this folder whose f0 lies in this window."""
    for meta in sorted(save_dir.glob("qcm_*_meta.json")):
        try:
            m = json.loads(meta.read_text())
        except (OSError, ValueError):
            continue
        if m.get("D") is not None and start_hz <= m["f0_hz"] <= stop_hz:
            return meta.name, m
    return None, None


def acquire_qcm_sweep(port=None, start_mhz=4.95, stop_mhz=5.05, points=401, save_dir=None) -> dict:
    try:
        start, stop, points = float(start_mhz) * 1e6, float(stop_mhz) * 1e6, int(points)
    except (TypeError, ValueError):
        return _err("start_mhz, stop_mhz must be numbers and points an integer.")
    if not (0 < start < stop) or not 2 <= points <= 5000:
        return _err("Need 0 < start_mhz < stop_mhz and 2 <= points <= 5000.")
    try:
        out_dir = _safe_save_dir(save_dir)
    except ValueError as e:
        return _err(e)
    if _CAL:
        return _err("A calibration is in progress; finish it or cancel it first.")
    try:
        with hw.vna_session(port) as (dev, used):
            cal = dev.pc_cal
            if cal is not None and (start < cal.freqs[0] or stop > cal.freqs[-1]):
                return _err(f"{start_mhz}-{stop_mhz} MHz is outside the calibrated range "
                            f"{cal.freqs[0]/1e6:.2f}-{cal.freqs[-1]/1e6:.2f} MHz.")
            bw = dev.set_bandwidth(100) if dev.has_bandwidth else None   # as nanovna.checked()
            firmware = dev.version()
            spec = N.measure_band({"sark_dev": dev, "set_band_points": _Val(points),
                                   "set_qcm_averaging": _Val(1)},
                                  (start + stop) / 2, stop - start)
    except hw.HardwareError as e:
        return _err(e)
    except Exception as e:
        return _err(f"Sweep failed: {e}")

    f0, D, g = _fit_f0_d(spec)
    warnings = []
    if cal is None:
        warnings.append(f"UNCALIBRATED: no PC-side SOL file at {N.CAL_FILE}.")
    ipk = int(np.argmax(g))
    if ipk in (0, len(g) - 1):
        warnings.append("Conductance maximum is at the edge of the window: no resonance "
                        "inside it. Widen or move the window.")
    if D is None:
        warnings.append("BVD fit failed; D not determined.")
    elif D * f0 > 0.5 * (stop - start):
        warnings.append("Peak FWHM fills most of the window; widen it for a reliable D.")

    out_dir.mkdir(parents=True, exist_ok=True)      # only once there is data to write
    stamp = time.strftime("%Y%m%d_%H%M%S")
    base = out_dir / f"qcm_{stamp}"
    z = spec[:, 1] + 1j * spec[:, 2]
    s11 = (z - N.Z0) / (z + N.Z0)
    s1p, csv, meta_path = (base.with_suffix(".s1p"), base.with_suffix(".csv"),
                           Path(str(base) + "_meta.json"))
    with open(s1p, "w") as fh:
        fh.write(f"! cnms-agent QCM sweep {stamp} port={used} fw={firmware}\n# Hz S RI R 50\n")
        for f, s in zip(spec[:, 0], s11):
            fh.write(f"{f:.0f} {s.real:.9e} {s.imag:.9e}\n")
    np.savetxt(csv, np.column_stack([spec, g]), delimiter=",", fmt="%.9g",
               header="frequency_Hz,Rs_ohm,Xs_ohm,G_S", comments="")
    ref_name, ref = _baseline(out_dir, start, stop)
    meta = {
        "schema": "cnms-agent/qcm-sweep/1", "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "instrument": {"model": "NanoVNA-H4", "port": used, "firmware": firmware,
                       "if_bandwidth_Hz": bw},
        "calibration": ({"file": str(N.CAL_FILE), "sha256": _sha256(N.CAL_FILE),
                         "summary": cal.describe()} if cal is not None else None),
        "start_hz": start, "stop_hz": stop, "points": int(len(spec)),
        "f0_hz": f0, "D": D,
        "baseline": ref_name,
        "delta_f_hz": (f0 - ref["f0_hz"]) if ref else 0.0,
        "delta_D": (D - ref["D"]) if (ref and D is not None) else (0.0 if not ref else None),
        "files": {p.name: {"sha256": _sha256(p)} for p in (s1p, csv)},
        "warnings": warnings,
    }
    meta_path.write_text(json.dumps(meta, indent=2))
    return {"ok": True, "f0_hz": round(f0, 1), "D": D, "delta_f_hz": round(meta["delta_f_hz"], 1),
            "delta_D": meta["delta_D"],
            "baseline": ref_name or "this sweep (first in folder for this window)",
            "points": meta["points"], "calibrated": cal is not None, "warnings": warnings,
            "files": [str(s1p), str(csv), str(meta_path)]}


# ── 4. search_materials_db ──────────────────────────────────────────────────

def _nk_633(layer):
    try:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            nk = complex(P.get_nk(layer, np.array([632.8]))[0])
    except Exception as e:
        return f"unavailable ({e})"
    if caught:          # physics clamps outside the tabulated range: not a real value
        return "unavailable at 632.8 nm: " + str(caught[0].message).split(". Values")[0]
    return {"n": round(nk.real, 4), "k": round(nk.imag, 4)}


def _density_kg_m3(layer):
    return ((layer.get("viscoelastic") or {}).get("density") or {}).get("value")


def search_materials_db(query, technique=None, limit=5) -> dict:
    tech = (technique or "").upper() or None
    if tech and tech not in TECHNIQUES:
        return _err(f"technique must be one of {', '.join(TECHNIQUES)}")
    try:
        res = MS.search_materials(query or "", limit=int(limit or 5) * 4)
    except MS.MaterialsUnavailable as e:
        return _err(e)
    results = res["results"]
    if tech:    # complete-for-technique first; incomplete ones stay so the gap is visible
        results = sorted(results, key=lambda m: not (m.get("tags") or {}).get(tech, {}).get("complete", True))
    hits = []
    for m in results:
        tags = m.get("tags") or {}
        complete = [t for t, v in tags.items() if v["complete"]]
        missing = {t: v["missing"] for t, v in tags.items() if not v["complete"]}
        # one explicit sentence: 3B models misread empty dicts as "data missing"
        status = "complete for " + (", ".join(complete) or "nothing") + "; " + (
            "; ".join(f"{t} missing {', '.join(v)}" for t, v in missing.items())
            if missing else "no missing data")
        hits.append({"material_id": m["material_id"], "name": m["name"], "formula": m["formula"],
                     "status": status, "db_flags": m["n_flags"]})
        if len(hits) >= int(limit or 5):
            break
    out = {"ok": True}
    if tech and tech != "QCM":      # first key: small models read the top of the payload
        good = [m["name"] for m in res["results"] if (m.get("tags") or {}).get(tech, {}).get("complete")]
        out["summary"] = (f"{len(good)} of {len(res['results'])} matches have complete {tech} data"
                          + (": " + ", ".join(good[:5]) if good else "; none is usable for " + tech) + ".")
    out.update({"query": query, "total_matches": res["total"], "results": hits,
                "database_version": (res.get("database") or {}).get("version")})
    if hits:
        try:
            L = MS.material_layer({"material_id": hits[0]["material_id"]})
            lay = L["layer"]
            MS.adapt_stack({"stack": [lay]})                 # maps DB density for QCM
            out["top_match_detail"] = {
                "name": hits[0]["name"], "nk_at_632.8nm": _nk_633(lay),
                "density_kg_m3": _density_kg_m3(lay),
                "xray_sld_1e-6_A^-2": (lay["xray"]["sld_real"] or {}).get("value"),
                "neutron_sld_1e-6_A^-2": (lay["neutron"]["sld_real"] or {}).get("value"),
                "optical_datasets": len(L["variants"]),
                "gaps_and_notes": L["notes"][:6],
            }
            if tech == "QCM" and _density_kg_m3(lay) is None:
                out["top_match_detail"]["gaps_and_notes"].append(
                    "QCM needs a density; this record has none (ModalFit would assume 1200 kg/m3).")
        except (MS.MaterialsInputError, MS.MaterialsUnavailable) as e:
            out["top_match_detail"] = {"error": str(e)}
    return out


# ── 5. build_or_explain_slab_model ──────────────────────────────────────────

PARAM_GLOSSARY = {
    "thick": "layer thickness (Å)",
    "rough": "interface roughness (Å)",
    "density": "mass density (kg/m3); drives QCM loading and XRR/NR SLD via formula",
    "density_gcm3": "substrate density (g/cm3) for XRR/NR SLD",
    "sld_real_xray": "X-ray SLD real part (1e-6 Å^-2)", "sld_imag_xray": "X-ray SLD imaginary part",
    "sld_real_neutron": "neutron SLD real part (1e-6 Å^-2)",
    "sld_imag_neutron": "neutron SLD imaginary part",
    "__scale_xrr__": "XRR intensity scale", "__log_bkg_xrr__": "XRR log10 background",
    "__scale_nr__": "NR intensity scale", "__log_bkg_nr__": "NR log10 background",
    "__xrr_dtheta__": "XRR angular resolution", "__xrr_sample_len__": "XRR footprint sample length",
    "__scale_spr__": "SPR reflectance scale", "__offset_spr__": "SPR angle offset",
    "__spr_resolution_deg__": "SPR angular resolution",
}


def _canonical_name(name):
    """The exporter matches names case-sensitively ('gold' fails, 'Gold' works).
    Use the DB's spelling when exactly one name/formula matches ignoring case."""
    q = str(name).strip()
    try:
        hits = MS.search_materials(q, limit=10)["results"]
    except MS.MaterialsUnavailable:
        return q
    exact = [m["name"] for m in hits
             if q.lower() in (m["name"].lower(), (m["formula"] or "").lower())]
    return exact[0] if len(exact) == 1 else q


def build_or_explain_slab_model(substrate_key="library:quartz_at_cut", layers_json="[]") -> dict:
    try:
        layers = json.loads(layers_json) if isinstance(layers_json, str) else layers_json
    except ValueError as e:
        return _err(f"layers_json is not valid JSON: {e}")
    if isinstance(layers, dict):
        layers = [layers]
    if not isinstance(layers, list) or not all(isinstance(x, dict) for x in layers):
        return _err("layers_json must be a list of {material, thickness_nm | thickness_a}")
    for lay in layers:          # chat speaks nm; ModalFit stores Å
        if lay.get("thickness_a") is None and lay.get("thickness_nm") is not None:
            try:
                lay["thickness_a"] = float(lay.pop("thickness_nm")) * 10
            except (TypeError, ValueError):
                return _err(f"thickness_nm must be a number, got {lay.get('thickness_nm')!r}")
    library = P.load_substrate_library()
    sub = (substrate_key or "").strip()
    if sub.lower() in library:
        sub = MS.LIBRARY_PREFIX + sub.lower()
    elif not sub.startswith(MS.LIBRARY_PREFIX):
        sub = _canonical_name(sub)
    for lay in layers:
        if lay.get("material"):
            lay["material"] = _canonical_name(lay["material"])
    body = {"layers": layers, "substrate": sub}
    tmp = Path(tempfile.mkdtemp(prefix="slab_"))
    try:
        stack, log = MS.build_stack(body, tmp)
    except MS.MaterialsInputError as e:
        return _err(e, library_substrates=[k for k in library if not k.startswith("_")],
                    hint="substrate is a DB material name (e.g. 'Silicon') or a library key; "
                         "each layer needs material and thickness_a (Å).")
    except MS.MaterialsUnavailable as e:
        return _err(e)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    st, _ = P.normalize_stack(stack)
    params = P.extract_params(st)
    locked = MS.locked_param_keys(st)
    summary, total_mass = [], 0.0
    for e in st:
        row = {"label": e.get("label") or e.get("material"), "role": e.get("role")}
        if e.get("role") == "layer":
            d_a = P._layer_thickness_A(e)
            rho = _density_kg_m3(e)
            row.update(thickness_nm=round(d_a / 10, 3), thickness_A=d_a,
                       roughness_A=P._layer_roughness_A(e),
                       nk_at_632_8nm=_nk_633(e), density_kg_m3=rho,
                       complete_for=[t for t, v in ((e.get("materials_db") or {})
                                                    .get("completeness") or {}).items()
                                     if v.get("complete")])
            if rho:
                mass = rho * 1e-3 * d_a * 1e-8 * 1e9            # ng/cm^2
                total_mass += mass
                row["sauerbrey_delta_f_over_n_Hz"] = round(-mass / SAUERBREY_NG_CM2_HZ, 1)
        summary.append(row)
    return {
        "ok": True, "stack": summary,
        "sauerbrey_total_delta_f_over_n_Hz": round(-total_mass / SAUERBREY_NG_CM2_HZ, 1),
        "sauerbrey_note": "Rigid-film estimate at 5 MHz (17.7 ng/cm^2/Hz); soft films deviate.",
        "fit_parameters": {
            "count": len(params),
            "film": [{"key": p.key, "meaning": PARAM_GLOSSARY.get(p.key.split(":", 1)[-1]),
                      "value": round(p.value, 4), "bounds": [p.lo, p.hi]}
                     for p in params if not p.key.split(":", 1)[-1].startswith("__")
                     and not p.overridden],
            "locked_db_verified": sorted(locked),
            "overridden_by_formula_density": [p.key for p in params if p.overridden],
        },
        "glossary": {k: v for k, v in PARAM_GLOSSARY.items()
                     if not k.startswith("__") and any(p.key.endswith(":" + k) for p in params)},
        "build_notes": log[:8],
        "modalfit_build_stack_body": body,      # POST to /api/materials/build_stack to load it
    }


# ── 6. lab_setup_and_troubleshooting ────────────────────────────────────────

def lab_setup_and_troubleshooting(topic="") -> dict:
    return {"ok": True, **kb.lookup(topic)}


# ── 7. explain_error ────────────────────────────────────────────────────────

_STR = re.compile(r"""(?:'([^'\n]{12,})'|"([^"\n]{12,})")""")
_WORD = re.compile(r"[a-z]{3,}")


def explain_error(error_text) -> dict:
    """Find where an error message comes from in the MultiMULES / ModalFit
    source: the string literal that matches best, its function and the code around it."""
    want = set(_WORD.findall(str(error_text).lower()))
    if len(want) < 3:
        return _err("Paste the full error message (at least a few words).")
    roots = [d for d in (config.MULTIMULES_DIR, config.MODALFIT_DIR) if d]
    best = []
    for root in roots:
        for path in root.rglob("*.py"):
            if any(x in path.parts for x in ("_to_delete", "tests", "windows", "__pycache__")):
                continue
            try:
                lines = path.read_text(errors="replace").splitlines()
            except OSError:
                continue
            for i, ln in enumerate(lines):
                for m in _STR.finditer(ln):
                    words = set(_WORD.findall((m.group(1) or m.group(2)).lower()))
                    if len(words) < 3:
                        continue
                    hit = len(words & want)
                    score = max(hit / len(words), hit / len(want)) * min(hit, 8)
                    # long match, or a short message whose words mostly appear in this literal
                    if (hit >= 3 and score >= 2) or (hit >= 2 and hit / len(want) >= 0.5):
                        best.append((score, path, i, lines))
    best.sort(key=lambda t: -t[0])
    seen, out = set(), []
    for score, path, i, lines in best:
        if (path, i // 15) in seen:
            continue
        seen.add((path, i // 15))
        func = next((lines[j].strip() for j in range(i, -1, -1)
                     if lines[j].lstrip().startswith(("def ", "class "))), None)
        out.append({"where": f"{path.name}:{i + 1}", "function": func,
                    "code": "\n".join(lines[max(0, i - 6):i + 5])})
        if len(out) == 2:
            break
    hints = kb.lookup(str(error_text))
    hints.pop("ok", None)
    if not out:
        return {"ok": True, "found_in_code": False, "hints": hints,
                "note": "No matching message in the MultiMULES/ModalFit source."}
    return {"ok": True, "found_in_code": True, "matches": out, "hints": hints}


# ── 8. search_calculated_db / 9. track_insitu_growth (materials_universe.db, read-only) ──

def _universe_db():
    return Path(config.CFG["paths"].get("materials_universe") or os.environ.get("MATERIALS_UNIVERSE_DB")
                or Path.home() / "Desktop/OX/materials_universe.db").expanduser()


_UNIVERSE_HELP = "set paths.materials_universe in config.yaml (or MATERIALS_UNIVERSE_DB) to the materials_universe.db file"


def search_calculated_db(formula, limit=5) -> dict:
    db = _universe_db()
    if not db.is_file():
        return _err(f"calculated database not found at {db}", fix=_UNIVERSE_HELP)
    q = (formula or "").strip()
    if not re.fullmatch(r"[A-Z][A-Za-z0-9-]{0,39}", q):
        return _err("give a reduced formula like AlN or Ga2O3, or an element system like Al-N")
    col = "chemsys" if "-" in q else "formula"
    if col == "chemsys":
        q = "-".join(sorted(q.split("-")))
    limit = max(1, min(int(limit or 5), 20))
    con = sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True)
    try:
        counts = dict(con.execute(f"select source, count(*) from unified_index where {col} = ? group by source", (q,)).fetchall())
        rows = con.execute(f"""select source, source_id, formula, space_group_number, band_gap, e_above_hull,
                                      decomposition_energy_per_atom from unified_index where {col} = ?
                               order by coalesce(e_above_hull, decomposition_energy_per_atom, 9), band_gap is null
                               limit ?""", (q, limit)).fetchall()
        methods = dict(con.execute("select source, method || ', licence ' || licence from data_sources").fetchall())
        eps = con.execute("""select material_id, formula, round(e_total, 2), round(e_electronic, 2), round(band_gap, 2),
                                    round(energy_above_hull, 3) from mp_materials where formula = ? and e_total is not null
                             order by energy_above_hull limit 3""", (q,)).fetchall() if col == "formula" else []
        optics = con.execute("""select substr(page, 6, length(page) - 9), form, temperature_C from optical_pages
                                where formula = ? order by temperature_C is not null, page limit 8""",
                             (q,)).fetchall() if col == "formula" else []
    finally:
        con.close()
    if not counts:
        return _err(f"no calculated records for {q}",
                    fix="use the reduced formula with elements as written by the sources (e.g. AlN, Al2O3), or an element system like Al-N")
    return {"ok": True,
            "summary": f"{sum(counts.values())} calculated records for {q}, from {len(counts)} sources. These are DFT "
                       "calculations, not measurements; PBE-type band gaps are usually below the measured gap. "
                       + _top_sentence(rows[0], methods),
            "records_per_source": counts,
            # whole results only: a cut-off JSON result made qwen2.5:14b answer in Thai, so no empty or repeated fields
            "most_stable_records": [{k: v for k, v in {"source": s_, "id": i, "formula": f if col == "chemsys" else None,
                                                       "space_group": sg, "band_gap_eV": g, "e_above_hull_eV_per_atom": h,
                                                       "gnome_decomposition_eV_per_atom": d}.items() if v is not None}
                                    for s_, i, f, sg, g, h, d in rows],
            "methods": {s_: methods.get(s_) for s_ in dict.fromkeys(r_[0] for r_ in rows)},
            "permittivity_mp": [{"id": i, "eps_total": e, "eps_electronic": ee, "band_gap_eV": g,
                                 "e_above_hull_eV_per_atom": h} for i, f, e, ee, g, h in eps],
            "measured_optical_datasets": [{"key": k, "form": fm, "temperature_C": None if t is None else round(t)}
                                          for k, fm, t in optics],
            "database": str(db)}


def _top_sentence(row, methods):
    src, i, f, _, gap, hull, dec = row
    gap = "unknown" if gap is None else f"{gap:.2f} eV"
    if hull is not None:
        stab = f"{hull:.3f} eV/atom above the convex hull ({'stable: the lowest-energy known phase' if hull <= 1e-3 else 'not the lowest-energy phase'})"
    else:
        stab = "no hull energy" if dec is None else f"GNoME decomposition energy {dec:.3f} eV/atom (negative means stable)"
    return f"Most stable record: {f} {i} from {src} ({methods.get(src, 'method unknown')}), band gap {gap}, {stab}."


def _misfit_rise(t, m):
    """Time of the first misfit above 1 deg after a good fit; a poor start (before growth) is not a warning."""
    low = np.flatnonzero(np.asarray(m) <= 1.0)
    return next((round(float(t[i]), 1) for i in range(low[0] + 1, len(m)) if m[i] > 1.0), None) if len(low) else None


_growth = None


def _growth_module():
    global _growth
    if _growth is None:
        path = _universe_db().parent / "universe" / "growth.py"
        spec = importlib.util.spec_from_file_location("ox_growth", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _growth = mod
    return _growth


def track_insitu_growth(file_path, film, substrate, fit_density=False) -> dict:
    """Fit thickness (and optionally film density) against time from a saved CompleteEASE .SE or .iSE file."""
    path = Path(str(file_path or "")).expanduser()
    if path.suffix.lower() not in (".se", ".ise") or not path.is_file():
        return _err(f"not a readable .SE or .iSE file: {path}", fix="give the full path of a CompleteEASE .SE or .iSE file on this computer")
    if not _universe_db().is_file():
        return _err(f"calculated database not found at {_universe_db()}", fix=_UNIVERSE_HELP)
    G = _growth_module()
    try:
        stack = G.build(film, substrate)
        times = G.ce_convert.read_ce(str(path)).get("time")
        n = 1 if times is None else len(times)
        every = max(1, -(-n // 40))    # shortcut: at most ~40 spectra so a chat answer takes under a minute; use growth.py for every spectrum
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            rows, angle, note = G.track_file(str(path), stack, 2000.0, 200.0 if every > 1 else 50.0, bool(fit_density), every)
    except (Exception, SystemExit) as e:     # growth.py exits with a message for an unknown dataset key
        return _err(f"{type(e).__name__}: {e}", fix="film and substrate are optical dataset keys such as AlN/nk/Beliaev1 and "
                    "Si/nk/Franta-25C; search_calculated_db lists them under measured_optical_datasets")
    t, d, m, f = rows.T
    out = {"ok": True,
           "summary": f"{len(rows)} spectra at {angle:.1f} deg: thickness {d[0]:.0f} to {d[-1]:.0f} A, "
                      f"misfit {m[0]:.2f} to {m[-1]:.2f} deg (largest {m.max():.2f}).",
           "spectra_used": f"{len(rows)} of {n}", "time_note": note,
           "growth_rate_A_per_s": round(float(np.polyfit(t, d, 1)[0]), 4) if len(rows) > 1 else None,
           "misfit_rose_above_1deg_at_s": _misfit_rise(t, m),
           "samples": [{"t_s": round(float(a), 1), "thickness_A": round(float(b), 1), "misfit_deg": round(float(c), 2),
                        **({"void_fraction": round(float(e), 2)} if fit_density else {})}
                       for a, b, c, e in rows[np.linspace(0, len(rows) - 1, min(8, len(rows))).astype(int)]],
           "how_to_read": "Misfit rising means the film no longer matches a single smooth uniform layer of these optics; "
                          "it does not say why. Check against AFM or XRD before calling it film quality."}
    return out


# ── 10. search_catalog / 11. run_scf (same code as agent_core/mcp_server.py; Postgres + Quantum ESPRESSO) ──

def search_catalog(formula, limit=10) -> dict:
    from agent_core import mcp_server as M          # lazy: needs mcp and ase installed
    return {"ok": True, "results": M.search_materials(formula, limit)}


def run_scf(formula="", source="", source_id="", ecutwfc=88, ecutrho=704, kspacing=0.4) -> dict:
    from agent_core import mcp_server as M
    return M.run_scf(formula, source, source_id, ecutwfc, ecutrho, kspacing)


def ask_dft_docs(query) -> dict:
    from agent_core import mcp_server as M
    return M.ask_dft_rag(query)


def recommended_cutoffs(formula, level="normal") -> dict:
    from agent_core import mcp_server as M
    return M.recommended_cutoffs(formula, level)


def _technique(tech):
    def ask(query) -> dict:
        from agent_core import instrument_server as I
        return I._ask(query, tech)
    ask.__name__ = f"ask_{tech.lower()}"
    return ask


ask_se, ask_xrr, ask_nr, ask_qcm = (_technique(t) for t in ("SE", "XRR", "NR", "QCM"))


def validate_instrument_params(check, params=None) -> dict:
    from agent_core import instrument_server as I
    return I.validate_instrument_params(check, params or {})


def run_verified_fit_pipeline(**kw) -> dict:
    from agent_core import pipeline          # imports this module: load on first use
    return pipeline.run_verified_fit_pipeline(**kw)


def find_growth_precedent(film, target_phase=None, substrate=None, substrate_orientation=None, method=None,
                          instrument_id=None, claims="phase,thickness", include_synthetic=False) -> dict:
    """Read-only: documented comparable growth runs, or why there are no supported starting conditions."""
    from agent_core import growth_evidence as GE
    target = {"film": film, "target_phase": target_phase, "substrate": substrate,
              "substrate_orientation": substrate_orientation, "method": method, "instrument_id": instrument_id}
    try:
        full = GE.find_growth_precedent(target, claims, include_synthetic=bool(include_synthetic))
        return {"ok": True, **GE.digest(full), "ui": full}     # the full record stays out of the LLM context
    except GE.EvidenceError as e:
        return _err(e)


# ── registry, schemas, truncation ───────────────────────────────────────────

TOOLS = {f.__name__: f for f in (scan_hardware, guided_sol_calibration, acquire_qcm_sweep,
                                 search_materials_db, build_or_explain_slab_model,
                                 lab_setup_and_troubleshooting, explain_error,
                                 search_calculated_db, track_insitu_growth, search_catalog, run_scf,
                                 ask_dft_docs, recommended_cutoffs, validate_instrument_params,
                                 ask_se, ask_xrr, ask_nr, ask_qcm, run_verified_fit_pipeline,
                                 find_growth_precedent)}

_S, _N, _I = {"type": "string"}, {"type": "number"}, {"type": "integer"}


def _fn(name, desc, props=None, required=()):
    return {"type": "function", "function": {
        "name": name, "description": desc,
        "parameters": {"type": "object", "properties": props or {}, "required": list(required)}}}


SCHEMAS = [
    _fn("scan_hardware", "Find the NanoVNA (USB or ORNL tunnel), firmware, calibration file, CompleteEASE reachability."),
    _fn("guided_sol_calibration", "SOL calibration 4.5-88 MHz, one step per call: start, open, short, load, save, cancel, status. Only run a standard step after the user confirms it is connected.",
        {"step": {"type": "string", "enum": ["status", "start", "open", "short", "load", "save", "cancel"]},
}, ["step"]),
    _fn("acquire_qcm_sweep", "Real NanoVNA QCM sweep of one harmonic window; saves .s1p/.csv/meta and returns f0, D, delta_f, delta_D. 5 MHz crystal: n=1 ~4.95-5.05 MHz, n=3 ~14.85-15.05.",
        {"start_mhz": _N, "stop_mhz": _N, "points": _I},
        ["start_mhz", "stop_mhz"]),
    _fn("search_materials_db", "Search the materials DB by name or formula; shows n,k, SLD, density and missing data.",
        {"query": _S, "technique": {"type": "string", "enum": list(TECHNIQUES)}}, ["query"]),
    _fn("build_or_explain_slab_model", "Build and validate a slab stack from the DB and explain its fit parameters.",
        {"substrate_key": {"type": "string", "description": "DB material (e.g. Silicon) or library key: quartz_at_cut, si_native_oxide, si_bare, glass_bk7, fused_silica, gold_on_glass"},
         "layers_json": {"type": "string", "description": 'JSON list, ambient side first, thickness in nm: [{"material":"Gold","thickness_nm":50}]'}},
        ["substrate_key", "layers_json"]),
    _fn("lab_setup_and_troubleshooting", "Lab help: serial ports (cu vs tty), CH340 drivers, CompleteEASE network/firewall, ORNL SSH tunnel, calibration, QCM, Ollama.",
        {"topic": _S}, ["topic"]),
    _fn("explain_error", "Paste a MultiMULES, nanovna, filexfer, woollam or ModalFit error message; finds the source line that raised it and the code around it, so you can say what it means and how to fix it.",
        {"error_text": _S}, ["error_text"]),
    _fn("search_calculated_db", "Read-only lookup in the 7.6-million-record calculated database (Materials Project, Alexandria, GNoME, JARVIS): band gap, stability, permittivity and the measured optical datasets for one formula or element system.",
        {"formula": {"type": "string", "description": "reduced formula like AlN or Ga2O3, or element system like Al-N"}}, ["formula"]),
    _fn("track_insitu_growth", "Fit film thickness (and optionally density) against time from a saved CompleteEASE .SE or .iSE ellipsometry file. Read-only; never touches the instrument.",
        {"file_path": _S, "film": {"type": "string", "description": "optical dataset key, e.g. AlN/nk/Beliaev1"},
         "substrate": {"type": "string", "description": "optical dataset key, e.g. Si/nk/Franta-25C"},
         "fit_density": {"type": "boolean", "description": "also fit the fraction of empty space in the film"}},
        ["file_path", "film", "substrate"]),
    _fn("search_catalog", "Find a formula (any element order) in the CNMS catalog: lab DB, energies computed here with run_scf, 1.35M oxide structures and 7.6M calculated entries.",
        {"formula": _S, "limit": _I}, ["formula"]),
    _fn("run_scf", "Run a Quantum ESPRESSO SCF (PBE, PseudoDojo) and return the total energy. Give the formula, and ecutwfc/ecutrho from recommended_cutoffs if the user wants recommended cutoffs; the tool picks the most stable Materials Project structure and says which. Only give source and source_id if the user named one. Small cells only; takes seconds to minutes. Results are stored; a repeat request returns the stored result (cached).",
        {"formula": _S, "source": _S, "source_id": _S, "ecutwfc": _N, "ecutrho": _N}, ["formula"]),
    _fn("recommended_cutoffs", "PseudoDojo cutoff hints for a formula: ecutwfc and ecutrho in Ry to pass to run_scf. level: low, normal (default) or high.",
        {"formula": _S, "level": _S}, ["formula"]),
    *(_fn(f"ask_{t.lower()}", f"Ask the {t} expert ({about}): cited answers from the {t} manuals and SOPs plus {t} physics checks. Quote its citations.",
          {"query": _S}, ["query"]) for t, about in (
        ("SE", "spectroscopic ellipsometry"), ("XRR", "X-ray reflectivity"),
        ("NR", "neutron reflectometry"), ("QCM", "quartz crystal microbalance"))),
    _fn("run_verified_fit_pipeline", "Build a stack, load it into ModalFit, fit it and audit the physics in one step: "
        "synthetic forward-and-recover fit (proves model and solver), NaN/conditioning/degeneracy/energy checks, "
        "QCM Sauerbrey/Kanazawa references, k>=0, mass balance and the technique experts' opinions. If ModalFit has "
        "measured data loaded, the real fit then starts in ModalFit. Takes up to a few minutes.",
        {"substrate_key": {"type": "string", "description": "DB material (e.g. Silicon) or library key: quartz_at_cut, si_native_oxide, si_bare, glass_bk7, fused_silica, gold_on_glass"},
         "layers_json": {"type": "string", "description": 'JSON list, ambient side first, thickness in nm: [{"material":"SiO2","thickness_nm":100}]. Optional per layer: n, k, density_kg_m3 (e.g. from DFT) or universe_page (optical dataset like AlN/nk/Beliaev1)'},
         "techniques": {"type": "string", "description": "comma list from SE, XRR, NR, QCM (default SE)"},
         "algorithm": {"type": "string", "enum": ["L-BFGS-B", "DREAM (emcee)"]},
         "fit_params": {"type": "string", "description": "comma list of parameter keys to fit, e.g. SiO2:thick,SiO2:rough; default every layer thickness"}},
        ["substrate_key", "layers_json"]),
    _fn("find_growth_precedent", "Documented growth runs of a film in a comparable context (same phase, substrate, "
        "substrate orientation and method), what each demonstrated and with which measurement, failed runs, and the "
        "evidence still missing. Never a recipe or process window; application FOM is NOT_SCORED. Read-only.",
        {"film": _S, "target_phase": _S, "substrate": _S, "substrate_orientation": {"type": "string", "description": "e.g. 111 or (0001)"},
         "method": {"type": "string", "description": "e.g. PLD, MBE, reactive sputtering"}, "instrument_id": _S,
         "claims": {"type": "string", "description": "comma list from thickness, phase, orientation, crystal_quality, composition, surface_roughness (default phase,thickness)"},
         "include_synthetic": {"type": "boolean", "description": "only when the user asks for synthetic or demo records"}},
        ["film"]),
    _fn("ask_dft_docs", "Search the Quantum ESPRESSO pw.x input reference and PseudoDojo cutoff hints per element. Returns cited excerpts; quote them.",
        {"query": _S}, ["query"]),
    _fn("validate_instrument_params", "Check measurement numbers before use. check: specular_q (angle_deg, convention theta|2theta, wavelength_angstrom), qcm_sauerbrey (delta_f_hz, delta_f_kind, overtone, baseline, medium, film, dissipation, calibration), nr_data, xrr_ras, se_psi_delta. Missing inputs are listed, never guessed.",
        {"check": _S, "params": {"type": "object"}}, ["check", "params"]),
]


def run_tool(name, args) -> dict:
    fn = TOOLS.get(name)
    if fn is None:
        return _err(f"unknown tool {name!r}")
    if isinstance(args, str):
        try:
            args = json.loads(args or "{}")
        except ValueError:
            return _err(f"arguments for {name} were not valid JSON")
    try:
        return fn(**{k: v for k, v in (args or {}).items() if v is not None})
    except TypeError as e:
        return _err(f"bad arguments for {name}: {e}")
    except Exception as e:          # a tool bug must not kill the chat
        return _err(f"{name} failed: {type(e).__name__}: {e}")


def _shrink(x, depth=0):
    if isinstance(x, dict):
        return {k: _shrink(v, depth + 1) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        head = [_shrink(v, depth + 1) for v in x[:8]]
        return head + ([f"...(+{len(x) - 8} more)"] if len(x) > 8 else [])
    if isinstance(x, str) and len(x) > 600:
        return x[:600] + "...(truncated)"
    if isinstance(x, (np.floating, float)):
        return None if not math.isfinite(float(x)) else float(f"{float(x):.6g}")
    if isinstance(x, np.integer):
        return int(x)
    if isinstance(x, (np.bool_,)):
        return bool(x)
    return x


def compact(result, limit=None) -> str:
    """Tool result -> short JSON for the LLM context."""
    limit = limit or config.CFG["llm"]["tool_result_chars"]
    if isinstance(result, dict) and "ui" in result:          # front-end payload (a whole model): not for the LLM
        result = {k: v for k, v in result.items() if k != "ui"}
    s = json.dumps(_shrink(result), separators=(",", ":"), default=str)
    return s if len(s) <= limit else s[:limit] + '..."(truncated)"'
