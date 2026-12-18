#!/usr/bin/env python3
"""Growth evidence store and precedent query (docs/growth/DISCOVERY.md PR 1). Synthetic fixtures only.

    python tests/test_growth_evidence.py
"""
import copy
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from agent_core import growth_evidence as GE     # noqa: E402

FIXTURE = json.loads((ROOT / "tests/fixtures/growth/synthetic_runs.json").read_text())
TARGET = {"film": "AlN", "target_phase": "wurtzite", "substrate": "Si", "substrate_orientation": "111",
          "method": "PLD", "instrument_id": "PLD-B"}
ok, fail = [0], [0]


def check(label, cond, detail=""):
    (ok if cond else fail)[0] += 1
    print(("  PASS  " if cond else "  FAIL  ") + label + ("" if cond else f"  {detail}"))


def store(runs=None, data=None):
    """A fresh store holding the fixture, or only the named runs."""
    d = copy.deepcopy(data or FIXTURE)
    if runs is not None:
        d["runs"] = [r for r in d["runs"] if r["run_id"] in runs]
        d["quantities"] = [q for q in d["quantities"] if q["run_id"] in runs]
        d["outcomes"] = [o for o in d["outcomes"] if o["run_id"] in runs]
    con = GE.open_store(Path(tempfile.mkdtemp()) / "evidence.sqlite", create=True)
    GE.load_records(con, d)
    return con


def query(con, target=TARGET, claims=("phase", "thickness"), synthetic=True):
    return GE.find_growth_precedent(target, claims, include_synthetic=synthetic, con=con)


def ids(r, group):
    return [x["run_id"] for x in r[group]]


# 1. empty store: abstention with specific evidence requests
ABSENT = Path(tempfile.mkdtemp()) / "absent.sqlite"
for label, kw in (("no store file", dict(path=ABSENT)),
                  ("empty store", dict(con=store(runs=[])))):
    r = GE.find_growth_precedent(TARGET, **kw)
    check(f"1. {label}: no supported starting conditions", r["status"] == "NO_SUPPORTED_STARTING_CONDITIONS"
          and r["answer"].startswith("No supported starting conditions"), r["answer"])
    check(f"1. {label}: one specific request per claim, no values", len(r["evidence_requests"]) == 2 and all(
        e["status"] == "REQUESTED" and e["value"] is None and e["application_status"] == "NOT_SCORED"
        and e["required_context"]["method"] == "PLD" for e in r["evidence_requests"])
        and "xrd_theta_2theta_phase" in r["evidence_requests"][0]["acceptable_evidence"][0], r["evidence_requests"])
check("1. a query never creates a store", not ABSENT.exists())

# 2. comparable success: a precedent with source and linked measurement, not a window
r = query(store())
p = r["precedents"]
check("2. comparable success is a precedent", r["status"] == "SUPPORTED_PRECEDENT" and ids(r, "precedents") == ["SYN-OK"], ids(r, "precedents"))
phase = next(o for o in p[0]["outcomes"] if o["claim"] == "phase")
check("2. precedent carries its source and the measurement behind each claim",
      p[0]["source"]["citation"] == "SYNTHETIC notebook, PLD-A" and phase["evidence"][0]["name"] == "xrd_theta_2theta_phase"
      and phase["evidence"][0]["provenance"]["file_uri"] == "synthetic://SYN-OK/xrd.xy", p[0]["outcomes"])
check("2. setpoints are raw and separate from results", [q["name"] for q in p[0]["process"]["setpoint"]] ==
      ["laser_fluence", "n2_pressure", "pulse_count", "substrate_heater_setpoint"]
      and all(q["kind"] != "setpoint" for k in p[0]["results"].values() for q in k))
def keys(x):
    return set(x) | set().union(*map(keys, x.values())) if isinstance(x, dict) else \
        set().union(*map(keys, x)) if isinstance(x, list) else set()
check("2. no window, range or recommendation anywhere in the response",
      not any(w in k for k in keys(r) for w in ("window", "range", "min", "max", "recommend")), sorted(keys(r)))
check("2. transfer to the asker's instrument is not claimed",
      any("PLD-B" in c and "not established" in c for c in p[0]["caveats"]), p[0]["caveats"])

# 3. different deposition method: related only, with the rule that excluded it
sput = next(x for x in r["related"] if x["run_id"] == "SYN-SPUTTER")
check("3. different method is related, not comparable", "SYN-SPUTTER" not in ids(r, "precedents")
      and sput["excluded_by"] == [{"rule": "method must match", "field": "method", "target": "PLD",
                                   "record": "reactive sputtering", "result": "mismatch"}], sput["excluded_by"])
r3 = query(store(runs=["SYN-SPUTTER"]))
check("3. a store with only another method abstains", r3["status"] == "NO_SUPPORTED_STARTING_CONDITIONS"
      and ids(r3, "related") == ["SYN-SPUTTER"], r3["status"])

# 4. unknown required context does not pass
noor = next(x for x in r["related"] if x["run_id"] == "SYN-NOORIENT")
check("4. unknown substrate orientation excludes the run", noor["excluded_by"][0]["field"] == "substrate_orientation"
      and noor["excluded_by"][0]["result"] == "unknown", noor["excluded_by"])
r4 = query(store(runs=["SYN-NOORIENT"]))
check("4. ... and asks for the missing field", r4["status"] == "NO_SUPPORTED_STARTING_CONDITIONS" and any(
    e["candidate"] == "SYN-NOORIENT" and "substrate_orientation" in e["missing_quantity"] for e in r4["evidence_requests"]))
r4b = query(store(), target={**TARGET, "substrate_orientation": None})
check("4. unknown target field: nothing comparable, target field requested", not r4b["precedents"]
      and any(e["missing_quantity"] == "target substrate_orientation" for e in r4b["evidence_requests"]))

# 5. comparable failed run: visible, never support
check("5. failed run is visible as comparable failed", ids(r, "comparable_failed") == ["SYN-FAIL"]
      and "SYN-FAIL" not in ids(r, "precedents"), ids(r, "comparable_failed"))
r5 = query(store(runs=["SYN-FAIL"]))
check("5. failed run alone gives no starting conditions", r5["status"] == "NO_SUPPORTED_STARTING_CONDITIONS"
      and ids(r5, "comparable_failed") == ["SYN-FAIL"] and not r5["precedents"], r5["answer"])

# 6. thickness evidence alone does not substantiate phase or crystal quality
check("6. thickness-only run is not a phase precedent", ids(r, "comparable_unverified") == ["SYN-THICK"], ids(r, "comparable_unverified"))
r6 = query(store(), claims=("crystal_quality",))
check("6. no run demonstrates crystal quality (an unknown outcome is not success)", r6["status"] == "NO_SUPPORTED_STARTING_CONDITIONS", r6["answer"])
bad = copy.deepcopy(FIXTURE)
bad["outcomes"].append({"outcome_id": "X", "run_id": "SYN-THICK", "claim": "phase", "result": "success", "basis": ["THICK-XRR"]})
try:
    store(data=bad)
    check("6. a phase claim backed by XRR thickness is refused", False)
except GE.EvidenceError as e:
    check("6. a phase claim backed by XRR thickness is refused", "cannot substantiate phase" in str(e), e)
bad = copy.deepcopy(FIXTURE)
bad["outcomes"].append({"outcome_id": "X", "run_id": "SYN-OK", "claim": "thickness", "result": "success", "basis": ["OK-INSITU"]})
try:
    store(data=bad)
    check("6. a model inference cannot decide an outcome", False)
except GE.EvidenceError as e:
    check("6. a model inference cannot decide an outcome", "only an independent measurement" in str(e), e)

# 7. synthetic excluded by default, labelled when used
r7 = query(store(), synthetic=False)
check("7. synthetic records are excluded by default", r7["status"] == "NO_SUPPORTED_STARTING_CONDITIONS"
      and not any(r7[g] for g in ("precedents", "comparable_failed", "comparable_unverified", "related"))
      and r7["synthetic"] == {"included": False, "used": False, "excluded_by_default": 5}, r7["synthetic"])
check("7. and labelled when explicitly used", r["answer"].startswith("SYNTHETIC RECORDS INCLUDED") and all(
    x["synthetic"] and x["label"].startswith("SYNTHETIC") for g in ("precedents", "related") for x in r[g]))
real = copy.deepcopy(FIXTURE)
real["runs"][0]["synthetic"] = False
try:
    store(data=real)
    check("7. a real run cannot link a synthetic specimen", False)
except GE.EvidenceError as e:
    check("7. a real run cannot link a synthetic specimen", "cannot be linked" in str(e), e)
nolabel = copy.deepcopy(FIXTURE)
del nolabel["sources"][0]["synthetic"]
try:
    store(data=nolabel)
    check("7. a record must state synthetic or real", False)
except TypeError:
    check("7. a record must state synthetic or real", True)

# 8. unknown uncertainty survives a round trip and is not zero
dump = json.loads(json.dumps(GE.export_records(store())))
r8 = query(store(data=dump))
rc = next(q for q in r8["precedents"][0]["results"]["measurement"] if q["name"] == "xrd_rocking_curve_fwhm")
pyro = r8["precedents"][0]["process"]["observation"][0]
check("8. unknown uncertainty round-trips as unknown, not 0", rc["uncertainty"] == {"status": "unknown", "value": None}
      and pyro["uncertainty"] == {"status": "unknown", "value": None}
      and next(q for q in dump["quantities"] if q["q_id"] == "OK-RC")["uncertainty_value"] is None, (rc, pyro))
xrr = next(q for q in r8["precedents"][0]["results"]["measurement"] if q["name"] == "xrr_thickness")
check("8. a stated uncertainty keeps its value and basis", xrr["uncertainty"] == {
    "status": "stated", "value": 15.0, "basis": "SYNTHETIC fit covariance"}, xrr["uncertainty"])
for label, q in (("zero with status unknown refused", {"uncertainty_value": 0.0, "uncertainty_status": "unknown"}),
                 ("stated without a basis refused", {"uncertainty_value": 1.0, "uncertainty_status": "stated"}),
                 ("number without unit refused", {"unit": None}),
                 ("inference without model version refused", {"kind": "inference", "model_id": "growth.track"})):
    d = copy.deepcopy(FIXTURE)
    d["quantities"].append({"q_id": "X", "run_id": "SYN-OK", "kind": "measurement", "name": "xrr_thickness",
                            "value": 1.0, "unit": "angstrom", **q})
    try:
        store(data=d)
        check(f"8. {label}", False)
    except GE.EvidenceError:
        check(f"8. {label}", True)

# every response
check("every response: application_fom NOT_SCORED", all(x["application_fom"] == "NOT_SCORED"
                                                         for x in (r, r3, r4, r4b, r5, r6, r7, r8)))
con = GE.open_store(Path(tempfile.mkdtemp()) / "e.sqlite", create=True)
broken = copy.deepcopy(FIXTURE)
broken["outcomes"].append({"outcome_id": "X", "run_id": "SYN-OK", "claim": "phase", "result": "success", "basis": []})
try:
    GE.load_records(con, broken)
except GE.EvidenceError:
    pass
check("a rejected load leaves nothing behind", con.execute("select count(*) from run").fetchone()[0] == 0)

sys.path.insert(0, str(ROOT / "modalfit_chat"))
from agent_core import tools as T     # noqa: E402
d = GE.digest(r)
seen = T.compact({"ok": True, **d})
check("LLM digest fits the context and names every run, rule and request", "(truncated)" not in seen and all(
    i in seen for i in ("SYN-OK", "SYN-FAIL", "SYN-THICK", "SYN-SPUTTER", "SYN-NOORIENT", "method: mismatch",
                        "substrate_orientation: unknown", "NOT_SCORED", "SYNTHETIC")), (len(seen), seen[-200:]))
d1 = T.compact({"ok": True, **GE.digest(GE.find_growth_precedent(TARGET, path=ABSENT))})
check("LLM digest of an abstention keeps the evidence requests", "(truncated)" not in d1 and "evidence_requests" in d1, d1)

print("%d passed, %d failed" % (ok[0], fail[0]))
sys.exit(1 if fail[0] else 0)
