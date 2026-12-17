-- Run after: migrate_to_postgres.py <materials-db.sqlite> agent.  psql -d cnms -f database/views_postgres.sql
SET search_path = agent;
-- SQLite generated columns are not copied; recreate them. k below 1e-154 squares to 0 in SQLite, Postgres raises underflow
ALTER TABLE optical_dispersion
  ADD COLUMN IF NOT EXISTS eps_real double precision GENERATED ALWAYS AS (CASE WHEN n IS NOT NULL AND k IS NOT NULL THEN n * n - CASE WHEN abs(k) < 1e-154 THEN 0 ELSE k * k END END) STORED,
  ADD COLUMN IF NOT EXISTS eps_imag double precision GENERATED ALWAYS AS (CASE WHEN n IS NOT NULL AND k IS NOT NULL THEN 2.0 * n * k END) STORED;
CREATE OR REPLACE VIEW spr_data AS
SELECT
    m.material_id,
    m.name AS material_name,
    o.wavelength_nm,
    o.n,
    o.k,
    o.eps_real,
    o.eps_imag,
    o.temperature_c,
    o.source_id,
    o.dataset_label,      -- which dataset (phase / variant / axis): v0.20.2
    o.raw_record_table    -- its source file
FROM materials m
JOIN optical_dispersion o ON o.material_id = m.material_id
WHERE o.wavelength_nm BETWEEN 600.0 AND 1000.0;
CREATE OR REPLACE VIEW xrr_data AS
SELECT
    m.material_id,
    m.name AS material_name,
    p.density_g_cm3,
    p.xray_sld,
    p.neutron_sld,
    p.energy_ev,
    p.wavelength_nm,
    p.source_id
FROM materials m
LEFT JOIN physical_properties p ON p.material_id = m.material_id
WHERE p.density_g_cm3 IS NOT NULL
   OR p.xray_sld IS NOT NULL
   OR p.neutron_sld IS NOT NULL;
CREATE OR REPLACE VIEW optical_summary AS
SELECT
    m.material_id,
    m.name AS material_name,
    COUNT(o.record_id) AS optical_records,
    MIN(o.wavelength_nm) AS min_wavelength_nm,
    MAX(o.wavelength_nm) AS max_wavelength_nm,
    AVG(o.n) AS mean_n,
    AVG(o.k) AS mean_k,
    COUNT(DISTINCT o.source_id) AS optical_sources
FROM materials m
LEFT JOIN optical_dispersion o ON o.material_id = m.material_id
GROUP BY m.material_id, m.name;
CREATE OR REPLACE VIEW material_summary AS
SELECT
    m.material_id,
    m.name,
    m.formula,
    m.smiles,
    m.inchikey,
    m.molecular_weight,
    COUNT(DISTINCT o.record_id) AS optical_records,
    COUNT(DISTINCT me.record_id) AS mechanical_records,
    COUNT(DISTINCT r.record_id) AS rheology_records,
    COUNT(DISTINCT p.record_id) AS physical_records
FROM materials m
LEFT JOIN optical_dispersion o ON o.material_id = m.material_id
LEFT JOIN mechanical_properties me ON me.material_id = m.material_id
LEFT JOIN rheology r ON r.material_id = m.material_id
LEFT JOIN physical_properties p ON p.material_id = m.material_id
GROUP BY m.material_id, m.name, m.formula, m.smiles, m.inchikey, m.molecular_weight;
CREATE OR REPLACE VIEW consensus_summary AS
SELECT
    m.material_id,
    m.name AS material_name,
    c.property_name,
    c.consensus_value,
    c.std_dev,
    c.num_sources,
    c.confidence_score,
    c.classification
FROM consensus_properties c
JOIN materials m ON m.material_id = c.material_id;

-- the copy carries no indexes; same ones as the SQLite release
CREATE INDEX IF NOT EXISTS idx_materials_name ON materials(name);
CREATE INDEX IF NOT EXISTS idx_synonyms_material ON material_synonyms(material_id);
CREATE INDEX IF NOT EXISTS idx_optical_material_wavelength ON optical_dispersion(material_id, wavelength_nm);
CREATE INDEX IF NOT EXISTS idx_mechanical_material_context ON mechanical_properties(material_id, temperature_c, frequency_hz);
CREATE INDEX IF NOT EXISTS idx_rheology_material_context ON rheology(material_id, temperature_c, shear_rate_s_inv);
CREATE INDEX IF NOT EXISTS idx_physical_material ON physical_properties(material_id);
CREATE INDEX IF NOT EXISTS idx_consensus_property ON consensus_properties(property_name);
-- read-only role used by the agent (PG_DEFAULT in materials_service.py)
GRANT USAGE ON SCHEMA agent TO cnms_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA agent TO cnms_reader;
