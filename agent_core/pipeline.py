"""run_verified_fit_pipeline: build -> load -> fit -> physics audit, as one agent tool.

The tool runs inside the chat request and cannot see the measured data loaded in the browser session, so it
always proves the model and solver on synthetic data made from the target stack (forward-and-recover). The chat
front end (modalfit_chat/static/js/chat.js) then loads the stack into ModalFit's panels and, if a technique there
has measured data, starts the real fit with the same free parameters.
"""
import copy
import json
import math
import shutil
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, wait

import numpy as np

from . import tools as T

P, MS = T.P, T.MS

FIT_TECHS = ("SE", "XRR", "NR", "QCM")
EXPERTS = {"SE": T.ask_se, "XRR": T.ask_xrr, "NR": T.ask_nr, "QCM": T.ask_qcm}
SETTINGS = {"SE": {"aoi": 70.0}, "XRR": {"wavelength_A": 1.5406}, "NR": {"wavelength_A": 4.75},
            "QCM": {"f_fund": 5e6, "overtones": [1, 3, 5]}}
OVERRIDE_KEYS = ("n", "k", "density_kg_m3", "universe_page")
Z_Q = 8.80e6                 # AT-cut quartz acoustic impedance, kg m^-2 s^-1 (physics.py default)
KAPPA_MAX, CORR_MAX = 1e6, 0.95


def _check(name, ok, detail, value=None):
    return {"check": name, "ok": None if ok is None else bool(ok), "value": value, "detail": detail}


def _f(x, digits=4):
    return None if x is None or not math.isfinite(float(x)) else float(f"{float(x):.{digits}g}")


# ── 1. build & validate ─────────────────────────────────────────────────────

def _validate_layers(layers):
    """Thickness > 0 and physical overrides; returns an error string or None."""
    for i, lay in enumerate(layers, 1):
        if not isinstance(lay, dict) or not (lay.get("material") or lay.get("universe_page")):
            return f"layer {i}: needs material (and optionally n, k, density_kg_m3 or universe_page)"
        d = lay.get("thickness_a", None if lay.get("thickness_nm") is None else float(lay["thickness_nm"]) * 10)
        if d is None or not float(d) > 0:
            return f"layer {i} ({lay.get('material')}): thickness must be > 0, got {d!r}"
        if lay.get("n") is not None and not 0 < float(lay["n"]) < 10:
            return f"layer {i}: n must be between 0 and 10, got {lay['n']}"
        if lay.get("k") is not None and not 0 <= float(lay["k"]) < 20:
            return f"layer {i}: k must be >= 0 (a passive film absorbs, it cannot amplify), got {lay['k']}"
        if lay.get("density_kg_m3") is not None and not 50 <= float(lay["density_kg_m3"]) <= 25000:
            return f"layer {i}: density_kg_m3 must be 50-25000, got {lay['density_kg_m3']}"
    return None


def _apply_overrides(model, overrides):
    """Custom (e.g. DFT) n, k, density, or a materials_universe.db optical dataset, onto the built layers."""
    notes = []
    layer_entries = [e for e in model["stack"] if e.get("role") == "layer"]
    for e, ov in zip(layer_entries, overrides):
        if ov.get("universe_page"):
            e["optical"] = T._growth_module().layer(ov["universe_page"], "layer")["optical"]
            notes.append(f"{e.get('label')}: n,k from materials_universe.db {ov['universe_page']}")
        if ov.get("n") is not None or ov.get("k") is not None:
            e["optical"] = {"model": "scalar", "params": {"n": float(ov.get("n") or 1.0), "k": float(ov.get("k") or 0.0)}}
            notes.append(f"{e.get('label')}: n,k overridden to constant {ov.get('n')}, {ov.get('k')}")
        if ov.get("density_kg_m3") is not None:
            rho = float(ov["density_kg_m3"])
            e.setdefault("viscoelastic", {})["density"] = {"value": rho, "min": 0.5 * rho, "max": 1.5 * rho}
            notes.append(f"{e.get('label')}: density overridden to {rho:g} kg/m3")
    return notes


def build_model(substrate_key, layers):
    """-> (summary from build_or_explain_slab_model, ModalFit model dict with n,k inlined, stack, notes) or error dict."""
    overrides = [{k: lay.pop(k) for k in OVERRIDE_KEYS if k in lay} for lay in layers]
    for lay, ov in zip(layers, overrides):
        if not lay.get("material") and ov.get("universe_page"):
            lay["material"] = ov["universe_page"].split("/")[0]       # formula, for density and SLD
    summary = T.build_or_explain_slab_model(substrate_key, copy.deepcopy(layers))
    if not summary.get("ok"):
        return summary
    tmp = tempfile.mkdtemp(prefix="pipeline_")
    try:
        model, _ = MS.build_stack(summary["modalfit_build_stack_body"], tmp)
        MS.adapt_stack(model, json_dir=tmp)           # inline tabulated n,k: the model works without tmp
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    for e in model["stack"]:
        e.pop("_json_dir", None)
    notes = _apply_overrides(model, overrides)
    stack, _ = P.normalize_stack(copy.deepcopy(model))
    key = (stack[-1] if stack else {}).get("substrate_library")
    if key and not stack[-1].get("is_substrate_support"):
        stack = P.apply_substrate(stack, key)          # as server._expand_library_substrate does
    return summary, model, stack, notes


def _nk_range(stack):
    """Wavelengths every tabulated material covers, within 300-1000 nm."""
    lo, hi = 300.0, 1000.0
    for e in stack:
        data = ((e.get("optical") or {}).get("params") or {}).get("data") or {}
        if data.get("wavelength_nm"):
            lo, hi = max(lo, min(data["wavelength_nm"])), min(hi, max(data["wavelength_nm"]))
    return lo, hi


def physical_bounds(stack):
    """n > 0 and k >= 0 everywhere on the SE grid, for every entry with optics."""
    lo, hi = _nk_range(stack)
    if lo >= hi:
        return [_check("nk_range", False, f"the materials' n,k tables share no wavelengths in 300-1000 nm")]
    wl = np.linspace(lo, hi, 141)
    out = []
    for e in stack:
        if not e.get("optical"):
            continue
        nk = P.get_nk(e, wl)
        bad_n, bad_k = int(np.sum(nk.real <= 0)), int(np.sum(nk.imag < 0))
        out.append(_check(f"nk_physical:{e.get('label')}", bad_n == 0 and bad_k == 0,
                          f"n>0 and k>=0 on {lo:.0f}-{hi:.0f} nm: {bad_n} points with n<=0, {bad_k} with k<0"
                          + ("" if not bad_k else ". k<0 means gain: not a passive film; small negative k is "
                             "often measurement noise in tabulated data"),
                          {"min_n": _f(nk.real.min()), "min_k": _f(nk.imag.min())}))
    return out


# ── 3. synthetic data, fit, health checks ───────────────────────────────────

def synthetic_data(stack, tech, rng):
    """Forward model of the target stack with realistic noise, in FitEngine's exp_data layout."""
    if tech == "SE":
        lo, hi = _nk_range(stack)
        wl = np.linspace(lo, hi, 141)
        psi, delta = P.compute_se(stack, wl, aoi_deg=SETTINGS["SE"]["aoi"])
        n = len(wl)
        return (wl, psi + rng.normal(0, 0.05, n), np.full(n, 0.05),
                wl, delta + rng.normal(0, 0.1, n), np.full(n, 0.1))
    if tech in ("XRR", "NR"):
        if tech == "XRR":
            Q = np.linspace(0.015, 0.25, 200)
            R = P.compute_xrr(stack, Q, wavelength_A=1.5406, sample_length=10.0, beam_height=0.05,
                              xrr_meta={}, scale=1.0, dtheta_deg=0.03, bkg=1e-9)
            rel = 0.03
        else:
            Q = np.linspace(0.01, 0.2, 150)
            R = P.compute_nr(stack, Q, wavelength_A=4.75, sample_length=10.0, beam_height=0.05,
                             scale=1.0, dq_percent=5.0, bkg=1e-7)
            rel = 0.05
        return (Q, R * (1 + rng.normal(0, rel, len(Q))), rel * R, None)
    if tech == "QCM":
        res = P.compute_qcm(stack, f_fund=SETTINGS["QCM"]["f_fund"], overtones=SETTINGS["QCM"]["overtones"])
        out = {}
        for n, r in res.items():
            s = 0.005 * np.max(r["G"])
            out[n] = (r["f"], r["G"] + rng.normal(0, s, len(r["f"])), r["B"] + rng.normal(0, s, len(r["f"])))
        return out
    raise ValueError(f"no synthetic generator for {tech}")


def _jacobian(fun, x, lo, hi):
    J = []
    for i in range(len(x)):
        h = 1e-6 * max(abs(x[i]), hi[i] - lo[i], 1e-12)
        xp, xm = x.copy(), x.copy()
        xp[i], xm[i] = min(x[i] + h, hi[i]), max(x[i] - h, lo[i])
        J.append((fun(xp) - fun(xm)) / (xp[i] - xm[i]))
    return np.array(J).T


def solver_health(engine, residuals, x, specs):
    """NaN/Inf, Jacobian conditioning, parameter correlations and bounds. -> (checks, sigma, chi2_red)."""
    lo = np.array([s.lo for s in specs])
    hi = np.array([s.hi for s in specs])
    r = residuals(x)
    n_bad = int(np.sum(~np.isfinite(r)))
    n_fail = int(np.sum(np.abs(r[np.isfinite(r)]) >= 1e6))      # FitEngine writes 1e6 when a forward model raises
    chi2 = float(np.sum(r[np.isfinite(r)] ** 2) / max(len(r) - len(x), 1))
    checks = [_check("residuals_finite", n_bad == 0 and n_fail == 0,
                     f"{n_bad} NaN/Inf residuals, {n_fail} from a forward model that failed", n_bad + n_fail)]
    J = _jacobian(residuals, x, lo, hi)
    norms = np.linalg.norm(J, axis=0)
    dead = [specs[i].key for i in np.flatnonzero(norms == 0)]
    Jn = J / np.where(norms == 0, 1, norms)               # equilibrated: conditioning without unit effects
    kappa = float(np.linalg.cond(Jn)) if not dead else math.inf
    checks.append(_check("jacobian_condition", kappa < KAPPA_MAX,
                         f"kappa(J) with unit-normalised columns = {kappa:.3g} (limit {KAPPA_MAX:g})"
                         + (f"; no sensitivity at all to {dead}" if dead else ""), _f(kappa)))
    cov = np.linalg.pinv(J.T @ J) * chi2
    sigma = np.sqrt(np.clip(np.diag(cov), 0, None))
    corr = cov / np.outer(np.where(sigma == 0, 1, sigma), np.where(sigma == 0, 1, sigma))
    pairs = [{"a": specs[i].key, "b": specs[j].key, "r": _f(corr[i, j], 3)}
             for i in range(len(x)) for j in range(i + 1, len(x)) if abs(corr[i, j]) > CORR_MAX]
    checks.append(_check("parameter_degeneracy", not pairs,
                         f"pairs with |r| > {CORR_MAX}: these cannot be told apart by this data "
                         "(e.g. n and d of an ultrathin film); fix one or add a technique" if pairs
                         else f"no parameter pair with |r| > {CORR_MAX}", pairs))
    at = [s.key for s, v in zip(specs, x) if min(v - s.lo, s.hi - v) <= 1e-6 * max(s.hi - s.lo, 1e-12)]
    checks.append(_check("parameters_off_bounds", not at,
                         f"at a bound (the fit wanted to go further): {at}" if at else "no parameter at a bound", at))
    return checks, sigma, chi2


def energy_conservation(stack, techs, exp):
    out = []
    for t in techs:
        if t == "XRR":
            R = P.compute_xrr(stack, exp[t][0], wavelength_A=1.5406, xrr_meta={}, bkg=1e-9)
        elif t == "NR":
            R = P.compute_nr(stack, exp[t][0], wavelength_A=4.75, bkg=1e-7)
        elif t == "SE":
            psi, _ = P.compute_se(stack, exp[t][0], aoi_deg=SETTINGS["SE"]["aoi"])
            out.append(_check("energy:SE", bool(np.all((psi >= 0) & (psi <= 90))),
                              f"Psi within 0-90 deg (|rp/rs| finite): {psi.min():.3g}-{psi.max():.3g}"))
            continue
        else:
            G = [P.qcm_curve(r, r["f"])[0] for r in P.compute_qcm(stack, overtones=SETTINGS["QCM"]["overtones"]).values()]
            gmin = float(min(g.min() for g in G))
            out.append(_check("energy:QCM", gmin > 0, f"conductance G > 0 (the load absorbs, never supplies, power): "
                                                      f"min G = {gmin:.3g} S"))
            continue
        out.append(_check(f"energy:{t}", bool(np.all((R >= 0) & (R <= 1 + 1e-6))),
                          f"0 <= R <= 1 (no more reflected than incident): {R.min():.3g}-{R.max():.3g}"))
    return out


def qcm_reference():
    """compute_qcm against closed forms: Sauerbrey (100 A at 1000 kg/m3) and Kanazawa (water), 5 MHz, n=1."""
    f0 = 5e6
    amb = lambda rho, eta: {"role": "ambient", "viscoelastic": {"density": {"value": rho}, "viscosity": {"value": eta}}}
    sub = {"role": "substrate", "qcm_substrate": {"density": 2648.0, "impedance": Z_Q}}
    film = {"role": "layer", "structural": {"thickness": {"value": 100.0}}, "viscoelastic": {"density": {"value": 1000.0}}}
    f = lambda st: P.compute_qcm(st, f_fund=f0, overtones=[1])[1]["f0"]
    vac = f([amb(1e-9, 1e-12), sub])
    got_s, got_k = f([amb(1e-9, 1e-12), film, sub]) - vac, f([amb(998.0, 1.0e-3), sub]) - vac
    want_s = -2 * f0 ** 2 * (1000.0 * 100e-10) / Z_Q                     # -56.8 Hz (-56.5 with 17.7 ng/cm2/Hz)
    want_k = -f0 ** 1.5 * math.sqrt(998.0 * 1.0e-3 / math.pi) / Z_Q         # -715 Hz
    return [_check(name, abs(got - want) <= 0.02 * abs(want),
                   f"compute_qcm {got:.1f} Hz vs closed form {want:.1f} Hz (2% tolerance)", _f(got))
            for name, got, want in (("qcm_sauerbrey_reference", got_s, want_s),
                                    ("qcm_kanazawa_reference", got_k, want_k))]


def run_fit(stack, techs, fit_keys, algorithm, seed, timeout_s):
    rng = np.random.default_rng(seed)
    try:
        exp = {t: synthetic_data(stack, t, rng) for t in techs}
    except P.ModelInputError as e:
        return {"error": f"{e}. XRR/NR need a substrate with formula and density (e.g. Silicon); library "
                         "substrates like quartz_at_cut carry optics only. QCM works on any substrate."}
    params = P.extract_params(stack)
    by_key = {p.key: p for p in params}
    keys = fit_keys or [p.key for p in params if p.key.endswith(":thick") and not p.locked
                        and not p.key.startswith("__") and p.hi > p.lo and p.value > 0]
    missing = [k for k in keys if k not in by_key]
    if missing or not keys:
        return {"error": f"unknown fit parameters {missing}; choose from {sorted(by_key)[:40]}" if missing
                else "no free parameters: the stack has no layer thickness to fit"}
    true = {k: by_key[k].value for k in keys}
    for k in keys:                       # perturb the start by +-15% so the solver must recover the truth
        p = by_key[k]
        p.vary = True
        p.value = float(np.clip(p.value * (1 + rng.choice([-1, 1]) * 0.15), p.lo, p.hi))
    start = {k: by_key[k].value for k in keys}
    log = []
    engine = P.FitEngine(stack, exp, {t: True for t in techs}, params, callback=log.append,
                         se_settings=SETTINGS["SE"], xrr_settings=SETTINGS["XRR"],
                         nr_settings=SETTINGS["NR"], qcm_settings=SETTINGS["QCM"])
    residuals, deadline = engine.residuals, time.monotonic() + timeout_s

    def guarded(x):
        if time.monotonic() > deadline:
            raise TimeoutError(f"fit stopped after {timeout_s} s")
        return residuals(x)
    engine.residuals = guarded
    t0 = time.monotonic()
    try:
        engine.run(algorithm=algorithm, n_steps=300)
    except TimeoutError as e:
        return {"error": str(e), "log": log[-5:]}
    finally:
        engine.residuals = residuals
    specs = engine.vary_specs
    x = np.array([s.value for s in specs])
    health, sigma, chi2 = solver_health(engine, residuals, x, specs)
    best = P._apply_vary_params(stack, {s.key: s.value for s in specs})
    health += energy_conservation(best, techs, exp)
    rows, recovered = [], True
    for s, sg in zip(specs, sigma):
        err = s.value - true[s.key]
        ok = bool(abs(err) <= max(3 * sg, 0.02 * abs(true[s.key])))
        recovered &= ok
        rows.append({"key": s.key, "true": _f(true[s.key]), "start": _f(start[s.key]), "fit": _f(s.value, 6),
                     "sigma": _f(sg, 3), "error": _f(err, 3), "recovered": ok})
    health.append(_check("forward_and_recover", recovered,
                         "every parameter back within max(3 sigma, 2%) of its true value from a +-15% start"))
    return {"techniques": list(techs), "algorithm": algorithm, "chi2_red": _f(chi2), "seconds": round(time.monotonic() - t0, 1),
            "parameters": rows, "health": health, "best_stack": best, "keys": keys}


# ── 4. physics audit ────────────────────────────────────────────────────────

def _layers(stack):
    return [e for e in stack if e.get("role") == "layer" and not e.get("is_substrate_support")]


def physics_audit(stack, techs, fit, ask_experts, expert_timeout_s):
    checks = physical_bounds(stack)          # k >= 0: passivity, necessary for a causal (Kramers-Kronig) medium
    for c in checks:
        c["detail"] += ". k >= 0 is passivity: necessary for Kramers-Kronig consistency, not a full KK test"
    rough = [(e.get("label"), P._layer_roughness_A(e)) for e in _layers(stack)]
    rough = [(lab, s) for lab, s in rough if s and s > 0]
    checks.append(_check("roughness_ema_scaling", None,
                         "; ".join(f"{lab}: Nevot-Croce sigma {s:.3g} A -> an SE Bruggeman 50% roughness layer "
                                   f"would be about 2 sigma = {2 * s:.3g} A" for lab, s in rough)
                         or "no interface roughness in the model; nothing to compare with an SE EMA layer"))
    dry = sum(P._layer_density(e) * P._layer_thickness_A(e) * 1e-10 for e in _layers(stack))   # kg/m2
    if "QCM" in techs:
        bare = [e for e in stack if e.get("role") != "layer" or e.get("is_substrate_support")]
        f0 = SETTINGS["QCM"]["f_fund"]
        df = P.compute_qcm(stack, f_fund=f0, overtones=[1])[1]["f0"] - P.compute_qcm(bare, f_fund=f0, overtones=[1])[1]["f0"]
        wet = -df * Z_Q / (2 * f0 ** 2)                                  # Sauerbrey-equivalent areal mass
        checks.append(_check("dry_mass_le_wet_mass", dry <= 1.05 * wet,
                             f"optical/XRR mass {dry * 1e8:.4g} ng/cm2 vs QCM {wet * 1e8:.4g} ng/cm2 (5% tolerance). "
                             "Only a real test with a liquid ambient or a hydrated film; in air they should agree",
                             {"ratio_dry_over_wet": _f(dry / wet) if wet else None}))
    else:
        checks.append(_check("dry_mass_le_wet_mass", None, "QCM not in this fit; nothing to compare"))
    experts = {}
    if ask_experts:
        desc = " / ".join(f"{e.get('label')} {P._layer_thickness_A(e) / 10:.4g} nm" for e in _layers(stack))
        fitted = "; ".join(f"{r['key']} = {r['fit']} +- {r['sigma']}" for r in fit["parameters"])
        pool = ThreadPoolExecutor(max_workers=len(techs))     # no "with": its exit would wait past the timeout
        futures = {t: pool.submit(EXPERTS[t],
                                  f"A {t} fit of the stack {desc} (ambient first) converged with reduced chi2 "
                                  f"{fit['chi2_red']}: {fitted}. Is each fitted value physically reasonable for "
                                  f"these materials, and what should be checked before trusting it?"[:2000])
                   for t in techs}
        wait(futures.values(), timeout=expert_timeout_s)
        for t, fu in futures.items():
            if not fu.done():
                experts[t] = {"state": "timeout", "note": f"no answer within {expert_timeout_s} s"}
                continue
            try:
                r = fu.result()
            except Exception as e:
                r = {"ok": False, "error": f"{type(e).__name__}: {e}"}
            if r.get("ok") is False:
                experts[t] = {"state": "error", "note": r.get("error")}
                continue
            answer = [a.get("text", a) if isinstance(a, dict) else a for a in r.get("answer", [])]
            experts[t] = {"state": r.get("state"), "answer": answer[:3],
                          "citations": sorted({f"{c.get('title')} {c.get('locator') or ''}".strip()
                                               for c in r.get("citations", [])})[:3]}
        pool.shutdown(wait=False, cancel_futures=True)
    return {"passed": all(c["ok"] is not False for c in checks), "checks": checks, "experts": experts,
            "experts_not_available": ["SPR (no ask_spr expert exists yet)"]}


# ── the tool ────────────────────────────────────────────────────────────────

def run_verified_fit_pipeline(substrate_key, layers_json, techniques="SE", algorithm="L-BFGS-B",
                              fit_params=None, seed=0, ask_experts=True, fit_timeout_s=120,
                              expert_timeout_s=300) -> dict:
    try:
        layers = json.loads(layers_json) if isinstance(layers_json, str) else copy.deepcopy(layers_json)
    except ValueError as e:
        return T._err(f"layers_json is not valid JSON: {e}")
    layers = [layers] if isinstance(layers, dict) else layers
    if not isinstance(layers, list) or not layers:
        return T._err("layers_json must be a non-empty list of layers, ambient side first")
    techs = [t.strip().upper() for t in (techniques.split(",") if isinstance(techniques, str) else techniques)]
    bad = [t for t in techs if t not in FIT_TECHS]
    if bad or not techs:
        return T._err(f"techniques must be from {list(FIT_TECHS)}, got {bad or techniques!r}"
                      + ("; SPR needs a prism stack and is not in this pipeline yet" if "SPR" in bad else ""))
    if algorithm not in P.FitEngine.ALGORITHMS:
        return T._err(f"algorithm must be one of {P.FitEngine.ALGORITHMS}")
    err = _validate_layers(layers)
    if err:
        return T._err(err)
    if isinstance(fit_params, str):
        fit_params = [k.strip() for k in fit_params.split(",") if k.strip()]
    built = build_model(substrate_key, layers)
    if isinstance(built, dict):
        return built
    summary, model, stack, notes = built
    bounds = physical_bounds(stack)
    if any(c["ok"] is False for c in bounds):
        return T._err("the stack is not physical; nothing was fitted", checks=bounds, stack=summary["stack"])
    fit = run_fit(stack, techs, fit_params, algorithm, int(seed), float(fit_timeout_s))
    if "error" in fit:
        return T._err(f"fit failed: {fit['error']}", stack=summary["stack"])
    fit["health"] = qcm_reference() + fit["health"]
    audit = physics_audit(fit.pop("best_stack"), techs, fit, ask_experts, float(expert_timeout_s))
    failed = [c["check"] for c in fit["health"] + audit["checks"] if c["ok"] is False]
    keys = fit.pop("keys")
    worst = max((abs(r["error"] or 0) / abs(r["true"] or 1) for r in fit["parameters"]), default=0)
    checks = fit.pop("health") + audit.pop("checks")
    report = {"fit": fit, "checks": checks, "experts": audit["experts"]}
    return {
        "ok": True,
        "summary": (f"Synthetic {'+'.join(techs)} forward-and-recover with {algorithm}: {len(keys)} parameters, "
                    f"reduced chi2 {fit['chi2_red']}, worst parameter error {100 * worst:.2g}%. "
                    + (f"FAILED checks: {', '.join(failed)}." if failed else "All solver and physics checks passed.")
                    + " The stack is being loaded into ModalFit; if a panel has measured data the real fit starts there."),
        "parameters": fit["parameters"],
        "failed_checks": [c for c in checks if c["ok"] is False],
        "notes": [f"{c['check']}: {c['detail']}" for c in checks if c["ok"] is None],
        "passed_checks": [c["check"] for c in checks if c["ok"]],
        "experts": audit["experts"],
        "not_covered": audit["experts_not_available"],
        "build_notes": (notes + summary.get("build_notes", []))[:4],
        # chat.js: loads the model, and keeps the full report in the chat history for "why" questions; never sent to the LLM
        "ui": {"action": "load_stack", "model": model, "vary": keys, "techniques": techs, "report": report},
    }
