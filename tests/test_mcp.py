"""MCP server (SPEC.md, SPEC 2): catalog search and QE SCF. Needs the local `cnms` Postgres and pw.x.
    python tests/test_mcp.py
"""
import asyncio
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["QE_RUN_DIR"] = tempfile.mkdtemp(prefix="qe_runs_")
from agent_core import mcp_server as S  # noqa: E402
import psycopg  # noqa: E402


def _cleanup():   # rows from earlier test runs (their run folders are temp folders named qe_runs_*)
    with psycopg.connect("dbname=cnms", autocommit=True) as c:
        if c.execute("SELECT to_regclass('computed.qe_runs')").fetchone()[0]:
            c.execute("DELETE FROM computed.qe_runs WHERE run_dir LIKE %s", ("%/qe_runs_%",))


_cleanup()

ok, fail = [0], [0]


def check(label, cond, detail=""):
    (ok if cond else fail)[0] += 1
    print(("  PASS  " if cond else "  FAIL  ") + label + ("" if cond else "  " + str(detail)[:300]))


def refused(fn, *a, **k):
    try:
        fn(*a, **k)
    except ValueError as e:
        return str(e)
    return ""


# search_materials
r = S.search_materials("Al2BeO4")                     # element order differs from the stored BeAl2O4
check("search: any element order, several sources", {x["origin"] for x in r} >= {"agent", "oxides"}, r[:3])
check("search: default limit", 0 < len(r) <= 20, len(r))
check("search: limit capped at 200", len(S.search_materials("SiO2", limit=10_000)) <= 200)
check("search: rejects non-formula text", "formula" in refused(S.search_materials, "x'; drop table y"))

# run_scf refusals
check("scf: unknown id refused", "not found" in refused(S.run_scf, source="MP", source_id="mp-0"))
check("scf: element without pseudopotential refused", "Ce" in refused(S.run_scf, source="MP", source_id="mp-1018659"))
os.environ["QE_MAX_ATOMS"] = "1"
check("scf: too many atoms refused", "atoms" in refused(S.run_scf, source="MP", source_id="mp-1778"))
os.environ.pop("QE_MAX_ATOMS")

# one real run: rock-salt BeO, 2 atoms, low cutoff so it takes seconds
res = S.run_scf(source="MP", source_id="mp-1778", ecutwfc=30, ecutrho=240)
print("        BeO:", {k: res[k] for k in ("energy_ry", "scf_iterations", "wall_s", "kpoints")})
check("scf: BeO converges", res.get("converged") is True, res)
check("scf: energy is negative, Ry and eV agree",
      res.get("energy_ry", 0) < 0 and abs(res["energy_ev"] - res["energy_ry"] * 13.605693) < 1e-3, res)
check("scf: run folder keeps input and output", all((Path(res["run_dir"]) / f).is_file() for f in ("pw.in", "pw.out")), res)

# results are stored, reused, and searchable (SPEC 3 A)
check("store: run stored with its id", res.get("stored") is True and isinstance(res.get("run_id"), int), res)
with psycopg.connect("dbname=cnms") as c:
    row = c.execute("SELECT energy_ry, input_sha256, converged FROM computed.qe_runs WHERE id = %s", (res.get("run_id"),)).fetchone()
check("store: row matches the run", row and abs(row[0] - res["energy_ry"]) < 1e-9 and row[2] and len(row[1]) == 64, row)
again = S.run_scf(source="MP", source_id="mp-1778", ecutwfc=30, ecutrho=240)
check("store: same request is answered from the database", again.get("cached") is True
      and again["energy_ry"] == res["energy_ry"] and again["run_id"] == res["run_id"], again)
check("store: search shows the computed result",
      any(r["origin"] == "computed" and r["energy_per_atom_ev"] for r in S.search_materials("BeO", limit=200)))
try:
    with psycopg.connect("dbname=cnms user=cnms_reader") as c:
        c.execute("INSERT INTO computed.qe_runs (source) VALUES ('x')")
    check("store: read-only role cannot write", False)
except psycopg.Error:
    check("store: read-only role cannot write", True)

# formula only: the tool picks a real structure, so a model cannot invent ids
res2 = S.run_scf(formula="OBe", ecutwfc=30, ecutrho=240)
check("scf by formula: picks the most stable structure (wurtzite BeO) and converges",
      res2.get("converged") is True and res2.get("source_id") == "mp-2542" and res2.get("e_above_hull") == 0, res2)
check("mp id conversion: mp-1143 is mp-aaaaabrz", S._mp_new_id("mp-1143") == "mp-aaaaabrz")
check("scf: needs a formula or a source id", "formula" in refused(S.run_scf))

# the MCP protocol itself
tools = {t.name for t in asyncio.run(S.server.list_tools())}
check("mcp: both tools listed", tools >= {"search_materials", "run_scf"}, tools)
out = asyncio.run(S.server.call_tool("search_materials", {"formula": "BeO", "limit": 3}))
check("mcp: call_tool returns rows", not out.is_error and "BeO" in str(out.content), out)

# expert template (SPEC 4): every tool answers {status, summary, data, provenance, warnings}
import json  # noqa: E402
def env(name, args):
    r = asyncio.run(S.server.call_tool(name, args))
    return json.loads(r.content[0].text)
e = env("search_materials", {"formula": "BeO", "limit": 3})
check("envelope: search has the five keys", set(e) == {"status", "summary", "data", "provenance", "warnings"}, e)
check("envelope: search ok with rows and its database named", e["status"] == "ok" and len(e["data"]) == 3
      and "catalog" in str(e["provenance"]), e)
e = env("search_materials", {"formula": "not a formula"})
check("envelope: bad input is status error, not a crash", e["status"] == "error" and "formula" in e["summary"], e)
e = env("run_scf", {"formula": "BeO", "ecutwfc": 30, "ecutrho": 240})
check("envelope: low-cutoff run_scf is warn, cached, provenance has the input hash", e["status"] == "warn" and e["data"]["cached"] is True
      and len(e["provenance"].get("input_sha256", "")) == 64, e)
check("cache: 30 and 30.0 are the same input", S.run_scf(formula="BeO", ecutwfc=30.0, ecutrho=240.0)["cached"] is True)
check("cutoff hint: 30 Ry is flagged below the PseudoDojo normal hint", any("PseudoDojo" in w for w in e["warnings"]), e)
check("cutoff hint: default 88 Ry for BeO gives no warning", not S._cutoff_warnings(["Be", "O"], 88), S._cutoff_warnings(["Be", "O"], 88))
e = env("ask_dft_rag", {"query": "ecutrho default value for norm-conserving pseudopotentials"})
check("dft rag: returns cited excerpts", e["status"] == "ok" and e["data"]["excerpts"]
      and all(x.get("title") and x.get("text") for x in e["data"]["excerpts"]), e)
check("dft rag: finds the INPUT_PW ecutrho entry", any("ecutrho" in x["text"] for x in e["data"]["excerpts"]), e)
e = env("recommended_cutoffs", {"formula": "ZnO"})
check("cutoffs: ZnO normal is the larger of Zn and O hints, in Ry, ecutrho 4x", e["status"] == "ok"
      and e["data"]["ecutwfc_ry"] == 84 and e["data"]["ecutrho_ry"] == 336 and e["data"]["per_element_ha"]["Zn"]["normal"] == 42, e)
check("cutoffs: high level", S.recommended_cutoffs("ZnO", "high")["ecutwfc_ry"] == 96)
check("cutoffs: element without a pseudopotential is an error", "Ce" in refused(S.recommended_cutoffs, "CeO2"))
e = env("ask_dft_rag", {"query": "PseudoDojo hint for Zn"})
check("dft rag: finds the Zn cutoff hint row", any("| Zn |" in x["text"] for x in e["data"]["excerpts"]), e)

_cleanup()
print("%d passed, %d failed" % (ok[0], fail[0]))
sys.exit(1 if fail[0] else 0)
