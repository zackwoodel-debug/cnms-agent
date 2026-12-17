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
check("scf: element without pseudopotential refused", "Al" in refused(S.run_scf, source="MP", source_id="mp-2352722"))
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

# formula only: the tool picks a real structure, so a model cannot invent ids
res2 = S.run_scf(formula="OBe", ecutwfc=30, ecutrho=240)
check("scf by formula: picks a catalog structure and converges",
      res2.get("converged") is True and res2.get("source") and res2.get("source_id") and res2.get("formula") == "BeO", res2)
check("scf: needs a formula or a source id", "formula" in refused(S.run_scf))

# the MCP protocol itself
tools = {t.name for t in asyncio.run(S.server.list_tools())}
check("mcp: both tools listed", tools >= {"search_materials", "run_scf"}, tools)
out = asyncio.run(S.server.call_tool("search_materials", {"formula": "BeO", "limit": 3}))
check("mcp: call_tool returns rows", not out.is_error and "BeO" in str(out.content), out)

print("%d passed, %d failed" % (ok[0], fail[0]))
sys.exit(1 if fail[0] else 0)
