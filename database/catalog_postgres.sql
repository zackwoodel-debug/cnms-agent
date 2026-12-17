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

DO $$
DECLARE parts text[] := '{}';
BEGIN
  IF to_regclass('agent.materials') IS NOT NULL THEN
    CREATE INDEX IF NOT EXISTS materials_formula_key ON agent.materials (catalog.formula_key(formula));
    parts := array_append(parts, $q$SELECT 'agent'::text AS origin, 'materials-db'::text AS source, material_id::text AS source_id,
      name::text, formula::text, catalog.formula_key(formula) AS formula_key, NULL::int AS space_group_number,
      NULL::float8 AS density_g_cm3, NULL::float8 AS band_gap_ev, NULL::float8 AS e_above_hull_ev
      FROM agent.materials$q$);
  END IF;
  IF to_regclass('oxides.materials') IS NOT NULL THEN
    CREATE INDEX IF NOT EXISTS materials_formula_key ON oxides.materials (catalog.formula_key(reduced_formula));
    parts := array_append(parts, $q$SELECT 'oxides', source::text, source_id::text, NULL, reduced_formula::text,
      catalog.formula_key(reduced_formula), space_group_number::int, density::float8, NULL, NULL
      FROM oxides.materials$q$);
  END IF;
  IF to_regclass('universe.unified_index') IS NOT NULL THEN
    CREATE INDEX IF NOT EXISTS unified_formula_key ON universe.unified_index (catalog.formula_key(formula));
    parts := array_append(parts, $q$SELECT 'universe', source::text, source_id::text, NULL, formula::text,
      catalog.formula_key(formula), space_group_number::int, NULL, band_gap::float8, e_above_hull::float8
      FROM universe.unified_index$q$);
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
