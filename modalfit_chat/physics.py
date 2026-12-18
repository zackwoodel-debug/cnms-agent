"""
physics.py
==========
Forward models, chi-squared, parameter extraction, and the fitting engine
for SE, XRR, NR, and QCM. Adapted from the reference implementation in
fitter_debug.py (HTIC Spectroscopic Data Management).

This module is UI-agnostic: it operates purely on slab-model stacks
(lists of layer dicts) and numpy arrays, so it can be driven by a Flask
API, a CLI, or a notebook.
"""

import copy
import json
import os
import re
from pathlib import Path

import numpy as np
from scipy import optimize
from scipy.interpolate import interp1d
from scipy.ndimage import gaussian_filter1d

try:
    from refellips.dispersion import RI as RE_RI
    from refellips.reflect_modelSE import ReflectModelSE as RE_ModelSE
    from refellips.structureSE import SlabSE as RE_Slab
    _HAS_REFELLIPS = True
except ImportError:
    _HAS_REFELLIPS = False

try:
    from refnx.reflect import SLD, MaterialSLD, Structure, ReflectModel
    from refnx.util import angle
    try:
        from refnx.reflect import ReflectModelTL, Footprint
        _HAS_REFNX_TL = True
    except ImportError:
        _HAS_REFNX_TL = False
    _HAS_REFNX = True
except ImportError:
    _HAS_REFNX = False
    _HAS_REFNX_TL = False

try:
    import emcee
    _HAS_EMCEE = True
except ImportError:
    _HAS_EMCEE = False


HC_EV_NM = 1239.84193
SARK_R1_DEFAULT = 6.9
SARK_C0_DEFAULT = 56.8e-12
TECHNIQUES = ["SE", "SPR", "QCM", "XRR", "NR"]


class ModelInputError(ValueError):
    """Raised when a slab model is missing data required for a prediction."""


# ═══════════════════════════════════════════════════════════════════════════
# 0. SMALL HELPERS
# ═══════════════════════════════════════════════════════════════════════════

def _pv(p):
    if isinstance(p, dict):
        return p.get("value")
    return p


def _range_mask(arr, lo, hi):
    """Boolean mask selecting arr values within [lo, hi]. None on either
    bound means unbounded on that side, so omitting both fit_*_min/max
    settings is equivalent to fitting the full dataset (today's default
    behavior is preserved when no fit range is configured)."""
    arr = np.asarray(arr, dtype=float)
    mask = np.ones(arr.shape, dtype=bool)
    if lo is not None:
        mask &= arr >= float(lo)
    if hi is not None:
        mask &= arr <= float(hi)
    return mask


def _pbounds(p):
    if isinstance(p, dict):
        return p.get("value"), p.get("min"), p.get("max")
    return p, None, None


def _layer_thickness_A(entry):
    st = entry.get("structural", {}) or {}
    val = _pv(st.get("thickness", {}))
    return float(val) if val is not None else 0.0


def _layer_roughness_A(entry):
    st = entry.get("structural", {}) or {}
    val = _pv(st.get("roughness", {}))
    return float(val) if val is not None else 0.0


def _layer_density(entry):
    ve = entry.get("viscoelastic", {}) or {}
    rho = _pv(ve.get("density", {}))
    return float(rho) if rho is not None else 1200.0


def _resolve_nk_path(fpath, json_dir=""):
    if not fpath:
        return fpath
    if os.path.isfile(fpath):
        return fpath
    if json_dir:
        c = os.path.join(json_dir, fpath)
        if os.path.isfile(c):
            return c
    return fpath


# ═══════════════════════════════════════════════════════════════════════════
# 1. OPTICAL DISPERSION
# ═══════════════════════════════════════════════════════════════════════════

def nk_scalar(entry, wl_nm):
    params = entry.get("optical", {}).get("params", {})
    n = float(params.get("n") or 1.0)
    k = float(params.get("k") or 0.0)
    return np.full(len(wl_nm), n + 1j * k)


def nk_cauchy(params, wl_nm):
    wl_um = wl_nm / 1000.0
    A = float(_pv(params.get("A", {"value": 1.5})) or 1.5)
    B = float(_pv(params.get("B", {"value": 0.0})) or 0.0)
    C = float(_pv(params.get("C", {"value": 0.0})) or 0.0)
    kA = float(_pv(params.get("k_A", {"value": 0.0})) or 0.0)
    kB = float(_pv(params.get("k_B", {"value": 0.0})) or 0.0)
    n = A + B / wl_um ** 2 + C / wl_um ** 4
    k = kA + kB / wl_um ** 2
    return n + 1j * k


def nk_sellmeier(params, wl_nm):
    wl_um = wl_nm / 1000.0
    lam2 = wl_um ** 2
    n2 = np.ones(len(wl_nm), dtype=complex)
    for term in params.get("terms", []):
        Bv = float(_pv(term.get("B", {"value": 0.0})) or 0.0)
        Cv = float(_pv(term.get("C", {"value": 0.0})) or 0.0)
        denom = lam2 - Cv
        denom = np.where(np.abs(denom) < 1e-12, 1e-12, denom)
        n2 += Bv * lam2 / denom
    return np.sqrt(n2.astype(complex))


def nk_lorentz(params, wl_nm):
    E = HC_EV_NM / wl_nm
    eps_inf = float(params.get("eps_inf") or 1.0)
    eps = np.full(len(wl_nm), eps_inf, dtype=complex)
    for osc in params.get("oscillators", []):
        Av = float(_pv(osc.get("amplitude", {"value": 0.0})) or 0.0)
        E0v = float(_pv(osc.get("resonance_eV", {"value": 1.0})) or 1.0)
        Gv = float(_pv(osc.get("broadening_eV", {"value": 0.1})) or 0.1)
        eps += Av * E0v ** 2 / (E0v ** 2 - E ** 2 - 1j * Gv * E)
    return np.sqrt(eps)


def _tabulated_nk(params, label="<unknown>", json_dir=""):
    """(wl_nm, n, k, where) for a 'Tabulated n,k' optical block.

    Inline data (params["data"] = {wavelength_nm, n, k} -- written by the
    materials database and by materials_service.adapt_stack) wins over the
    file, so a model keeps its optics after export, DataFed push and
    re-load. The wavelength column is returned in nm whatever the source
    used (micron-scale columns are detected below)."""
    inline = params.get("data")
    if isinstance(inline, dict) and inline.get("wavelength_nm"):
        wl_ref = np.asarray(inline["wavelength_nm"], dtype=float)
        n_ref = np.asarray(inline["n"], dtype=float)
        k_raw = inline.get("k")
        k_ref = (np.asarray([0.0 if v is None else v for v in k_raw], dtype=float)
                 if k_raw is not None else np.zeros_like(n_ref))
        if not (len(wl_ref) == len(n_ref) == len(k_ref)) or len(wl_ref) < 2:
            raise ModelInputError(f"Layer '{label}': inline n,k data is malformed.")
        where = "inline n,k data"
    else:
        fpath = params.get("file", "")
        if not fpath:
            raise ModelInputError(
                f"Layer '{label}': optical model is 'Tabulated n,k' but no file path is set.")
        resolved = _resolve_nk_path(fpath, json_dir)
        if not os.path.isfile(resolved):
            raise ModelInputError(f"Layer '{label}': tabulated n,k file not found:\n  {fpath}")
        data = np.loadtxt(resolved, delimiter=",", skiprows=1)
        if data.ndim != 2 or data.shape[1] < 3:
            raise ModelInputError(f"Layer '{label}': n,k file must have >= 3 columns.")
        wl_ref, n_ref, k_ref = data[:, 0], data[:, 1], data[:, 2]
        where = resolved

    # Many public n,k databases (e.g. refractiveindex.info) tabulate
    # wavelength in micrometers, not nanometers. Silently treating a
    # micron-scale column as nm sends every lookup ~1000x outside the
    # file's actual range; interp1d then clamps to the first/last row
    # (e.g. deep-IR values) for EVERY query, producing a wrong-but-flat
    # n,k across the whole probe range with no error at all. Detect this
    # from the column's magnitude: real nm-scale optical data spans
    # roughly 100-3000; micron-scale data spans roughly 0.1-20.
    wl_med = float(np.median(wl_ref))
    if wl_med < 50:
        wl_ref = wl_ref * 1000.0  # um -> nm
    return wl_ref, n_ref, k_ref, where


def nk_tabulated(params, wl_nm, label="<unknown>", json_dir=""):
    wl_ref, n_ref, k_ref, resolved = _tabulated_nk(params, label, json_dir)

    lo, hi = float(wl_ref.min()), float(wl_ref.max())
    wl_nm_arr = np.atleast_1d(wl_nm)
    out_of_range = (wl_nm_arr < lo) | (wl_nm_arr > hi)
    if np.any(out_of_range):
        import warnings
        warnings.warn(
            f"Layer '{label}': requested wavelength(s) "
            f"{wl_nm_arr[out_of_range].tolist()} nm fall outside the "
            f"tabulated n,k file's range [{lo:.1f}, {hi:.1f}] nm "
            f"({resolved}). Values are being extrapolated (clamped to "
            f"the nearest tabulated edge), which is very likely wrong "
            f"-- check the file's wavelength units and coverage.",
            stacklevel=2)

    fn = interp1d(wl_ref, n_ref, kind="linear", bounds_error=False,
                  fill_value=(n_ref[0], n_ref[-1]))
    fk = interp1d(wl_ref, k_ref, kind="linear", bounds_error=False,
                  fill_value=(k_ref[0], k_ref[-1]))
    return fn(wl_nm) + 1j * fk(wl_nm)


def get_nk(entry, wl_nm):
    label = entry.get("label", "<unknown>")
    optical = entry.get("optical", {})
    model = optical.get("model", "scalar")
    params = optical.get("params", {})
    json_dir = entry.get("_json_dir", "")
    if model == "scalar":
        return nk_scalar(entry, wl_nm)
    elif model == "Cauchy":
        return nk_cauchy(params, wl_nm)
    elif model == "Sellmeier":
        return nk_sellmeier(params, wl_nm)
    elif model == "Lorentz":
        return nk_lorentz(params, wl_nm)
    elif model == "Tabulated n,k":
        return nk_tabulated(params, wl_nm, label=label, json_dir=json_dir)
    else:
        n = float(params.get("n") or entry.get("n") or 1.0)
        k = float(params.get("k") or entry.get("k") or 0.0)
        return np.full(len(wl_nm), n + 1j * k)


def _make_refellips_ri(entry, wl_nm):
    optical = entry.get("optical", {}) or {}
    model = optical.get("model", "scalar")
    params = optical.get("params", {}) or {}
    label = entry.get("label", "<unknown>")
    jd = entry.get("_json_dir", "")
    if model == "scalar":
        n_val = float(params.get("n") or entry.get("n") or 1.0)
        k_val = float(params.get("k") or entry.get("k") or 0.0)
        return RE_RI((n_val, k_val))
    if model == "Tabulated n,k":
        try:
            wl_ref_nm, n_col, k_col, _ = _tabulated_nk(params, label, jd)
        except ModelInputError:
            raise
        except Exception as exc:
            raise ModelInputError(f"Layer '{label}': cannot read n,k data: {exc}")
        # refellips' RI takes wavelength in MICRONS. The column used to be
        # passed through unconverted, so nm-scale files (the database's,
        # and nk_tabulated's own convention) were read ~1000x out of range.
        return RE_RI((wl_ref_nm / 1000.0, n_col, k_col))
    nk_arr = get_nk(entry, wl_nm)
    wl_um = wl_nm / 1000.0
    return RE_RI((wl_um, np.real(nk_arr), np.imag(nk_arr)))


# ═══════════════════════════════════════════════════════════════════════════
# 2. SE FORWARD MODEL
# ═══════════════════════════════════════════════════════════════════════════

def compute_se(stack, wl_nm, aoi_deg=70.0, vary_params=None):
    if not _HAS_REFELLIPS:
        raise ImportError("refellips required for SE.  pip install refellips")
    if not _HAS_REFNX:
        raise ImportError("refnx required for SE.  pip install refnx")
    if vary_params:
        stack = _apply_vary_params(stack, vary_params)
    ri_ambient = _make_refellips_ri(stack[0], wl_nm)
    ri_substrate = _make_refellips_ri(stack[-1], wl_nm)
    # A film layer is anything that isn't explicitly ambient/substrate; some
    # model exports omit "role" entirely on interior layers rather than
    # setting it to "layer" -- treat that the same as "layer" (see
    # extract_params for the full explanation of why this matters).
    film_layers = [e for e in stack if e.get("role") not in ("ambient", "substrate")]
    structure = ri_ambient
    for layer in film_layers:
        d_A = _layer_thickness_A(layer)
        rough = _layer_roughness_A(layer)
        ri = _make_refellips_ri(layer, wl_nm)
        st = layer.get("structural", {}) or {}
        slab = RE_Slab(d_A, ri, rough, name=layer.get("label", "layer"))
        t_val, t_min, t_max = _pbounds(st.get("thickness", {}))
        r_val, r_min, r_max = _pbounds(st.get("roughness", {}))
        t_lo = float(t_min) if t_min is not None else max(0.0, d_A * 0.2)
        t_hi = float(t_max) if t_max is not None else d_A * 3.0 + 50.0
        r_lo = float(r_min) if r_min is not None else 0.0
        r_hi = float(r_max) if r_max is not None else 50.0
        slab.thick.setp(vary=True, bounds=(t_lo, t_hi))
        slab.rough.setp(vary=True, bounds=(r_lo, r_hi))
        structure = structure | slab
    structure = structure | ri_substrate
    se_model = RE_ModelSE(structure)
    psi, delta = se_model(np.c_[wl_nm, np.full_like(wl_nm, aoi_deg)])
    return np.asarray(psi, dtype=float), np.asarray(delta, dtype=float) % 360


# ═══════════════════════════════════════════════════════════════════════════
# 3. XRR / NR (shared reflectometry) FORWARD MODEL
# ═══════════════════════════════════════════════════════════════════════════

def _clean_formula(formula: str) -> str:
    """Strip polymer repeat-unit notation, e.g. '(C8H8)n' -> 'C8H8'."""
    cleaned = re.sub(r'\(([^)]+)\)n', r'\1', formula.strip())
    cleaned = re.sub(r'\bn\b', '', cleaned).strip()
    return cleaned


def _get_sld(entry, probe="x-ray"):
    block_key = "neutron" if probe == "neutron" else "xray"
    sc = entry.get(block_key, {}) or {}
    sld_rv = _pv(sc.get("sld_real", {}))
    sld_iv = _pv(sc.get("sld_imag", {}))
    if sld_rv is None:
        return None, None
    return float(sld_rv), float(sld_iv or 0.0)


def _get_molecular(entry):
    mol = entry.get("molecular", {}) or {}
    formula = mol.get("formula") or None
    density = mol.get("density_g_cm3") or mol.get("density") or None
    if density is not None:
        try:
            density = float(density)
        except (TypeError, ValueError):
            density = None
    return formula, density


def _make_xrr_slab(entry, probe, wavelength_A, use_material_sld=True):
    label = entry.get("label", "<unknown>")
    d_A = _layer_thickness_A(entry)
    rough = _layer_roughness_A(entry)

    formula, density_mol = _get_molecular(entry)
    sld_r, sld_i = _get_sld(entry, probe)

    ve = entry.get("viscoelastic", {}) or {}
    rho_ve = _pv(ve.get("density", {}))
    if rho_ve is not None:
        try:
            density = float(rho_ve) / 1000.0  # kg/m3 -> g/cm3
        except (TypeError, ValueError):
            density = density_mol
    else:
        density = density_mol

    if use_material_sld and formula is not None and density is not None:
        if not _HAS_REFNX:
            raise ImportError("refnx required.  pip install refnx")
        formula_clean = _clean_formula(formula)
        try:
            mat = MaterialSLD(formula_clean, density, probe=probe, name=label)
            mat.wavelength = wavelength_A
        except Exception as exc:
            raise ModelInputError(
                f"XRR/NR layer '{label}': MaterialSLD failed for formula "
                f"'{formula_clean}' density={density}: {exc}")
        slab = mat(d_A, rough)
        return slab, mat, True
    elif sld_r is not None:
        if not _HAS_REFNX:
            raise ImportError("refnx required.  pip install refnx")
        sld_obj = SLD(sld_r + (sld_i or 0.0) * 1j, name=label)
        slab = sld_obj(d_A, rough)
        return slab, sld_obj, False
    else:
        block_name = "neutron" if probe == "neutron" else "xray"
        raise ModelInputError(
            f"XRR/NR layer '{label}': needs either molecular.formula + "
            f"molecular.density (for MaterialSLD) or {block_name}.sld_real.")


def _make_xrr_boundary(entry, role, probe, wavelength_A, use_material_sld=True):
    label = entry.get("label", role)
    rough = _layer_roughness_A(entry)
    formula, density = _get_molecular(entry)
    sld_r, sld_i = _get_sld(entry, probe)

    if role == "ambient":
        if use_material_sld and formula and density:
            formula_clean = _clean_formula(formula)
            try:
                mat = MaterialSLD(formula_clean, density, probe=probe, name=label)
                mat.wavelength = wavelength_A
                return mat(0, 0), mat, True
            except Exception:
                pass
        sld_val = sld_r if sld_r is not None else 0.0
        sld_obj = SLD(sld_val, name=label)
        return sld_obj(0, 0), sld_obj, False
    else:  # substrate
        if use_material_sld and formula and density:
            formula_clean = _clean_formula(formula)
            try:
                mat = MaterialSLD(formula_clean, density, probe=probe, name=label)
                mat.wavelength = wavelength_A
                return mat(0, rough), mat, True
            except Exception:
                pass
        if sld_r is not None:
            sld_obj = SLD(sld_r + (sld_i or 0.0) * 1j, name=label)
            return sld_obj(0, rough), sld_obj, False
        block_name = "neutron" if probe == "neutron" else "xray"
        raise ModelInputError(
            f"XRR/NR substrate '{label}': needs molecular.formula + density "
            f"or {block_name}.sld_real.")


def _vp_scale(vary_params, key, default=1.0):
    if not vary_params:
        return default
    val = vary_params.get(key)
    return float(val) if val is not None else default


def unpack_refl(t):
    """(Q, R, R_err, dQ) from an XRR/NR exp_data tuple. Tolerates the older
    3-tuple (no dQ column) so sessions/pickles from before keep working."""
    t = tuple(t)
    return t + (None,) * (4 - len(t))


FWHM_PER_SIGMA = 2.0 * np.sqrt(2.0 * np.log(2.0))


def refl_dq(dQ, settings):
    """A data file's dQ column as FWHM (what refnx expects). ORSO files and
    refl1d use 1-sigma; settings["dq_is_sigma"] says which this file is."""
    if dQ is None:
        return None
    dQ = np.asarray(dQ, dtype=float)
    return dQ * FWHM_PER_SIGMA if (settings or {}).get("dq_is_sigma") else dQ


def dq_from_dtheta(Q_arr, wavelength_A, dtheta_deg):
    """Q-resolution (FWHM, 1/A) for a constant angular resolution dtheta
    (FWHM, degrees) -- the usual situation on a lab X-ray reflectometer:
    dQ = (4 pi / lambda) cos(theta) dtheta, i.e. ~constant in absolute Q,
    so dQ/Q is large at low Q and small at high Q."""
    Q_arr = np.asarray(Q_arr, dtype=float)
    th = np.arcsin(np.clip(Q_arr * wavelength_A / (4 * np.pi), -1.0, 1.0))
    return 4 * np.pi / wavelength_A * np.cos(th) * np.radians(float(dtheta_deg))


def _compute_reflectometry(stack, Q_arr, probe, wavelength_A,
                            vary_params=None, use_material_sld=True,
                            sample_length=10.0, beam_height=0.05,
                            scale=1.0, scale_vp_key="__scale_xrr__",
                            dq=None, dq_percent=5.0,
                            bkg=1e-7, log_bkg_vp_key=None, footprint_vp_key=None):
    """dq: per-point Q resolution, FWHM in 1/A (refnx convention), or None
    for a constant dQ/Q of dq_percent. All-zero dq means no smearing.
    bkg: constant background in R; vary_params[log_bkg_vp_key] (log10 R)
    overrides it when present."""
    if not _HAS_REFNX:
        raise ImportError("refnx required for XRR/NR.  pip install refnx")

    eff_scale = _vp_scale(vary_params, scale_vp_key, default=scale)
    eff_bkg = float(bkg)
    if vary_params and log_bkg_vp_key and vary_params.get(log_bkg_vp_key) is not None:
        eff_bkg = 10.0 ** float(vary_params[log_bkg_vp_key])
    if vary_params:
        stack = _apply_vary_params(stack, vary_params)

    amb_slab, _, _ = _make_xrr_boundary(stack[0], "ambient", probe,
                                        wavelength_A, use_material_sld)

    # Same fix as compute_se / extract_params: treat a missing "role" as an
    # implicit film layer rather than requiring the literal string "layer".
    film_layers = [e for e in stack if e.get("role") not in ("ambient", "substrate")]
    film_slabs = []
    for entry in film_layers:
        slab, sld_obj, used_mat = _make_xrr_slab(entry, probe, wavelength_A,
                                                  use_material_sld)
        st = entry.get("structural", {}) or {}
        t_val, t_min, t_max = _pbounds(st.get("thickness", {}))
        r_val, r_min, r_max = _pbounds(st.get("roughness", {}))
        d_A = _layer_thickness_A(entry)
        rough = _layer_roughness_A(entry)
        t_lo = float(t_min) if t_min is not None else max(0.0, d_A * 0.2)
        t_hi = float(t_max) if t_max is not None else d_A * 3.0 + 50.0
        r_lo = float(r_min) if r_min is not None else 0.0
        r_hi = float(r_max) if r_max is not None else 50.0
        slab.thick.setp(vary=True, bounds=(t_lo, t_hi))
        slab.rough.setp(vary=True, bounds=(r_lo, r_hi))
        if used_mat and hasattr(sld_obj, 'density'):
            ve = entry.get("viscoelastic", {}) or {}
            rho_ve = _pv(ve.get("density", {}))
            if rho_ve is not None:
                rho_val, rho_min, rho_max = _pbounds(ve.get("density", {}))
                if rho_min is not None and rho_max is not None:
                    sld_obj.density.setp(
                        vary=True,
                        bounds=(float(rho_min) / 1000.0, float(rho_max) / 1000.0))
            else:
                mol_e = entry.get("molecular", {}) or {}
                rho_val, rho_min, rho_max = _pbounds(mol_e.get("density", {}))
                if rho_min is not None and rho_max is not None:
                    sld_obj.density.setp(vary=True, bounds=(rho_min, rho_max))
        film_slabs.append(slab)

    sub_slab, _, _ = _make_xrr_boundary(stack[-1], "substrate", probe,
                                        wavelength_A, use_material_sld)

    structure = amb_slab
    for slab in film_slabs:
        structure = structure | slab
    structure = structure | sub_slab

    # NOTE: refnx's models default to dq=5 (constant 5 % dQ/Q smearing).
    # That used to be applied to every XRR curve here, washing out the
    # Kiessig fringes above Q ~ 0.1 -- always pass the resolution explicitly.
    Q_arr = np.asarray(Q_arr, dtype=float)
    x_err = None if dq is None else np.broadcast_to(np.asarray(dq, dtype=float), Q_arr.shape).copy()
    if _HAS_REFNX_TL:
        L_mm = _vp_scale(vary_params, footprint_vp_key, default=sample_length) if footprint_vp_key else sample_length
        fp = Footprint(max(float(L_mm), 1e-3), beam_height)
        # scale multiplies the reflectivity only; the background is added
        # after it (it used to be scaled too).
        model = ReflectModelTL(structure, scale=float(eff_scale), bkg=eff_bkg, footprint=fp,
                               dq=float(dq_percent))
        aoi_arr = angle(Q_arr, wavelength=wavelength_A)
        wl_arr = np.ones(len(aoi_arr)) * wavelength_A
        R = model.model(np.c_[aoi_arr, wl_arr], x_err=x_err)
    else:
        model = ReflectModel(structure, scale=float(eff_scale), bkg=eff_bkg, dq=float(dq_percent))
        R = model.model(Q_arr, x_err=x_err)
    return np.atleast_1d(np.asarray(R, dtype=float))


def compute_xrr(stack, Q_arr, wavelength_A=None, energy_keV=8.04,
                vary_params=None, use_material_sld=True,
                sample_length=10.0, beam_height=0.05,
                xrr_meta=None, scale=1.0, dtheta_deg=0.03, dq=None, bkg=1e-9):
    """dq (per-point FWHM, 1/A, e.g. from the data file) wins; otherwise a
    constant angular resolution dtheta_deg (FWHM) is assumed -- itself
    overridden by the fittable vary_params["__xrr_dtheta__"]. dtheta_deg=0
    turns smearing off. Background: bkg, or 10**vary_params["__log_bkg_xrr__"]."""
    if wavelength_A is None:
        if xrr_meta is not None:
            raw_wl = xrr_meta.get("HW_XG_WAVE_LENGTH_ALPHA1")
            if raw_wl is not None:
                try:
                    wavelength_A = float(str(raw_wl).strip().strip('"').split()[0])
                except (ValueError, IndexError):
                    wavelength_A = None
        if wavelength_A is None:
            wavelength_A = 12.3984 / energy_keV
    if dq is None:
        dth = _vp_scale(vary_params, "__xrr_dtheta__", default=dtheta_deg or 0.0)
        dq = dq_from_dtheta(Q_arr, wavelength_A, max(float(dth), 0.0))
    return _compute_reflectometry(
        stack, Q_arr, probe="x-ray", wavelength_A=wavelength_A,
        vary_params=vary_params, use_material_sld=use_material_sld,
        sample_length=sample_length, beam_height=beam_height,
        scale=scale, scale_vp_key="__scale_xrr__", dq=dq,
        bkg=bkg, log_bkg_vp_key="__log_bkg_xrr__", footprint_vp_key="__xrr_sample_len__")


def compute_nr(stack, Q_arr, wavelength_A=4.75,
               vary_params=None, use_material_sld=True,
               sample_length=10.0, beam_height=0.05,
               scale=1.0, dq=None, dq_percent=5.0, bkg=1e-7):
    """dq: per-point FWHM from the data file if it has one, else constant
    dQ/Q = dq_percent (unchanged default)."""
    return _compute_reflectometry(
        stack, Q_arr, probe="neutron", wavelength_A=wavelength_A,
        vary_params=vary_params, use_material_sld=use_material_sld,
        sample_length=sample_length, beam_height=beam_height,
        scale=scale, scale_vp_key="__scale_nr__", dq=dq, dq_percent=dq_percent,
        bkg=bkg, log_bkg_vp_key="__log_bkg_nr__")


# ═══════════════════════════════════════════════════════════════════════════
# 4. QCM FORWARD MODEL
# ═══════════════════════════════════════════════════════════════════════════

def _qcm_substrate_params(stack):
    for entry in stack:
        if entry.get("role") == "substrate":
            qs = entry.get("qcm_substrate") or {}
            rho_q = float(qs.get("density", 2648.0) or 2648.0)
            Z_q = float(qs.get("impedance", 8.80e6) or 8.80e6)
            return rho_q, Z_q
    return 2648.0, 8.80e6


def _qcm_ambient_params(stack):
    for entry in stack:
        if entry.get("role") == "ambient":
            ve = entry.get("viscoelastic", {}) or {}
            rho_f = _pv(ve.get("density", {}))
            eta_f = _pv(ve.get("viscosity", {}))
            return (float(rho_f) if rho_f is not None else 1.2,
                    float(eta_f) if eta_f is not None else 1.81e-5)
    return 1.2, 1.81e-5


def _voigt_layer_impedance(f, entry):
    ve = entry.get("viscoelastic", {}) or {}
    rho = _pv(ve.get("density", {}))
    eta = _pv(ve.get("viscosity", {}))
    Gp = _pv(ve.get("modulus_storage", {}))
    Gpp = _pv(ve.get("modulus_loss", {}))
    rho = float(rho) if rho is not None else 1200.0
    Gp = float(Gp) if Gp is not None else 1e6
    Gpp = float(Gpp) if Gpp is not None else Gp * 0.1
    eta = float(eta) if eta is not None else Gpp / (2 * np.pi * f + 1e-30)
    omega = 2 * np.pi * f
    G_star = Gp + 1j * (Gpp + omega * eta)
    Z_L = np.sqrt(rho * G_star + 0j)
    if np.real(Z_L) < 0:
        Z_L = -Z_L
    return Z_L


def qcm_curve(r, f):
    """(G, B) in siemens at frequencies f, for one overtone of compute_qcm's result."""
    w = 2.0 * np.pi * np.asarray(f, dtype=float)
    Y = 1.0 / (r["R1"] + 1j * (w * r["L1"] - 1.0 / (w * r["C1"]))) + 1j * w * r["C0"]
    return np.real(Y), np.imag(Y)


def qcm_fit_mask(f, G, lo, hi):
    """Points within [lo, hi] kHz of the MEASURED resonance (the peak of G). Measured from the model's own
    resonance, a wrong model could move its range off the data and be scored on fewer points."""
    return _range_mask((f - f[np.argmax(G)]) * 1e-3, lo, hi)


def compute_qcm(stack, f_fund=5e6, overtones=None, f_span_rel=2e-4, n_pts=500,
                C0=SARK_C0_DEFAULT, R1_base=SARK_R1_DEFAULT, vary_params=None):
    if overtones is None:
        overtones = list(range(1, 18, 2))
    if vary_params:
        stack = _apply_vary_params(stack, vary_params)
    rho_q, Z_q = _qcm_substrate_params(stack)
    rho_f, eta_f = _qcm_ambient_params(stack)
    film_layers = [e for e in stack if e.get("role") not in ("ambient", "substrate")]
    results = {}
    for n in overtones:
        fn = n * f_fund
        omega_n = 2 * np.pi * fn
        k2 = 7.74e-3
        C1 = 8 * C0 * k2 / (n ** 2 * np.pi ** 2)
        L1 = 1.0 / (omega_n ** 2 * C1)
        Z_load = 0.0 + 0j
        for layer in film_layers:
            d_m = _layer_thickness_A(layer) * 1e-10
            Z_L = _voigt_layer_impedance(fn, layer)
            if abs(Z_L) < 1e-30:
                continue
            rho_l = _layer_density(layer)
            k_L = omega_n * rho_l / (Z_L + 1e-30j)      # k = w/c = w*rho/Z, since Z = rho*c
            Z_load += 1j * Z_L * np.tan(k_L * d_m + 1e-30j)
        Z_fluid = (1 + 1j) * np.sqrt(rho_f * eta_f * omega_n / 2)       # Kanazawa: -715 Hz in water at 5 MHz
        Z_load += Z_fluid
        dZ = Z_load / (Z_q * np.pi * n)
        L1_eff = L1 / (1.0 - 2.0 * np.imag(dZ))
        R1_eff = R1_base + 2.0 * np.real(dZ) * omega_n * L1
        f0_eff = 1.0 / (2 * np.pi * np.sqrt(L1_eff * C1))
        f_arr = np.linspace(f0_eff * (1 - f_span_rel), f0_eff * (1 + f_span_rel), n_pts)
        r = {"f": f_arr, "f_off": (f_arr - f0_eff) * 1e-3, "f0": f0_eff,
             "R1": R1_eff, "L1": L1_eff, "C1": C1, "C0": C0}
        r["G"], r["B"] = qcm_curve(r, f_arr)
        results[n] = r
    return results


# ═══════════════════════════════════════════════════════════════════════════
# 5. PARAMETER PERTURBATION
# ═══════════════════════════════════════════════════════════════════════════

def _set_bparam(container, key, val):
    existing = container.get(key, {})
    if isinstance(existing, dict):
        existing["value"] = val
        container[key] = existing
    else:
        container[key] = {"value": val}


AMBIENT_PREFIX = "__ambient__"
SUBSTRATE_PREFIX = "__substrate__"
BOUNDARY_PREFIXES = (AMBIENT_PREFIX + ":", SUBSTRATE_PREFIX + ":")


def _boundary_entry(stack, prefix):
    role = "ambient" if prefix == AMBIENT_PREFIX else "substrate"
    for e in (stack if role == "ambient" else reversed(stack)):
        if e.get("role") == role:
            return e
    return stack[0] if role == "ambient" else stack[-1]


def _apply_boundary_param(stack, prefix, field, val):
    """Write one ambient/substrate parameter. Only the fields the forward
    models actually read from a boundary are accepted (see extract_params)."""
    if not stack:
        return
    entry = _boundary_entry(stack, prefix)
    if field in ("sld_real_xray", "sld_imag_xray", "sld_real_neutron", "sld_imag_neutron"):
        part, probe = field.rsplit("_", 1)                  # "sld_real", "xray"
        _set_bparam(entry.setdefault(probe, {}), part, val)
    elif field == "rough" and prefix == SUBSTRATE_PREFIX:
        _set_bparam(entry.setdefault("structural", {}), "roughness", val)
    elif field == "density_gcm3" and prefix == SUBSTRATE_PREFIX:
        mol = entry.setdefault("molecular", {})
        mol["density"] = val
        if "density_g_cm3" in mol:
            mol["density_g_cm3"] = val
    elif field in ("density", "viscosity") and prefix == AMBIENT_PREFIX:
        # QCM fluid only. Unlike a film's "density", this does NOT also
        # write molecular.density: the ambient's molecular block stays as
        # given (a fluid density in kg/m3 is not an XRR/NR mass density).
        _set_bparam(entry.setdefault("viscoelastic", {}), field, val)


def _apply_vary_params(stack, vary_params):
    """
    Apply a flat {key: value} perturbation dict onto a deep copy of the stack.
    Per-layer keys are "label:field". "__scale_xrr__"/"__scale_nr__" are
    technique-scoped globals handled separately by the caller.
    """
    stack = copy.deepcopy(stack)
    for key, val in vary_params.items():
        if key in ("__scale_xrr__", "__scale_nr__"):
            continue
        if ":" not in key:
            continue
        # Boundary keys target the ambient / substrate entry by ROLE, never
        # by label: a film labelled "silicon" over a "silicon" substrate
        # must not be moved by a substrate parameter (or vice versa).
        if key.startswith(BOUNDARY_PREFIXES):
            prefix, field = key.split(":", 1)
            _apply_boundary_param(stack, prefix, field, val)
            continue
        label, field = key.split(":", 1)
        for entry in stack:
            if entry.get("label") != label:
                continue
            st = entry.setdefault("structural", {})
            ve = entry.setdefault("viscoelastic", {})
            xr = entry.setdefault("xray", {})
            nr = entry.setdefault("neutron", {})
            mol = entry.setdefault("molecular", {})
            if field == "thick":
                _set_bparam(st, "thickness", val)
            elif field == "rough":
                _set_bparam(st, "roughness", val)
            elif field == "sld_real_xray":
                _set_bparam(xr, "sld_real", val)
            elif field == "sld_imag_xray":
                _set_bparam(xr, "sld_imag", val)
            elif field == "sld_real_neutron":
                _set_bparam(nr, "sld_real", val)
            elif field == "sld_imag_neutron":
                _set_bparam(nr, "sld_imag", val)
            elif field == "density_gcm3":
                # _get_molecular reads density_g_cm3 BEFORE density, so
                # writing only "density" left this parameter dead whenever
                # the model stored density_g_cm3 (builder, database).
                mol["density"] = val
                if "density_g_cm3" in mol:
                    mol["density_g_cm3"] = val
            elif field == "G_prime":
                _set_bparam(ve, "modulus_storage", val)
            elif field == "G_dprime":
                _set_bparam(ve, "modulus_loss", val)
            elif field == "viscosity":
                _set_bparam(ve, "viscosity", val)
            elif field == "density":
                _set_bparam(ve, "density", val)
                mol["density"] = val / 1000.0
    return stack


try:
    import PyMoosh as pym
    _HAS_PYMOOSH = True
except ImportError:
    _HAS_PYMOOSH = False


# ═══════════════════════════════════════════════════════════════════════════
# 5. SPR FORWARD MODEL (PyMoosh, Kretschmann geometry)
# ═══════════════════════════════════════════════════════════════════════════
#
# Stack convention (this app): stack[0] role=="ambient", stack[-1]
# role=="substrate", everything between is a deposited film, listed
# ambient-first. For SPR the optical path is prism -> oil -> substrate ->
# films (reversed) -> ambient, so we rebuild PyMoosh's material/layer lists
# in that order, with the prism and oil sharing one refractive index.

def _spr_prism_params(stack, vary_params=None):
    """Prism is always the semi-infinite incident medium for SPR."""
    amb = next((e for e in stack if e.get("role") == "ambient"), {}) or {}
    spr = amb.get("spr", {}) or {}
    n_prism = float(_pv(spr.get("prism_index", {})) or spr.get("prism_index") or 1.515)
    k_prism = float(_pv(spr.get("prism_k", {})) or spr.get("prism_k") or 0.0)
    n_prism = _vp_scale(vary_params, "__spr_prism_n__", default=n_prism)
    k_prism = _vp_scale(vary_params, "__spr_prism_k__", default=k_prism)
    return complex(n_prism, k_prism)


def _spr_oil_params(stack, vary_params=None):
    """Optional thin coupling layer between the prism and the substrate."""
    amb = next((e for e in stack if e.get("role") == "ambient"), {}) or {}
    spr = amb.get("spr", {}) or {}
    n_oil = float(_pv(spr.get("oil_index", {})) or spr.get("oil_index") or 1.515)
    k_oil = float(_pv(spr.get("oil_k", {})) or spr.get("oil_k") or 0.0)
    oil_thick_nm = float(_pv(spr.get("oil_thickness_nm", {})) or spr.get("oil_thickness_nm") or 5.0)
    n_oil = _vp_scale(vary_params, "__spr_oil_n__", default=n_oil)
    k_oil = _vp_scale(vary_params, "__spr_oil_k__", default=k_oil)
    oil_thick_nm = _vp_scale(vary_params, "__spr_oil_thick__", default=oil_thick_nm)
    return complex(n_oil, k_oil), oil_thick_nm


def compute_spr(stack, angle_deg, wavelength_nm=632.8, vary_params=None,
                 n_pts=None, polarization=1.0, scale=1.0, offset=0.0,
                 resolution_deg=0.0, include_oil=False,
                 scale_vp_key="__scale_spr__", offset_vp_key="__offset_spr__",
                 resolution_vp_key="__spr_resolution_deg__"):
    """Predict R(angle) for a Kretschmann SPR stack via PyMoosh.

    polarization: PyMoosh convention -- 0 = TE (s-pol), 1 = TM (p-pol).
    SPR only exists for TM light; default is 1.0 (TM) intentionally, since
    an s-pol call silently returns a featureless, dip-free curve.

    scale / offset: relative-intensity normalization applied to the raw
    PyMoosh reflectivity, R_model = scale * R_pymoosh + offset, so the
    curve can be matched to un-normalized experimental SPR intensity
    (arbitrary detector units, non-zero baseline, etc.) during refinement.
    Both are also settable via vary_params using scale_vp_key/offset_vp_key,
    matching the __scale_xrr__/__scale_nr__ convention used elsewhere.

    resolution_deg: 1-sigma angular resolution / beam divergence (degrees).
    The ideal PyMoosh curve is convolved with a Gaussian of this width
    before sampling onto angle_deg, the same role SE's instrumental
    broadening plays for psi/delta. 0 (default) disables convolution.
    Also settable via vary_params[resolution_vp_key].

    The prism is ALWAYS the semi-infinite incident medium (its n/k come
    from the ambient entry's 'spr' metadata, or vary_params
    ["__spr_prism_n__"/"__spr_prism_k__"] -- both fittable, see
    extract_params()). The stack's own substrate entry sits behind the
    prism (and behind the oil layer, if included) as a normal finite
    layer using its real thickness/optical constants.

    include_oil: if True, inserts a thin coupling layer between the prism
    and the substrate, with its OWN tunable index/absorption/thickness
    (vary_params["__spr_oil_n__"/"__spr_oil_k__"/"__spr_oil_thick__"], or
    the ambient 'spr' metadata defaults). If False (default), the prism
    sits directly against the substrate with no coupling layer.
    """
    if not _HAS_PYMOOSH:
        raise ImportError("PyMoosh required for SPR.  pip install PyMoosh")

    eff_scale = _vp_scale(vary_params, scale_vp_key, default=scale)
    eff_offset = _vp_scale(vary_params, offset_vp_key, default=offset)
    eff_resolution = _vp_scale(vary_params, resolution_vp_key, default=resolution_deg)
    if vary_params:
        stack = _apply_vary_params(stack, vary_params)

    wl_arr = np.array([wavelength_nm])

    amb_entry = next((e for e in stack if e.get("role") == "ambient"), None)
    sub_entry = next((e for e in stack if e.get("role") == "substrate"), None)
    film_layers = [e for e in stack if e.get("role") not in ("ambient", "substrate")]
    if amb_entry is None or sub_entry is None:
        raise ModelInputError("SPR stack requires an ambient and a substrate entry")

    eps_prism = _spr_prism_params(stack, vary_params) ** 2
    eps_substrate = complex(get_nk(sub_entry, wl_arr)[0]) ** 2
    eps_ambient = complex(get_nk(amb_entry, wl_arr)[0]) ** 2

    # Sanity check: with no absorptive material anywhere in the film stack,
    # there is no surface plasmon to excite and R(angle) degenerates into a
    # plain multilayer Fresnel curve (monotonic rise/fall through the
    # critical angle, no dip). This is a very common "featureless curve"
    # cause (a metal layer left without real optical constants), so it's
    # surfaced explicitly rather than silently returning a flat-looking plot.
    max_k = max((abs(complex(get_nk(e, wl_arr)[0]).imag) for e in film_layers), default=0.0)
    if max_k < 1e-3:
        import warnings
        warnings.warn(
            "SPR stack has no absorptive (k>0) film layer -- no plasmon "
            "resonance is possible and R(angle) will look like a plain "
            "Fresnel curve. Check that metal layers (Cr, Au, Ag, ...) have "
            "real dispersion (n,k) set, not a default n=1,k=0 placeholder.",
            stacklevel=2)

    eps_list = [eps_prism]
    layer_order = [0]
    thickness_order = [0.0]

    if include_oil:
        eps_oil, oil_thick_nm = _spr_oil_params(stack, vary_params)
        eps_list.append(eps_oil ** 2)
        layer_order.append(len(eps_list) - 1)
        thickness_order.append(oil_thick_nm)

    eps_list.append(eps_substrate)
    layer_order.append(len(eps_list) - 1)
    thickness_order.append(0.0)

    for entry in film_layers[::-1]:
        eps_list.append(complex(get_nk(entry, wl_arr)[0]) ** 2)
        layer_order.append(len(eps_list) - 1)
        thickness_order.append(_layer_thickness_A(entry) / 10.0)  # Angstrom -> nm

    eps_list.append(eps_ambient)
    layer_order.append(len(eps_list) - 1)
    thickness_order.append(0.0)

    struct = pym.Structure(eps_list, layer_order, thickness_order)

    angle_deg = np.asarray(angle_deg, dtype=float)
    lo, hi = float(np.min(angle_deg)), float(np.max(angle_deg))
    sigma = max(float(eff_resolution), 0.0)
    pad = 4.0 * sigma if sigma > 0 else 0.0
    lo_pad, hi_pad = lo - pad, hi + pad
    npts = n_pts or max(len(angle_deg), 200)
    if sigma > 0:
        npts = max(npts, int((hi_pad - lo_pad) / max(sigma / 8.0, 1e-3)))
    inc, r, t, R, T = pym.angular(struct, wavelength_nm, polarization, lo_pad, hi_pad, npts)
    inc, R = np.ravel(inc), np.ravel(R)

    if sigma > 0 and len(inc) > 3:
        step = (inc[-1] - inc[0]) / (len(inc) - 1)
        sigma_pts = sigma / step
        R = gaussian_filter1d(R, sigma_pts, mode="nearest")

    interp = interp1d(inc, R, kind="cubic", bounds_error=False, fill_value="extrapolate")
    return float(eff_scale) * interp(angle_deg) + float(eff_offset)


# ═══════════════════════════════════════════════════════════════════════════
# 6. CHI-SQUARED
# ═══════════════════════════════════════════════════════════════════════════

def _weights(y_err):
    """1/sigma, with non-positive / non-finite sigmas replaced by the mean
    of the valid ones. None when there is nothing usable."""
    if y_err is None:
        return None
    y_err = np.asarray(y_err, dtype=float)
    ok = np.isfinite(y_err) & (y_err > 0)
    if not ok.any():
        return None
    return 1.0 / np.where(ok, y_err, np.mean(y_err[ok]))


def reduced_chi2(res, n_free=0):
    """sum(r^2) / (N - P) for an already sigma-normalised residual vector."""
    res = np.asarray(res, dtype=float)
    return float(np.sum(res ** 2) / max(res.size - int(n_free), 1))


def chi2(y_model, y_data, y_err=None, n_free=0):
    return reduced_chi2(residuals_flat(y_model, y_data, y_err), n_free)


def residuals_flat(y_model, y_data, y_err=None):
    res = np.asarray(y_model, dtype=float) - np.asarray(y_data, dtype=float)
    w = _weights(y_err)
    return res * w if w is not None else res


def wrap_deg(x):
    """Map an angle difference onto (-180, 180]. compute_se returns delta in
    [0, 360) while data files may use (-180, 180]; without wrapping, a point
    either side of the seam counts as a ~360 deg miss."""
    return (np.asarray(x, dtype=float) + 180.0) % 360.0 - 180.0


def se_residuals(psi_m, psi_d, psi_err, del_m, del_d, del_err):
    """(r_psi, r_delta, weighted) -- sigma-normalised when the file carries
    psi/delta errors (CompleteEASE / WVASE exports always do)."""
    r_psi = residuals_flat(psi_m, psi_d, psi_err)
    r_del = wrap_deg(np.asarray(del_m, dtype=float) - np.asarray(del_d, dtype=float))
    w_del = _weights(del_err)
    if w_del is not None:
        r_del = r_del * w_del
    weighted = _weights(psi_err) is not None and w_del is not None
    return r_psi, r_del, weighted


LN10 = np.log(10.0)


def refl_residuals(R_m, R_d, R_err=None, log_scale=True, Q=None,
                   sigma_Q=None, err_floor_rel=0.0):
    """(residuals, keep_mask, weighted) for XRR / NR.

    log_scale: residual is log10(R_m) - log10(R_d) divided by the error
    propagated into log space, sigma_log = R_err / (R ln 10). This is the
    same chi^2 as fitting in linear space (to first order) but keeps the
    optimiser from ignoring the high-Q decades. Points with R_d <= 0 have
    no defined log and are dropped (keep_mask) rather than clamped to
    1e-10, which used to turn each zero-count point into a ~5-decade miss.

    Without R_err there is no absolute scale: the residual is left
    unweighted and weighted=False, so the caller can say the number is
    not a true chi^2.

    Effective variance (only when R_err is given):
      sigma^2 = sigma_counting^2 + (dy/dQ * sigma_Q)^2 + floor^2
    sigma_Q: per-point 1-sigma uncertainty in Q (e.g. from a constant
    angular uncertainty) -- it inflates the error where the curve is steep
    (critical edge, fringe flanks), which is what stops a handful of
    high-count low-Q points from dominating the fit. The slope comes from
    the lightly smoothed DATA, not the model, so the fit cannot lower chi^2
    by making its own curve steeper.
    err_floor_rel: relative error floor (0.01 = 1 % of R) for systematic
    errors counting statistics don't cover (normalisation, absorbers)."""
    R_m = np.asarray(R_m, dtype=float)
    R_d = np.asarray(R_d, dtype=float)
    floor = float(err_floor_rel or 0.0)
    use_q = sigma_Q is not None and Q is not None and np.any(np.asarray(sigma_Q) > 0)
    if not log_scale:
        if R_err is None:
            return R_m - R_d, np.ones(R_d.shape, dtype=bool), False
        var = np.asarray(R_err, dtype=float) ** 2 + (floor * R_d) ** 2
        if use_q:
            var = var + (_data_slope(Q, R_d) * sigma_Q) ** 2
        w = _weights(np.sqrt(var))
        return (R_m - R_d) * (w if w is not None else 1.0), np.ones(R_d.shape, dtype=bool), w is not None
    keep = R_d > 0
    y_m = np.log10(np.where(R_m[keep] > 0, R_m[keep], 1e-12))
    y_d = np.log10(R_d[keep])
    res = y_m - y_d
    if R_err is None:
        return res, keep, False
    var = (np.asarray(R_err, dtype=float)[keep] / (R_d[keep] * LN10)) ** 2 + (floor / LN10) ** 2
    if use_q:
        sq = np.broadcast_to(np.asarray(sigma_Q, dtype=float), R_d.shape)[keep]
        var = var + (_data_slope(np.asarray(Q, dtype=float)[keep], y_d) * sq) ** 2
    w = _weights(np.sqrt(var))
    if w is not None:
        res = res * w
    return res, keep, w is not None


def _data_slope(Q, y):
    """dy/dQ of the data, smoothed over ~7 points so counting noise at high
    Q doesn't masquerade as slope."""
    Q = np.asarray(Q, dtype=float)
    y = np.asarray(y, dtype=float)
    if y.size < 3:
        return np.zeros_like(y)
    if y.size >= 7:
        from scipy.signal import savgol_filter
        y = savgol_filter(y, 7, 2, mode="interp")
    return np.gradient(y, Q)


def refl_sigma_Q(Q, wavelength_A, sigma_theta_deg):
    """1-sigma Q uncertainty from a constant 1-sigma angular uncertainty."""
    if not sigma_theta_deg:
        return None
    return dq_from_dtheta(Q, wavelength_A, sigma_theta_deg)


# ═══════════════════════════════════════════════════════════════════════════
# 7. PARAMETER SPEC / EXTRACTION
# ═══════════════════════════════════════════════════════════════════════════

class ParamSpec:
    # locked:     never varied (server: DB-verified densities). It was set by
    #             server.py but missing here, so with __slots__ every
    #             /api/params/update raised AttributeError.
    # overridden: computed but not used by the current physics -- e.g. an
    #             SLD while formula + density drive MaterialSLD. Still
    #             toggleable one at a time; bulk toggles skip it.
    # note:       why, for the UI tooltip.
    __slots__ = ("key", "label", "value", "lo", "hi", "vary", "locked", "overridden", "note")

    def __init__(self, key, label, value, lo, hi, vary=False, *, locked=False,
                 overridden=False, note=None):
        self.key = key
        self.label = label
        self.value = float(value) if value is not None else 0.0
        self.lo = float(lo) if lo is not None else self.value * 0.5
        self.hi = float(hi) if hi is not None else self.value * 2.0 + 1.0
        self.vary = vary
        self.locked = locked
        self.overridden = overridden
        self.note = note

    def to_dict(self):
        return {"key": self.key, "label": self.label, "value": self.value,
                "lo": self.lo, "hi": self.hi, "vary": self.vary,
                "locked": self.locked, "overridden": self.overridden, "note": self.note}


_OVERRIDDEN_NOTE = ("Overridden: formula + density are set, so XRR/NR compute this "
                    "SLD with MaterialSLD and ignore this value (unless 'use material "
                    "SLD' is off for the technique). Fit the density instead.")


def _material_sld_wins(entry, boundary=False):
    """True when _make_xrr_slab / _make_xrr_boundary would use MaterialSLD
    (formula + a density) instead of the stored SLD. A film may take its
    density from viscoelastic.density; a boundary only from molecular."""
    formula, density = _get_molecular(entry)
    if formula and density is None and not boundary:
        density = _pv((entry.get("viscoelastic") or {}).get("density", {}))
    return bool(formula) and density is not None


def _sld_bounds(v, lo, hi, imag=False, probe="xray"):
    """Explicit bounds for an SLD. Never leave them to ParamSpec's default,
    which puts a negative value outside its own range (H2O: -0.56 ->
    [-0.28, -0.12])."""
    if lo is None:
        lo = (min(v * 2.0, -10.0) if v < 0 else 0.0)
    if hi is None:
        hi = max(v * 2.0, (10.0 if imag else 150.0) if probe == "xray" else (1.0 if imag else 10.0))
    return lo, hi


def _boundary_params(entry, prefix):
    """Fittable parameters of the ambient or substrate entry -- only the
    quantities a forward model actually reads from a boundary:

      ambient:   X-ray / neutron SLD (XRR / NR), QCM fluid density + viscosity
      substrate: X-ray / neutron SLD (XRR / NR), roughness of the
                 film/substrate interface (XRR / NR only -- SE builds the
                 substrate as a refellips RI, which has no roughness)

    No ambient roughness (the top film's roughness carries that interface)
    and no boundary optics yet (_apply_vary_params has no optical fields).
    Keys are "__ambient__:<field>" / "__substrate__:<field>"."""
    is_amb = prefix == AMBIENT_PREFIX
    name = entry.get("label") or entry.get("material") or ("ambient" if is_amb else "substrate")
    tag = f"{'ambient' if is_amb else 'substrate'} ({name})"
    out = []
    sld_overridden = _material_sld_wins(entry, boundary=True)

    for probe, probe_name in (("xray", "X-ray"), ("neutron", "Neutron")):
        blk = entry.get(probe, {}) or {}
        for part, part_name in (("sld_real", "SLD real"), ("sld_imag", "SLD imag")):
            v, lo, hi = _pbounds(blk.get(part, {}))
            if v is None:
                continue
            v = float(v)
            # An exact 0 with no stored bounds (air, vacuum) is a placeholder,
            # not something to fit -- skip it rather than offer [0, 1].
            if v == 0.0 and lo is None and hi is None:
                continue
            lo, hi = _sld_bounds(v, lo, hi, imag=(part == "sld_imag"), probe=probe)
            label = f"{tag}  {part_name} ({probe_name})"
            if sld_overridden:
                label += "  [overridden by formula+density]"
            out.append(ParamSpec(f"{prefix}:{part}_{probe}", label, v, lo, hi,
                                 overridden=sld_overridden,
                                 note=_OVERRIDDEN_NOTE if sld_overridden else None))

    if not is_amb and sld_overridden:
        # The live XRR/NR knob when formula + density drive MaterialSLD.
        mol = entry.get("molecular", {}) or {}
        _, rho = _get_molecular(entry)
        b = mol.get("density_bounds") or {}
        lo, hi = b.get("min"), b.get("max")
        if lo is None or hi is None or lo == hi:      # unbounded, or pinned by the DB
            lo, hi = rho * 0.9, rho * 1.1
        out.append(ParamSpec(f"{prefix}:density_gcm3",
                             f"{tag}  \u03c1 (g/cm\u00b3) [XRR+NR, via formula]", rho, lo, hi))
    if not is_amb:
        r, lo, hi = _pbounds((entry.get("structural", {}) or {}).get("roughness", {}))
        if r is not None:
            r = float(r)
            out.append(ParamSpec(f"{prefix}:rough", f"{tag}  \u03c3 (\u00c5) [XRR+NR only]", r,
                                 lo if lo is not None else 0.0,
                                 hi if hi is not None else max(30.0, r * 3.0),
                                 note="Film/substrate interface roughness. SE ignores it, so in "
                                      "an SE+XRR/NR co-refinement only XRR/NR constrain it."))
    else:
        ve = entry.get("viscoelastic", {}) or {}
        rho, lo, hi = _pbounds(ve.get("density", {}))
        if rho is not None and float(rho) > 0:
            rho = float(rho)
            out.append(ParamSpec(f"{prefix}:density", f"{tag}  fluid \u03c1 (kg/m\u00b3) [QCM]", rho,
                                 lo if lo is not None else rho * 0.5,
                                 hi if hi is not None else rho * 2.0))
        eta, lo, hi = _pbounds(ve.get("viscosity", {}))
        if eta is not None and float(eta) > 0:
            eta = float(eta)
            out.append(ParamSpec(f"{prefix}:viscosity", f"{tag}  fluid \u03b7 (Pa\u00b7s) [QCM]", eta,
                                 lo if lo is not None else eta * 0.1,
                                 hi if hi is not None else eta * 10.0))
    return out


def extract_params(stack):
    """Walk a stack and return all fittable ParamSpec objects (vary=False by
    default): every film layer's, then the ambient's and the substrate's
    (see _boundary_params), then the technique-scoped globals."""
    params = []
    for entry in stack:
        # A film layer is anything that isn't explicitly the ambient or
        # substrate role. Some model files (notably newer exports from
        # slab_model_builder.py) omit the "role" key entirely on interior
        # layers rather than setting it to "layer" -- treat a missing role
        # the same as "layer" here, matching the convention every forward
        # model (compute_spr, compute_xrr, compute_nr, compute_qcm, ...)
        # already uses. Requiring role == "layer" literally silently
        # dropped every thickness/roughness/etc. toggle for such models.
        role = entry.get("role")
        if role in ("ambient", "substrate"):
            continue                 # boundaries: see _boundary_params below
        label = entry.get("label", "?")
        first = len(params)
        st = entry.get("structural", {}) or {}
        ve = entry.get("viscoelastic", {}) or {}
        xr = entry.get("xray", {}) or {}
        nr = entry.get("neutron", {}) or {}
        mol = entry.get("molecular", {}) or {}

        t_val, t_min, t_max = _pbounds(st.get("thickness", {}))
        r_val, r_min, r_max = _pbounds(st.get("roughness", {}))

        if t_val is not None and float(t_val) > 0:
            tv = float(t_val)
            params.append(ParamSpec(
                f"{label}:thick", f"{label}  d (\u00c5)", tv,
                t_min if t_min is not None else max(0.0, tv * 0.2),
                t_max if t_max is not None else tv * 3.0 + 50.0))
        if r_val is not None:
            rv = float(r_val)
            params.append(ParamSpec(
                f"{label}:rough", f"{label}  \u03c3 (\u00c5)", rv,
                r_min if r_min is not None else 0.0,
                r_max if r_max is not None else 50.0))

        sr_val, sr_min, sr_max = _pbounds(xr.get("sld_real", {}))
        if sr_val is not None:
            sv = float(sr_val)
            params.append(ParamSpec(
                f"{label}:sld_real_xray", f"{label}  SLD real (X-ray)", sv,
                sr_min if sr_min is not None else 0.0,
                sr_max if sr_max is not None else max(sv * 2.0, 150.0)))
        si_val, si_min, si_max = _pbounds(xr.get("sld_imag", {}))
        if si_val is not None:
            siv = float(si_val)
            params.append(ParamSpec(
                f"{label}:sld_imag_xray", f"{label}  SLD imag (X-ray)", siv,
                si_min if si_min is not None else 0.0,
                si_max if si_max is not None else max(siv * 2.0, 10.0)))

        nsr_val, nsr_min, nsr_max = _pbounds(nr.get("sld_real", {}))
        if nsr_val is not None:
            nsv = float(nsr_val)
            params.append(ParamSpec(
                f"{label}:sld_real_neutron", f"{label}  SLD real (Neutron)", nsv,
                nsr_min if nsr_min is not None else (min(nsv * 2.0, -10.0) if nsv < 0 else 0.0),
                nsr_max if nsr_max is not None else max(nsv * 2.0, 10.0)))
        nsi_val, nsi_min, nsi_max = _pbounds(nr.get("sld_imag", {}))
        if nsi_val is not None:
            nsiv = float(nsi_val)
            params.append(ParamSpec(
                f"{label}:sld_imag_neutron", f"{label}  SLD imag (Neutron)", nsiv,
                nsi_min if nsi_min is not None else 0.0,
                nsi_max if nsi_max is not None else max(nsiv * 2.0, 1.0)))

        rho_val, rho_min, rho_max = _pbounds(ve.get("density", {}))
        if rho_val is not None:
            rho = float(rho_val)
            params.append(ParamSpec(
                f"{label}:density", f"{label}  \u03c1 (kg/m\u00b3) [XRR+NR+QCM]", rho,
                rho_min if rho_min is not None else max(100.0, rho * 0.5),
                rho_max if rho_max is not None else rho * 2.0))
        elif (mol.get("density_g_cm3") if mol.get("density_g_cm3") is not None
              else mol.get("density")) is not None:
            try:
                # density_g_cm3 is the key physics reads first (_get_molecular);
                # "density" alone missed every builder/database model.
                rho_mol_v = float(mol.get("density_g_cm3") if mol.get("density_g_cm3") is not None
                                  else mol.get("density"))
                rho_bounds = mol.get("density_bounds", {}) or {}
                rho_lo = float(rho_bounds.get("min", rho_mol_v * 0.5))
                rho_hi = float(rho_bounds.get("max", rho_mol_v * 2.0))
                params.append(ParamSpec(
                    f"{label}:density_gcm3", f"{label}  \u03c1 (g/cm\u00b3)", rho_mol_v,
                    rho_lo, rho_hi))
            except (TypeError, ValueError):
                pass

        gp_val, gp_min, gp_max = _pbounds(ve.get("modulus_storage", {}))
        gpp_val, gpp_min, gpp_max = _pbounds(ve.get("modulus_loss", {}))
        eta_val, eta_min, eta_max = _pbounds(ve.get("viscosity", {}))

        if gp_val is not None:
            gp = float(gp_val)
            params.append(ParamSpec(
                f"{label}:G_prime", f"{label}  G' (Pa)", gp,
                gp_min if gp_min is not None else gp * 0.01,
                gp_max if gp_max is not None else gp * 100.0))
        if gpp_val is not None:
            gpp = float(gpp_val)
            params.append(ParamSpec(
                f"{label}:G_dprime", f"{label}  G'' (Pa)", gpp,
                gpp_min if gpp_min is not None else gpp * 0.01,
                gpp_max if gpp_max is not None else gpp * 100.0))
        if eta_val is not None:
            eta = float(eta_val)
            params.append(ParamSpec(
                f"{label}:viscosity", f"{label}  \u03b7 (Pa\u00b7s)", eta,
                eta_min if eta_min is not None else eta * 0.01,
                eta_max if eta_max is not None else eta * 100.0))

        # Same dead-parameter problem as the boundaries: with formula +
        # density, MaterialSLD wins and a varied SLD would not move chi^2.
        if _material_sld_wins(entry):
            for p in params[first:]:
                if ":sld_" in p.key:
                    p.overridden = True
                    p.note = _OVERRIDDEN_NOTE
                    p.label += "  [overridden by formula+density]"

    ambient = next((e for e in stack if e.get("role") == "ambient"), None)
    substrate = next((e for e in reversed(stack) if e.get("role") == "substrate"), None)
    if ambient is not None:
        params += _boundary_params(ambient, AMBIENT_PREFIX)
    if substrate is not None:
        params += _boundary_params(substrate, SUBSTRATE_PREFIX)

    # Instrument parameters. Values are re-seeded from the technique
    # settings by the server (settings <-> params are kept in sync).
    # Scale range is wide on purpose: normalising a lab XRR scan to its
    # 2theta=0 point (a half-blocked beam) needs a scale of ~2.
    params.append(ParamSpec("__scale_xrr__", "XRR  scale factor", 1.0, 0.2, 5.0))
    params.append(ParamSpec("__xrr_dtheta__", "XRR  \u0394\u03b8 resolution FWHM (\u00b0)", 0.03, 0.0, 0.15,
                            note="Angular resolution; ignored when the data file has a dQ column."))
    params.append(ParamSpec("__log_bkg_xrr__", "XRR  background log\u2081\u2080(R)", -9.0, -12.0, -4.0))
    params.append(ParamSpec("__xrr_sample_len__", "XRR  footprint sample length (mm)", 10.0, 1.0, 50.0,
                            note="Illuminated sample length along the beam; sets the low-angle footprint "
                                 "fall-off. On a QCM crystal this is usually the gold electrode."))
    params.append(ParamSpec("__scale_nr__", "NR  scale factor", 1.0, 0.2, 5.0))
    params.append(ParamSpec("__log_bkg_nr__", "NR  background log\u2081\u2080(R)", -7.0, -10.0, -4.0))
    amb_entry = next((e for e in stack if e.get("role") == "ambient"), {}) or {}
    spr_meta = amb_entry.get("spr", {}) or {}
    n_prism0 = float(_pv(spr_meta.get("prism_index", {})) or spr_meta.get("prism_index") or 1.515)
    k_prism0 = float(_pv(spr_meta.get("prism_k", {})) or spr_meta.get("prism_k") or 0.0)
    n_oil0 = float(_pv(spr_meta.get("oil_index", {})) or spr_meta.get("oil_index") or 1.515)
    k_oil0 = float(_pv(spr_meta.get("oil_k", {})) or spr_meta.get("oil_k") or 0.0)
    oil_thick0 = float(_pv(spr_meta.get("oil_thickness_nm", {})) or spr_meta.get("oil_thickness_nm") or 5.0)
    res0 = float(_pv(spr_meta.get("resolution_deg", {})) or spr_meta.get("resolution_deg") or 0.05)

    params.append(ParamSpec("__scale_spr__", "SPR  relative intensity (scale)", 1.0, 0.5, 1.5))
    params.append(ParamSpec("__offset_spr__", "SPR  baseline offset", 0.0, -0.2, 0.2))
    params.append(ParamSpec("__spr_resolution_deg__", "SPR  angular resolution \u03c3 (deg)", res0, 0.0, 1.0))
    params.append(ParamSpec("__spr_prism_n__", "SPR  prism index n", n_prism0, 1.3, 2.2))
    params.append(ParamSpec("__spr_prism_k__", "SPR  prism index k", k_prism0, 0.0, 0.1))
    params.append(ParamSpec("__spr_oil_n__", "SPR  oil layer index n", n_oil0, 1.0, 2.2))
    params.append(ParamSpec("__spr_oil_k__", "SPR  oil layer index k", k_oil0, 0.0, 0.1))
    params.append(ParamSpec("__spr_oil_thick__", "SPR  oil layer thickness (nm)", oil_thick0, 0.0, 50.0))
    return params


# ═══════════════════════════════════════════════════════════════════════════
# 8. FITTING ENGINE
# ═══════════════════════════════════════════════════════════════════════════

class FitEngine:
    ALGORITHMS = [
        "L-BFGS-B",
        "Nelder-Mead",
        "Differential Evolution",
        "Basin-Hopping",
        "DREAM (emcee)",
    ]

    def __init__(self, stack, exp_data, tech_active, params,
                 se_settings=None, xrr_settings=None, qcm_settings=None,
                 nr_settings=None, spr_settings=None, callback=None,
                 tech_weights=None):
        self.stack = stack
        self.exp_data = exp_data
        self.tech_active = tech_active
        self.all_params = params
        self.se_s = se_settings or {}
        self.xrr_s = xrr_settings or {}
        self.qcm_s = qcm_settings or {}
        self.nr_s = nr_settings or {}
        self.spr_s = spr_settings or {}
        self.callback = callback or (lambda m: None)
        raw_w = tech_weights or {}
        self._weights = {t: float(raw_w.get(t, 1.0)) for t in ("SE", "XRR", "QCM", "NR", "SPR")}
        self.vary_specs = [p for p in self.all_params if p.vary]
        self._iter = 0
        self._best_chi2 = np.inf
        # Model curves from the best evaluation so far, for live plotting.
        # Replaced (never mutated) on each improvement, so a reader in
        # another thread always sees one consistent snapshot.
        self._snapshot = None
        self.result = None
        self.chain = None
        self._unit = 1.0

    def _x_to_vp(self, x):
        return {sp.key: x[i] for i, sp in enumerate(self.vary_specs)}

    def residuals(self, x):
        vp = self._x_to_vp(x)
        res_all = []
        stack = self.stack
        snap = {}            # tech -> model arrays already computed below
        n_free = len(self.vary_specs)

        active_techs = [t for t in ("SE", "XRR", "QCM", "NR", "SPR")
                        if self.tech_active.get(t) and t in self.exp_data]
        w_sum = sum(self._weights.get(t, 1.0) for t in active_techs) or 1.0

        def _sw(tech):
            return np.sqrt(self._weights.get(tech, 1.0) / w_sum)

        if self.tech_active.get("SE") and "SE" in self.exp_data:
            sw = _sw("SE")
            try:
                wl_d, psi_d, psi_err, wl_d2, del_d, del_err = self.exp_data["SE"]
                aoi = self.se_s.get("aoi", 70.0)
                fit_lo = self.se_s.get("fit_wl_min")
                fit_hi = self.se_s.get("fit_wl_max")
                m1 = _range_mask(wl_d, fit_lo, fit_hi)
                m2 = _range_mask(wl_d2, fit_lo, fit_hi)
                wl_nm = np.union1d(wl_d[m1], wl_d2[m2]) if (m1.any() or m2.any()) else np.union1d(wl_d, wl_d2)
                psi_m, del_m = compute_se(stack, wl_nm, aoi_deg=aoi, vary_params=vp)
                r_psi, r_del, w_se = se_residuals(
                    np.interp(wl_d[m1], wl_nm, psi_m), psi_d[m1],
                    psi_err[m1] if psi_err is not None else None,
                    np.interp(wl_d2[m2], wl_nm, del_m), del_d[m2],
                    del_err[m2] if del_err is not None else None)
                res_all.extend((sw * r_psi).tolist())
                res_all.extend((sw * r_del).tolist())
                snap["SE"] = {"wl": wl_nm, "psi": psi_m, "delta": del_m, "weighted": w_se,
                              "chi2": reduced_chi2(np.concatenate([r_psi, r_del]), n_free)}
            except Exception:
                res_all.extend([1e6] * 100)

        if self.tech_active.get("XRR") and "XRR" in self.exp_data:
            sw = _sw("XRR")
            try:
                Q_d, R_d, R_err, dQ_d = unpack_refl(self.exp_data["XRR"])
                m = _range_mask(Q_d, self.xrr_s.get("fit_q_min"), self.xrr_s.get("fit_q_max"))
                Q_fit, R_fit = Q_d[m], R_d[m]
                R_err_fit = R_err[m] if R_err is not None else None
                if Q_fit.size:
                    lam = self.xrr_s.get("wavelength_A", 1.5406)
                    R_m = compute_xrr(
                        stack, Q_fit,
                        wavelength_A=lam,
                        vary_params=vp,
                        use_material_sld=self.xrr_s.get("use_material_sld", True),
                        sample_length=self.xrr_s.get("sample_length", 10.0),
                        beam_height=self.xrr_s.get("beam_height", 0.05),
                        xrr_meta=self.xrr_s.get("xrr_meta", {}),
                        scale=self.xrr_s.get("scale", 1.0),
                        dtheta_deg=self.xrr_s.get("dtheta_deg", 0.03),
                        bkg=self.xrr_s.get("bkg", 1e-9),
                        dq=refl_dq(dQ_d[m], self.xrr_s) if dQ_d is not None else None)
                    r, _, w_r = refl_residuals(
                        R_m, R_fit, R_err_fit, self.xrr_s.get("log_scale", True), Q=Q_fit,
                        sigma_Q=refl_sigma_Q(Q_fit, lam, self.xrr_s.get("sigma_theta_deg", 0.004)),
                        err_floor_rel=self.xrr_s.get("err_floor_pct", 0.0) / 100.0)
                    res_all.extend((sw * r).tolist())
                    snap["XRR"] = {"x": Q_fit, "R": R_m, "weighted": w_r,
                                   "chi2": reduced_chi2(r, n_free)}
            except Exception:
                res_all.extend([1e6] * 100)

        if self.tech_active.get("NR") and "NR" in self.exp_data:
            sw = _sw("NR")
            try:
                Q_d, R_d, R_err, dQ_d = unpack_refl(self.exp_data["NR"])
                m = _range_mask(Q_d, self.nr_s.get("fit_q_min"), self.nr_s.get("fit_q_max"))
                Q_fit, R_fit = Q_d[m], R_d[m]
                R_err_fit = R_err[m] if R_err is not None else None
                if Q_fit.size:
                    R_m = compute_nr(
                        stack, Q_fit,
                        wavelength_A=self.nr_s.get("wavelength_A", 4.75),
                        vary_params=vp,
                        use_material_sld=self.nr_s.get("use_material_sld", True),
                        sample_length=self.nr_s.get("sample_length", 10.0),
                        beam_height=self.nr_s.get("beam_height", 0.05),
                        scale=self.nr_s.get("scale", 1.0),
                        dq=refl_dq(dQ_d[m], self.nr_s) if dQ_d is not None else None,
                        dq_percent=self.nr_s.get("dq_percent", 5.0),
                        bkg=self.nr_s.get("bkg", 1e-7))
                    r, _, w_r = refl_residuals(R_m, R_fit, R_err_fit,
                                               self.nr_s.get("log_scale", True), Q=Q_fit,
                                               err_floor_rel=self.nr_s.get("err_floor_pct", 0.0) / 100.0)
                    res_all.extend((sw * r).tolist())
                    snap["NR"] = {"x": Q_fit, "R": R_m, "weighted": w_r,
                                   "chi2": reduced_chi2(r, n_free)}
            except Exception:
                res_all.extend([1e6] * 100)

        if self.tech_active.get("QCM") and "QCM" in self.exp_data:
            sw = _sw("QCM")
            try:
                f_fund = self.qcm_s.get("f_fund", 5e6)
                C0 = self.qcm_s.get("C0", SARK_C0_DEFAULT)
                R1_base = self.qcm_s.get("R1_base", SARK_R1_DEFAULT)
                ov_exp = self.exp_data["QCM"]
                enabled_overtones = self.qcm_s.get("overtones")
                ov_list = (sorted(set(ov_exp.keys()) & set(enabled_overtones))
                          if enabled_overtones else sorted(ov_exp.keys()))
                fit_df_min = self.qcm_s.get("fit_df_min")
                fit_df_max = self.qcm_s.get("fit_df_max")
                res_qcm = compute_qcm(stack, f_fund=f_fund, overtones=ov_list,
                                      C0=C0, R1_base=R1_base, vary_params=vp)
                r_qcm = []
                for n in ov_list:
                    if n not in res_qcm:
                        continue
                    f_d, G_d, B_d = ov_exp[n]
                    m = qcm_fit_mask(f_d, G_d, fit_df_min, fit_df_max)
                    if not m.any():
                        continue
                    G_m, B_m = qcm_curve(res_qcm[n], f_d[m])
                    r_g = residuals_flat(G_m, G_d[m])
                    r_b = residuals_flat(B_m, B_d[m])
                    r_qcm += [r_g, r_b]
                    res_all.extend((sw * r_g).tolist())
                    res_all.extend((sw * r_b).tolist())
                if r_qcm:
                    snap["QCM"] = {"res": res_qcm, "weighted": False,
                                   "chi2": reduced_chi2(np.concatenate(r_qcm), n_free)}
            except Exception:
                res_all.extend([1e6] * 100)

        if self.tech_active.get("SPR") and "SPR" in self.exp_data:
            sw = _sw("SPR")
            try:
                aoi_d, R_d, R_err = self.exp_data["SPR"]
                m = _range_mask(aoi_d, self.spr_s.get("fit_aoi_min"),
                                self.spr_s.get("fit_aoi_max"))
                aoi_fit, R_fit = aoi_d[m], R_d[m]
                R_err_fit = R_err[m] if R_err is not None else None
                if aoi_fit.size:
                    vp_spr = dict(vp)
                    vp_spr.setdefault("__scale_spr__", self.spr_s.get("scale", 1.0))
                    vp_spr.setdefault("__offset_spr__", self.spr_s.get("offset", 0.0))
                    vp_spr.setdefault("__spr_resolution_deg__", self.spr_s.get("resolution_deg", 0.0))
                    R_m = compute_spr(
                        stack, aoi_fit,
                        wavelength_nm=self.spr_s.get("wavelength_nm", 632.8),
                        polarization=self.spr_s.get("polarization", 1.0),
                        include_oil=self.spr_s.get("include_oil", False),
                        vary_params=vp_spr)
                    r_spr = residuals_flat(R_m, R_fit, R_err_fit)
                    res_all.extend((sw * r_spr).tolist())
                    snap["SPR"] = {"x": aoi_fit, "R": R_m, "weighted": _weights(R_err_fit) is not None,
                                   "chi2": reduced_chi2(r_spr, n_free)}
            except Exception:
                res_all.extend([1e6] * 100)

        arr = np.array(res_all, dtype=float)
        c2 = float(np.sum(arr ** 2) / max(len(arr) - len(self.vary_specs), 1))
        self._iter += 1
        if c2 < self._best_chi2:
            self._best_chi2 = c2
            prev = self._snapshot
            self._snapshot = {
                "version": (prev["version"] + 1) if prev else 1,
                "iter": self._iter, "chi2": c2,
                "params": {sp.key: float(x[i]) for i, sp in enumerate(self.vary_specs)},
                "techs": snap,
            }
        if self._iter % 10 == 0:
            self.callback(f"Iter {self._iter:5d}  chi^2 = {c2:.6g}")
        return arr

    def objective(self, x):
        return 0.5 * np.sum(self.residuals(x) ** 2) / self._unit

    def _scan_points(self, width_A):
        """Enough thicknesses across width_A that the dip at the right one is not stepped over."""
        n = 100
        for tech, s in (("XRR", self.xrr_s), ("NR", self.nr_s)):
            if self.tech_active.get(tech) and tech in self.exp_data:
                Q = np.asarray(self.exp_data[tech][0], dtype=float)
                Q = Q[_range_mask(Q, s.get("fit_q_min"), s.get("fit_q_max"))]
                if Q.size:          # a fringe repeats every 2 pi / Q in thickness
                    n = max(n, int(4 * width_A * Q.max() / (2 * np.pi)))
        if self.tech_active.get("QCM") and "QCM" in self.exp_data:
            n = max(n, 1000)        # a resonance is narrow compared with how far the film moves it
        return min(n, 2000)

    def _find_start(self, x0, lo, hi):
        """The chi^2 of a film thickness has many false minima. Scan each free thickness over its bounds and
        polish the best dips, so that every algorithm starts from the deepest one found.

        shortcut: films are scanned one at a time, for up to three rounds, not in combination; stacks whose
        films mask each other may need a joint scan."""
        def polish(x):
            r = optimize.minimize(self.objective, x, method="L-BFGS-B", bounds=list(zip(lo, hi)), options={"maxiter": 30})
            return min((r.x, x), key=self.objective)

        best = x0
        films = [i for i, sp in enumerate(self.vary_specs) if sp.key.endswith(":thick") and hi[i] > lo[i]]
        for i in films * (3 if len(films) > 1 else 1):      # a film's scan is only as good as the other films' values
            sp = self.vary_specs[i]
            grid = np.linspace(lo[i], hi[i], self._scan_points(hi[i] - lo[i]))
            self.callback(f"Scanning {sp.label}: {len(grid)} values from {lo[i]:g} to {hi[i]:g}")
            tries = np.tile(best, (len(grid), 1))
            tries[:, i] = grid
            cost = np.array([self.objective(x) for x in tries])
            edge = np.r_[np.inf, cost, np.inf]
            dips = np.flatnonzero((cost <= edge[:-2]) & (cost <= edge[2:]))
            dips = dips[np.argsort(cost[dips])][:5]
            best = min([polish(x) for x in (best, *tries[dips])], key=self.objective)
        return best

    def run(self, algorithm="L-BFGS-B", n_walkers=32, n_steps=500):
        if not self.vary_specs:
            raise ValueError("No parameters selected for fitting.")
        x0 = np.array([sp.value for sp in self.vary_specs])
        lo = np.array([sp.lo for sp in self.vary_specs])
        hi = np.array([sp.hi for sp in self.vary_specs])
        bnds = list(zip(lo, hi))
        self._iter = 0
        self._best_chi2 = np.inf
        self._snapshot = None
        self.callback(f"Starting {algorithm}  ({len(self.vary_specs)} free params)...")
        x0 = np.clip(x0, lo, hi)
        self._unit = 1.0            # unweighted QCM residuals are ~1e-3: rescale, or L-BFGS-B stops at once
        self._unit = min(1.0, self.objective(x0)) or 1.0
        x0 = self._start = self._find_start(x0, lo, hi)

        if algorithm == "L-BFGS-B":
            res = optimize.minimize(self.objective, x0, method="L-BFGS-B",
                                    bounds=bnds, options={"maxiter": 2000, "ftol": 1e-12})
            self.result = res
            self._finalise(res.x)
        elif algorithm == "Nelder-Mead":
            res = optimize.minimize(self.objective, x0, method="Nelder-Mead",
                                    options={"maxiter": 20000, "xatol": 1e-6,
                                             "fatol": 1e-8, "adaptive": True})
            self.result = res
            self._finalise(res.x)
        elif algorithm == "Differential Evolution":
            res = optimize.differential_evolution(
                self.objective, bnds, x0=x0, maxiter=1000, tol=1e-8,
                seed=42, workers=1, polish=True,
                callback=lambda xk, convergence:
                    self.callback(f"DE  conv={convergence:.4f}"))
            self.result = res
            self._finalise(res.x)
        elif algorithm == "Basin-Hopping":
            minimizer_kwargs = dict(method="L-BFGS-B", bounds=bnds,
                                    options={"maxiter": 500})
            res = optimize.basinhopping(
                self.objective, x0, niter=200, T=1.0,
                minimizer_kwargs=minimizer_kwargs,
                callback=lambda x, f, acc:
                    self.callback(f"BH  f={f:.6g}  accepted={acc}"))
            self.result = res
            self._finalise(res.x)
        elif algorithm == "DREAM (emcee)":
            if not _HAS_EMCEE:
                raise ImportError("emcee required for DREAM.  pip install emcee")
            ndim = len(self.vary_specs)
            nwalk = max(n_walkers, 2 * ndim + 2)
            if nwalk % 2 != 0:
                nwalk += 1

            def log_prob(x):
                if np.any(x < lo) or np.any(x > hi):
                    return -np.inf
                return -0.5 * np.sum(self.residuals(x) ** 2)

            p0 = np.clip(
                np.array([x0 + 1e-4 * np.random.randn(ndim) for _ in range(nwalk)]),
                lo, hi)
            sampler = emcee.EnsembleSampler(nwalk, ndim, log_prob)
            burn = min(200, n_steps // 4)
            self.callback("Burning in...")
            sampler.run_mcmc(p0, burn, progress=False)
            p0_burn = sampler.get_last_sample().coords
            sampler.reset()
            self.callback(f"Production run ({n_steps} steps)...")
            sampler.run_mcmc(p0_burn, n_steps, progress=False)
            self.chain = sampler.get_chain(flat=True)
            tau = sampler.get_autocorr_time(quiet=True)
            self.callback(f"DREAM done. tau={np.mean(tau):.1f}")
            lp = sampler.get_log_prob(flat=True)
            best = self.chain[np.argmax(lp)]
            self._finalise(best)
        else:
            raise ValueError(f"Unknown algorithm: {algorithm}")

    def _finalise(self, x_best):
        x_best = np.clip(x_best, [sp.lo for sp in self.vary_specs], [sp.hi for sp in self.vary_specs])
        x_best = min((x_best, self._start), key=self.objective)     # never end worse than the start
        for i, sp in enumerate(self.vary_specs):
            sp.value = float(x_best[i])
        self.callback(f"Done.  Best chi^2 = {self._best_chi2:.6g}")
        for sp in self.vary_specs:
            self.callback(f"  {sp.label:<36s} = {sp.value:.6g}")

    def best_vary_params(self):
        return {sp.key: sp.value for sp in self.vary_specs}


# ═══════════════════════════════════════════════════════════════════════════
# 9. SLAB MODEL JSON LOADER
# ═══════════════════════════════════════════════════════════════════════════

def load_slab_model(path):
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    return normalize_stack(data)


def normalize_stack(data):
    """Take a parsed slab-model dict and return (stack, data) with roles
    normalised and consistent."""
    stack = data.get("stack")
    if stack is None:
        ambient = data.get("ambient", {})
        substrate = data.get("substrate", {})
        layers = data.get("layers", [])
        ambient.setdefault("role", "ambient")
        substrate.setdefault("role", "substrate")
        for i, lay in enumerate(layers):
            lay.setdefault("role", "layer")
            lay.setdefault("index", i + 1)
        stack = [ambient] + layers + [substrate]
    if stack:
        stack[0].setdefault("role", "ambient")
        stack[-1].setdefault("role", "substrate")
        for e in stack[1:-1]:
            e.setdefault("role", "layer")
    for e in stack:
        if "role" not in e:
            idx = e.get("index", 0)
            e["role"] = "ambient" if idx == 0 else ("substrate" if idx == -1 else "layer")
    return stack, data


def angle_deg_to_Q(angle_deg, wavelength_A=1.5406):
    theta_rad = np.radians(np.asarray(angle_deg) / 2.0)
    return 4.0 * np.pi * np.sin(theta_rad) / wavelength_A


# ═══════════════════════════════════════════════════════════════════════════
# 10. SUBSTRATE SWAPPING
# ═══════════════════════════════════════════════════════════════════════════

_SUBSTRATE_LIB_PATH = os.path.join(os.path.dirname(__file__), "substrates", "library.json")
_substrate_lib_cache = None


def load_substrate_library():
    global _substrate_lib_cache
    if _substrate_lib_cache is None:
        with open(_SUBSTRATE_LIB_PATH, encoding="utf-8") as fh:
            _substrate_lib_cache = json.load(fh)
    return _substrate_lib_cache


def list_substrates():
    lib = load_substrate_library()
    out = []
    for key, entry in lib.items():
        if key.startswith("_"):
            continue
        out.append({
            "key": key,
            "label": entry.get("label", key),
            "category": entry.get("category", ""),
            "description": entry.get("description", ""),
            "applicable_techniques": entry.get("applicable_techniques", []),
        })
    return out


def apply_substrate(stack, substrate_key):
    """
    Replace the substrate-side of a stack (everything from the first
    role='substrate' entry onward — there is exactly one — plus any
    existing pre-substrate "fixed" support layers tagged
    is_substrate_support=True) with the chosen substrate's stack
    definition from the library. Film layers deposited by the user
    (role='layer' without is_substrate_support) are preserved untouched
    and re-stacked on top of the new substrate stack.
    """
    lib = load_substrate_library()
    if substrate_key not in lib:
        raise KeyError(f"Unknown substrate key: {substrate_key}")
    sub_def = lib[substrate_key]
    sub_stack = copy.deepcopy(sub_def["stack"])
    substrates_dir = os.path.dirname(_SUBSTRATE_LIB_PATH)
    for e in sub_stack:
        e["is_substrate_support"] = True
        e["_json_dir"] = substrates_dir

    stack = copy.deepcopy(stack)
    ambient = stack[0]
    user_film_layers = [e for e in stack[1:-1]
                        if not e.get("is_substrate_support")]
    new_stack = [ambient] + user_film_layers + sub_stack
    return new_stack


def substrate_choices_for_technique(technique):
    return [s for s in list_substrates()
            if technique in s.get("applicable_techniques", [])]