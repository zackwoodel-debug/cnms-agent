"""
materials_service.py
====================
ModalFit's only doorway to the materials-db SQLite database.

    MODALFIT_MATERIALS_DB  ->  read-only snapshot  ->  modalfit_export.py
                                                        (vendored, UNCHANGED)
                                                    ->  adapt_stack()
                                                    ->  server._apply_model_payload

Three jobs:

1. OPEN THE DATABASE SAFELY. The database is the single .db file in
   ~/modalfit/database/releases/current/ (see paths.py; `current` is a
   symlink to the stable release written by tools/publish_materials_db.py).
   $MODALFIT_MATERIALS_DB overrides this with one explicit file. The
   symlink is resolved at the start of every request, so promoting a
   release takes effect without a restart and never changes the file under
   an open connection.
   Connections are opened `mode=ro&immutable=1`: releases are never
   modified in place, so SQLite can skip locking entirely -- which is also
   what makes a read-only (or network) mount safe.

2. WRAP THE EXPORTER. modalfit_export.py stays byte-identical to upstream;
   everything ModalFit-specific lives here. The exporter reports decisions
   (optical axis chosen, k defaulted to 0) with print(); those are captured
   and handed back to the UI as log lines. stdout redirection is
   process-global, so exports are serialized under a lock -- they take
   milliseconds, so this costs nothing.

3. ADAPT THE OUTPUT to what physics.py actually reads (see adapt_stack):
     - tabulated n,k sidecar CSVs are INLINED into the JSON, so a model
       survives /api/model/export, DataFed push and re-load;
     - DB density (g/cm3) is mapped into viscoelastic.density (kg/m3),
       the key extract_params / QCM / XRR all prefer -- otherwise QCM
       silently uses its 1200 kg/m3 default and no density parameter
       appears in the fit table;
     - verified densities are reported as LOCKED parameter keys so the
       server can keep them out of a fit.

4. ANSWER ONE MATERIAL AT A TIME for the model builder's picker
   (section 5): search by name or formula, then material_layer() returns
   one layer plus its per-technique completeness, the database's own
   flags, per-property provenance and the flat list of datasets. Gaps are
   holes in the layer, not errors. build_stack() is built on the same
   path. check_model_version() backs the "older database" notice.
"""

from __future__ import annotations

import contextlib
import functools
import csv
import hashlib
import io
import json
import os
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Optional

import numpy as np

import modalfit_export as MX
import paths

ENV_DB = "MODALFIT_MATERIALS_DB"

# Every ordinary spelling of "this is a SQLite file". The publisher
# keeps whatever name the source database had (db_out = stage /
# src.name), so constraining discovery to one extension meant a
# perfectly good release reported itself as missing. Recognising the
# set here is cheaper and less surprising than renaming files at
# publish time, which would also desynchronise SHA256SUMS.
DB_SUFFIXES = (".db", ".sqlite", ".sqlite3", ".db3")
ENV_ENRICH = "MODALFIT_MATERIALS_ENRICH_DIR"

# Tables/columns the exporter reads (its "WHAT THE DATABASE MUST PROVIDE").
REQUIRED_SCHEMA = {
    "materials": {"material_id", "name", "formula"},
    "physical_properties": {"material_id", "dataset_label", "density_g_cm3",
                            "xray_sld", "neutron_sld", "source_id"},
    "optical_dispersion": {"material_id", "dataset_label", "wavelength_nm",
                           "n", "k", "source_id"},
    "sources": {"source_id", "doi", "title", "authors", "journal", "year"},
}

MAX_LAYERS = 50
_EXPORT_LOCK = threading.Lock()
_CACHE_LOCK = threading.Lock()
_CACHE: dict = {}          # (resolved path, mtime_ns, size) -> {...}


class MaterialsUnavailable(RuntimeError):
    """The database is not configured, missing, or fails validation."""


class MaterialsInputError(ValueError):
    """Bad request from the UI (unknown material, bad number, ...)."""


# ═══════════════════════════════════════════════════════════════════════════
# 1. Locating / opening / validating the snapshot
# ═══════════════════════════════════════════════════════════════════════════

def configured_path() -> Optional[Path]:
    """$MODALFIT_MATERIALS_DB if set, else the one SQLite file in
    ~/modalfit/database/releases/current/ (None if there isn't one)."""
    raw = os.environ.get(ENV_DB, "").strip()
    if raw:
        return Path(raw).expanduser()
    current = paths.DB_CURRENT
    if not current.is_dir():
        return None
    dbs = sorted(p for suffix in DB_SUFFIXES
                 for p in current.glob("*" + suffix))
    if len(dbs) > 1:
        raise MaterialsUnavailable(
            f"{current} holds {len(dbs)} database files ({', '.join(p.name for p in dbs)}); "
            f"keep one per release or set {ENV_DB}.")
    return current / dbs[0].name if dbs else None


def resolved_path() -> Path:
    """The concrete release file right now (symlinks resolved)."""
    p = configured_path()
    if p is None:
        raise MaterialsUnavailable(
            f"No materials database: {paths.DB_CURRENT} does not exist or holds no "
            f"database file ({', '.join(DB_SUFFIXES)}). Publish one with "
            f"tools/publish_materials_db.py (or set {ENV_DB}).")
    try:
        rp = p.resolve(strict=True)
    except (FileNotFoundError, RuntimeError):
        raise MaterialsUnavailable(f"Materials database not found: {p}")
    if not rp.is_file():
        raise MaterialsUnavailable(f"Materials database is not a file: {rp}")
    return rp


ENV_PG = "CNMS_PG_DSN"   # Postgres copy of the release (SPEC.md); "off" = SQLite only
PG_DEFAULT = "dbname=cnms user=cnms_reader"   # SELECT-only role: read-only is enforced, not just defaulted


class _PG:
    """A psycopg connection that takes this module's SQLite dialect: ? parameters and PRAGMA table_info."""
    # shortcut: assumes no ? or % inside SQL string literals and unquoted PRAGMA names (true of every query here);
    # move the queries to %s placeholders if one ever needs them

    def __init__(self, conn):
        self._c = conn

    def execute(self, sql: str, params=()):
        import psycopg
        m = re.fullmatch(r"\s*PRAGMA table_info\((\w+)\)\s*", sql)
        try:
            if m:   # same column positions as SQLite: r[1] is the column name
                return self._c.execute("SELECT ordinal_position, column_name FROM information_schema.columns "
                                       "WHERE table_schema = current_schema() AND table_name = %s", (m[1],))
            return self._c.execute(sql.replace("%", "%%").replace("?", "%s"), params)
        except psycopg.Error as exc:   # callers catch sqlite3 errors
            raise sqlite3.DatabaseError(str(exc)) from exc

    def close(self):
        self._c.close()


@functools.lru_cache(maxsize=8)
def _sha_of(path: str, mtime_ns: int, size: int) -> str:
    return _sha256(Path(path))   # once per file version, not per connection


def connect(path: Optional[Path] = None):
    """Read-only connection to a release: its Postgres copy when that is reachable and made from this
    exact file, otherwise the immutable SQLite file itself."""
    path = path or resolved_path()
    dsn = os.environ.get(ENV_PG, PG_DEFAULT)
    if dsn != "off":
        pg = None
        try:
            import psycopg
            pg = psycopg.connect(dsn, autocommit=True, connect_timeout=2,
                                 options="-c search_path=agent -c default_transaction_read_only=on")
            st = path.stat()
            if pg.execute("SELECT file, sha256 FROM _source").fetchone() == (
                    path.name, _sha_of(str(path), st.st_mtime_ns, st.st_size)):
                return _PG(pg)
        except Exception:   # no driver, no server or no copy: use SQLite
            pass
        if pg is not None:
            pg.close()
    uri = path.as_uri() + "?mode=ro&immutable=1"
    return sqlite3.connect(uri, uri=True)


def check_schema(conn: sqlite3.Connection) -> list:
    """Return a list of human-readable problems (empty = OK)."""
    problems = []
    for table, cols in REQUIRED_SCHEMA.items():
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        if not have:
            problems.append(f"missing table '{table}'")
            continue
        missing = sorted(cols - have)
        if missing:
            problems.append(f"table '{table}' missing column(s): {', '.join(missing)}")
    return problems


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _expected_sha(path: Path) -> Optional[str]:
    """Hash recorded by the publish step in SHA256SUMS, if present."""
    sums = path.parent / "SHA256SUMS"
    if not sums.is_file():
        return None
    for line in sums.read_text().splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].lstrip("*") == path.name:
            return parts[0].lower()
    return None


def _snapshot_info(path: Path) -> dict:
    """Validated, cached description of one release file. Cached on
    (path, mtime, size) so the hash is computed once per release."""
    st = path.stat()
    key = (str(path), st.st_mtime_ns, st.st_size)
    with _CACHE_LOCK:
        if key in _CACHE:
            return _CACHE[key]

    info = {"path": str(path), "release": paths.release_name(path),
            "size_bytes": st.st_size, "problems": []}
    info["sha256"] = _sha256(path)
    expected = _expected_sha(path)
    info["sha256_verified"] = (expected == info["sha256"]) if expected else None
    if expected and expected != info["sha256"]:
        info["problems"].append("SHA256 does not match the release's SHA256SUMS")

    try:
        conn = connect(path)
        try:
            info["problems"] += check_schema(conn)
            if not info["problems"]:
                rows = conn.execute(
                    "SELECT material_id, name, formula FROM materials ORDER BY name"
                ).fetchall()
                info["materials"] = [dict(material_id=r[0], name=r[1], formula=r[2])
                                     for r in rows]
        finally:
            conn.close()
    except sqlite3.DatabaseError as exc:
        info["problems"].append(f"not a readable SQLite database: {exc}")

    info.setdefault("materials", [])
    with _CACHE_LOCK:
        _CACHE.clear()          # only the current release is worth keeping
        _CACHE[key] = info
    return info


def _usable_snapshot() -> dict:
    info = _snapshot_info(resolved_path())
    if info["problems"]:
        raise MaterialsUnavailable(
            "Materials database failed validation: " + "; ".join(info["problems"]))
    return info


def status() -> dict:
    """For /api/materials/status -- never raises."""
    out = {"available": False, "configured": False, "configured_path": None,
           "search_dir": str(paths.DB_CURRENT),
           "env_var": ENV_DB, "exporter_version": MX.__version__}
    try:
        configured = configured_path()
    except MaterialsUnavailable as exc:
        out["reason"] = str(exc)
        return out
    out["configured"] = configured is not None
    out["configured_path"] = str(configured) if configured else None
    try:
        info = _snapshot_info(resolved_path())
    except MaterialsUnavailable as exc:
        out["reason"] = str(exc)
        return out
    except OSError as exc:
        out["reason"] = f"Cannot read materials database: {exc}"
        return out
    out.update({k: v for k, v in info.items() if k != "materials"})
    out["n_materials"] = len(info["materials"])
    out["available"] = not info["problems"]
    if info["problems"]:
        out["reason"] = "; ".join(info["problems"])
    else:
        try:
            out["version"] = database_info().get("version")
        except (MaterialsUnavailable, OSError):
            out["version"] = None
    return out


def enrichment_dir() -> Optional[Path]:
    raw = os.environ.get(ENV_ENRICH, "").strip()
    if raw:
        return Path(raw).expanduser()
    try:
        return resolved_path().parent      # CSVs published beside the .db
    except MaterialsUnavailable:
        return None


# ═══════════════════════════════════════════════════════════════════════════
# 2. Browsing
# ═══════════════════════════════════════════════════════════════════════════

def list_materials(query: str = "") -> list:
    mats = _usable_snapshot()["materials"]
    q = (query or "").strip().lower()
    if not q:
        return mats
    return [m for m in mats if q in m["name"].lower() or q in (m["formula"] or "").lower()]


def substrate_options() -> dict:
    """For the UI's substrate picker: ModalFit's own library plus which
    database materials exist, and what to preselect."""
    import physics as P
    lib = [{"value": LIBRARY_PREFIX + k, "label": v.get("label", k),
            "techniques": v.get("applicable_techniques", [])}
           for k, v in P.load_substrate_library().items() if not k.startswith("_")]
    return {"library": lib, "default": default_substrate()}


def variants(name: str) -> dict:
    """Polymorphs (with density confidence) and optical axes of one material,
    so the UI can offer explicit choices instead of tripping the exporter's
    'ambiguous dataset_label' ExportError."""
    _usable_snapshot()
    conn = connect()
    try:
        try:
            row = MX._find_material(conn, name)
        except MX.ExportError as exc:
            raise MaterialsInputError(_clean_msg(exc))
        if row is None:
            raise MaterialsInputError(f"Material '{name}' not found in the database.")
        material_id, db_name, formula = row

        phys = conn.execute(
            "SELECT dataset_label, density_g_cm3 FROM physical_properties "
            "WHERE material_id = ?", (material_id,)).fetchall()
        opt = [r[0] for r in conn.execute(
            "SELECT DISTINCT dataset_label FROM optical_dispersion "
            "WHERE material_id = ?", (material_id,)).fetchall()]
    finally:
        conn.close()

    by_poly: dict = {}
    for label, density in phys:
        poly = MX._polymorph_prefix(label)
        d = by_poly.setdefault(poly, {"polymorph": poly, "density_g_cm3": None,
                                      "density_confidence": None, "optical_axes": []})
        if density is not None:
            d["density_g_cm3"] = density
            d["density_confidence"] = MX._density_confidence(label)
    for label in opt:
        poly = MX._polymorph_prefix(label)
        if poly in by_poly:
            by_poly[poly]["optical_axes"].append(label)

    polys = sorted(by_poly.values(), key=lambda d: (d["polymorph"] is None, d["polymorph"] or ""))
    for p in polys:
        p["exportable"] = p["density_g_cm3"] is not None and bool(p["optical_axes"])
        p["optical_axes"].sort()
    return {"name": db_name, "formula": formula, "polymorphs": polys,
            "needs_polymorph": len(polys) > 1,
            "known_exclusion": MX.KNOWN_EXCLUSIONS.get(formula)}


# ═══════════════════════════════════════════════════════════════════════════
# 3. Building a stack
# ═══════════════════════════════════════════════════════════════════════════

def _num(value, what, *, required=False, minimum=None):
    if value in (None, ""):
        if required:
            raise MaterialsInputError(f"{what} is required.")
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise MaterialsInputError(f"{what} must be a number, got {value!r}.")
    if not np.isfinite(v):
        raise MaterialsInputError(f"{what} must be finite.")
    if minimum is not None and v < minimum:
        raise MaterialsInputError(f"{what} must be >= {minimum}.")
    return v


def _clean_id(value, default):
    value = (value or "").strip()
    return re.sub(r"[^A-Za-z0-9_.\-]+", "_", value)[:120] or default


def _clean_msg(exc) -> str:
    """ExportError text is written for people -- but when handed a
    Connection it interpolates the object's repr where a path would go."""
    return re.sub(r"<sqlite3\.Connection object at 0x[0-9a-fA-F]+>",
                  "the materials database", str(exc))


def _layer_spec(i, raw: dict) -> dict:
    what = f"Layer {i + 1}"
    material = (raw.get("material") or "").strip()
    if not material:
        raise MaterialsInputError(f"{what}: choose a material.")
    spec = {"material": material}
    if raw.get("dataset_label"):
        spec["dataset_label"] = str(raw["dataset_label"])
    spec["thickness_a"] = _num(raw.get("thickness_a"), f"{what} thickness (Å)",
                               required=True, minimum=0)
    for key, label in (("roughness_a", "roughness (Å)"), ("thickness_min", "thickness min"),
                       ("thickness_max", "thickness max"), ("roughness_min", "roughness min"),
                       ("roughness_max", "roughness max")):
        v = _num(raw.get(key), f"{what} {label}", minimum=0)
        if v is not None:
            spec[key] = v
    if ("thickness_min" in spec and "thickness_max" in spec
            and spec["thickness_min"] > spec["thickness_max"]):
        raise MaterialsInputError(f"{what}: thickness min > max.")
    if raw.get("label"):
        spec["label"] = str(raw["label"]).strip()
    return spec


LIBRARY_PREFIX = "library:"


def _db_has(conn, name) -> bool:
    try:
        return MX._find_material(conn, name) is not None
    except MX.ExportError:
        return True          # ambiguous = present; the export will say which


def default_substrate() -> str:
    """'Silicon' from the database when it has it, else ModalFit's own
    Si-with-native-oxide substrate (databases need not carry substrates)."""
    try:
        conn = connect()
        try:
            if _db_has(conn, "Silicon"):
                return "Silicon"
        finally:
            conn.close()
    except (MaterialsUnavailable, sqlite3.Error):
        pass
    return LIBRARY_PREFIX + "si_native_oxide"


def build_stack(body: dict, out_dir: Path) -> tuple:
    """Build ambient + layers + substrate from the database, adapt it for
    physics.py, and return (stack_dict, log_lines).

    Rebuilt on top of material_layer(): every film and the substrate goes
    through the same per-material path the model builder's picker uses, so
    there is one resolver, not two. Incomplete materials load with their
    gaps reported in the log instead of failing the whole stack.

    body = {
      "layers": [{material | material_id, dataset_label?, thickness_a,
                  roughness_a?, thickness_min?, thickness_max?,
                  roughness_min?, roughness_max?, label?}, ...],
                                         # outermost (ambient side) first
      "substrate": "Silicon"             # a database material, or
                 | "library:si_native_oxide",   # ModalFit's substrate library
      "substrate_dataset_label": null,
      "substrate_roughness_a": 4.0,
      "stack_id": "...", "sample_id": "..."
    }
    """
    info = _usable_snapshot()
    raw_layers = body.get("layers") or []
    if not isinstance(raw_layers, list) or not raw_layers:
        raise MaterialsInputError("Add at least one film layer.")
    if len(raw_layers) > MAX_LAYERS:
        raise MaterialsInputError(f"At most {MAX_LAYERS} layers.")
    specs = []
    for i, raw in enumerate(raw_layers):
        raw = raw or {}
        spec = _layer_spec(i, {**raw, "material": raw.get("material") or
                               (str(raw["material_id"]) if raw.get("material_id") else "")})
        spec["material_id"] = raw.get("material_id")
        specs.append(spec)

    substrate = (body.get("substrate") or "").strip() or default_substrate()
    sub_label = body.get("substrate_dataset_label") or None
    library_key = None
    if substrate.startswith(LIBRARY_PREFIX):
        library_key = substrate[len(LIBRARY_PREFIX):]
        import physics as P                      # only needed for this path
        if library_key not in P.load_substrate_library():
            raise MaterialsInputError(f"Unknown ModalFit substrate '{library_key}'.")
    sub_rough = _num(body.get("substrate_roughness_a"), "Substrate roughness (Å)", minimum=0)
    stack_id = _clean_id(body.get("stack_id"), f"materials_db_{time.strftime('%Y%m%d_%H%M%S')}")
    sample_id = _clean_id(body.get("sample_id"), stack_id)

    log = []
    entries = []
    for i, spec in enumerate(specs):
        try:
            res = material_layer({
                "material_id": spec.get("material_id"), "name": spec["material"],
                "dataset_label": spec.get("dataset_label"), "role": "layer",
                "label": spec.get("label"),
                "thickness_a": spec.get("thickness_a"), "thickness_min": spec.get("thickness_min"),
                "thickness_max": spec.get("thickness_max"), "roughness_a": spec.get("roughness_a"),
                "roughness_min": spec.get("roughness_min"), "roughness_max": spec.get("roughness_max"),
            })
        except MaterialsInputError as exc:
            raise MaterialsInputError(f"Layer {i + 1}: {exc}")
        entries.append(res["layer"])
        log += [f"{res['layer']['label']}: {n}" for n in res["layer"]["materials_db"]["notes"]]

    if library_key:
        sub_entry = None
    else:
        try:
            res = material_layer({"name": substrate, "dataset_label": sub_label,
                                  "role": "substrate", "roughness_a": sub_rough})
        except MaterialsInputError as exc:
            raise MaterialsInputError(f"Substrate: {exc}")
        sub_entry = res["layer"]
        log += [f"substrate {sub_entry['label']}: {n}" for n in sub_entry["materials_db"]["notes"]]

    # Same collision rule as the exporter: the substrate's label is seeded
    # first, repeated film labels get "#2", "#3", ... (a label is also the
    # fit-parameter key, so two layers must never share one).
    seen = {sub_entry["label"]: 1} if sub_entry else {}
    for e in entries:
        base = e["label"]
        seen[base] = seen.get(base, 0) + 1
        if seen[base] > 1:
            e["label"] = f"{base}#{seen[base]}"
            e["optical"]["params"]["file"] = _nk_filename(e["label"])

    ambient = {"label": "Air", "role": "ambient", "material_type": "ambient",
               "xray": {"sld_real": {"value": 0.0}, "sld_imag": {"value": 0.0}},
               "neutron": {"sld_real": {"value": 0.0}, "sld_imag": {"value": 0.0}}}
    if library_key:
        import physics as P
        stack_list = P.apply_substrate([ambient] + entries + [{"role": "substrate"}], library_key)
        for e in stack_list:
            if e.get("is_substrate_support"):
                e["substrate_library"] = library_key
        if sub_rough is not None:
            # film/substrate interface: physics reads structural.roughness
            st = stack_list[len(entries) + 1].setdefault("structural", {})
            st["roughness"] = {"value": sub_rough, "min": None, "max": None}
        lib = P.load_substrate_library()[library_key]
        log.append(f"Substrate from ModalFit's library: {lib.get('label', library_key)} "
                   f"(constant n,k -- not from the materials database).")
    else:
        stack_list = [ambient] + entries + [sub_entry]

    db_block = database_info()
    stack = {
        "stack_id": stack_id, "sample_id": sample_id, "version": 1,
        "n_layers": len(entries),
        "materials_database": db_block,
        "provenance": {
            "source_db": info["path"],
            "materials_db_release": info["release"],
            "materials_db_sha256": info["sha256"],
            "materials_db_version": db_block.get("version"),
            "exporter_version": MX.__version__,
            "built_by": "ModalFit materials panel (per-material path)",
            "substrate_source": (f"modalfit substrate library: {library_key}" if library_key
                                 else "materials database"),
            "built_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        },
        "stack": stack_list,
    }
    log += adapt_stack(stack, json_dir=out_dir)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "stack.json").write_text(json.dumps(stack, indent=2))
    return stack, log


# ═══════════════════════════════════════════════════════════════════════════
# 4. Adapter: exporter output -> what physics.py reads
# ═══════════════════════════════════════════════════════════════════════════

def _read_nk_file(path: Path) -> dict:
    wl, n, k = [], [], []
    with open(path, newline="") as f:
        rows = csv.reader(f)
        header = next(rows, None)
        try:                                   # headerless file
            float(header[0]); rows = [header] + list(rows)
        except (TypeError, ValueError, IndexError):
            pass
        for r in rows:
            if len(r) < 2:
                continue
            wl.append(float(r[0])); n.append(float(r[1]))
            k.append(float(r[2]) if len(r) > 2 and r[2] != "" else 0.0)
    if len(wl) < 2:
        raise ValueError("fewer than 2 rows")
    return {"wavelength_nm": wl, "n": n, "k": k}


def _find_nk(fname: str, dirs) -> Optional[Path]:
    p = Path(fname)
    if p.is_absolute() and p.is_file():
        return p
    for d in dirs:
        if d and (Path(d) / fname).is_file():
            return Path(d) / fname
    return None


def adapt_stack(data: dict, json_dir: Optional[Path] = None) -> list:
    """Mutate a slab-model dict in place; return log lines.

    Safe to run on ANY model (uploads, DataFed pulls, builder output):
      - n,k inlining touches only 'Tabulated n,k' layers whose file can be
        found and which are not already inlined;
      - the density mapping touches only entries carrying a 'materials_db'
        block (exporter output), so hand-built models keep their existing
        behavior.
    """
    log = []
    stack = data.get("stack") or []
    for e in stack:
        label = e.get("label", "?")

        # (a) inline tabulated n,k -------------------------------------
        opt = e.get("optical") or {}
        params = opt.get("params") or {}
        if opt.get("model") == "Tabulated n,k" and params.get("file") and not params.get("data"):
            found = _find_nk(params["file"], [e.get("_json_dir"), json_dir])
            if found is None:
                log.append(f"WARNING {label}: n,k file '{params['file']}' not found -- "
                           f"upload the model as a .zip together with its CSVs.")
            else:
                try:
                    params["data"] = _read_nk_file(found)
                    params["source_file"] = params["file"]
                    opt["params"] = params
                    e["optical"] = opt
                except (OSError, ValueError) as exc:
                    log.append(f"WARNING {label}: could not read n,k file {found.name}: {exc}")
        if json_dir and "_json_dir" not in e:
            e["_json_dir"] = str(json_dir)

        # (b) density -> viscoelastic.density (kg/m3) --------------------
        mdb = e.get("materials_db")
        mol = e.get("molecular") or {}
        rho = mol.get("density_g_cm3", mol.get("density"))
        rho = rho.get("value") if isinstance(rho, dict) else rho
        if mdb and rho is not None:
            ve = e.setdefault("viscoelastic", {})
            if "density" not in ve:
                b = mol.get("density_bounds") or {}
                lo = b.get("min", rho * 0.5)
                hi = b.get("max", rho * 2.0)
                ve["density"] = {"value": rho * 1000.0, "min": lo * 1000.0,
                                 "max": hi * 1000.0}
            mol.setdefault("density", rho)          # scalar alias
    return log


def locked_param_keys(stack: list) -> set:
    """Fit-parameter keys that must never vary: densities the database marks
    VERIFIED (the exporter pins them with zero-width bounds)."""
    keys = set()
    for e in stack or []:
        if e.get("role") in ("ambient", "substrate"):
            continue
        mdb = e.get("materials_db") or {}
        if mdb.get("density_confidence") == MX.DENSITY_VERIFIED:
            keys.add(f"{e.get('label', '?')}:density")
    return keys


# ═══════════════════════════════════════════════════════════════════════════
# 5. One material -> one layer (the model builder's picker)
# ═══════════════════════════════════════════════════════════════════════════
#
# The upload path answers "give me one material for this layer"; this is
# the database's answer to the same question. One request, one reply: the
# layer itself plus everything the picker shows about it -- per-technique
# completeness, every flag the database carries, where each value came
# from, and the flat list of datasets to switch between.
#
# Why this does not call MX.export_layer(): the exporter refuses a layer
# with any gap (by design -- it is the strict publishing path), and in
# v0.22.0 it can produce only ~186 of 2129 materials. A null formula
# crashes its label sanitizer, 304 materials have no physical_properties
# rows, and bare "dielectric_* | MP_DFPT" rows are mistaken for polymorphs.
# Here a gap is a hole in the layer, reported against the techniques it
# blocks. For a material the exporter CAN export, the physics-relevant
# fields come out identical (checked by tests/test_material_layer.py).

TAG_TECHNIQUES = ("SE", "SPR", "XRR", "NR")      # QCM deliberately not tagged yet

# Materials offered first in the substrate picker when the database has
# them (after ModalFit's own substrate library). Names, not ids: ids are
# not stable across releases.
COMMON_DB_SUBSTRATES = (
    "Silicon",
    "Silicon dioxide (fused silica)",
    "Aluminium oxide / sapphire",
    "N-BK7 borosilicate crown glass (SCHOTT)",
    "Soda-lime silica glass",
    "Gold",
    "Germanium",
    "Gallium arsenide",
)

_EXTRA_QUANTITY_MARKERS = ("dielectric_",)
_AXIS_MARKERS = ("o-ray", "e-ray", "alpha-axis", "beta-axis", "gamma-axis")
# "AuthorYYYY", "Chen2009-nk", "Rowe2020-273K", "OHARA2017": a source label,
# not a polymorph claim.
_SOURCE_LIKE_RE = re.compile(r"^[A-Za-z]+(?:-[A-Za-z]+)?\d{4}")
_VERSION_RE = re.compile(r"v?(\d+)[._-](\d+)[._-](\d+)")
_CATALOG_LOCK = threading.Lock()
_CATALOG: dict = {}        # sha256 -> catalog


def _phys_prefix(label: Optional[str]) -> Optional[str]:
    """Polymorph segment of a physical_properties dataset_label, or None.
    MX._polymorph_prefix plus the dielectric rows it does not know about."""
    if not label:
        return None
    first = label.split(" | ", 1)[0]
    if first.startswith(_EXTRA_QUANTITY_MARKERS):
        return None
    return MX._polymorph_prefix(label)


def _optical_claim(label: str) -> Optional[str]:
    """The polymorph an optical dataset_label names, if it names one."""
    first = label.split(" | ", 1)[0]
    if _SOURCE_LIKE_RE.match(first) or first in _AXIS_MARKERS:
        return None
    return first


def _default_optical(labels: list) -> str:
    """Same preference as the exporter: isotropic, else ordinary ray,
    else alphabetical."""
    labels = sorted(labels)
    iso = [l for l in labels if not any(a in l for a in _AXIS_MARKERS)]
    ordinary = [l for l in labels if "o-ray" in l]
    return (iso or ordinary or labels)[0]


def _material_type(formula: Optional[str]) -> str:
    """The exporter's anion rule calls every oxygen-containing organic an
    oxide (acetone -> "oxide"). Carbon + hydrogen is organic first."""
    if formula:
        elements = set(re.findall(r"[A-Z][a-z]?", formula))
        if {"C", "H"} <= elements:
            return "organic"
    return MX._classify_material_type(formula)


def _nk_filename(label: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", label) + "_nk.csv"


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _version_tuple(v) -> Optional[tuple]:
    m = _VERSION_RE.search(str(v or ""))
    return tuple(int(x) for x in m.groups()) if m else None


def database_info() -> dict:
    """{version, release, sha256, file} of the database in use. The version
    comes from PUBLISHED.json when the release has one, else from the file
    name (materials-db-v0_22_0.sqlite -> 0.22.0)."""
    info = _usable_snapshot()
    path = Path(info["path"])
    version = None
    pub = path.parent / "PUBLISHED.json"
    if pub.is_file():
        try:
            meta = json.loads(pub.read_text())
            for key in ("version", "db_version", "materials_db_version"):
                if meta.get(key):
                    version = str(meta[key]).lstrip("v")
                    break
        except (OSError, ValueError):
            pass
    if version is None:
        t = _version_tuple(path.name) or _version_tuple(info.get("release"))
        version = ".".join(map(str, t)) if t else None
    return {"version": version, "release": info.get("release"),
            "sha256": info["sha256"], "file": path.name}


def _cite(src: Optional[dict]) -> Optional[str]:
    if not src:
        return None
    parts = [src.get("authors"), f"({src['year']})" if src.get("year") else None,
             src.get("title"), src.get("journal")]
    return " ".join(p for p in parts if p) or None


# ── Catalog (one pass per release, for search and tags) ─────────────────────

def _catalog() -> dict:
    info = _usable_snapshot()
    with _CATALOG_LOCK:
        if info["sha256"] in _CATALOG:
            return _CATALOG[info["sha256"]]
    conn = connect(Path(info["path"]))
    try:
        mats = {r[0]: {"material_id": r[0], "name": r[1], "formula": r[2] or None,
                       "synonyms": [], "n_datasets": 0, "has_density": False,
                       "has_xray_sld": False, "has_neutron_sld": False, "flags": []}
                for r in conn.execute("SELECT material_id, name, formula FROM materials")}
        for mid, syn in conn.execute("SELECT material_id, synonym FROM material_synonyms"):
            if mid in mats:
                mats[mid]["synonyms"].append(syn)
        for mid, n in conn.execute(
                "SELECT material_id, COUNT(DISTINCT dataset_label) FROM optical_dispersion "
                "WHERE n IS NOT NULL GROUP BY material_id"):
            if mid in mats:
                mats[mid]["n_datasets"] = n
        for mid, d, x, nu in conn.execute(
                "SELECT material_id, MAX(CASE WHEN density_g_cm3 IS NOT NULL THEN 1 ELSE 0 END), MAX(CASE WHEN xray_sld IS NOT NULL THEN 1 ELSE 0 END), "
                "MAX(CASE WHEN neutron_sld IS NOT NULL THEN 1 ELSE 0 END) FROM physical_properties GROUP BY material_id"):
            if mid in mats:
                mats[mid].update(has_density=bool(d), has_xray_sld=bool(x), has_neutron_sld=bool(nu))
        for mid, flag in _all_flags(conn):
            if mid in mats:
                mats[mid]["flags"].append(flag)
    finally:
        conn.close()
    for m in mats.values():
        m["tags"] = _tags(optical=m["n_datasets"] > 0,
                          formula=m["formula"], density=m["has_density"],
                          xray_sld=m["has_xray_sld"], neutron_sld=m["has_neutron_sld"])
        m["display"] = f"{m['name']} - {m['formula'] or '(no formula)'}"
        m["source"] = "database"
    cat = {"by_id": mats,
           "by_name": {m["name"]: m for m in mats.values()},
           "sorted": sorted(mats.values(), key=lambda m: m["name"].lower())}
    with _CATALOG_LOCK:
        _CATALOG.clear()
        _CATALOG[info["sha256"]] = cat
    return cat


def _tags(*, optical, formula, density, xray_sld, neutron_sld) -> dict:
    """Complete / incomplete per technique, with what is missing.
    SE/SPR: tabulated n (k missing is assumed 0, not a gap).
    XRR/NR: formula AND density (ModalFit computes the SLD), or a stored SLD."""
    def refl(sld, tech, probe):
        if (formula and density) or sld:
            return {"complete": True, "missing": []}
        missing = []
        if not formula:
            missing.append("formula")
        if not density:
            missing.append("density")
        return {"complete": False, "missing": missing,
                "message": f"{tech} cannot be computed: needs formula + density, "
                           f"or an {probe} SLD (missing: {', '.join(missing)})."}
    opt = ({"complete": True, "missing": []} if optical else
           {"complete": False, "missing": ["n,k"], "message": "No optical (n,k) data."})
    return {"SE": opt, "SPR": dict(opt), "XRR": refl(xray_sld, "XRR", "X-ray"),
            "NR": refl(neutron_sld, "NR", "neutron")}


def _all_flags(conn):
    """Every flag the database itself raises, as (material_id, flag)."""
    for mid, prop, cls, sd, nsrc in conn.execute(
            "SELECT material_id, property_name, classification, std_dev, num_sources "
            "FROM consensus_properties WHERE classification IN ('warning', 'suspicious')"):
        quantity, _, variant = prop.partition(" | ")
        yield mid, {"kind": "consensus", "classification": cls, "property": quantity,
                    "variant": variant or None,
                    "detail": f"{nsrc} sources disagree on {quantity}"
                              + (f" ({variant})" if variant else "")
                              + (f": std dev {sd:.3g}" if sd is not None else ""),
                    "datasets": []}
    for mid, prop, a, b, cls, notes, r, rmse in conn.execute(
            "SELECT material_id, property_name, dataset_a, dataset_b, classification, notes, "
            "pearson_r, rmse FROM dataset_validation "
            "WHERE classification IN ('warning', 'suspicious')"):
        yield mid, {"kind": "cross_dataset", "classification": cls, "property": prop,
                    "variant": None,
                    "detail": f"{prop}: '{a}' vs '{b}' disagree"
                              + (f" (RMSE {rmse:.3g})" if rmse is not None else "")
                              + (f"; {notes}" if notes else ""),
                    "datasets": [a, b]}


# ── Search ──────────────────────────────────────────────────────────────────

def _summary(m: dict) -> dict:
    return {k: m[k] for k in ("material_id", "name", "formula", "display", "source",
                              "n_datasets", "tags")} | {
        "n_flags": len(m["flags"]),
        "flag_levels": sorted({f["classification"] for f in m["flags"]}),
    }


def search_materials(query: str = "", limit: int = 50) -> dict:
    """Name or formula (synonyms count as names). Exact matches first, then
    prefix, then substring; alphabetical within each."""
    cat = _catalog()
    q = (query or "").strip().lower()
    limit = max(1, min(int(limit or 50), 500))
    if not q:
        hits = cat["sorted"]
    else:
        ranked = []
        for m in cat["sorted"]:
            keys = [m["name"].lower(), (m["formula"] or "").lower()] + [s.lower() for s in m["synonyms"]]
            if q in keys:
                rank = 0
            elif any(k.startswith(q) for k in keys):
                rank = 1
            elif any(q in k for k in keys):
                rank = 2
            else:
                continue
            ranked.append((rank, m))
        ranked.sort(key=lambda t: t[0])
        hits = [m for _, m in ranked]
    return {"query": query, "total": len(hits), "results": [_summary(m) for m in hits[:limit]],
            "database": database_info()}


def substrate_picker_options() -> dict:
    """Common substrates first (ModalFit's library, then common database
    materials), then the rest of the database via search."""
    import physics as P
    library = [{"value": LIBRARY_PREFIX + k, "display": v.get("label", k),
                "description": v.get("description", ""), "source": "library",
                "techniques": v.get("applicable_techniques", [])}
               for k, v in P.load_substrate_library().items() if not k.startswith("_")]
    common = []
    try:
        cat = _catalog()
        common = [_summary(cat["by_name"][n]) for n in COMMON_DB_SUBSTRATES if n in cat["by_name"]]
    except MaterialsUnavailable:
        pass
    return {"library": library, "common_database": common}


# ── The layer ───────────────────────────────────────────────────────────────

def _resolve_material(conn, body: dict) -> tuple:
    mid = body.get("material_id")
    if mid not in (None, ""):
        try:
            mid = int(mid)
        except (TypeError, ValueError):
            raise MaterialsInputError(f"material_id must be an integer, got {mid!r}.")
        row = conn.execute("SELECT material_id, name, formula FROM materials "
                           "WHERE material_id = ?", (mid,)).fetchone()
        if row is None:
            raise MaterialsInputError(f"No material with id {mid} in the database.")
        return row
    name = (body.get("name") or body.get("material") or "").strip()
    if not name:
        raise MaterialsInputError("Give a material_id or a material name.")
    try:
        row = MX._find_material(conn, name)
    except MX.ExportError as exc:
        raise MaterialsInputError(_clean_msg(exc))
    if row is None:
        raise MaterialsInputError(f"Material '{name}' not found in the database.")
    return row


def _physical_for(rows, optical_label):
    """Pick the physical_properties group that belongs to this optical
    dataset. Returns (prefix, rows, note). Never borrows another
    polymorph's density: when the match is not clear, returns no rows."""
    groups: dict = {}
    for r in rows:
        groups.setdefault(_phys_prefix(r[0]), []).append(r)
    if not groups:
        return None, [], "The database has no physical properties for this material."
    claim = _optical_claim(optical_label)
    if len(groups) == 1:
        (p, grp), = groups.items()
        if p is None or claim is None or optical_label.startswith(p):
            return p, grp, None
        return p, [], (f"Database physical properties are for '{p}', but this optical "
                       f"dataset is '{claim}' -- not applied. Enter values or pick a '{p}' dataset.")
    named = sorted((p for p in groups if p and optical_label.startswith(p)), key=len, reverse=True)
    if named:
        return named[0], groups[named[0]], None
    if None in groups and (claim is None or claim not in groups):
        return None, groups[None], None
    return None, [], (f"Physical properties exist for {sorted(p for p in groups if p)} "
                      f"but none clearly match '{optical_label}' -- not applied.")


def _prop(value, origin, *, material_id, material_name, dataset_label=None,
          source_id=None, source=None, temperature_c=None, db_flags=None, note=None,
          extra=None) -> dict:
    out = {"value": value, "origin": origin, "material_id": material_id,
           "material_name": material_name, "dataset_label": dataset_label,
           "source_id": source_id, "doi": (source or {}).get("doi"),
           "citation": _cite(source), "temperature_c": temperature_c,
           "db_flags": db_flags or [], "overridden_value": None, "note": note,
           "set_at": _now()}
    if extra:
        out.update(extra)
    return out


def material_layer(body: dict) -> dict:
    """One material -> {layer, variants, selected, tags, flags, notes, database}.

    body: {material_id | name, dataset_label?, role? ("layer"|"substrate"),
           label?, thickness_a?, thickness_min?, thickness_max?,
           roughness_a?, roughness_min?, roughness_max?}

    dataset_label is an optical_dispersion label from `variants` (a flat
    list); the physical properties of the matching polymorph follow it.
    """
    info = _usable_snapshot()
    db = database_info()
    role = body.get("role") or "layer"
    if role not in ("layer", "substrate"):
        raise MaterialsInputError("role must be 'layer' or 'substrate'.")
    conn = connect(Path(info["path"]))
    try:
        material_id, name, formula = _resolve_material(conn, body)
        formula = formula or None

        variant_rows = conn.execute(
            "SELECT dataset_label, COUNT(*), MIN(wavelength_nm), MAX(wavelength_nm), "
            "COUNT(*) - COUNT(k), MIN(temperature_c), MAX(temperature_c), MIN(source_id) "
            "FROM optical_dispersion WHERE material_id = ? AND n IS NOT NULL "
            "GROUP BY dataset_label ORDER BY dataset_label", (material_id,)).fetchall()
        labels = [r[0] for r in variant_rows]
        want = body.get("dataset_label") or None
        if want and want not in labels:
            raise MaterialsInputError(
                f"{name}: optical dataset '{want}' not found. Available: {labels}")
        chosen = want or (_default_optical(labels) if labels else None)

        if chosen:
            nk = conn.execute(
                "SELECT wavelength_nm, n, k FROM optical_dispersion WHERE material_id = ? "
                "AND dataset_label = ? AND n IS NOT NULL ORDER BY wavelength_nm",
                (material_id, chosen)).fetchall()
            vrow = next(r for r in variant_rows if r[0] == chosen)
            opt_source_id = vrow[7]
            opt_temp = vrow[5] if vrow[5] == vrow[6] else None
        else:
            nk, opt_source_id, opt_temp = [], None, None

        phys_rows = conn.execute(
            "SELECT dataset_label, density_g_cm3, xray_sld, neutron_sld, source_id, temperature_c "
            "FROM physical_properties WHERE material_id = ?", (material_id,)).fetchall()
        polymorph, phys, phys_note = _physical_for(phys_rows, chosen or "")

        def src(sid):
            return MX._source_citation(conn, sid)
        opt_source = src(opt_source_id)
        resolved = MX.RESOLVED_OPTICAL_SOURCE_CITATION.get(formula) if formula else None
        if opt_source is not None and resolved is not None:
            opt_source = dict(opt_source, verification_note=resolved["verification_note"])

        vals = {"density_g_cm3": None, "xray_sld_real": None, "xray_sld_imag": None,
                "neutron_sld_real": None, "neutron_sld_imag": None}
        meta = {}
        for label, density, xray, neutron, sid, temp in phys:
            if density is not None:
                key, v = "density_g_cm3", density
            elif xray is not None and "xray_sld_real" in label:
                key, v = "xray_sld_real", xray
            elif xray is not None and "xray_sld_imag" in label:
                key, v = "xray_sld_imag", xray
            elif neutron is not None and "neutron_sld_real" in label:
                key, v = "neutron_sld_real", neutron
            elif neutron is not None and "neutron_sld_imag" in label:
                key, v = "neutron_sld_imag", neutron
            else:
                continue
            vals[key] = v
            meta[key] = (label, sid, temp)

        all_flags = [f for mid, f in _all_flags(conn) if mid == material_id]
    finally:
        conn.close()

    # flags: all of the material's, each marked whether it touches the selection
    for f in all_flags:
        f["applies_to_selected"] = bool(
            (chosen and chosen in f["datasets"]) or
            (f["variant"] and chosen and f["variant"] in chosen) or
            (not f["datasets"] and not f["variant"]))
    rho = vals["density_g_cm3"]
    confidence = MX._density_confidence(meta["density_g_cm3"][0]) if rho is not None else None
    if confidence == MX.DENSITY_BULK_APPROXIMATION:
        all_flags.append({"kind": "density_approximation", "classification": "approximation",
                          "property": "density", "variant": None, "datasets": [],
                          "applies_to_selected": True,
                          "detail": "Density is a bulk value standing in for an unmeasured "
                                    "film (bulk_elemental_approximation); fit bounds 0.70x-1.02x."})
    flag_text = {}
    for f in all_flags:
        flag_text.setdefault(f["property"], []).append(f"{f['classification']}: {f['detail']}")

    notes = []
    k_missing = sum(1 for _, _, k in nk if k is None)
    if not nk:
        notes.append("No optical (n,k) data -- SE/SPR cannot be computed until n,k is supplied.")
    elif k_missing:
        notes.append(f"{k_missing}/{len(nk)} points have no k in the database; k = 0 assumed.")
    if len(labels) > 1 and not want:
        notes.append(f"{len(labels)} optical datasets available; using '{chosen}'. "
                     f"Pick another in the variant list.")
    if chosen and any(a in chosen for a in _AXIS_MARKERS):
        notes.append(f"Optical axis '{chosen}' used as an isotropic layer (one axis per layer).")
    if phys_note:
        notes.append(phys_note)
    if formula and formula in MX.KNOWN_EXCLUSIONS:
        notes.append(MX.KNOWN_EXCLUSIONS[formula])

    tags = _tags(optical=bool(nk), formula=formula, density=rho is not None,
                 xray_sld=vals["xray_sld_real"] is not None,
                 neutron_sld=vals["neutron_sld_real"] is not None)
    for t in TAG_TECHNIQUES:
        if not tags[t]["complete"]:
            notes.append(tags[t]["message"])

    # ── assemble the layer: same shape as MX.export_layer, holes allowed ──
    label = (body.get("label") or "").strip() or None
    if label is None:
        base = formula or re.sub(r"\s*\(.*?\)\s*", " ", name).strip() or name
        label = f"{base}_{polymorph}" if polymorph else base
    u = MX._to_modalfit_units(
        density_g_cm3=rho, xray_sld_real=vals["xray_sld_real"], xray_sld_imag=vals["xray_sld_imag"],
        neutron_sld_real=vals["neutron_sld_real"], neutron_sld_imag=vals["neutron_sld_imag"],
        thickness_a=_num(body.get("thickness_a"), "Thickness (Å)", minimum=0),
        roughness_a=_num(body.get("roughness_a"), "Roughness (Å)", minimum=0))

    molecular = {"formula": formula}
    if rho is not None:
        molecular.update(
            density_g_cm3=u["density_g_cm3"], density_confidence=confidence,
            density_bounds=(MX.bulk_approximation_density_bounds(rho)
                            if confidence == MX.DENSITY_BULK_APPROXIMATION
                            else MX.verified_density_bounds(rho)))
    nk_file = _nk_filename(label)
    optical = {"model": "Tabulated n,k", "params": {"file": nk_file}}
    if nk:
        optical["params"].update(
            data={"wavelength_nm": [float(r[0]) for r in nk], "n": [float(r[1]) for r in nk],
                  "k": [float(r[2]) if r[2] is not None else 0.0 for r in nk]},
            source_file=nk_file)

    def bounded(v, lo, hi):
        return {"value": v, "min": _num(body.get(lo), lo, minimum=0),
                "max": _num(body.get(hi), hi, minimum=0)}

    def sld(key):
        return {"value": u[key], "min": None, "max": None}

    common = dict(material_id=material_id, material_name=name)

    def phys_prop(key, unit):
        if vals[key] is None:
            return _prop(None, None, **common, note=f"not in database ({unit})")
        lbl, sid, temp = meta[key]          # citation filled in by _fill_sources
        return _prop(vals[key], "database", **common, dataset_label=lbl, source_id=sid,
                     temperature_c=temp, db_flags=flag_text.get("density", []) if key == "density_g_cm3" else [],
                     extra={"unit": unit})

    properties = {
        "optical_nk": _prop(
            chosen, "database" if nk else None, **common, dataset_label=chosen,
            source_id=opt_source_id, source=opt_source, temperature_c=opt_temp,
            db_flags=flag_text.get("n", []) + flag_text.get("k", []) +
                     flag_text.get("n_633nm", []) + flag_text.get("k_633nm", []),
            note=(f"k = 0 assumed at {k_missing}/{len(nk)} points" if k_missing else None),
            extra={"n_points": len(nk),
                   "wavelength_range_nm": [float(nk[0][0]), float(nk[-1][0])] if nk else None}),
        "k": _prop("0 (assumed)" if nk and k_missing == len(nk) else
                   ("partly assumed 0" if k_missing else ("database" if nk else None)),
                   ("assumed" if k_missing else "database") if nk else None, **common,
                   dataset_label=chosen,
                   note=(f"{k_missing}/{len(nk)} points k = 0 (transparent approximation)"
                         if k_missing else None),
                   extra={"k_assumed_points": k_missing}),
        "formula": _prop(formula, "database" if formula else None, **common,
                         note=None if formula else "not in database"),
        "density_g_cm3": phys_prop("density_g_cm3", "g/cm3"),
        "xray_sld_real": phys_prop("xray_sld_real", "1e-6 A^-2 (Cu K-alpha)"),
        "xray_sld_imag": phys_prop("xray_sld_imag", "1e-6 A^-2 (Cu K-alpha)"),
        "neutron_sld_real": phys_prop("neutron_sld_real", "1e-6 A^-2"),
        "neutron_sld_imag": phys_prop("neutron_sld_imag", "1e-6 A^-2"),
    }
    if rho is not None:
        properties["density_g_cm3"]["density_confidence"] = confidence

    layer = {
        "label": label,
        "role": role,
        "material_type": _material_type(formula),
        "molecular": molecular,
        "structural": {"thickness": bounded(u["thickness_a"], "thickness_min", "thickness_max"),
                       "roughness": bounded(u["roughness_a"], "roughness_min", "roughness_max")},
        "optical": optical,
        "xray": {"sld_real": sld("xray_sld_real"), "sld_imag": sld("xray_sld_imag")},
        "neutron": {"sld_real": sld("neutron_sld_real"), "sld_imag": sld("neutron_sld_imag")},
        "scattering": {"sld_real": sld("xray_sld_real"), "sld_imag": sld("xray_sld_imag")},
        "materials_db": {
            "material_id": material_id,
            "material_name": name,
            "dataset_label": meta.get("density_g_cm3", (None,))[0],
            "optical_dataset_label": chosen,
            "polymorph": polymorph,
            "mp_id": MX._lookup_mp_id(formula, enrichment_dir()) if formula else None,
            "density_confidence": confidence,
            "density_source": None,
            "optical_source": opt_source,
            "database": db,
            "completeness": tags,
            "flags": all_flags,
            "notes": notes,
            "properties": properties,
        },
    }
    _fill_sources(layer, meta)
    variants = [{"dataset_label": r[0], "n_points": r[1],
                 "wavelength_range_nm": [r[2], r[3]], "k_missing_points": r[4],
                 "temperature_c": r[5] if r[5] == r[6] else None,
                 "default": r[0] == (_default_optical(labels) if labels else None)}
                for r in variant_rows]
    return {"layer": layer, "variants": variants, "selected": chosen, "tags": tags,
            "flags": all_flags, "notes": notes, "database": db,
            "display": f"{name} - {formula or '(no formula)'}", "source": "database"}


def _fill_sources(layer: dict, meta: dict) -> None:
    """Citations for the physical-property provenance entries (one
    connection, after the fact, so the builder above stays readable)."""
    sids = {sid for _, sid, _ in meta.values() if sid is not None}
    if not sids:
        return
    conn = connect()
    try:
        cites = {sid: MX._source_citation(conn, sid) for sid in sids}
    finally:
        conn.close()
    props = layer["materials_db"]["properties"]
    for key, (_, sid, _) in meta.items():
        s = cites.get(sid)
        props[key]["doi"] = (s or {}).get("doi")
        props[key]["citation"] = _cite(s)
    if "density_g_cm3" in meta:
        layer["materials_db"]["density_source"] = cites.get(meta["density_g_cm3"][1])


# ── Saved-model version check ───────────────────────────────────────────────

def check_model_version(data: dict) -> dict:
    """Compare the materials-database version a model was built with
    against the one in use. status: same | older | newer | unknown |
    not_from_database | unavailable. 'older' is what the UI pops up for."""
    stack = data.get("stack") or []
    versions = set()
    top = data.get("materials_database") or {}
    if top.get("version"):
        versions.add(str(top["version"]))
    for e in stack:
        v = ((e.get("materials_db") or {}).get("database") or {}).get("version")
        if v:
            versions.add(str(v))
    legacy = (data.get("provenance") or {}).get("materials_db_release")
    uses_db = bool(versions) or bool(legacy) or any(e.get("materials_db") for e in stack)
    if not uses_db:
        return {"status": "not_from_database"}
    try:
        current = database_info()
    except MaterialsUnavailable as exc:
        return {"status": "unavailable", "model_versions": sorted(versions),
                "message": f"Model uses materials-database data, but the database is "
                           f"unavailable: {exc}"}
    cur = _version_tuple(current.get("version"))
    if not versions and legacy:
        t = _version_tuple(legacy)
        if t:
            versions.add(".".join(map(str, t)))
    tuples = [t for t in (_version_tuple(v) for v in versions) if t]
    out = {"model_versions": sorted(versions), "current_version": current.get("version")}
    if not tuples or cur is None:
        return {**out, "status": "unknown",
                "message": "This model's material data has no recorded database version."}
    oldest, newest = min(tuples), max(tuples)
    if oldest < cur:
        return {**out, "status": "older",
                "message": (f"This model contains material data from an older materials "
                            f"database (v{'.'.join(map(str, oldest))}); the current database is "
                            f"v{current.get('version')}. The stored values are kept as saved -- "
                            f"re-pick materials to update them.")}
    if newest > cur:
        return {**out, "status": "newer",
                "message": (f"This model was built with a newer materials database "
                            f"(v{'.'.join(map(str, newest))}) than this server has "
                            f"(v{current.get('version')}).")}
    return {**out, "status": "same"}