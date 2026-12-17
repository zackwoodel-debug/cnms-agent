-- One search across every copied source. Run after the copies: psql -d cnms -f database/catalog_postgres.sql
-- Rerunnable; covers whichever of agent / oxides / universe exist now, so rerun it after each new copy.
CREATE SCHEMA IF NOT EXISTS catalog;

-- Element-sorted key so BeAl2O4 and Al2BeO4 match.
-- shortcut: does not reduce (Al4O6 != Al2O3) or merge repeated elements (CH3CH2OH); use pymatgen keys if that matters
CREATE OR REPLACE FUNCTION catalog.formula_key(f text) RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
  SELECT string_agg(m[1] || CASE WHEN m[2] IN ('', '1') THEN '' ELSE m[2] END, '' ORDER BY m[1], m[2])
  FROM regexp_matches(f, '([A-Z][a-z]?)([0-9]*\.?[0-9]*)', 'g') AS m
$$;

-- computed results written back by run_scf (SPEC 3 A); cnms_writer may only add rows
CREATE SCHEMA IF NOT EXISTS computed;
CREATE TABLE IF NOT EXISTS computed.qe_runs (
  id bigserial PRIMARY KEY, created_at timestamptz NOT NULL DEFAULT now(),
  source text NOT NULL, source_id text NOT NULL, formula text NOT NULL, nat int NOT NULL,
  functional text NOT NULL, pseudo_set text NOT NULL, ecutwfc float8 NOT NULL, ecutrho float8 NOT NULL,
  kspacing float8 NOT NULL, kpoints text, converged boolean NOT NULL, energy_ry float8, energy_per_atom_ev float8,
  scf_iterations int, wall_s float8, input_sha256 text NOT NULL, run_dir text NOT NULL, host text NOT NULL);
CREATE INDEX IF NOT EXISTS qe_runs_input ON computed.qe_runs (input_sha256) WHERE converged;
CREATE INDEX IF NOT EXISTS qe_runs_formula_key ON computed.qe_runs (catalog.formula_key(formula));
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'cnms_writer') THEN CREATE ROLE cnms_writer LOGIN; END IF;
END $$;
GRANT USAGE ON SCHEMA computed TO cnms_writer, cnms_reader;
GRANT INSERT ON computed.qe_runs TO cnms_writer;
GRANT SELECT (id) ON computed.qe_runs TO cnms_writer;   -- INSERT ... RETURNING id needs it
GRANT USAGE ON SEQUENCE computed.qe_runs_id_seq TO cnms_writer;
GRANT SELECT ON computed.qe_runs TO cnms_reader;

DO $$
DECLARE parts text[] := '{}';
BEGIN
  IF to_regclass('agent.materials') IS NOT NULL THEN
    CREATE INDEX IF NOT EXISTS materials_formula_key ON agent.materials (catalog.formula_key(formula));
    parts := array_append(parts, $q$SELECT 'agent'::text AS origin, 'materials-db'::text AS source, material_id::text AS source_id,
      name::text, formula::text, catalog.formula_key(formula) AS formula_key, NULL::int AS space_group_number,
      NULL::float8 AS density_g_cm3, NULL::float8 AS band_gap_ev, NULL::float8 AS e_above_hull_ev,
      NULL::float8 AS energy_per_atom_ev FROM agent.materials$q$);
  END IF;
  IF to_regclass('oxides.materials') IS NOT NULL THEN
    CREATE INDEX IF NOT EXISTS materials_formula_key ON oxides.materials (catalog.formula_key(reduced_formula));
    parts := array_append(parts, $q$SELECT 'oxides', source::text, source_id::text, NULL, reduced_formula::text,
      catalog.formula_key(reduced_formula), space_group_number::int, density::float8, NULL, NULL, NULL
      FROM oxides.materials$q$);
  END IF;
  IF to_regclass('universe.unified_index') IS NOT NULL THEN
    CREATE INDEX IF NOT EXISTS unified_formula_key ON universe.unified_index (catalog.formula_key(formula));
    parts := array_append(parts, $q$SELECT 'universe', source::text, source_id::text, NULL, formula::text,
      catalog.formula_key(formula), space_group_number::int, NULL, band_gap::float8, e_above_hull::float8, NULL
      FROM universe.unified_index$q$);
  END IF;
  IF to_regclass('computed.qe_runs') IS NOT NULL THEN   -- calculated here: source names the structure it came from
    parts := array_append(parts, $q$SELECT 'computed', 'QE ' || pseudo_set || ' on ' || source, source_id, NULL, formula,
      catalog.formula_key(formula), NULL, NULL, NULL, NULL, energy_per_atom_ev FROM computed.qe_runs WHERE converged$q$);
  END IF;
  EXECUTE 'CREATE OR REPLACE VIEW catalog.materials AS ' || array_to_string(parts, ' UNION ALL ');
END $$;

GRANT USAGE ON SCHEMA catalog TO cnms_reader;
GRANT SELECT ON catalog.materials TO cnms_reader;   -- the view reads its tables with its owner's rights
-- read access for the MCP server (run_scf reads oxides.structures); re-granted after every --replace copy
DO $$ BEGIN
  IF to_regnamespace('oxides') IS NOT NULL THEN
    GRANT USAGE ON SCHEMA oxides TO cnms_reader; GRANT SELECT ON ALL TABLES IN SCHEMA oxides TO cnms_reader; END IF;
  IF to_regnamespace('universe') IS NOT NULL THEN
    GRANT USAGE ON SCHEMA universe TO cnms_reader; GRANT SELECT ON ALL TABLES IN SCHEMA universe TO cnms_reader; END IF;
END $$;
