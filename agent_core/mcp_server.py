"""DFT & materials catalog expert (SPEC 2, SPEC 4): catalog search, Quantum ESPRESSO SCF, DFT document search.
    python -m agent_core.mcp_server           # stdio
    python -m agent_core.mcp_server --http    # streamable HTTP on MCP_HOST:DFT_MCP_PORT (127.0.0.1:8765)
Settings come from the environment (SPEC 2, Settings) so the same code runs here and on the CNMS VM.
"""
import hashlib
import io
import math
import os
import re
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import json

import psycopg
from mcp.server.mcpserver import MCPServer

from agent_core.expert_mcp import ROOT, ask_corpus, env as _env, expert_tool

server = MCPServer("cnms-dft", instructions="DFT and materials catalog expert: search the CNMS materials catalog, run small "
                   "Quantum ESPRESSO SCF calculations, and look up QE input syntax and PseudoDojo cutoff hints (ask_dft_rag) "
                   "before choosing parameters. Every tool answers {status, summary, data, provenance, warnings}.")
_FORMULA = re.compile(r"(?:[A-Z][a-z]?\d*(?:\.\d+)?)+")
_RUN_LOCK = threading.Lock()
_QE_ENV = Path("/opt/miniconda3/envs/qe_pilot/bin")
RY_EV = 13.605693123
_STORED = ("id", "source", "source_id", "formula", "nat", "functional", "pseudo_set", "ecutwfc", "ecutrho", "kspacing",
           "kpoints", "converged", "energy_ry", "energy_per_atom_ev", "scf_iterations", "wall_s", "input_sha256",
           "run_dir", "host")
COLUMNS = ("origin", "source", "source_id", "name", "formula", "space_group_number",
           "density_g_cm3", "band_gap_ev", "e_above_hull_ev", "energy_per_atom_ev")


def _connect():
    return psycopg.connect(_env("CNMS_PG_DSN", "dbname=cnms user=cnms_reader"), connect_timeout=5,
                           options="-c default_transaction_read_only=on")


@expert_tool(server, summary=lambda r: f"{len(r)} catalog entries",
             provenance=lambda r: {"database": "cnms catalog.materials (PostgreSQL)",
                                   "origins": sorted({x["origin"] for x in r})})
def search_materials(formula: str, limit: int = 20) -> list[dict]:
    """Materials in the CNMS catalog with this formula, in any element order: lab DB first, then results computed
    here with run_scf (origin 'computed', energy_per_atom_ev), then 1.35M oxides and 7.6M calculated entries.
    Returns origin, source, source_id, name, formula, space group, density (g/cm3), band gap (eV), energy above
    hull (eV/atom) and energy per atom (eV); missing values are null. Use source and source_id with run_scf."""
    if not isinstance(formula, str) or len(formula) > 64 or not _FORMULA.fullmatch(formula):
        raise ValueError("formula must look like a chemical formula, e.g. Al2O3")
    limit = max(1, min(int(limit), 200))
    with _connect() as c:
        rows = c.execute("SELECT " + ", ".join(COLUMNS) + " FROM catalog.materials "
                         "WHERE formula_key = catalog.formula_key(%s) "
                         # lab data first, then our own calculations, then the external databases
                         "ORDER BY array_position(ARRAY['agent', 'computed', 'oxides', 'universe'], origin) "
                         "LIMIT %s", (formula, limit)).fetchall()
    return [dict(zip(COLUMNS, r)) for r in rows]


@expert_tool(server, summary=lambda r: (f"{r['formula']} ({r['source']} {r['source_id']}): E = {r['energy_ry']} Ry, "
                                         f"{'converged' if r['converged'] else 'NOT converged'}, k-grid {r['kpoints']}"
                                         + (", from the database" if r.get("cached") else "")),
             provenance=lambda r: {k: r.get(k) for k in ("source", "source_id", "input_sha256", "pseudo_set", "run_dir",
                                                         "host", "run_id", "cached")} | {"code": "Quantum ESPRESSO pw.x"})
def run_scf(formula: str = "", source: str = "", source_id: str = "", ecutwfc: float = 88, ecutrho: float = 704,
            kspacing: float = 0.4) -> dict:
    """Run a Quantum ESPRESSO SCF. Give a formula (the most stable Materials Project structure is
    used, lowest energy above hull, reported as e_above_hull; else the smallest cell from any source), or source and source_id of an 'oxides' row from search_materials.
    PBE with PseudoDojo pseudopotentials, smearing so metals converge too. Returns total energy (Ry and eV),
    whether SCF converged, iterations, wall time, k-point grid and the run folder. Small cells only. Every finished
    run is stored in the database; the same input again is answered from there (cached: true) without rerunning.
    kspacing is the k-point spacing in 1/Angstrom with the 2*pi factor (smaller = denser grid)."""
    import ase.io
    ecutwfc, ecutrho, kspacing = float(ecutwfc), float(ecutrho), float(kspacing)   # 30 and 30.0 must hash the same
    by_id = bool(source and source_id)
    if by_id and not (isinstance(source, str) and isinstance(source_id, str) and len(source) <= 40 and len(source_id) <= 100):
        raise ValueError("source and source_id must be short strings from search_materials")
    if not by_id and not (isinstance(formula, str) and len(formula) <= 64 and _FORMULA.fullmatch(formula)):
        raise ValueError("give a chemical formula (e.g. BeO), or source and source_id from search_materials")
    if not (10 <= ecutwfc <= 200 and 4 * ecutwfc <= ecutrho <= 12 * ecutwfc):
        raise ValueError("need 10 <= ecutwfc <= 200 Ry and ecutrho between 4x and 12x ecutwfc")
    if not 0.1 <= kspacing <= 1.0:
        raise ValueError("need 0.1 <= kspacing <= 1.0 (1/Angstrom, 2*pi included)")
    with _connect() as c:
        if by_id:
            row = c.execute("SELECT source, source_id, cif FROM oxides.structures WHERE source = %s AND source_id = %s "
                            "AND cif IS NOT NULL", (source, source_id)).fetchone()
        else:   # the most stable Materials Project structure; else the smallest cell from any source
            row, hull = _most_stable_mp(c, formula), None
            if row:
                row, hull = row[:3], row[3]
            else:
                row = c.execute("SELECT m.source, m.source_id, s.cif FROM oxides.materials m JOIN oxides.structures s "
                                "USING (source, source_id) WHERE catalog.formula_key(m.reduced_formula) = "
                                "catalog.formula_key(%s) AND s.cif IS NOT NULL ORDER BY m.volume NULLS LAST LIMIT 1",
                                (formula,)).fetchone()
    if not row:
        raise ValueError(f"structure {source} {source_id} not found in oxides.structures" if by_id
                         else f"no structure for {formula} in oxides.structures")
    source, source_id = row[0], row[1]
    atoms = ase.io.read(io.StringIO(row[2]), format="cif")
    max_atoms = int(_env("QE_MAX_ATOMS", 16))
    if len(atoms) > max_atoms:
        raise ValueError(f"{len(atoms)} atoms is more than QE_MAX_ATOMS={max_atoms}")
    pseudo_dir = Path(_env("QE_PSEUDO_DIR", Path.home() / "cnms-agent/data/pseudo_dojo_pbe_sr_std")).expanduser()
    elements = sorted(set(atoms.get_chemical_symbols()))
    missing = [e for e in elements if not (pseudo_dir / f"{e}_std.upf").is_file()]
    warns = _cutoff_warnings(elements, ecutwfc)
    if missing:
        raise ValueError(f"no pseudopotential for {', '.join(missing)} in {pseudo_dir}")
    buf = io.StringIO()   # ASE's kspacing has no 2*pi factor, ours does
    ase.io.write(buf, atoms, format="espresso-in", kspacing=kspacing / (2 * math.pi),
                 pseudopotentials={e: f"{e}_std.upf" for e in elements},
                 input_data={"control": {"calculation": "scf", "prefix": "pw", "outdir": "./tmp/", "pseudo_dir": str(pseudo_dir)},
                             "system": {"ecutwfc": ecutwfc, "ecutrho": ecutrho, "occupations": "smearing",
                                        "smearing": "mv", "degauss": 0.01},
                             "electrons": {"conv_thr": 1e-8 * len(atoms)}})
    pw_in = buf.getvalue()
    sha = hashlib.sha256(pw_in.encode()).hexdigest()
    with _connect() as c:   # the same input already converged: answer from the database, no rerun
        row = c.execute("SELECT " + ", ".join(_STORED) + " FROM computed.qe_runs WHERE input_sha256 = %s AND converged "
                        "ORDER BY id DESC LIMIT 1", (sha,)).fetchone()
    if row:
        return {**_result(dict(zip(_STORED, row))), "cached": True, "stored": True, "warnings": warns,
                **({} if by_id else {"e_above_hull": hull})}
    if not _RUN_LOCK.acquire(blocking=False):
        raise ValueError("another SCF is running; try again when it finishes")
    try:
        run_dir = Path(_env("QE_RUN_DIR", Path.home() / "cnms-agent/data/qe_runs")).expanduser() / (
            time.strftime("%Y%m%d_%H%M%S_") + re.sub(r"[^A-Za-z0-9_.-]", "_", f"{source}_{source_id}"))
        run_dir.mkdir(parents=True, exist_ok=False)          # never reuse a run folder
        (run_dir / "pw.in").write_text(pw_in)
        mpirun, n = _env("QE_MPIRUN", _QE_ENV / "mpirun"), _env("QE_NPROCS", 4)
        cmd = ([mpirun, "-n", n] if mpirun != "none" else []) + [_env("QE_PW", _QE_ENV / "pw.x"), "-in", "pw.in"]
        t = time.time()
        with open(run_dir / "pw.out", "w") as out:
            # shortcut: on timeout only the mpirun process is killed; use a process group if strays appear
            proc = subprocess.run(cmd, cwd=run_dir, stdout=out, stderr=subprocess.STDOUT, timeout=int(_env("QE_TIMEOUT", 900)),
                                  env={**os.environ, "OMP_NUM_THREADS": "1"})
        text = (run_dir / "pw.out").read_text(errors="replace")
    finally:
        _RUN_LOCK.release()
    energy = re.findall(r"^!\s+total energy\s+=\s+(-?\d+\.\d+) Ry", text, re.M)
    iters = re.search(r"convergence has been achieved in\s+(\d+) iterations", text)
    kgrid = re.search(r"K_POINTS automatic\s*\n\s*(\d+ \d+ \d+)", pw_in)
    rec = {"source": source, "source_id": source_id, "formula": atoms.get_chemical_formula(), "nat": len(atoms),
           "functional": "PBE", "pseudo_set": _env("QE_PSEUDO_SET", "PseudoDojo-PBE-std"), "ecutwfc": ecutwfc,
           "ecutrho": ecutrho, "kspacing": kspacing, "kpoints": kgrid[1] if kgrid else None, "converged": bool(iters),
           "energy_ry": float(energy[-1]) if energy else None,
           "energy_per_atom_ev": float(energy[-1]) * RY_EV / len(atoms) if energy else None,
           "scf_iterations": int(iters[1]) if iters else None, "wall_s": round(time.time() - t, 1),
           "input_sha256": sha, "run_dir": str(run_dir), "host": socket.gethostname()}
    out = {**_result(rec), "ok": proc.returncode == 0 and bool(energy), "returncode": proc.returncode, "cached": False,
           "warnings": warns + ([] if rec["converged"] else ["SCF did not converge: see pw.out in run_dir; ask_dft_rag "
                                                             "on mixing_beta / electron_maxstep before rerunning"])}
    if not by_id:
        out["e_above_hull"] = hull
    if energy:   # finished runs are kept, converged or not; only converged ones are reused
        try:
            with psycopg.connect(_env("CNMS_PG_WRITE_DSN", "dbname=cnms user=cnms_writer"), connect_timeout=5) as c:
                cols = [k for k in _STORED if k != "id"]
                out["run_id"] = c.execute("INSERT INTO computed.qe_runs (" + ", ".join(cols) + ") VALUES ("
                                          + ", ".join(["%s"] * len(cols)) + ") RETURNING id", [rec[k] for k in cols]).fetchone()[0]
            out["stored"] = True
        except psycopg.Error as e:   # the result still goes back to the caller; say why it was not kept
            out["stored"], out["store_error"] = False, str(e).splitlines()[0]
    return out


def _mp_new_id(old: str) -> str:
    """Materials Project's new ids are the old number in base 26, 'a' = 0, eight letters: mp-1143 = mp-aaaaabrz."""
    n, s = int(old.removeprefix("mp-")), ""
    for _ in range(8):
        n, r = divmod(n, 26)
        s = chr(97 + r) + s
    return "mp-" + s


def _most_stable_mp(c, formula):
    """(source, source_id, cif, e_above_hull) of the MP structure with the lowest energy above hull, or None."""
    rows = c.execute("SELECT m.source_id, s.cif FROM oxides.materials m JOIN oxides.structures s USING (source, source_id) "
                     "WHERE m.source = 'MP' AND catalog.formula_key(m.reduced_formula) = catalog.formula_key(%s) "
                     "AND s.cif IS NOT NULL", (formula,)).fetchall()
    ids = {_mp_new_id(sid): (sid, cif) for sid, cif in rows if re.fullmatch(r"mp-\d+", sid)}
    hull = dict(c.execute("SELECT source_id, e_above_hull FROM universe.unified_index WHERE source = 'mp' "
                          "AND source_id = ANY(%s) AND e_above_hull IS NOT NULL", (list(ids),)).fetchall())
    if not hull:
        return None
    best = min(hull, key=hull.get)
    return ("MP", *ids[best], hull[best])


def _result(r: dict) -> dict:
    """What run_scf returns, from a stored row or a fresh run."""
    e = r.get("energy_ry")
    return {"ok": e is not None, "converged": r["converged"], "energy_ry": e,
            "energy_ev": round(e * RY_EV, 6) if e is not None else None, "scf_iterations": r["scf_iterations"],
            "wall_s": r["wall_s"], "nat": r["nat"], "formula": r["formula"], "source": r["source"],
            "source_id": r["source_id"], "kpoints": r["kpoints"], "run_dir": r["run_dir"], "run_id": r.get("id"),
            "input_sha256": r["input_sha256"], "pseudo_set": r["pseudo_set"], "host": r["host"]}


def _cutoff_warnings(elements, ecutwfc):
    """PseudoDojo 'normal' ecutwfc hints (hints.json next to the pseudopotentials) that ecutwfc falls below."""
    try:
        hints = json.loads((Path(_env("QE_PSEUDO_DIR", ROOT / "data/pseudo_dojo_pbe_sr_std")).expanduser()
                            / "hints.json").read_text())["hints"]
    except (OSError, ValueError, KeyError):
        return ["no PseudoDojo hints.json next to the pseudopotentials, so the cutoff is unchecked"]
    low = {e: 2 * hints[e]["normal"] for e in elements if e in hints and ecutwfc < 2 * hints[e]["normal"]}
    return [f"ecutwfc {ecutwfc:g} Ry is below the PseudoDojo 'normal' hint for {e} ({ry:g} Ry); "
            "energies may not be converged" for e, ry in low.items()]


@expert_tool(server, summary=lambda r: f"{r['level']} cutoffs for {r['formula']}: ecutwfc {r['ecutwfc_ry']:g} Ry, "
                                         f"ecutrho {r['ecutrho_ry']:g} Ry",
             provenance=lambda r: {"source": r["source"]})
def recommended_cutoffs(formula: str, level: str = "normal") -> dict:
    """PseudoDojo cutoff hints for a formula's elements: ecutwfc is the largest element hint (Ry), ecutrho 4x
    (norm-conserving). level: low, normal (default, production) or high (stress, phonons). Pass these to run_scf."""
    if not isinstance(formula, str) or len(formula) > 64 or not _FORMULA.fullmatch(formula):
        raise ValueError("formula must look like a chemical formula, e.g. ZnO")
    if level not in ("low", "normal", "high"):
        raise ValueError("level must be low, normal or high")
    d = json.loads((Path(_env("QE_PSEUDO_DIR", ROOT / "data/pseudo_dojo_pbe_sr_std")).expanduser() / "hints.json").read_text())
    els = sorted(set(re.findall(r"[A-Z][a-z]?", formula)))
    missing = [e for e in els if e not in d["hints"]]
    if missing:
        raise ValueError(f"no PseudoDojo standard pseudopotential for {', '.join(missing)}")
    ry = 2 * max(d["hints"][e][level] for e in els)
    return {"formula": formula, "level": level, "ecutwfc_ry": ry, "ecutrho_ry": 4 * ry, "source": d["source"],
            "per_element_ha": {e: {k: d["hints"][e][k] for k in ("low", "normal", "high")} for e in els}}


@expert_tool(server, summary=lambda r: f"{len(r['excerpts'])} excerpts from the DFT documents ({r['mode']})",
             provenance=lambda r: {"index": str(_dft_index()),
                                   "sources": sorted({f"{x['title']} {x.get('software_version') or x.get('revision')}"
                                                      for x in r["excerpts"]})})
def ask_dft_rag(query: str, top_k: int = 3) -> dict:
    """Search the DFT documents: Quantum ESPRESSO pw.x input reference (INPUT_PW, QE 7.5) and the PseudoDojo
    standard-table cutoff hints per element. Use before choosing ecutwfc, ecutrho, smearing, mixing or k-points,
    and when an SCF does not converge. Returns up to 3 excerpts, each with its title, version and location; quote
    them, do not paraphrase numbers from memory."""
    if not isinstance(query, str) or not 2 <= len(query) <= 500:
        raise ValueError("query must be 2-500 characters")
    return ask_corpus(_dft_index(), query, top_k)


def _dft_index():
    return Path(_env("CNMS_DFT_INDEX", ROOT / "expert_data/dft_index.sqlite")).expanduser()

if __name__ == "__main__":
    if "--http" in sys.argv:
        server.run("streamable-http", host=_env("MCP_HOST", "127.0.0.1"), port=int(_env("DFT_MCP_PORT", 8765)))
    else:
        server.run()
