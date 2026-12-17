# SPEC: unified CNMS materials database in PostgreSQL

Status: draft 2026-12-17. Source of the ask: CNMS collaborator email ("PostgreSQL alone while developing; later
Postgres for the metadata catalog + S3 for files").

## 1. Objective

One local Postgres database, `cnms`, holding the materials data the agent and the OX analysis use, so that
(a) the agent searches one place, and (b) the later move to "Postgres catalog + S3 files" is a path-to-key swap,
not a redesign. Users: Zack now; CNMS staff through the agent later.

Decisions (2026-12-17):
- One schema per source, copied as-is. No merging of rows across sources yet.
- Existing DBs `matnexus`, `highk`, `cnms_fom`, `cnms_m8` stay separate and untouched.
- `materials_universe.db` goes in whole (all tables).
- Agent materials search reads Postgres; falls back to the SQLite file when Postgres is unreachable.
- Raw files (CIFs, downloads, scans) stay on disk; Postgres stores their paths only.

| Schema | Source | Size at source | State |
|---|---|---|---|
| `agent` | `cnms-agent/database/materials-db-v0.22.0.sqlite` | 300 MB | **done**: 10 tables + 5 views, counts match; agent search reads it |
| `universe` | `OX/materials_universe.db` (SQLite, ~90 tables) | 41 GB | **done** 2026-12-17: 89 tables, counts match |
| `oxides` | `OX/data/db/oxides.duckdb` | 10 GB | **done** 2026-12-17: 9 tables, counts match |
| `catalog` | `catalog.materials`: one view over all three, indexed `formula_key` (database/catalog_postgres.sql) | — | **done**: 8.9M rows |

Acceptance criteria:
1. Every copied table has the same row count as its source (the script exits 1 otherwise).
2. The 5 agent views (`spr_data`, `xrr_data`, `optical_summary`, `material_summary`, `consensus_summary`) exist in
   `cnms.agent` and return the same row counts as in SQLite.
3. `search_materials_db` returns the same top results from Postgres as from SQLite for the queries in
   `tests/test_agent.py`, and still works with Postgres stopped.
4. Sources are never written to (opened read-only).

## 2. Commands

```bash
# copy one source into one schema (read-only source; --replace drops only that schema)
cd ~/Desktop/OX && uv run python ~/cnms-agent/migrate_to_postgres.py <file> <schema> [--replace]
psql -d cnms -c '\dn+'                                  # schemas and sizes
unset CNMS_EXPERT_GPU; python tests/test_expert.py && python tests/test_agent.py   # in conda env cnms-agent
```

## 3. Project structure

- `migrate_to_postgres.py`: generic copier (SQLite or DuckDB → one schema), row-count check. Exists.
- `database/views_postgres.sql`: the 5 agent views rewritten for Postgres (new).
- `modalfit_chat/materials_service.py`: `connect()` chooses Postgres (`CNMS_PG_DSN`, default `dbname=cnms`) or
  SQLite; its 14 queries move to placeholders and catalog lookups that work on both.
- `CNMS_PG_DSN` env var: default `dbname=cnms`; `off` = SQLite only. The Postgres copy is used only when its
  `agent._source` row names the same release file and SHA-256 as the current SQLite release. Default DSN
  `dbname=cnms user=cnms_reader` (SELECT-only role). `cnms` uses C collation so text sorts as in SQLite.

## 4. Code style

Follow the repo: small functions, one-line why-comments, `shortcut:` markers for known limits. No ORM.
Driver: `psycopg` 3 (new dependency, approved 2026-12-17), imported lazily like `openai` in `agent.py`.

## 5. Testing

- Tests first (`/agent-skills:test`): add checks to `tests/test_agent.py` for criteria 2 and 3: same results on
  Postgres and SQLite, and SQLite fallback when the DSN points at a dead port. Skip the Postgres half when
  Postgres is not running, and say so in the output.
- No real hardware in tests (existing rule).

## 6. Boundaries

- Always: open sources read-only; check row counts; keep the SQLite fallback working.
- Ask first: the `universe` and `oxides` copies. Free disk is 66 GB and Postgres will need roughly 1.2–1.5x the
  source size (about 50–60 GB for `universe`, 15–30 GB for `oxides`). Both together likely do not fit until about
  42 GB is freed (the two APFS clones of `OX.zip`, in Downloads and Dropbox, share those blocks). Also ask before
  pushing, touching the other four Postgres DBs, or adding indexes beyond the primary keys.
- Never: write to the source files, drop a schema other than the one named, commit DSNs with passwords, IPs or
  the CompleteEASE host.

Lesson: the DuckDB copier skips SQLite generated columns (now reported as NOT COPIED); `database/views_postgres.sql`
recreates them. Rebuild agent: migrate_to_postgres.py ... agent --replace, then psql -d cnms -f database/views_postgres.sql.

Out of scope now: S3, row-level merging across sources, multi-user Postgres roles, Open WebUI.

---

# SPEC 2: CNMS MCP server (catalog search + QE SCF)

Status: draft 2026-12-17. Ask from the CNMS email: "write an MCP server to run scf calculation from the above LLM".

## Objective
One MCP server any MCP client (Nemotron agent, Open WebUI, Claude) can call. Done when an LLM can find a material in
the catalog and get a real QE SCF result for it, locally now, on the CNMS VM later by changing environment variables.

## Tools
- `search_materials(formula, limit=20)`: rows of `catalog.materials` whose `formula_key` matches (any element order).
  Read-only role `cnms_reader`; limit capped at 200; formula must look like a formula.
- `run_scf(formula | source+source_id, ecutwfc=88, ecutrho=704, kspacing=0.4)`: with a formula it picks the most stable
  Materials Project structure (lowest e_above_hull via universe.unified_index; new MP ids are old numbers in base 26),
  else the smallest cell from any source, so a model cannot invent ids; takes the CIF from `oxides.structures`, writes a pw.x input
  (smearing `mv` 0.01 Ry so metals converge too; k-points from `kspacing` in 1/Å with the 2π factor; ASE's own spacing omits 2π), runs pw.x, returns energy (Ry, eV),
  converged, SCF iterations, wall time, k-grid and the run folder. Refuses: unknown id, an element with no pseudopotential,
  more than `QE_MAX_ATOMS` atoms. One run at a time; killed after `QE_TIMEOUT` seconds.

## Commands
```bash
python -m agent_core.mcp_server            # stdio (Claude, agents)
python -m agent_core.mcp_server --http     # streamable HTTP on 127.0.0.1:8765 (Open WebUI later)
python tests/test_mcp.py                   # in conda env cnms-agent
```

## Settings (env, defaults for this Mac)
`QE_PW` (qe_pilot env pw.x), `QE_MPIRUN` (same env; blank = no MPI), `QE_NPROCS` 4, `QE_PSEUDO_DIR`
(`~/cnms-agent/data/pseudo_dojo_pbe_sr_std`: 72 `<El>_std.upf` files from github.com/PseudoDojo/ONCVPSP-PBE-SR at
commit 823b18f, the same set as the OX BeO runs (Be, O SHA-256 identical); no lanthanides except La, Lu),
`QE_MAX_ATOMS` 16, `QE_TIMEOUT` 900, `QE_RUN_DIR` (`~/cnms-agent/data/qe_runs`), `CNMS_PG_DSN`.

## Structure and style
One file `agent_core/mcp_server.py`. Dependencies: `mcp` 2.x (MCPServer), `ase` (CIF -> pw.x input, read output), both
approved 2026-12-17. pw.x runs as an argument list (no shell). Inputs and outputs are kept in the run folder.

## Testing
`tests/test_mcp.py`, tests first: search finds BeAl2O4 in several sources; bad formula and limit cap; run_scf refuses
unknown id, missing pseudopotential, too many atoms; one real BeO SCF at low cutoff converges with a negative energy;
both tools are listed and callable through the MCP protocol (`call_tool`).

## Boundaries
Always: validate every argument; keep runs small; never overwrite a run folder. Ask first: more pseudopotentials,
running on the VM, exposing HTTP beyond 127.0.0.1. Never: shell strings built from tool input, write access to Postgres.
Known limits: no pseudopotentials for most lanthanides and actinides; structures come from `oxides.structures` only.

The agent (`agent_core/tools.py`) exposes the same two functions as `search_catalog` and `run_scf`; tested end to end
with qwen2.5:14b-8k ("Run a QE SCF on BeO" -> run_scf(formula=BeO) -> mp-1794, -61.159 Ry, 2.7 s).

---

# SPEC 3: CNMS lab assistant: experts, dynamic database, DFT gap-filling

Status: draft 2026-12-17. Goal (Zack): technique experts (SE, XRR, NR, QCM) under one orchestrator; a database that
experiments write into; DFT that computes what the database lacks and stores it, so the data grows past what was measured.

Decisions 2026-12-17: build order A -> B -> C -> D; experiments reach the database only through an explicit save
(no automatic saving of trial fits); writable database is the local Postgres `cnms` until Sumner picks dumps or a VM.

## A. Computed results stored back (now)
- `computed.qe_runs`: one row per finished pw.x run: source, source_id, formula, formula_key, nat, functional PBE,
  pseudo set, ecutwfc, ecutrho, kspacing, k-grid, converged, energy (Ry, eV/atom), iterations, wall time,
  input SHA-256, run folder, host, created_at.
- Role `cnms_writer`: INSERT on `computed.qe_runs` only. The read-only role stays read-only.
- `run_scf` first looks for a converged row with the same structure and settings and returns it (`cached: true`)
  without running pw.x; otherwise it runs and stores the result.
- `catalog.materials` gains origin `computed` rows and an `energy_per_atom_ev` column, so search shows what was calculated.
- Accept: the row matches the run (energy, input SHA); a repeat call is cached; search finds it; reader cannot insert.

## B. Lab data (after Sumner's catalog schema)
`lab` schema: samples, measurement files (path now, S3 key later; technique, instrument, date, SHA-256), and fit
results (thickness, roughness, n/k, density, SLD) linked to a material. ModalFit "Save to database" writes one fit.

## C. Orchestrator and technique experts
Nemotron routes a question to the SE / XRR / NR / QCM expert (Expert mode retrieval and physics checks per technique)
and to tools (catalog, lab data, run_scf). SE first; the others as Aiden's documents arrive.

## D. DFPT
A tool for dielectric constants, phonons and band gap (reusing the OX DFPT pipeline), stored like A.

## SPEC 4: Expert MCP servers (2026-12-17)

Two MCP servers, one per expert, both answering `{status, summary, data, provenance, warnings}`
(`agent_core/expert_mcp.py`: `expert_tool` decorator, `ask_corpus` retrieval). Python callers still get plain results.

| Server | Port | Tools |
|---|---|---|
| DFT & catalog `agent_core/mcp_server.py` | 8765 | search_materials, run_scf (warns below PseudoDojo 'normal' cutoff hints), ask_dft_rag |
| Instruments `agent_core/instrument_server.py` | 8766 | ask_se, ask_xrr, ask_nr, ask_qcm (one agent per technique: Expert mode with the technique pinned), ask_instrument_rag (several techniques), validate_instrument_params (checks.*, se.*), fit_qcm_growth, build_slab_model |

- Document search reuses the SQLite hybrid index (no pgvector). DFT index: `expert_data/dft_index.sqlite` from
  `expert_data/sources_dft` (INPUT_PW 7.5 + PseudoDojo hint table; manifest copy in `examples/`).
- Cutoff hints: `<QE_PSEUDO_DIR>/hints.json`, .djrepo hints of ONCVPSP-PBE-SR @ 823b18f matched to each `<El>_std.psp8` by MD5.
- No hardware tools and no database writes from the instrument server (writes are layer B's explicit Save).
- Settings: `.env` (template `.env.example`), loaded by `manage_experts.sh start|stop|status` (pid files, logs in data/run).
- Orchestrator system prompt for Open WebUI: `docs/orchestrator_prompt.md`.
