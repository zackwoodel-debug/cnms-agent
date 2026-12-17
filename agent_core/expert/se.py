"""Deterministic spectroscopic ellipsometry checks. Equations, pages and conventions: equations.py."""
import cmath
import math
import re

from . import checks
from .checks import _finding, _given, _number
from .equations import RECORDS

VERIFIED_REFELLIPS = "0.0.6"      # version the analytic comparisons in tests/test_expert.py were run with
TOLERANCE_DEG = 1e-6              # largest accepted difference between ModalFit and the analytic film formula
MAX_POINTS = 20
FORWARD_KEYS = ("wavelength_nm", "aoi_deg", "ambient_n", "film_n", "film_k", "film_thickness_nm", "substrate_n", "substrate_k")

_N = r"(?:\d+(?:\.\d+)?|\.\d+)"
_COMPLEX = rf"[-+]?\s*(?:{_N}\s*[-+]\s*{_N}?[ij]|{_N}?[ij]|{_N})(?![\w^]|\.\d)"
_RHO = re.compile(r"(?:ρ|\brho)\s*(?:=|≡|is)\s*tan\s*\(?\s*(?:psi|ψ)\s*\)?\s*[·*×]?\s*(?:exp|e\s*\^)\s*[(\[{]?\s*([-+]?)\s*"
                  r"[ij]\s*[·*]?\s*(?:delta|[Δ∆])", re.I)
_PSI_DELTA = re.compile(r"(?:\bpsi\b|ψ).{0,20}(?:\bdelta\b|[Δ∆])", re.I)


def extract(question):
    """r_p, r_s and the rho convention as written in the text. Other values need key=value."""
    q, out = checks.clean(question), {}
    for key, letter in (("r_p", "p"), ("r_s", "s")):
        m = re.search(rf"\br_?{letter}\s*(?:=|≡|is)\s*(?P<value>{_COMPLEX})?", q)
        if m:
            out[key] = re.sub(r"\s", "", m["value"] or "") or "unreadable"
    m = _RHO.search(q)
    if m:
        out["rho_convention"] = (m[1] or "+") + "i"
    return out


def gates(question, inputs, typed, calculation):
    """Findings that settle a question about the user's own ellipsometry numbers."""
    if {"r_p", "r_s", "rho_convention"} & set(inputs):
        return [psi_delta(inputs)]
    if set(FORWARD_KEYS) & typed or (_PSI_DELTA.search(question) and re.search(r"\d\s*(?:nm|°|deg|eV)", question) and (
            calculation or re.search(r"\b(?:predict|simulat)\w*", question, re.I))):
        return [se_forward(inputs)]
    return []


def _complex(v):
    try:
        z = complex(re.sub(r"\s", "", str(v)).replace("i", "j"))
    except ValueError:
        return None
    return z if cmath.isfinite(z) else None


def _delta_deg(rho):
    d = math.degrees(cmath.phase(rho)) % 360
    return 0.0 if 360 - d < 1e-9 else d


# ── Psi and Delta from reflection coefficients ───────────────────────────────
def psi_delta(inputs):
    missing, bad, warn, values, statement = [], [], [], {}, None
    r = {}
    for key in ("r_p", "r_s"):
        if not _given(inputs, key):
            missing.append(f"the complex reflection coefficient {key}, for example {key}=0.3+0.4i")
        else:
            r[key] = _complex(inputs[key])
            if r[key] is None:
                bad.append(f"{key} = {inputs[key]!r} is not a finite complex number such as 0.3+0.4i")
    conv = str(inputs.get("rho_convention") or "").replace(" ", "")
    if not conv:
        missing.append("the convention: rho = tan(Psi) exp(i Delta) or rho = tan(Psi) exp(-i Delta) (rho_convention=+i or -i)")
    elif conv not in ("+i", "-i"):
        bad.append(f"the rho convention must be +i or -i, got {conv!r}")
    if r.get("r_s") == 0:
        bad.append("r_s = 0, so rho = r_p / r_s is undefined")
    if not bad and not missing:
        rho = r["r_p"] / r["r_s"]
        values = {"psi_deg": math.degrees(math.atan(abs(rho)))}
        head = f"Under ρ = tan(Ψ) exp({conv}Δ), r_p = {inputs['r_p']} and r_s = {inputs['r_s']} give Ψ = {values['psi_deg']:.3f}°"
        if rho == 0:
            warn.append("r_p = 0, so the phase Δ is undefined.")
            statement = head + "; Δ is undefined."
        else:
            values["delta_deg"] = _delta_deg(rho if conv == "+i" else rho.conjugate())
            statement = head + f" and Δ = {values['delta_deg']:.3f}° (range 0° ≤ Δ < 360°)."
    return _finding(
        "psi_delta", "fail" if bad else "insufficient_evidence" if missing else "warn" if warn else "pass",
        bad + ["Missing " + m + "." for m in missing] + warn or [statement],
        "The arithmetic of Ψ and Δ from the stated r_p, r_s and convention.",
        "That r_p and r_s are right, or that they use the time and sign convention that goes with this ρ "
        "(exp(+iΔ) with N = n − ik, exp(−iΔ) with N = n + ik).",
        [RECORDS["psi_delta"]["source"]], values, statement)


# ── one isotropic film on a substrate ────────────────────────────────────────
def _film_rho(wl, aoi, n0, n1, d, n2):
    """rho from the analytic film formula, N = n - ik. Independent of refellips; used to cross-check it."""
    s0 = n0 * math.sin(math.radians(aoi))
    c0, c1, c2 = (cmath.sqrt(1 - (s0 / n) ** 2) for n in (n0, n1, n2))

    def p(a, ca, b, cb):
        return (b * ca - a * cb) / (b * ca + a * cb)

    def s(a, ca, b, cb):
        return (a * ca - b * cb) / (a * ca + b * cb)
    phase = cmath.exp(-4j * math.pi * d * n1 * c1 / wl)
    rp, rs = ((f(n0, c0, n1, c1) + f(n1, c1, n2, c2) * phase) / (1 + f(n0, c0, n1, c1) * f(n1, c1, n2, c2) * phase) for f in (p, s))
    return rp / rs


def _modalfit(wl, aoi, v):
    """(psi, delta) from ModalFit's production forward model."""
    import numpy as np
    from .. import config                           # noqa: F401  puts modalfit_chat/ on the import path
    import physics

    def layer(role, n, k, d=0.0):
        return {"role": role, "label": role, "optical": {"model": "scalar", "params": {"n": n, "k": k}},
                "structural": {"thickness": {"value": d * 10, "unit": "A"}, "roughness": {"value": 0.0}}}
    psi, delta = physics.compute_se([layer("ambient", v["ambient_n"], 0.0), layer("layer", v["film_n"], v["film_k"], v["film_thickness_nm"]),
                                     layer("substrate", v["substrate_n"], v["substrate_k"])], np.array([wl]), aoi)
    return float(psi[0]), float(delta[0])


def se_forward(inputs):
    label = {"wavelength_nm": "the wavelength in nm", "aoi_deg": "the angle of incidence from the surface normal, in degrees",
             "ambient_n": "the ambient index (ambient_n=1 for air)", "film_n": "the film index n at that wavelength",
             "film_k": "the film extinction coefficient k at that wavelength (film_k=0 if transparent)",
             "film_thickness_nm": "the film thickness in nm (0 for a bare substrate)",
             "substrate_n": "the substrate index n at that wavelength", "substrate_k": "the substrate k at that wavelength"}
    missing, bad, warn, v = [], [], [], {}
    for key in FORWARD_KEYS:
        if not _given(inputs, key):
            missing.append(f"{label[key]} ({key}=...)")
            continue
        many = key in ("wavelength_nm", "aoi_deg")
        x = [_number(p) for p in str(inputs[key]).split(",")] if many else [_number(inputs[key])]
        ok = {"aoi_deg": lambda a: 0 < a < 90}.get(key, (lambda a: a >= 0) if key in ("film_k", "substrate_k", "film_thickness_nm") else lambda a: a > 0)
        if any(a is None or not ok(a) for a in x):
            bad.append(f"{key} = {inputs[key]!r} is not a physical value")
        v[key] = x if many else x[0]
    if not bad and not missing and len(v["wavelength_nm"]) * len(v["aoi_deg"]) > MAX_POINTS:
        bad.append(f"at most {MAX_POINTS} wavelength and angle pairs")

    values, statement, have = {}, None, checks.installed("refellips")
    if not bad and not missing:
        n1, n2 = complex(v["film_n"], -v["film_k"]), complex(v["substrate_n"], -v["substrate_k"])
        points, worst = [], 0.0
        try:
            for wl in v["wavelength_nm"]:
                for aoi in v["aoi_deg"]:
                    psi, delta = _modalfit(wl, aoi, v)
                    rho = _film_rho(wl, aoi, v["ambient_n"], n1, v["film_thickness_nm"], n2)
                    diff = max(abs(psi - math.degrees(math.atan(abs(rho)))), abs((delta - _delta_deg(rho) + 180) % 360 - 180))
                    worst = max(worst, diff if math.isfinite(diff) else math.inf)
                    points.append({"wavelength_nm": wl, "aoi_deg": aoi, "psi_deg": psi, "delta_deg": delta % 360})
        except (ImportError, ArithmeticError, ValueError) as exc:
            missing.append(f"a working ModalFit forward model ({type(exc).__name__}: {exc})")
        else:
            if worst > TOLERANCE_DEG:
                bad.append(f"ModalFit and the analytic film formula differ by {worst:.2g}°, more than {TOLERANCE_DEG:g}°; no value is given")
            else:
                values = {"points": points, "max_difference_deg": worst}
                statement = "Predicted " + "; ".join(f"at {p['wavelength_nm']:g} nm and {p['aoi_deg']:g}°: Ψ = {p['psi_deg']:.3f}°, "
                                                     f"Δ = {p['delta_deg']:.3f}°" for p in points) + " (0° ≤ Δ < 360°)."
                if len(v["wavelength_nm"]) > 1:
                    warn.append("The same n and k were used at every wavelength; real materials are dispersive.")
                if have != VERIFIED_REFELLIPS:
                    warn.append(f"refellips {have} is installed; the test comparisons were made with {VERIFIED_REFELLIPS}.")
    return _finding(
        "se_forward", "fail" if bad else "insufficient_evidence" if missing else "warn" if warn else "pass",
        bad + ["Missing " + m + "." for m in missing] + warn
        or [f"ModalFit and the independent analytic film formula agree within {TOLERANCE_DEG:g}° (largest difference {worst:.1e}°)."],
        "Ψ and Δ of one flat isotropic film on a substrate for exactly the stated inputs.",
        "That the optical constants, thickness or layer model describe your sample. Roughness, gradients, anisotropy, "
        "depolarization and bandwidth are not included.",
        [f"ModalFit compute_se with refellips {have}", RECORDS["se_forward"]["source"]], values, statement)


def asks_nk_convention(question):
    """About the two conventions themselves, not only using one of them."""
    q = checks.clean(question)
    signs = set(re.findall(r"\bn\s*([+-]|±)\s*[ij]\s*[·*]?\s*k\b", q, re.I))
    return len(signs) > 1 or bool(signs and ("±" in signs or re.search(r"\bconventions?\b|\bsigns?\b|\bdiffer|\bmeans?\b", q, re.I)))


def nk_convention():
    text = ("Both describe the same material, with k ≥ 0 for absorption. Optics writes N = n − ik with ρ = tan(Ψ) exp(iΔ); "
            "physics writes N = n + ik with ρ = tan(Ψ) exp(−iΔ). Mixing them flips the sign of Δ, so check which one your software uses.")
    return _finding("nk_convention", "pass", ["Reviewed against the page images; the extracted PDF text loses these symbols."],
                    "The pairing of refractive index and ρ conventions in the cited book.",
                    "Which convention your data file or software uses.", [RECORDS["nk_convention"]["source"]], {}, text)


# ── model assumptions and claims no fit statistic can support ────────────────
def cauchy(question):
    q = checks.clean(question)
    stated = re.search(r"non-?absorbing|(?<!not )(?<!un)\btransparent (?:over|in|across|at|everywhere|there)|\b(?:film|layer|it) is transparent", q, re.I)
    absorbs = re.search(r"(?<!non)(?<!non-)(?<!not )\babsorb|\bopaque|\bmetal|not transparent|\bband ?gap|\bk\s*(?:>|≠|!=)\s*0", q, re.I)
    ok = stated and not absorbs
    reason = ("You stated that the film is transparent there. That was not checked." if ok else
              "The question describes absorption, but the Cauchy equation sets k = 0." if absorbs else
              "Not stated whether the film is transparent over the whole fitted range; the Cauchy equation sets k = 0.")
    return _finding(
        "cauchy_transparency", "pass" if ok else "warn", [reason],
        "Whether a transparent Cauchy layer is consistent with what the question says about absorption.",
        "Where your film absorbs, or that the fit is right.", [RECORDS["cauchy_transparency"]["source"]], {},
        None if ok else "A transparent Cauchy model (k = 0) is not justified over a range where the film absorbs. Limit the fit to "
                        "the transparent range, or use a model that includes absorption.")


_NOT = r"\b(?:not|no|never|cannot|neither|without|wrong|false|incorrect|unjustified|invalid)\b|n['’]t\b"
_LOW_MSE = (r"\b(?:low|lower|lowest|small|smaller|smallest|minimum|minimal|minimi[sz]\w*|good|best|acceptable)\b[^.;?!]{0,40}"
            r"(?:\bMSE\b|chi-?\s?squared?|χ|\bfit\b|\bresiduals?\b)|(?:\bMSE\b|chi-?\s?squared?|χ²?)\s+(?:is|was)\s+(?:[\d.]+ and )?(?:(?:very|really|so|quite) )?(?:low|small|good|minimal)")
_UNIQUE = r"\bunique\w*|\bcorrect\b|\bright\b|\btrue\b|\bthe only\b|\bonly (?:solution|answer|model|thickness)"
_PROVES = (r"\b(?:prov\w+|proof|guarantee\w*|ensur\w+|confirm\w*|mean\w*|show\w*|establish\w*|demonstrat\w+|impl(?:y|ies)|indicat\w+|verif\w+|giv\w+|yield\w*"
           r"|sufficient|is|are|must)\b")


def asks_uniqueness(question):
    q = checks.clean(question)
    return bool(re.search(_LOW_MSE, q, re.I) and re.search(_UNIQUE + r"|\b(?:prov\w+|proof|confirm\w*|guarantee\w*)\b|\bmust be\b", q, re.I))


def uniqueness():
    f = _finding(
        "fit_uniqueness", "fail", ["Claim rejected: a low MSE or chi-squared alone does not prove that a thickness or model is unique or correct."],
        "That this claim does not follow from a low MSE.", "Whether your thickness is right or wrong.",
        ["Built-in rule: agent_core/expert/se.py uniqueness"])
    f["statement"] = ("No. A low MSE shows that the model reproduces the data, not that the thickness is unique or correct. Other "
                      "combinations of thickness and optical constants can fit equally well. Check parameter correlations, "
                      "a thickness uniqueness scan and independent measurements.")
    return f


_DIRECT = (r"\b(?:measur\w*|determin\w*|gives?|obtain\w*|reads?)\b[^.;]{0,40}\bthickness\w*\b[^.;]{0,30}\bdirectly\b"
           r"|\bdirectly\s+(?:measur\w*|determin\w*|gives?|obtain\w*)\b[^.;]{0,30}\bthickness")


def asks_direct_thickness(question):
    q = checks.clean(question)
    return bool(re.search(r"ellipsometr|\bSE\b", q, re.I) and re.search(_DIRECT + r"|\bthickness\b[^.?]{0,30}\bmeasured directly", q, re.I))


def direct_thickness():
    f = _finding(
        "direct_thickness", "fail", ["Claim rejected: ellipsometry measures Psi and Delta; thickness comes from fitting a layer model."],
        "That thickness is a fitted, model-dependent result.", "Whether a particular fitted thickness is right.",
        ["Built-in rule: agent_core/expert/se.py direct_thickness", "Ellipsometry Agent Training Guide (group draft), sections 1 and 14"])
    f["statement"] = ("No. Ellipsometry measures the change in polarization (Psi and Delta). Thickness is obtained by fitting a "
                      "layered optical model to those data, so it is only as good as the model and the optical constants used.")
    return f


def backside(question):
    """Transparent substrates reflect from their back face too, which a one-sided model does not include."""
    q = checks.clean(question)
    if re.search(r"\bQCM\b|\bAT-cut\b|quartz (?:crystal|sensor|resonator)|\bHz\b", q, re.I):   # a QCM sensor is quartz too
        return None
    if not re.search(r"\b(?:glass|sapphire|quartz|fused silica|BK7|transparent substrate|on (?:mica|MgO|SrTiO3|STO|LaAlO3|LAO))\b(?!\s+transition)", q, re.I):
        return None
    return _finding(
        "backside_reflection", "warn", ["The question names a substrate that is transparent over at least part of the usual range."],
        "That backside reflections are a likely error source to rule out.", "That they are the cause in your measurement.",
        ["Built-in rule: agent_core/expert/se.py backside", "Ellipsometry Agent Training Guide (group draft), section 15.3"], {},
        "On a transparent substrate, light reflected from the backside can reach the detector and spoil the fit. Suppress it "
        "(roughen or blacken the backside, use backside tape or a wedged substrate) or include it in the model, then refit.")


def unsupported_claim(text, uniqueness_asked=False):
    """Why a model-written statement may not be shown, or None. Same rules as the two checks above.
    uniqueness_asked: the question's own claim was just rejected, so no statement may affirm it, with or without naming the MSE.
    shortcut: word patterns, not understanding; use a larger checker model if rephrased claims get through."""
    for sentence in re.split(r"(?<=[.;?!])\s", checks.clean(text)):
        m = re.search(rf"(?:{_LOW_MSE}).*?{_PROVES}.*?(?:{_UNIQUE})|(?:{_LOW_MSE}),.*?(?:{_UNIQUE})"
                      rf"|(?:{_UNIQUE}).*?\b(?:because|since|as|given|due to|by)\b.*?(?:{_LOW_MSE})"
                      rf"|(?:{_LOW_MSE}) (?:prov|confirm|guarantee|establish|verif)\w*|\b(?:proven|confirmed|guaranteed|established|verified) by\b.*?(?:{_LOW_MSE})",
                      sentence, re.I)
        if not m and uniqueness_asked and not re.search(r"\b(?:if|when|whether|unless|only|test|check)\b", sentence, re.I):
            m = re.search(rf"\b(?:is|are|must be)\b[^,;]*?(?:{_UNIQUE})", sentence, re.I)
        if m and not re.search(_NOT, sentence[:m.end()], re.I):
            return "A low MSE or chi-squared alone does not prove that a result is unique or correct."
        if re.search(r"\bcauchy\b", sentence, re.I) and re.search(r"(?<!non)(?<!non-)\babsorbing|\bopaque|\bmetal", sentence, re.I) \
                and not re.search(_NOT + r"|urbach|weakly|partially|extend|convert|replace|instead|unless|only", sentence, re.I):
            return "A transparent Cauchy model (k = 0) is not justified over an absorbing range."
        m = re.search(_DIRECT, sentence, re.I)
        if m and not re.search(_NOT, sentence[:m.end()], re.I):
            return "Ellipsometry does not measure thickness directly; thickness comes from fitting a model."
    return None
