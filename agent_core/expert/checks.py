"""Deterministic checks of the Physics & Software Checker. Plain Python, no model.

Every check returns a finding:
  {check, status, method, reasons, values, establishes, does_not_establish, sources, statement?}
status: pass | warn | fail | insufficient_evidence. A pass covers only the named
check. Missing input is reported, never filled with a default.
"""
import importlib
import importlib.metadata
import inspect
import math
import re
import unicodedata
from decimal import Decimal

from .equations import RECORDS

ORDER = ["pass", "warn", "insufficient_evidence", "fail"]
INPUT_KEYS = {
    "angle_deg", "convention", "wavelength_angstrom", "claimed_q",                       # specular Q
    "scan_axis",                                                                         # Rigaku .ras export
    "loader", "columns", "q_unit", "dr", "dq",                                           # reflectivity file
    "delta_f_hz", "delta_f_kind", "overtone", "baseline", "medium", "film", "dissipation", "calibration",  # QCM
    "r_p", "r_s", "rho_convention",                                                      # ellipsometry, see se.py
    "wavelength_nm", "aoi_deg", "ambient_n", "film_n", "film_k", "film_thickness_nm", "substrate_n", "substrate_k",
}
VERIFIED_REFNX = "0.1.67"         # tests/test_expert.py checks the loader facts below against it
PYTHON_PACKAGES = ("refnx", "refellips", "periodictable", "scipy", "numpy")

_NUM = r"([-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)"
_DEG = r"\s*(?:°|deg(?:rees?)?\b)"
_IS = r"\s*(?:=|:|≈|of|is|at)?\s*"


def worst(statuses):
    return max(statuses, key=ORDER.index, default=None)


def _finding(check, status, reasons, establishes, not_established, sources, values=None, statement=None):
    f = {"check": check, "status": status, "method": "deterministic", "reasons": reasons, "values": values or {},
         "establishes": establishes, "does_not_establish": not_established, "sources": sources}
    if statement and status in ("pass", "warn"):
        f["statement"] = statement
    return f


def _number(v):
    """Finite float, or None."""
    if isinstance(v, bool):
        return None
    try:
        x = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return x if math.isfinite(x) else None


def _given(inputs, key):
    v = inputs.get(key)
    return v is not None and str(v).strip().lower() not in ("", "unknown", "none", "no", "?", "n/a")


# ── reading inputs out of a question ─────────────────────────────────────────
_NOT_AN_ANGLE = re.compile(r"(?:Δ|delta|spacing|separation|resolution|offset|step|width|divergence|error|uncertainty"
                           r"|difference)\W*(?:(?:of|in|is)\W*)?$", re.I)


def clean(q):
    """One spelling for what papers paste in (and gpt-oss writes): whitespace, hyphen, minus and dash signs, the angstrom sign."""
    return unicodedata.normalize("NFC", " ".join(q.split()).translate({0x2010: "-", 0x2011: "-", 0x2212: "-", 0x2013: "-"}))


def extract(q):
    """Values stated in the text. key=value works for every INPUT_KEYS name."""
    q, out = clean(q), {}
    for k, quoted, bare in re.findall(r'\b(' + "|".join(INPUT_KEYS) + r')\s*=\s*(?:"([^"]*)"|([^\s;]+))', q):
        out[k] = quoted or bare.rstrip(".?,")
    cols = re.search(r"\bcolumns\s*=\s*([\w/]+(?:\(%\))?(?:\s*,\s*[\w/]+(?:\(%\))?)*)", q)
    if cols:
        out["columns"] = cols[1]

    two = re.search(r"(?:\b2\s*-?\s*(?:theta|θ)|\b(?:two|2)[ -]theta|\btth)" + _IS + _NUM + _DEG, q, re.I)
    rest = q[:two.start()] + " " * len(two[0]) + q[two.end():] if two else q
    one = re.search(r"(?<![\w-])(?:theta|θ)" + _IS + _NUM + _DEG, rest, re.I)
    plain = None if two or one else re.search(r"\bangles?\b(?: of incidence)?" + _IS + _NUM + _DEG, q, re.I)
    named = [m for m in (two, one, plain) if m]
    if named and (len(re.findall(_NUM + _DEG, q, re.I)) > len(named)
                  or any(_NOT_AN_ANGLE.search(q[max(0, m.start() - 30):m.start()]) for m in named)):
        out["angle_deg"] = "ambiguous"
    elif two and one:
        agree = math.isclose(float(two[1]), 2 * float(one[1]), rel_tol=1e-6)
        out.update(angle_deg=one[1], convention="theta" if agree else "conflicting theta and 2theta values")
    elif two or one:
        out.update(angle_deg=(two or one)[1], convention="2theta" if two else "theta")
    elif plain:
        out.setdefault("angle_deg", plain[1])

    wl = re.search(r"(?:\bwavelength|λ|\blambda)" + _IS + _NUM + r"\s*(?:Å|angstroms?\b|A\b)", q, re.I)
    if wl:
        out["wavelength_angstrom"] = wl[1]
    cq = re.search(r"\bQz?\s*(?:=|≈|is|of)\s*" + _NUM + r"(?!\.?\d|\s*π|\s*-?\s*(?:theta|θ))\s*(nm)?", q)
    if cq:
        out["claimed_q"] = str(Decimal(cq[1]) / 10) if cq[2] else cq[1]

    df = re.search(r"(?:Δ\s*f|\bdelta[ _-]?f|\bfrequency (?:has )?(shift|change|drop|fell|fall|decreas|increas|rose|ris)\w*)"
                   r"(?:\s*/\s*n)?(?:\s*(?:=|:|≈|of|is|was|by|at)){0,2}\s*" + _NUM + r"\s*Hz", q, re.I)
    if df:
        down = (df[1] or "").lower() in ("drop", "fell", "fall", "decreas") and df[2][0].isdigit()
        out["delta_f_hz"] = "-" * down + df[2]
    raw = re.search(r"\braw\b|\b(?:un|non-?|not )normali[sz]ed", q, re.I)
    normalized = re.search(r"(?<!un)(?<!non)(?<!non-)(?<!not )\bnormali[sz]ed|Δ\s*f\s*/\s*n", q, re.I)
    if bool(raw) != bool(normalized):
        out.setdefault("delta_f_kind", "raw" if raw else "normalized")
    n = re.search(r"\bn\s*=\s*(\d+)|\b(\d+)(?:st|nd|rd|th) overtone|\bovertone\s+(\d+)", q, re.I)
    if n:
        out.setdefault("overtone", next(g for g in n.groups() if g))
    return out


# ── specular Q ───────────────────────────────────────────────────────────────
def specular_q(inputs):
    missing, bad, values = [], [], {}
    conv, angle, wl = inputs.get("convention"), None, None
    if not _given(inputs, "convention"):
        missing.append("the angle convention: say whether the angle is theta or 2theta")
    elif conv not in ("theta", "2theta"):
        bad.append(f"convention must be theta or 2theta, got: {conv}")
    if not _given(inputs, "angle_deg"):
        missing.append("the angle, in degrees")
    elif inputs["angle_deg"] == "ambiguous":
        missing.append("one single angle: the question gives several angles, a range or a difference")
    else:
        angle = _number(inputs["angle_deg"])
        if angle is None or not 0 <= angle <= (180 if conv == "2theta" else 90):
            bad.append(f"angle {inputs['angle_deg']!r} is not a physical {conv or 'theta'} angle in degrees")
    if not _given(inputs, "wavelength_angstrom"):
        missing.append("the wavelength, in angstroms (no default source is assumed)")
    else:
        wl = _number(inputs["wavelength_angstrom"])
        if wl is None or wl <= 0:
            bad.append(f"wavelength {inputs['wavelength_angstrom']!r} must be a positive finite number of angstroms")

    statement = None
    reasons = bad or ["Missing " + m + "." for m in missing]
    if not reasons:
        q = 4 * math.pi * math.sin(math.radians(angle / 2 if conv == "2theta" else angle)) / wl
        values = {"q_inv_angstrom": q}
        statement = f"For {conv} = {angle:g}° and λ = {wl:g} Å, specular Q = 4π sin(θ)/λ = {q:.8f} Å⁻¹."
        reasons = [statement]
        if _given(inputs, "claimed_q"):
            text = str(inputs["claimed_q"])
            claimed, digits = _number(text), len(text.partition(".")[2])
            if claimed is None or abs(claimed - q) > 0.5 * 10 ** -digits + 1e-12:
                bad.append("claimed Q")
                reasons = [f"The stated Q = {text} Å⁻¹ does not match. " + statement]
    return _finding(
        "specular_q", "fail" if bad else "insufficient_evidence" if missing else "pass", reasons,
        "The arithmetic of Q = 4π sin(θ)/λ for the stated angle, convention and wavelength.",
        "Instrument alignment, zero offset, refraction inside a layer, or anything about a fit.",
        ["Built-in formula: agent_core/expert/checks.py specular_q"], values, statement)


# ── reflectivity file layout ─────────────────────────────────────────────────
_ROLES = {"q": "Q", "qz": "Q", "r": "R", "refl": "R", "reflectivity": "R",
          "dr": "dR", "rerr": "dR", "sigmar": "dR", "dq": "dQ", "dqz": "dQ", "qerr": "dQ", "sigmaq": "dQ",
          "dqq": "dQ/Q", "drr": "dR/R"}
_PER_A = {"1/angstrom", "1/å", "1/a", "å^-1", "a^-1", "å⁻¹", "angstrom^-1"}
_PER_NM = {"1/nm", "nm^-1", "nm⁻¹"}
_LOADER_FACTS = {
    "modalfit": ("ModalFit load_nr_generic, and load_xrr_generic for XRR text files, read columns by position: Q, R, then dR, then dQ. They fail on a "
                 "header line that does not start with #, do not convert units, and ModalFit treats dQ as FWHM unless the setting 'dQ column is 1σ (ORSO)' is on.",
                 "modalfit_chat/loaders.py load_nr_generic; modalfit_chat/physics.py refl_dq"),
    "refnx": (f"refnx {VERIFIED_REFNX} ReflectDataset reads plain text columns by position: Q, R, dR, dQ. It does not "
              "convert units, and its models use dQ as FWHM.",
              f"refnx {VERIFIED_REFNX} refnx/dataset/data1d.py, refnx/reflect/reflect_model.py"),
}


def modalfit_dq():
    return {**_finding(
        "modalfit_dq_convention", "pass", ["Compared with this checkout by tests/test_expert.py."],
        "What this checkout of ModalFit does with dQ.", "Which convention your file uses, or its real resolution.",
        ["modalfit_chat/loaders.py load_nr_generic, load_xrr_generic; modalfit_chat/physics.py refl_dq, compute_nr, compute_xrr; "
         "modalfit_chat/session_store.py SessionState"], {},
        "ModalFit reads the fourth column of a plain-text XRR or NR file as dQ and treats it as FWHM unless the setting 'dQ column is 1σ (ORSO)' is on, "
        "which multiplies it by 2.355. That setting is off by default. Without a dQ column, NR assumes a constant dQ/Q of 5 % and XRR a constant "
        "angular resolution of 0.03° FWHM. Both values are settings you can change."), "origin": "implementation"}


def installed(package):
    try:
        return importlib.metadata.version(package)
    except importlib.metadata.PackageNotFoundError:
        return None


def nr_data(inputs, version=None):
    missing, bad, warn = [], [], []
    loader = str(inputs.get("loader") or "").lower()
    if loader not in _LOADER_FACTS:
        missing.append("which loader will read the file: loader=modalfit or loader=refnx (others were not verified)")
    elif loader == "refnx" and not (installed("refnx") == VERIFIED_REFNX and version in (None, VERIFIED_REFNX)):
        missing.append(f"a verified loader description: only refnx {VERIFIED_REFNX} was checked "
                       f"(installed: {installed('refnx')}, requested: {version or 'installed'})")

    roles = []
    if not _given(inputs, "columns"):
        missing.append("the column order, for example columns=Q,R,dR,dQ")
    else:
        cols = inputs["columns"]
        cols = cols if isinstance(cols, list) else str(cols).split(",")
        roles = [_ROLES.get(re.sub(r"[\W_]", "", str(c).lower())) for c in cols]
        if None in roles:
            missing.append(f"the meaning of column {str(cols[roles.index(None)]).strip()!r} (use Q, R, dR, dQ)")
        elif {"dQ/Q", "dR/R"} & set(roles):
            bad.append("a relative column (dQ/Q or dR/R) was declared, but the loader reads absolute dQ and dR; nothing was converted")
        elif roles != ["Q", "R", "dR", "dQ"][:len(roles)] or len(roles) < 2:
            bad.append(f"declared order {', '.join(roles)} does not match the order the loader reads: Q, R, dR, dQ")

    unit = str(inputs.get("q_unit") or "").lower().replace(" ", "")
    if not _given(inputs, "q_unit"):
        missing.append("the Q unit, for example q_unit=1/angstrom")
    elif unit in _PER_NM:
        bad.append("Q is in nm⁻¹ but the loader expects Å⁻¹ and does not convert")
    elif unit not in _PER_A:
        missing.append(f"a recognized Q unit (got {inputs['q_unit']!r})")

    if roles and None not in roles:
        if "dR" not in roles:
            warn.append("No dR column: the file carries no reflectivity uncertainty.")
        elif str(inputs.get("dr") or "").lower() != "sigma":
            warn.append("Not stated whether dR is an absolute 1σ uncertainty (dr=sigma).")
        if "dQ" not in roles:
            warn.append("No dQ column: the fit will use a resolution setting instead of measured resolution.")
        else:
            dq = str(inputs.get("dq") or "").lower()
            if dq not in ("fwhm", "sigma"):
                missing.append("whether dQ is FWHM or 1σ (dq=fwhm or dq=sigma)")
            elif dq == "sigma" and loader == "refnx":
                bad.append("dQ is 1σ but refnx uses a plain-text dQ column as FWHM; nothing was converted")
            elif dq == "sigma" and loader == "modalfit":
                warn.append("dQ is 1σ: turn on 'dQ column is 1σ (ORSO)' in ModalFit, which is off by default.")

    facts = _LOADER_FACTS.get(loader)
    status = "fail" if bad else "insufficient_evidence" if missing else "warn" if warn else "pass"
    reasons = bad + ["Missing " + m + "." for m in missing] + warn
    return _finding(
        "nr_data_layout", status, reasons or ["The declared columns, unit and dQ convention match the loader."],
        "The declared column order, Q unit and dQ convention against the named loader.",
        "The numbers in the file, whether the declaration is true, or the quality of a fit.",
        [facts[1]] if facts else [], {}, facts and "Declared layout fits the loader. " + facts[0])


# ── Rigaku .ras export ───────────────────────────────────────────────────────
_RAS_FACT = ("ModalFit's .ras and .rasx loaders accept only a coupled 2theta/omega scan in degrees, halve it, and read the K-alpha1 wavelength "
             "from the file. They refuse a file where any of these is not recorded, or where the attenuator column is not 1. R is divided "
             "by the first intensity, and R_err is estimated as sqrt(counts) because the file has no uncertainty.")


def xrr_ras(inputs):
    missing, bad = [], []
    axis = re.sub(r"[\s_-]", "", str(inputs.get("scan_axis") or "").lower().replace("θ", "theta"))
    if axis in ("theta", "omega"):
        bad.append(f"the scan axis is {inputs['scan_axis']}, which is not a coupled 2theta/omega scan, so it is not specular reflectivity")
    elif not re.fullmatch(r"(2|two)theta/?(omega|theta)", axis):
        missing.append("a coupled scan axis as the file names it (scan_axis=2theta/omega); 2theta alone can also mean that only the detector moved")
    wl = _number(inputs.get("wavelength_angstrom")) if _given(inputs, "wavelength_angstrom") else None
    if not _given(inputs, "wavelength_angstrom"):
        missing.append("the wavelength recorded in the file, in angstroms (wavelength_angstrom=...)")
    elif wl is None or wl <= 0:
        bad.append(f"wavelength {inputs['wavelength_angstrom']!r} must be a positive finite number of angstroms")
    return _finding(
        "xrr_ras_export", "fail" if bad else "insufficient_evidence" if missing else "pass",
        bad + ["Missing " + m + "." for m in missing] or ["The declared axis and wavelength are what the loader needs."],
        "The declared scan axis and wavelength against what ModalFit's Rigaku loaders accept.",
        "What the file really contains, the alignment, or anything about a fit.",
        ["modalfit_chat/loaders.py load_xrr_rigaku, load_xrr_rasx"], {}, "The declared axis fits the loader. " + _RAS_FACT)


# ── QCM ──────────────────────────────────────────────────────────────────────
SWEEP_FACT = ("Sweeps saved by this project store a raw shift, f0 minus the first sweep in the folder; they do not store the overtone, "
              "and 0.0 there can mean that no baseline existed.")
_SENSITIVITY = re.compile(r"\d(?:\.\d+)?\s*(?:ng|[µμu]g|mg|kg|g)\s*[/·*(]?\s*\(?\s*(?:c?m)\s*(?:\^?-?2|²|⁻²)\W*(?:/|per|·|\s)?\s*\(?Hz", re.I)


def qcm_sauerbrey(inputs):
    need = {
        "delta_f_hz": "the frequency shift in Hz",
        "delta_f_kind": "whether the shift is raw or divided by the overtone (delta_f_kind=raw or normalized)",
        "overtone": "the overtone number (overtone=3)",
        "baseline": "the baseline the shift is measured from (baseline=\"bare crystal, same medium\")",
        "medium": "the medium (medium=air, vacuum or liquid)",
        "film": "whether the film is rigid or viscoelastic (film=rigid)",
        "dissipation": "the dissipation or multi-overtone evidence for that (dissipation=\"...\")",
        "calibration": "the crystal's mass sensitivity with its unit and where it comes from "
                       "(calibration=\"<number> ng/cm2/Hz, <sensor data sheet>\")",
    }
    missing = [text for k, text in need.items() if not _given(inputs, k)]
    bad, warn, values = [], [], {}
    kind, medium, film = (str(inputs.get(k) or "").lower() for k in ("delta_f_kind", "medium", "film"))
    shift, n = _number(inputs.get("delta_f_hz")), _number(inputs.get("overtone"))
    if _given(inputs, "delta_f_hz") and shift is None:
        bad.append("the frequency shift is not a finite number")
    if _given(inputs, "overtone") and (n is None or n < 1 or n % 2 != 1):
        bad.append("the overtone must be a positive odd integer")
    if _given(inputs, "delta_f_kind") and kind not in ("raw", "normalized"):
        missing.append(need["delta_f_kind"])
    if _given(inputs, "medium") and medium not in ("air", "vacuum", "gas", "liquid"):
        missing.append(need["medium"])
    coefficient = _SENSITIVITY.search(str(inputs.get("calibration") or ""))
    if _given(inputs, "calibration") and not (coefficient and re.search(
            r"[^\W\d_]{4,}", re.sub(r"[\d.]*" + _SENSITIVITY.pattern + r"\S*", " ", str(inputs["calibration"]), flags=re.I))):
        missing.append(need["calibration"])
    if film in ("viscoelastic", "soft"):
        bad.append("the film is declared viscoelastic, so the rigid-film Sauerbrey relation does not apply")
    elif _given(inputs, "film") and film != "rigid":
        missing.append(need["film"])
    if medium == "liquid":
        warn.append("In liquid the shift can include coupled liquid, so a Sauerbrey value is not a dry film mass.")
    if not bad and not missing:
        values = {"normalized_shift_hz": shift / n if kind == "raw" else shift}
    statement = values and (f"The overtone-normalized shift is {values['normalized_shift_hz']:g} Hz and the stated conditions "
                            "for a Sauerbrey estimate are all present. Use the sensitivity from your own calibration source.")
    return _finding(
        "qcm_sauerbrey_conditions", "fail" if bad else "insufficient_evidence" if missing else "warn" if warn else "pass",
        bad + ["Missing " + m + "." for m in missing] + warn + ([SWEEP_FACT] if missing else []) or ["All required conditions were stated."],
        "That every condition needed before a Sauerbrey conversion was stated, and the raw or normalized convention.",
        "That the stated conditions are true, that the film is rigid, or any mass. No coefficient or dissipation limit is assumed.",
        ["Built-in rule: agent_core/expert/checks.py qcm_sauerbrey"], values, statement)


# ── software ─────────────────────────────────────────────────────────────────
_MODALFIT_QCM = ("ModalFit fits QCM as impedance spectra: it loads per-overtone CSV files with frequency, Rs and Xs "
                 "columns, and compute_qcm models each overtone with a Butterworth-Van Dyke circuit and layer impedances. "
                 "It does not read a Δf table or apply a Sauerbrey conversion.")
QCM_DEFECT = ("Do not rely on a QCM thickness or mass from ModalFit yet. Its formula, compute_qcm, had a known defect (a rigid 100 Å film "
              "of 1000 kg/m³ gave -1799 Hz, water -404 Hz). It was corrected on 2026-12-18 and now gives -56.8 Hz where the Sauerbrey "
              "limit is -57 Hz, and -716 Hz where the Kanazawa limit is -717 Hz (5 MHz, n = 1), but nobody has reviewed the correction yet.")
_TRUST = re.compile(r"\b(?:trust\w*|rely|reliab\w*|(?:in)?correct\w*|right|(?:in)?accura\w*|(?:in)?valid\w*|believ\w*|wrong|bugs?|defects?"
                    r"|review\w*|verif\w*|report|publish|good enough|safe)\b", re.I)
_RESULT = re.compile(r"\bmass|\bareal|\bthick|\bhow much\b|[nµμ]g\b", re.I)
_PRAISE = re.compile(r"(?<!\bnot )(?<!n't )\b(?:correct(?:ly|ness)?|right|accurate(?:ly)?|accuracy|valid(?:ated|ity)?|reliabl[ey]|trust\w*|verified|proven"
                     r"|exact(?:ly)?)\b", re.I)


def modalfit_qcm(question):
    """The warning about compute_qcm. It answers a question about trusting or getting a result; other questions only carry it."""
    asked = _TRUST.search(question) or _RESULT.search(question)
    return _finding(
        "modalfit_qcm_defect", "warn", [QCM_DEFECT], "That this checkout's QCM formula disagrees with two textbook limits.",
        "What the right formula is, or that any QCM fit result is usable.", ["HANDOFF.md, section 6", "modalfit_chat/physics.py compute_qcm"], {},
        asked and "Do not rely on a QCM thickness or mass from ModalFit, and do not treat its QCM formula as correct.")


def asks_sauerbrey_limit(question):
    return bool(re.search("sauerbrey", question, re.I) and re.search(r"\bassum|\bvalid|\bappl(?:y|ies|icable)|\bholds?\b|\bconditions?\b", question, re.I))


def sauerbrey_limit():
    return _finding(
        "sauerbrey_limit", "warn",
        ["A soft or thicker film, or a layer in liquid, needs a viscoelastic model instead. No general thickness or dissipation limit is given here."],
        "What the relation assumes, from one review article.", "That your film meets the assumptions.", [RECORDS["sauerbrey_limit"]["source"]], {},
        "The Sauerbrey relation is the limit of a very thin film that is not sheared noticeably: the overtone-normalized shift is proportional to "
        "the film's mass per unit area. It gives mass, not thickness, and the film need not have the acoustic properties of the quartz.")


def praises(text):
    return bool(_PRAISE.search(text))


def asks_polystyrene(question, techniques, inputs):
    """A request for the mass or thickness of a polystyrene film. Ellipsometry and general XRR/NR questions are not meant."""
    said = " ".join([question, *map(str, inputs.values())])
    if not re.search(r"\bpoly[\s(-]*styrene|\b[dh]?PS\b(?!-)", said, re.I if "styrene" in said.lower() else 0) or not _RESULT.search(said):
        return False
    if not techniques or "QCM" in techniques:
        return True
    return bool(set(techniques) & {"XRR", "NR"} and re.search(
        r"\b(?:calculat\w*|comput\w*|estimat\w*|determine the|how (?:much|thick)|what(?:'s| is| was) (?:the|my|our)|sensor)\b", question, re.I))


def polystyrene():
    return _finding(
        "polystyrene_refusal", "insufficient_evidence",
        ["Expert mode does not compute a polystyrene mass or thickness. The sensor's gold and chromium thicknesses and its mass sensitivity are not "
         "known here, and there is no QCM sweep with its bare-sensor baseline.", QCM_DEFECT],
        "Nothing: no value was calculated.", "Any polystyrene mass or thickness.", ["Built-in rule: agent_core/expert/checks.py polystyrene"])


def _signatures(question):
    """Signatures of refnx names used in the question, read from the installed package."""
    out = []
    for name in dict.fromkeys(re.findall(r"\b[A-Z][a-z]+(?:[A-Z]\w*)+\b|\bSLD\b", question)):
        for module in ("refnx.reflect", "refnx.dataset", "refnx.analysis"):
            obj = getattr(importlib.import_module(module), name, None)
            if inspect.isclass(obj) or inspect.isfunction(obj):
                out.append(f"{module}.{name}{inspect.signature(obj)}")
                break
    return out


def software(package, version, doc_titles, question):
    """version: what the user asked for, or None. doc_titles: indexed docs that match it."""
    key = package.lower()
    have = installed(key) if key in PYTHON_PACKAGES else None
    verified, unknown, reasons, sources = [], [], [], []
    if key == "modalfit":
        verified = [_LOADER_FACTS["modalfit"][0], _MODALFIT_QCM, QCM_DEFECT]
        sources = [_LOADER_FACTS["modalfit"][1], "modalfit_chat/loaders.py load_qcm_single_csv; modalfit_chat/physics.py compute_qcm"]
    elif have:
        verified = [f"{package} {have} is installed."]
        sources = ["Installed package metadata"]
        if key == "refnx" and version in (None, have):
            verified += _signatures(question)
            if have == VERIFIED_REFNX:
                verified.append(_LOADER_FACTS["refnx"][0])
                sources.append(_LOADER_FACTS["refnx"][1])
    else:
        unknown.append(f"Whether {package} is installed, and which version: it cannot be checked from here.")
    label = f"{package} {version or have or ''}".strip()
    if not doc_titles:
        unknown.append(f"Anything else about {label}: no documentation for it is indexed.")
        reasons.append(f"No indexed documentation for {label}.")
    if version and have and version != have:
        reasons.append(f"You asked about {version}, but {have} is installed here.")
    status = "insufficient_evidence" if not doc_titles else "warn" if reasons else "pass"
    return _finding(
        "software_version", status, reasons or [f"Documentation matching {label} is indexed."],
        "Which package version is installed here and whether documentation for the requested version is indexed.",
        "That the documentation is correct, or how any other version behaves.", sources,
        {"verified_in_checkout": verified, "indexed_docs": list(doc_titles), "unknown": unknown})


# ── questions no formula can settle ──────────────────────────────────────────
def fit_interpretation():
    return _finding(
        "fit_interpretation", "warn",
        ["No automatic check can show that a fit or a layer model is correct or unique. Compare alternative models, "
         "residuals, parameter uncertainties and correlations."],
        "Nothing about the fit itself.", "That the model, its parameters or its physical interpretation are right.",
        ["Built-in rule: agent_core/expert/checks.py fit_interpretation"])


def uncovered_calculation():
    return _finding(
        "uncovered_calculation", "warn", ["No built-in calculation covers this question; only reference text was compared."],
        "Nothing numerical.", "Any number, unit conversion or equation in the answer.", [])
