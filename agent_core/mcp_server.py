"""CNMS MCP server: search the materials catalog and run Quantum ESPRESSO SCF (SPEC.md, SPEC 2).
    python -m agent_core.mcp_server           # stdio
    python -m agent_core.mcp_server --http    # streamable HTTP on 127.0.0.1:8765
Settings come from the environment (SPEC 2, Settings) so the same code runs here and on the CNMS VM.
"""
import io
import math
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from mcp.server.mcpserver import MCPServer

server = MCPServer("cnms", instructions="Search the CNMS materials catalog and run small Quantum ESPRESSO SCF calculations.")
_FORMULA = re.compile(r"(?:[A-Z][a-z]?\d*(?:\.\d+)?)+")
_RUN_LOCK = threading.Lock()
_QE_ENV = Path("/opt/miniconda3/envs/qe_pilot/bin")
COLUMNS = ("origin", "source", "source_id", "name", "formula", "space_group_number",
           "density_g_cm3", "band_gap_ev", "e_above_hull_ev")


def _env(name, default):
    return os.environ.get(name) or str(default)


def _connect():
    import psycopg
    return psycopg.connect(_env("CNMS_PG_DSN", "dbname=cnms user=cnms_reader"), connect_timeout=5,
                           options="-c default_transaction_read_only=on")


@server.tool()
def search_materials(formula: str, limit: int = 20) -> list[dict]:
    """Materials in the CNMS catalog (lab DB, 1.35M oxides, 7.6M calculated) with this formula, in any element
    order. Returns origin, source, source_id, name, formula, space group, density (g/cm3), band gap (eV) and
    energy above hull (eV/atom); missing values are null. Use source and source_id with run_scf."""
    if not isinstance(formula, str) or len(formula) > 64 or not _FORMULA.fullmatch(formula):
        raise ValueError("formula must look like a chemical formula, e.g. Al2O3")
    limit = max(1, min(int(limit), 200))
    with _connect() as c:
        rows = c.execute("SELECT " + ", ".join(COLUMNS) + " FROM catalog.materials "
                         "WHERE formula_key = catalog.formula_key(%s) LIMIT %s", (formula, limit)).fetchall()
    return [dict(zip(COLUMNS, r)) for r in rows]


@server.tool()
def run_scf(formula: str = "", source: str = "", source_id: str = "", ecutwfc: float = 88, ecutrho: float = 704,
            kspacing: float = 0.4) -> dict:
    """Run a Quantum ESPRESSO SCF. Give a formula (the smallest Materials Project cell with a structure is used,
    else the smallest from any source), or source and source_id of an 'oxides' row from search_materials.
    PBE with PseudoDojo pseudopotentials, smearing so metals converge too. Returns total energy (Ry and eV),
    whether SCF converged, iterations, wall time, k-point grid and the run folder. Small cells only.
    kspacing is the k-point spacing in 1/Angstrom with the 2*pi factor (smaller = denser grid)."""
    import ase.io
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
        else:   # smallest cell = fewest atoms, Materials Project first
            row = c.execute("SELECT m.source, m.source_id, s.cif FROM oxides.materials m JOIN oxides.structures s "
                            "USING (source, source_id) WHERE catalog.formula_key(m.reduced_formula) = catalog.formula_key(%s) "
                            "AND s.cif IS NOT NULL ORDER BY m.source <> 'MP', m.volume NULLS LAST LIMIT 1", (formula,)).fetchone()
    if not row:
        raise ValueError(f"structure {source} {source_id} not found in oxides.structures" if by_id
                         else f"no structure for {formula} in oxides.structures")
    source, source_id = row[0], row[1]
    atoms = ase.io.read(io.StringIO(row[2]), format="cif")
    max_atoms = int(_env("QE_MAX_ATOMS", 16))
    if len(atoms) > max_atoms:
        raise ValueError(f"{len(atoms)} atoms is more than QE_MAX_ATOMS={max_atoms}")
    pseudo_dir = Path(_env("QE_PSEUDO_DIR", Path.home() / "Desktop/OX/qe_phase_followup/beo_pilot/pseudo")).expanduser()
    elements = sorted(set(atoms.get_chemical_symbols()))
    missing = [e for e in elements if not (pseudo_dir / f"{e}_std.upf").is_file()]
    if missing:
        raise ValueError(f"no pseudopotential for {', '.join(missing)} in {pseudo_dir}")
    if not _RUN_LOCK.acquire(blocking=False):
        raise ValueError("another SCF is running; try again when it finishes")
    try:
        run_dir = Path(_env("QE_RUN_DIR", Path.home() / "cnms-agent/data/qe_runs")).expanduser() / (
            time.strftime("%Y%m%d_%H%M%S_") + re.sub(r"[^A-Za-z0-9_.-]", "_", f"{source}_{source_id}"))
        run_dir.mkdir(parents=True, exist_ok=False)          # never reuse a run folder
        with open(run_dir / "pw.in", "w") as f:   # ASE's kspacing has no 2*pi factor, ours does
            ase.io.write(f, atoms, format="espresso-in", kspacing=kspacing / (2 * math.pi), pseudopotentials={e: f"{e}_std.upf" for e in elements},
                         input_data={"control": {"calculation": "scf", "prefix": "pw", "outdir": "./tmp/",
                                                 "pseudo_dir": str(pseudo_dir)},
                                     "system": {"ecutwfc": ecutwfc, "ecutrho": ecutrho, "occupations": "smearing",
                                                "smearing": "mv", "degauss": 0.01},
                                     "electrons": {"conv_thr": 1e-8 * len(atoms)}})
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
    kgrid = re.search(r"K_POINTS automatic\s*\n\s*(\d+ \d+ \d+)", (run_dir / "pw.in").read_text())
    return {"ok": proc.returncode == 0 and bool(energy), "converged": bool(iters),
            "energy_ry": float(energy[-1]) if energy else None,
            "energy_ev": round(float(energy[-1]) * 13.605693123, 6) if energy else None,
            "scf_iterations": int(iters[1]) if iters else None, "wall_s": round(time.time() - t, 1),
            "nat": len(atoms), "formula": atoms.get_chemical_formula(), "source": source, "source_id": source_id, "kpoints": kgrid[1] if kgrid else None,
            "run_dir": str(run_dir), "returncode": proc.returncode}


if __name__ == "__main__":
    if "--http" in sys.argv:
        server.run("streamable-http", host="127.0.0.1", port=8765)
    else:
        server.run()
