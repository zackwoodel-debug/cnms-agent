"""Growth evidence store and evidence-first precedent query (docs/growth/DISCOVERY.md, PR 1).

Answers: for this target film, which documented runs grew it in a comparable context, what each one demonstrated
and with which measurement, and what evidence is missing. It never proposes a recipe or a process window, never
validates physics, and never scores an application: every response carries application_fom = NOT_SCORED.

Records (SQLite, standard library only):
  source    where a run is documented (lab notebook, paper, database entry)
  specimen  the sample: film, target phase, substrate and its orientation
  run       one growth: method, instrument, status
  quantity  one value, of one kind: setpoint (asked for), observation (logged), inference (model output, needs a model
            version) or measurement (independent characterization). Unknown uncertainty is NULL with status 'unknown'.
  outcome   a claim about the run (thickness, phase, ...): success / failed / unknown, with the measurements behind it.

Synthetic records carry synthetic = 1, are excluded from queries unless asked for, and are labelled when used.
"""
import json
import sqlite3
from pathlib import Path

KINDS = ("setpoint", "observation", "inference", "measurement")
UNCERTAINTY = ("stated", "estimated", "unknown")
SOURCE_KINDS = ("lab_run", "literature", "database")
RESULTS = ("success", "failed", "unknown")
CLAIMS = ("thickness", "phase", "orientation", "crystal_quality", "composition", "surface_roughness")

# Which independent measurement can back which claim. Provisional: a scientist must review this table before real use.
MEASUREMENT_SUPPORTS = {
    "xrr_thickness": {"thickness"}, "ex_situ_se_thickness": {"thickness"}, "profilometer_thickness": {"thickness"},
    "tem_thickness": {"thickness"},
    "xrd_theta_2theta_phase": {"phase", "orientation"}, "tem_diffraction_phase": {"phase", "orientation"},
    "raman_phase": {"phase"},
    "xrd_rocking_curve_fwhm": {"crystal_quality"},
    "xps_composition": {"composition"}, "rbs_composition": {"composition"},
    "afm_rms_roughness": {"surface_roughness"},
}

# Comparability: every field must MATCH. Unknown on either side is not a match. The film must match to be retrieved.
REQUIRED_FIELDS = ("film", "target_phase", "substrate", "substrate_orientation", "method")
INFO_FIELDS = ("instrument_id",)          # reported, never required; transfer to another instrument is never implied

SCHEMA = """
CREATE TABLE IF NOT EXISTS source(source_id TEXT PRIMARY KEY, kind TEXT NOT NULL, citation TEXT NOT NULL, locator TEXT,
    review_status TEXT, synthetic INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS specimen(specimen_id TEXT PRIMARY KEY, film TEXT NOT NULL, target_phase TEXT, substrate TEXT,
    substrate_orientation TEXT, notes TEXT, synthetic INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS run(run_id TEXT PRIMARY KEY, specimen_id TEXT NOT NULL REFERENCES specimen, method TEXT,
    instrument_id TEXT, source_id TEXT NOT NULL REFERENCES source, status TEXT NOT NULL, synthetic INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS quantity(q_id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES run, kind TEXT NOT NULL,
    name TEXT NOT NULL, value REAL, value_text TEXT, unit TEXT, t_s REAL, uncertainty_value REAL,
    uncertainty_status TEXT NOT NULL, uncertainty_basis TEXT, file_uri TEXT, file_sha256 TEXT, locator TEXT,
    model_id TEXT, model_version TEXT);
CREATE TABLE IF NOT EXISTS outcome(outcome_id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES run, claim TEXT NOT NULL,
    result TEXT NOT NULL, basis_json TEXT NOT NULL, note TEXT);
"""


class EvidenceError(ValueError):
    """A record that would misrepresent evidence; the message says what is wrong."""


def default_path():
    import os
    return Path(os.environ.get("GROWTH_EVIDENCE_DB") or Path(__file__).resolve().parents[1] / "growth_data" / "evidence.sqlite")


def open_store(path=None, create=False):
    """A store at path. create=False never makes a file: a missing store is an empty one (None)."""
    path = Path(path or default_path())
    if not path.is_file():
        if not create:
            return None
        path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path) if create else sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    if create:
        con.executescript(SCHEMA)
    return con


def _bool(x, what):
    if x not in (True, False, 0, 1):
        raise EvidenceError(f"{what}: synthetic must be stated as true or false")
    return int(bool(x))


def _same_label(con, table, key, value, synthetic, what):
    row = con.execute(f"SELECT synthetic FROM {table} WHERE {key} = ?", (value,)).fetchone()
    if row is None:
        raise EvidenceError(f"{what}: unknown {table} {value!r}")
    if row["synthetic"] != synthetic:
        raise EvidenceError(f"{what}: synthetic and real records cannot be linked ({table} {value!r})")


# ── writing records ─────────────────────────────────────────────────────────

def add_source(con, source_id, kind, citation, synthetic, locator=None, review_status=None):
    if kind not in SOURCE_KINDS:
        raise EvidenceError(f"source {source_id}: kind must be one of {SOURCE_KINDS}")
    if not citation:
        raise EvidenceError(f"source {source_id}: a citation is required")
    con.execute("INSERT INTO source VALUES (?,?,?,?,?,?)",
                (source_id, kind, citation, locator, review_status, _bool(synthetic, f"source {source_id}")))


def add_specimen(con, specimen_id, film, synthetic, target_phase=None, substrate=None, substrate_orientation=None, notes=None):
    if not film:
        raise EvidenceError(f"specimen {specimen_id}: film is required")
    con.execute("INSERT INTO specimen VALUES (?,?,?,?,?,?,?)", (specimen_id, film, target_phase, substrate,
                substrate_orientation, notes, _bool(synthetic, f"specimen {specimen_id}")))


def add_run(con, run_id, specimen_id, source_id, status, synthetic, method=None, instrument_id=None):
    if status not in ("completed", "aborted"):
        raise EvidenceError(f"run {run_id}: status must be completed or aborted")
    s = _bool(synthetic, f"run {run_id}")
    _same_label(con, "specimen", "specimen_id", specimen_id, s, f"run {run_id}")
    _same_label(con, "source", "source_id", source_id, s, f"run {run_id}")
    con.execute("INSERT INTO run VALUES (?,?,?,?,?,?,?)", (run_id, specimen_id, method, instrument_id, source_id, status, s))


def add_quantity(con, q_id, run_id, kind, name, value=None, unit=None, value_text=None, t_s=None,
                 uncertainty_value=None, uncertainty_status="unknown", uncertainty_basis=None,
                 file_uri=None, file_sha256=None, locator=None, model_id=None, model_version=None):
    what = f"quantity {q_id}"
    if kind not in KINDS:
        raise EvidenceError(f"{what}: kind must be one of {KINDS}")
    if (value is None) == (value_text is None):
        raise EvidenceError(f"{what}: give exactly one of value (number) or value_text")
    if value is not None and not unit:
        raise EvidenceError(f"{what}: a numeric value needs a unit ('1' if dimensionless)")
    if uncertainty_status not in UNCERTAINTY:
        raise EvidenceError(f"{what}: uncertainty_status must be one of {UNCERTAINTY}")
    if uncertainty_status == "unknown" and uncertainty_value is not None:
        raise EvidenceError(f"{what}: an unknown uncertainty has no value")
    if uncertainty_status != "unknown" and (uncertainty_value is None or uncertainty_value < 0 or not uncertainty_basis):
        raise EvidenceError(f"{what}: a {uncertainty_status} uncertainty needs a value >= 0 and its basis")
    if kind == "inference" and not (model_id and model_version):
        raise EvidenceError(f"{what}: an inference must name its model_id and model_version")
    if con.execute("SELECT 1 FROM run WHERE run_id = ?", (run_id,)).fetchone() is None:
        raise EvidenceError(f"{what}: unknown run {run_id!r}")
    con.execute("INSERT INTO quantity VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (q_id, run_id, kind, name, value, value_text, unit, t_s, uncertainty_value, uncertainty_status,
                 uncertainty_basis, file_uri, file_sha256, locator, model_id, model_version))


def add_outcome(con, outcome_id, run_id, claim, result, basis=(), note=None):
    """success or failed must rest on independent measurements of this run that can back this claim."""
    what = f"outcome {outcome_id}"
    if claim not in CLAIMS:
        raise EvidenceError(f"{what}: claim must be one of {CLAIMS}")
    if result not in RESULTS:
        raise EvidenceError(f"{what}: result must be one of {RESULTS}")
    basis = list(basis or [])
    if result != "unknown" and not basis:
        raise EvidenceError(f"{what}: a {result} {claim} claim needs the measurement behind it; otherwise store unknown")
    for q in basis:
        row = con.execute("SELECT run_id, kind, name FROM quantity WHERE q_id = ?", (q,)).fetchone()
        if row is None or row["run_id"] != run_id:
            raise EvidenceError(f"{what}: basis {q!r} is not a quantity of run {run_id}")
        if result != "unknown" and row["kind"] != "measurement":
            raise EvidenceError(f"{what}: basis {q!r} is a {row['kind']}; only an independent measurement "
                                f"can decide a {claim} claim")
        if result != "unknown" and claim not in MEASUREMENT_SUPPORTS.get(row["name"], ()):
            raise EvidenceError(f"{what}: {row['name']} cannot substantiate {claim} "
                                f"(it supports: {sorted(MEASUREMENT_SUPPORTS.get(row['name'], ())) or 'nothing listed'})")
    con.execute("INSERT INTO outcome VALUES (?,?,?,?,?,?)", (outcome_id, run_id, claim, result, json.dumps(basis), note))


def load_records(con, data):
    """Load {"sources", "specimens", "runs", "quantities", "outcomes"}: lists of keyword dicts. All or nothing."""
    with con:
        for s in data.get("sources", []):
            add_source(con, **s)
        for s in data.get("specimens", []):
            add_specimen(con, **s)
        for r in data.get("runs", []):
            add_run(con, **r)
        for q in data.get("quantities", []):
            add_quantity(con, **q)
        for o in data.get("outcomes", []):
            add_outcome(con, **o)


def export_records(con):
    """The whole store in load_records' format (round-trips; unknown uncertainty stays null and 'unknown')."""
    def rows(sql):
        return [dict(r) for r in con.execute(sql)]
    outcomes = rows("SELECT * FROM outcome")
    for o in outcomes:
        o["basis"] = json.loads(o.pop("basis_json"))
    return {"sources": [{**s, "synthetic": bool(s["synthetic"])} for s in rows("SELECT * FROM source")],
            "specimens": [{**s, "synthetic": bool(s["synthetic"])} for s in rows("SELECT * FROM specimen")],
            "runs": [{**r, "synthetic": bool(r["synthetic"])} for r in rows("SELECT * FROM run")],
            "quantities": rows("SELECT * FROM quantity"), "outcomes": outcomes}


# ── the query ───────────────────────────────────────────────────────────────

def _norm(field, v):
    if v is None or str(v).strip() == "":
        return None
    v = str(v).strip().casefold()
    if field == "substrate_orientation":
        v = v.strip("()[]{} ").replace(" ", "")
    return v


def compare(target, record):
    """Field by field: match, mismatch or unknown. Only all-match is comparable."""
    out = {}
    for f in REQUIRED_FIELDS + INFO_FIELDS:
        a, b = _norm(f, target.get(f)), _norm(f, record.get(f))
        out[f] = {"target": target.get(f), "record": record.get(f), "required": f in REQUIRED_FIELDS,
                  "result": "unknown" if a is None or b is None else ("match" if a == b else "mismatch")}
    return out


def evidence_request(candidate, missing, context, why, acceptable) -> dict:
    """Same shape as OX stage7b.evidence_request: carries no value; the application stays NOT_SCORED."""
    return {"status": "REQUESTED", "candidate": candidate, "missing_quantity": missing, "units": None,
            "required_context": context, "decision_impact": why, "acceptable_evidence": acceptable,
            "value": None, "application_status": "NOT_SCORED"}


def _quantity(r):
    q = {k: r[k] for k in ("q_id", "kind", "name", "value", "value_text", "unit", "t_s") if r[k] is not None}
    q["uncertainty"] = ({"status": "unknown", "value": None} if r["uncertainty_status"] == "unknown" else
                        {"status": r["uncertainty_status"], "value": r["uncertainty_value"], "basis": r["uncertainty_basis"]})
    q["provenance"] = {k: r[k] for k in ("file_uri", "file_sha256", "locator", "model_id", "model_version") if r[k]}
    return q


def _run_record(con, run, comparison, claims):
    qs = [_quantity(r) for r in con.execute("SELECT * FROM quantity WHERE run_id = ? ORDER BY kind, name", (run["run_id"],))]
    by_id = {q["q_id"]: q for q in qs}
    outcomes = []
    for o in con.execute("SELECT * FROM outcome WHERE run_id = ? ORDER BY claim", (run["run_id"],)):
        outcomes.append({"claim": o["claim"], "result": o["result"], "note": o["note"],
                         "evidence": [by_id[q] for q in json.loads(o["basis_json"]) if q in by_id]})
    src = con.execute("SELECT * FROM source WHERE source_id = ?", (run["source_id"],)).fetchone()
    rec = {"run_id": run["run_id"], "synthetic": bool(run["synthetic"]), "status": run["status"],
           "source": {k: src[k] for k in ("source_id", "kind", "citation", "locator", "review_status")},
           "comparison": comparison,
           "excluded_by": [{"rule": f"{f} must match", "field": f, "target": c["target"], "record": c["record"],
                            "result": c["result"]} for f, c in comparison.items() if c["required"] and c["result"] != "match"],
           # raw setpoints and observations, as recorded; derived values and measurements kept apart
           "process": {k: [q for q in qs if q["kind"] == k] for k in ("setpoint", "observation")},
           "results": {k: [q for q in qs if q["kind"] == k] for k in ("inference", "measurement")},
           "outcomes": outcomes,
           "demonstrated": sorted({o["claim"] for o in outcomes if o["result"] == "success"}),
           "failed_claims": sorted({o["claim"] for o in outcomes if o["result"] == "failed"})}
    if rec["synthetic"]:
        rec["label"] = "SYNTHETIC: illustration only, not lab evidence"
    return rec


def find_growth_precedent(target, claims=("phase", "thickness"), include_synthetic=False, con=None, path=None):
    """Documented runs of target['film'], classed as comparable precedent, comparable failed, comparable unverified
    or related (with the rule that excluded each). Never a recipe, never a window; application_fom NOT_SCORED."""
    claims = [c.strip() for c in (claims.split(",") if isinstance(claims, str) else claims) if c and c.strip()]
    bad = [c for c in claims if c not in CLAIMS]
    if bad or not claims:
        raise EvidenceError(f"claims must be from {CLAIMS}, got {bad or claims}")
    if not target.get("film"):
        raise EvidenceError("target film is required")
    own = con is None
    con = con or open_store(path)
    try:
        runs = [] if con is None else [dict(r) for r in con.execute(
            """SELECT r.*, s.film, s.target_phase, s.substrate, s.substrate_orientation FROM run r
               JOIN specimen s USING (specimen_id)""") if _norm("film", r["film"]) == _norm("film", target["film"])]
        excluded_synthetic = sum(r["synthetic"] for r in runs) if not include_synthetic else 0
        runs = [r for r in runs if include_synthetic or not r["synthetic"]]
        groups = {"precedents": [], "comparable_failed": [], "comparable_unverified": [], "related": []}
        for run in sorted(runs, key=lambda r: r["run_id"]):
            cmp_ = compare(target, run)
            rec = _run_record(con, run, cmp_, claims)
            if rec["excluded_by"]:
                groups["related"].append(rec)
            elif run["status"] == "completed" and set(claims) <= set(rec["demonstrated"]):
                rec["caveats"] = ["One documented success is a precedent, not a process window.",
                                  "Transfer to another instrument is not established"
                                  + ("" if cmp_["instrument_id"]["result"] == "match" else
                                     f" (target instrument {target.get('instrument_id') or 'not stated'}, "
                                     f"record {run.get('instrument_id') or 'not stated'})") + "."]
                groups["precedents"].append(rec)
            elif rec["failed_claims"] and set(rec["failed_claims"]) & set(claims):
                rec["caveats"] = ["A failed run shows conditions that did not give the claim; it cannot support a "
                                  "starting condition."]
                groups["comparable_failed"].append(rec)
            else:
                missing = sorted(set(claims) - set(rec["demonstrated"]))
                rec["caveats"] = [f"Comparable context, but no independent measurement demonstrates {', '.join(missing)}."]
                groups["comparable_unverified"].append(rec)
    finally:
        if own and con is not None:
            con.close()
    return _response(target, claims, include_synthetic, excluded_synthetic, groups)


def _response(target, claims, include_synthetic, excluded_synthetic, g):
    context = {f: target.get(f) for f in REQUIRED_FIELDS}
    requests = [evidence_request("target", f"target {f}", context, "without it no record can be compared",
                                 [f"state the target {f}"]) for f in REQUIRED_FIELDS if not _norm(f, target.get(f))]
    if not g["precedents"]:
        for c in claims:
            requests.append(evidence_request(
                "new or documented run", f"{c}, demonstrated by an independent measurement",
                context, f"no comparable run demonstrates {c}",
                [f"a completed run with every required field recorded and a {c} outcome backed by: "
                 + ", ".join(sorted(m for m, s in MEASUREMENT_SUPPORTS.items() if c in s))]))
        for rec in g["related"]:
            unknown = [e["field"] for e in rec["excluded_by"] if e["result"] == "unknown"]
            if unknown:
                requests.append(evidence_request(rec["run_id"], ", ".join(unknown), context,
                                                 "the record cannot be compared until these are stated",
                                                 [f"the {f} of run {rec['run_id']} from its source" for f in unknown]))
    status = "SUPPORTED_PRECEDENT" if g["precedents"] else "NO_SUPPORTED_STARTING_CONDITIONS"
    n = {k: len(v) for k, v in g.items()}
    if g["precedents"]:
        answer = (f"{n['precedents']} documented comparable run(s) demonstrated {', '.join(claims)}. These are precedents "
                  "with their recorded conditions, not a process window, and they do not show transfer to another instrument.")
    else:
        answer = (f"No supported starting conditions: no comparable run demonstrates {', '.join(claims)}. "
                  f"Comparable failed: {n['comparable_failed']}; comparable without the needed measurement: "
                  f"{n['comparable_unverified']}; related but not comparable: {n['related']}.")
    synthetic_used = any(r["synthetic"] for v in g.values() for r in v)
    if synthetic_used:
        answer = "SYNTHETIC RECORDS INCLUDED (not lab evidence). " + answer
    return {"status": status, "answer": answer, "target": target, "claims": claims,
            "application_fom": "NOT_SCORED",
            "application_note": "Growth evidence only; it says nothing about application performance.",
            **g, "evidence_requests": requests,
            "synthetic": {"included": bool(include_synthetic), "used": synthetic_used,
                          "excluded_by_default": excluded_synthetic},
            "policy": {"required_fields_must_match": list(REQUIRED_FIELDS), "unknown_is_not_a_match": True,
                       "informational": list(INFO_FIELDS),
                       "claim_evidence": {m: sorted(s) for m, s in MEASUREMENT_SUPPORTS.items()},
                       "claim_evidence_status": "provisional: needs review by a scientist"}}


def digest(resp):
    """The response in a few lines per run, for an LLM context: every run, every rule and request, no raw rows."""
    def run(r):
        ev = {o["claim"]: [f"{q['name']}={q.get('value', q.get('value_text'))}{' ' + q['unit'] if q.get('unit') else ''}"
                           f" (uncertainty {q['uncertainty']['status']})" for q in o["evidence"]]
              for o in r["outcomes"] if o["result"] != "unknown"}
        return {"run": r["run_id"], "source": f"{r['source']['citation']} {r['source']['locator'] or ''}".strip(),
                **({"SYNTHETIC": True} if r["synthetic"] else {}),
                "demonstrated": r["demonstrated"], "failed": r["failed_claims"],
                "not_matching": [f"{e['field']}: {e['result']} (target {e['target']}, record {e['record']})" for e in r["excluded_by"]],
                "setpoints": [f"{q['name']}={q['value']} {q['unit']}" for q in r["process"]["setpoint"] if "value" in q],
                "evidence": ev}
    return {"status": resp["status"], "answer": resp["answer"], "application_fom": resp["application_fom"],
            **{g: [run(r) for r in resp[g]] for g in ("precedents", "comparable_failed", "comparable_unverified", "related")},
            "caveats": sorted({c for r in resp["precedents"] for c in r.get("caveats", [])}),
            "evidence_requests": [f"{e['candidate']}: {e['missing_quantity']}" for e in resp["evidence_requests"]],
            "synthetic": resp["synthetic"]}
