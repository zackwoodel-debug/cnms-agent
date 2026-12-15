"""
server.py
=========
Flask application: SE / SPR / XRR / QCM / NR model prediction, fitting,
DataFed integration, materials-db stack building, and CompleteEASE (.SE /
.iSE) ellipsometry import.

Run with:  python server.py
Then open http://localhost:5000
"""

import copy
import hashlib
import io
import json
import os
import shutil
import threading
import traceback
import uuid
import warnings
import zipfile
from pathlib import Path

import numpy as np
from flask import Flask, Response, request, jsonify, session, send_file, render_template
from werkzeug.utils import secure_filename

import physics as P
import loaders as L
import datafed_integration as DF
import materials_service as MS
import paths
from session_store import SessionState, get_session, new_session_id

BASE_DIR = Path(__file__).resolve().parent      # code only (templates, static)
# User data lives under ~/modalfit/data, never inside a release directory:
# releases are swapped by repointing app/releases/current, and anything
# written into one would vanish (or leak into the next build) on promotion.
UPLOAD_DIR = paths.UPLOAD_DIR
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
APP_RELEASE = paths.running_app_release()

app = Flask(__name__, static_folder="static", template_folder="templates")
app.secret_key = os.environ.get("MODALFIT_SECRET", "dev-secret-change-me")

TECHNIQUES = ["SE", "SPR", "QCM", "XRR", "NR"]

# What people told us about a measured file, by the SHA-256 of its content: sample, stack, and
# no_fit = why a fit of it would mean nothing. Such a scan is shown as measured data only.
SAMPLE_NOTES = json.loads(Path(__file__).with_name("sample_notes.json").read_text(encoding="utf-8"))


# ═══════════════════════════════════════════════════════════════════════════
# Session helper
# ═══════════════════════════════════════════════════════════════════════════

def _sess():
    if "sid" not in session:
        session["sid"] = new_session_id()
    return get_session(session["sid"])


def _sess_upload_dir(sess_id):
    d = UPLOAD_DIR / sess_id
    d.mkdir(parents=True, exist_ok=True)
    return d


# ═══════════════════════════════════════════════════════════════════════════
# Page
# ═══════════════════════════════════════════════════════════════════════════

@app.route("/")
def index():
    # A site-specific templates/index.html wins; every build also ships
    # index.default.html so a build is never missing its page.
    if (BASE_DIR / "templates" / "index.html").is_file():
        return render_template("index.html")
    return render_template("index.default.html")


# ═══════════════════════════════════════════════════════════════════════════
# Model loading
# ═══════════════════════════════════════════════════════════════════════════

def _apply_model_payload(sess, data: dict, filename: str = "", json_dir=None) -> list:
    """Parse a slab-model JSON dict and load it into the session.

    Every model -- uploaded, DataFed-pulled, or built from the materials
    database -- first goes through MS.adapt_stack, which inlines any
    tabulated n,k it can find (relative to json_dir) and maps materials-db
    densities onto the keys physics.py reads. Returns its log lines.
    """
    log = MS.adapt_stack(data, json_dir=Path(json_dir) if json_dir else None)
    stack, full = P.normalize_stack(data)
    stack = _expand_library_substrate(stack, log)
    sess.stack = stack
    sess.raw_stack = copy.deepcopy(stack)
    sess.model_meta = {
        "stack_id": full.get("stack_id"),
        "sample_id": full.get("sample_id"),
        "filename": filename,
        "n_layers": full.get("n_layers", max(0, len(stack) - 2)),
    }
    if full.get("provenance"):
        sess.model_meta["provenance"] = full["provenance"]
    # Which materials-database release the stored material data came from.
    # Carried in model_meta so /api/model/export and DataFed pushes keep it.
    db_block = full.get("materials_database") or next(
        ((e.get("materials_db") or {}).get("database") for e in stack
         if (e.get("materials_db") or {}).get("database")), None)
    if db_block:
        sess.model_meta["materials_database"] = db_block
    check = MS.check_model_version(full)
    sess.model_meta["materials_db_check"] = check
    if check.get("message"):
        log.append(check["message"])      # "older" also pops up in the UI
    _refresh_params(sess)
    return log


def _expand_library_substrate(stack, log):
    """A substrate entry may name a ModalFit library substrate instead of
    carrying its own optics ({"role": "substrate", "substrate_library":
    "si_native_oxide"} -- what the model builder writes). Replace it with
    the library's support stack, tagging each support entry with the key
    so the builder can show it as one substrate again. Idempotent."""
    key = (stack[-1] if stack else {}).get("substrate_library")
    if not key or stack[-1].get("is_substrate_support"):
        return stack          # nothing to do, or already expanded (keep its values)
    try:
        new = P.apply_substrate(stack, key)
    except KeyError:
        log.append(f"WARNING Unknown ModalFit substrate '{key}' -- kept the substrate entry as given.")
        return stack
    for e in new:
        if e.get("is_substrate_support"):
            e["substrate_library"] = key
    rough = (stack[-1].get("structural") or {}).get("roughness")
    if rough and rough.get("value") is not None:
        top = next(e for e in new if e.get("is_substrate_support"))
        top.setdefault("structural", {})["roughness"] = dict(rough)
    return new


def _model_meta_for_export(sess) -> dict:
    """model_meta minus session-only keys."""
    return {k: v for k, v in sess.model_meta.items() if k != "materials_db_check"}


# Technique settings that are also fit parameters. The settings panel and
# the parameter table edit the same quantity, so each write goes both ways:
# settings -> params on settings change / model load, params -> settings
# on parameter edits and after a fit. (setting key, param key, to_param, to_setting)
_SETTING_PARAMS = {
    "XRR": [("scale", "__scale_xrr__", float, float),
            ("dtheta_deg", "__xrr_dtheta__", float, float),
            ("sample_length", "__xrr_sample_len__", float, float),
            ("bkg", "__log_bkg_xrr__", lambda v: float(np.log10(max(float(v), 1e-15))),
             lambda v: float(10.0 ** v))],
    "NR": [("scale", "__scale_nr__", float, float),
           ("bkg", "__log_bkg_nr__", lambda v: float(np.log10(max(float(v), 1e-15))),
            lambda v: float(10.0 ** v))],
}


def _settings_to_params(sess, tech=None, keys=None):
    by_key = {p.key: p for p in sess.params}
    for t, rows in _SETTING_PARAMS.items():
        if tech and t != tech:
            continue
        s = sess.tech_settings.get(t, {})
        for skey, pkey, to_p, _ in rows:
            if (keys is not None and skey not in keys) or s.get(skey) is None or pkey not in by_key:
                continue
            p = by_key[pkey]
            p.value = to_p(s[skey])
            p.lo, p.hi = min(p.lo, p.value), max(p.hi, p.value)


def _params_to_settings(sess):
    by_key = {p.key: p for p in sess.params}
    for t, rows in _SETTING_PARAMS.items():
        s = sess.tech_settings.setdefault(t, {})
        for skey, pkey, _, to_s in rows:
            if pkey in by_key:
                s[skey] = to_s(by_key[pkey].value)


def _refresh_params(sess):
    """Rebuild the fit-parameter list from the current stack and lock any
    parameter the materials database marks as verified (never fitted)."""
    sess.params = P.extract_params(sess.stack)
    _settings_to_params(sess)
    locked = MS.locked_param_keys(sess.stack)
    for p in sess.params:
        if p.key in locked:
            p.locked = True
            p.vary = False
            p.label += "  [DB-verified, locked]"


def _model_state_payload(sess, load_log=None) -> dict:
    """Return the dict the UI needs after any model load (upload, DataFed
    pull, or materials-db build)."""
    return {
        "ok": True,
        "load_log": load_log or [],
        "model_meta": sess.model_meta,
        "stack": _stack_for_display(sess.stack),
        "params": [p.to_dict() for p in sess.params],
        "tech_active": sess.tech_active,
        "tech_settings": sess.tech_settings,
        "tech_weights": sess.tech_weights,
        "exp_data_meta": sess.exp_data_meta,
        "algorithms": P.FitEngine.ALGORITHMS,
        "materials_db_check": sess.model_meta.get("materials_db_check"),
    }


_MODEL_ZIP_MAX_BYTES = 200 * 1024 * 1024     # uncompressed


def _unpack_model_zip(fileobj, dest: Path) -> Path:
    """Extract a model .zip (stack JSON + sidecar n,k CSVs, e.g. the output
    of modalfit_export.py) into dest and return the stack JSON's path.
    Rejects path traversal and oversized archives."""
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    with zipfile.ZipFile(fileobj) as zf:
        members = [m for m in zf.infolist() if not m.is_dir()]
        if sum(m.file_size for m in members) > _MODEL_ZIP_MAX_BYTES:
            raise ValueError("archive is too large")
        root = dest.resolve()
        for m in members:
            target = (dest / m.filename).resolve()
            if root not in target.parents:
                raise ValueError(f"unsafe path in archive: {m.filename}")
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(m) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)
    jsons = [p for p in dest.rglob("*.json") if not p.name.startswith("._")]
    if len(jsons) > 1:
        named = [p for p in jsons if p.name == "stack.json"]
        jsons = named or jsons
    if len(jsons) != 1:
        raise ValueError("archive must contain exactly one model .json "
                         f"(found {len(jsons)})")
    return jsons[0]


@app.route("/api/model/upload", methods=["POST"])
def model_upload():
    """Accepts a slab-model .json, or a .zip holding the JSON together with
    the tabulated n,k CSVs it references (modalfit_export.py output)."""
    sess = _sess()
    sid = session["sid"]
    f = request.files.get("file")
    if f is None:
        return jsonify({"error": "No file uploaded"}), 400
    json_dir = None
    try:
        if (f.filename or "").lower().endswith(".zip"):
            json_path = _unpack_model_zip(f.stream, _sess_upload_dir(sid) / "model_zip")
            json_dir = json_path.parent
            with open(json_path, encoding="utf-8") as fh:
                data = json.load(fh)
        else:
            data = json.load(f.stream)
    except (zipfile.BadZipFile, ValueError) as exc:
        return jsonify({"error": f"Invalid model file: {exc}"}), 400
    except Exception as exc:
        return jsonify({"error": f"Invalid JSON: {exc}"}), 400
    try:
        log = _apply_model_payload(sess, data, filename=f.filename, json_dir=json_dir)
    except Exception as exc:
        return jsonify({"error": f"Could not parse slab model: {exc}"}), 400
    return jsonify(_model_state_payload(sess, log))


@app.route("/api/model/state", methods=["GET"])
def model_state():
    sess = _sess()
    if sess.stack is None:
        return jsonify({"loaded": False, "tech_active": sess.tech_active, "tech_settings": sess.tech_settings,
                        "exp_data_meta": sess.exp_data_meta})
    return jsonify({
        "loaded": True,
        "model_meta": sess.model_meta,
        "stack": _stack_for_display(sess.stack),
        "params": [p.to_dict() for p in sess.params],
        "tech_active": sess.tech_active,
        "tech_settings": sess.tech_settings,
        "tech_weights": sess.tech_weights,
        "exp_data_meta": sess.exp_data_meta,
        "algorithms": P.FitEngine.ALGORITHMS,
    })


@app.route("/api/model/reset", methods=["POST"])
def model_reset():
    sess = _sess()
    if sess.raw_stack is None:
        return jsonify({"error": "No model loaded."}), 400
    sess.stack = copy.deepcopy(sess.raw_stack)
    _refresh_params(sess)
    return jsonify({"ok": True, "stack": _stack_for_display(sess.stack),
                    "params": [p.to_dict() for p in sess.params]})


@app.route("/api/model/molecular", methods=["POST"])
def model_molecular():
    """
    Update the molecular.formula and/or molecular.density_g_cm3 for one
    layer (identified by its label).  Called live as the user edits the
    Molecular Formulae panel; returns the updated stack so the UI can
    re-render the stack diagram and immediately re-predict.

    Body: { "label": "<layer label>", "formula": "...", "density_g_cm3": 1.05 }
    Either field may be omitted to leave it unchanged.
    """
    sess = _sess()
    if sess.stack is None:
        return jsonify({"error": "No model loaded."}), 400
    body   = request.get_json(force=True) or {}
    label  = (body.get("label") or "").strip()
    if not label:
        return jsonify({"error": "label required"}), 400

    formula     = body.get("formula")     # None = don't touch
    density_raw = body.get("density_g_cm3")

    updated = False
    for entry in sess.stack:
        if entry.get("label") == label:
            mol = entry.setdefault("molecular", {})
            if formula is not None:
                mol["formula"] = formula.strip() or None
            if density_raw is not None:
                try:
                    mol["density_g_cm3"] = float(density_raw)
                except (TypeError, ValueError):
                    mol["density_g_cm3"] = None
            updated = True
            break

    if not updated:
        return jsonify({"error": f"No layer with label '{label}'"}), 404

    return jsonify({
        "ok": True,
        "stack": _stack_for_display(sess.stack),
    })


def _stack_for_display(stack):
    """Strip internal-only keys before sending to client."""
    out = []
    for e in stack:
        e2 = {k: v for k, v in e.items() if not k.startswith("_")}
        out.append(e2)
    return out


# ═══════════════════════════════════════════════════════════════════════════
# Substrate library
# ═══════════════════════════════════════════════════════════════════════════

@app.route("/api/substrates", methods=["GET"])
def substrates_list():
    technique = request.args.get("technique")
    if technique:
        return jsonify({"substrates": P.substrate_choices_for_technique(technique)})
    return jsonify({"substrates": P.list_substrates()})


@app.route("/api/substrates/apply", methods=["POST"])
def substrates_apply():
    sess = _sess()
    if sess.stack is None:
        return jsonify({"error": "No model loaded."}), 400
    body = request.get_json(force=True)
    key = body.get("substrate_key")
    if not key:
        return jsonify({"error": "substrate_key required"}), 400
    try:
        sess.stack = P.apply_substrate(sess.stack, key)
    except KeyError as exc:
        return jsonify({"error": str(exc)}), 400
    _refresh_params(sess)
    return jsonify({"ok": True, "stack": _stack_for_display(sess.stack),
                    "params": [p.to_dict() for p in sess.params]})


# ═══════════════════════════════════════════════════════════════════════════
# Parameter editing (values, bounds, vary toggles)
# ═══════════════════════════════════════════════════════════════════════════

@app.route("/api/params/update", methods=["POST"])
def params_update():
    """
    Body: {"updates": [{"key": "...", "value": 1.0, "lo": ..., "hi": ..., "vary": true}, ...]}
    Any field omitted is left unchanged. Updates ParamSpec objects AND
    writes value changes back into the stack so predictions reflect them.
    """
    sess = _sess()
    if sess.stack is None:
        return jsonify({"error": "No model loaded."}), 400
    body = request.get_json(force=True)
    updates = {u["key"]: u for u in body.get("updates", [])}
    by_key = {p.key: p for p in sess.params}
    for key, u in updates.items():
        sp = by_key.get(key)
        if sp is None:
            continue
        if sp.locked:
            sp.vary = False          # DB-verified: value/bounds/vary are fixed
            continue
        if "value" in u and u["value"] is not None:
            sp.value = float(u["value"])
        if "lo" in u and u["lo"] is not None:
            sp.lo = float(u["lo"])
        if "hi" in u and u["hi"] is not None:
            sp.hi = float(u["hi"])
        if "vary" in u:
            sp.vary = bool(u["vary"])

    # Push current param VALUES back into the stack (so non-varying display
    # also reflects manual edits made via the parameter table / sliders).
    vp = {p.key: p.value for p in sess.params if not p.key.startswith("__scale")}
    sess.stack = P._apply_vary_params(sess.stack, vp)
    _params_to_settings(sess)
    return jsonify({"ok": True, "params": [p.to_dict() for p in sess.params],
                    "tech_settings": sess.tech_settings})


# Friendly field names (as used by the UI's "Thickness" / "Roughness" toggle
# buttons) mapped to the actual ParamSpec key suffix produced by
# extract_params() (e.g. "<label>:thick", "<label>:rough"). Both the
# friendly name and the raw suffix are accepted so this keeps working
# regardless of which spelling a caller uses.
_TOGGLE_FIELD_ALIASES = {
    "thickness": "thick",
    "thick": "thick",
    "roughness": "rough",
    "rough": "rough",
    "scale": "scale",
}


@app.route("/api/params/toggle_all", methods=["POST"])
def params_toggle_all():
    sess = _sess()
    body = request.get_json(force=True)
    state = bool(body.get("vary", True))
    field = body.get("field")  # optional: only toggle params matching a field suffix
    suffix = _TOGGLE_FIELD_ALIASES.get(field, field) if field else None
    for p in sess.params:
        # Bulk toggles never switch on a locked parameter (DB-verified) or
        # one the physics currently ignores (SLD overridden by formula +
        # density) -- those would be varied with no effect on chi^2.
        if state and (getattr(p, "locked", False) or getattr(p, "overridden", False)):
            continue
        if suffix is None or p.key.endswith(f":{suffix}") or (suffix == "scale" and p.key.startswith("__scale")):
            p.vary = state
    return jsonify({"ok": True, "params": [p.to_dict() for p in sess.params]})


# ═══════════════════════════════════════════════════════════════════════════
# Technique settings / active toggles / weights
# ═══════════════════════════════════════════════════════════════════════════

@app.route("/api/technique/settings", methods=["POST"])
def technique_settings():
    sess = _sess()
    body = request.get_json(force=True)
    tech = body.get("technique")
    if tech not in TECHNIQUES:
        return jsonify({"error": "invalid technique"}), 400
    settings = body.get("settings", {})
    sess.tech_settings.setdefault(tech, {}).update(settings)
    _settings_to_params(sess, tech=tech, keys=set(settings))
    return jsonify({"ok": True, "tech_settings": sess.tech_settings,
                    "params": [p.to_dict() for p in sess.params]})


@app.route("/api/technique/active", methods=["POST"])
def technique_active():
    sess = _sess()
    body = request.get_json(force=True)
    tech = body.get("technique")
    active = bool(body.get("active", False))
    if tech not in TECHNIQUES:
        return jsonify({"error": "invalid technique"}), 400
    sess.tech_active[tech] = active
    return jsonify({"ok": True, "tech_active": sess.tech_active})


@app.route("/api/technique/weights", methods=["POST"])
def technique_weights():
    sess = _sess()
    body = request.get_json(force=True)
    for tech, w in (body.get("weights") or {}).items():
        if tech in TECHNIQUES:
            sess.tech_weights[tech] = float(w)
    return jsonify({"ok": True, "tech_weights": sess.tech_weights})


# ═══════════════════════════════════════════════════════════════════════════
# Experimental data upload
# ═══════════════════════════════════════════════════════════════════════════

@app.route("/api/data/upload", methods=["POST"])
def data_upload():
    """
    multipart/form-data with field 'technique' in {SE,XRR,QCM,NR} and one
    or more files under 'files'. For QCM, multiple per-overtone CSVs may
    be sent together.
    """
    sess = _sess()
    sid = session["sid"]
    technique = request.form.get("technique")
    if technique not in TECHNIQUES:
        return jsonify({"error": "invalid technique"}), 400
    files = request.files.getlist("files")
    if not files:
        return jsonify({"error": "No files uploaded"}), 400

    tech_dir = _sess_upload_dir(sid) / technique
    if tech_dir.exists():
        shutil.rmtree(tech_dir)
    tech_dir.mkdir(parents=True, exist_ok=True)
    saved_paths = []
    for f in files:
        dest = tech_dir / (secure_filename(f.filename or "") or "upload.dat")
        f.save(dest)
        saved_paths.append(dest)

    # .iSE (in-situ ellipsometry): which time point to fit. Default -1 =
    # the last spectrum. Ignored for every other file type.
    se_spectrum = request.form.get("se_spectrum", "-1")

    try:
        display_meta = _load_technique_file_into_session(
            sess, technique, saved_paths, se_spectrum=se_spectrum)
    except Exception as exc:
        return jsonify({"error": f"Could not load {technique} data: {exc}"}), 400

    return jsonify({
        "ok": True,
        "technique": technique,
        "meta": display_meta,
        "tech_active": sess.tech_active,
        "tech_settings": sess.tech_settings,
    })


def _load_technique_file_into_session(sess, technique, paths, se_spectrum=-1):
    """
    Parse data file(s) for one technique and load the result into the
    session: sets exp_data / exp_data_meta / tech_active, and (matching the
    original desktop app) auto-populates the XRR wavelength setting from
    .ras metadata when present. Shared by the manual upload route and both
    DataFed routes so this behavior can't silently drift between them.
    Returns the display-meta dict for the loaded technique.
    """
    if sess.fit_running:            # the fit reads exp_data live and writes its result into the model
        raise RuntimeError("a fit is running; wait until it has finished")
    if technique == "QCM" and len(paths) > 1:
        tech_dir = paths[0].parent
        data, meta = L.load_qcm_imes_folder(tech_dir)
    else:
        path = paths[0]
        if technique == "SE" and len(paths) > 1:
            # Several SE files (typical of a DataFed experiment): prefer a
            # raw CompleteEASE file -- it is the primary record -- else the
            # first .dat.
            ce = [p for p in paths if p.suffix.lower() in L.CE_EXTS]
            path = ce[0] if ce else paths[0]
        data, meta = L.sniff_and_load(path, technique, se_spectrum=se_spectrum)
        paths = [path] + [p for p in paths if p != path]
    physics_ready, display_meta = _to_physics_ready(technique, data, meta, paths)
    curves = list(display_meta["plot"].values())
    if technique == "QCM":          # one {name: values} per overtone
        curves = [c for overtone in curves for c in overtone.values()]
    if not curves or not all(curves) or not _is_json(curves):
        raise ValueError(f"'{paths[0].name}' has no usable numbers, or some of its values are blank or not numbers.")
    sha = hashlib.sha256(paths[0].read_bytes()).hexdigest() if paths[0].is_file() else None
    display_meta.update({"sha256": sha, "sample_in_file": (meta or {}).get("FILE_SAMPLE"), **SAMPLE_NOTES.get(sha, {})})
    if display_meta.get("no_fit"):  # the loaded model and its fitted values describe another sample
        sess.stack = sess.raw_stack = None
        sess.params, sess.model_meta = [], {}
        sess.tech_settings[technique] = SessionState().tech_settings[technique]
    if technique == "SE" and meta and meta.get("converted_dat"):
        conv = Path(meta["converted_dat"])
        sess.converted_files["SE"] = conv
        display_meta.update({
            "source_format": meta.get("source_format"),
            "converted_dat": conv.name,
            "angle_deg": meta.get("angle_deg"),
            "n_spectra": meta.get("n_spectra"),
            "spectrum_index": meta.get("spectrum_index"),
            "time_s": meta.get("time_s"),
        })
        # The file knows its angle of incidence; don't make the user
        # re-enter it (same idea as the XRR .ras wavelength below).
        if meta.get("angle_deg"):
            sess.tech_settings.setdefault("SE", {})["aoi"] = round(float(meta["angle_deg"]), 3)
    elif technique == "SE":
        sess.converted_files.pop("SE", None)
    sess.exp_data[technique] = physics_ready
    sess.exp_data_meta[technique] = display_meta
    sess.tech_active[technique] = True
    if technique == "XRR" and display_meta.get("wavelength_A"):
        sess.tech_settings.setdefault("XRR", {})["wavelength_A"] = display_meta["wavelength_A"]
    return display_meta


def _to_physics_ready(technique, data, meta, saved_paths):
    """Convert a loader's raw DataFrame/dict output into the tuple/dict
    shape physics.FitEngine expects, plus a small JSON-safe meta blob for
    the UI (point counts, filenames, and arrays for plotting)."""
    if technique == "SE":
        df = data
        wl = df["wavelength (nm)"].to_numpy(dtype=float)
        psi = df["psi (deg)"].to_numpy(dtype=float)
        delta = df["delta (deg)"].to_numpy(dtype=float)
        psi_err = df["psi_err (deg)"].to_numpy(dtype=float) if "psi_err (deg)" in df else None
        del_err = df["delta_err (deg)"].to_numpy(dtype=float) if "delta_err (deg)" in df else None
        physics_ready = (wl, psi, psi_err, wl, delta, del_err)
        disp = {
            "filename": saved_paths[0].name, "n_points": len(wl),
            "plot": {"wavelength": wl.tolist(), "psi": psi.tolist(), "delta": delta.tolist()},
        }
        return physics_ready, disp

    if technique == "XRR":
        df = data
        if "Q (A^-1)" in df.columns:
            Q = df["Q (A^-1)"].to_numpy(dtype=float)
        else:
            Q = df["Q (\u00c5\u207b\u00b9)"].to_numpy(dtype=float)
        R = df["R"].to_numpy(dtype=float)
        R_err = df["R_err"].to_numpy(dtype=float) if "R_err" in df.columns else None
        dQ = df["dQ"].to_numpy(dtype=float) if "dQ" in df.columns else None
        physics_ready = (Q, R, R_err, dQ)
        disp = {
            "filename": saved_paths[0].name, "n_points": len(Q),
            **{k: meta[k] for k in ("wavelength_A", "wavelength_source", "scan_axis", "intensity_unit", "R_err_source") if k in meta},
            "has_dQ": dQ is not None,
            "plot": {"Q": Q.tolist(), "R": R.tolist()},
        }
        return physics_ready, disp

    if technique == "NR":
        df = data
        Q = df["Q (A^-1)"].to_numpy(dtype=float)
        R = df["R"].to_numpy(dtype=float)
        R_err = df["R_err"].to_numpy(dtype=float) if "R_err" in df.columns else None
        dQ = df["dQ"].to_numpy(dtype=float) if "dQ" in df.columns else None
        physics_ready = (Q, R, R_err, dQ)
        disp = {
            "filename": saved_paths[0].name, "n_points": len(Q), "has_dQ": dQ is not None,
            "plot": {"Q": Q.tolist(), "R": R.tolist()},
        }
        return physics_ready, disp

    if technique == "SPR":
        df = data
        aoi = df["angle (deg)"].to_numpy(dtype=float)
        R = df["R"].to_numpy(dtype=float)
        R_err = df["R_err"].to_numpy(dtype=float) if "R_err" in df.columns else None
        physics_ready = (aoi, R, R_err)
        disp = {
            "filename": saved_paths[0].name, "n_points": len(aoi),
            "plot": {"angle": aoi.tolist(), "R": R.tolist()},
        }
        return physics_ready, disp

    if technique == "QCM":
        ov_dict = data  # {n-key: df}
        ov_exp = {}
        plot = {}
        for key, df in ov_dict.items():
            n = int(key.replace("n", ""))
            f_arr = df["frequency (Hz)"].to_numpy(dtype=float)
            Rs = df["Rs (Ohm)"].to_numpy(dtype=float)
            Xs = df["Xs (Ohm)"].to_numpy(dtype=float)
            denom = Rs ** 2 + Xs ** 2
            denom = np.where(denom > 0, denom, np.nan)
            G = Rs / denom
            B = -Xs / denom
            valid = np.isfinite(f_arr) & np.isfinite(G) & np.isfinite(B)
            ov_exp[n] = (f_arr[valid], G[valid], B[valid])
            plot[key] = {"frequency": f_arr[valid].tolist(),
                         "G": (G[valid] * 1e3).tolist(),
                         "B": (B[valid] * 1e3).tolist()}
        disp = {
            "filename": ", ".join(p.name for p in saved_paths),
            "n_overtones": len(ov_exp),
            "overtones": sorted(ov_exp.keys()),
            "plot": plot,
        }
        return ov_exp, disp

    raise ValueError(technique)


@app.route("/api/data/converted/<technique>", methods=["GET"])
def data_converted(technique):
    """Download the text file a binary upload was converted to (currently:
    the CompleteEASE-format .dat made from a .SE / .iSE)."""
    sess = _sess()
    path = sess.converted_files.get(technique)
    if not path or not Path(path).is_file():
        return jsonify({"error": f"No converted {technique} file in this session."}), 404
    return send_file(path, as_attachment=True, download_name=Path(path).name)


@app.route("/api/data/clear", methods=["POST"])
def data_clear():
    sess = _sess()
    body = request.get_json(force=True) or {}
    tech = body.get("technique")
    if tech:
        sess.exp_data.pop(tech, None)
        sess.exp_data_meta.pop(tech, None)
        sess.tech_active[tech] = False
    else:
        sess.exp_data.clear()
        sess.exp_data_meta.clear()
        sess.tech_active = {t: False for t in TECHNIQUES}
    return jsonify({"ok": True, "tech_active": sess.tech_active})


# ═══════════════════════════════════════════════════════════════════════════
# Prediction + chi-squared
# ═══════════════════════════════════════════════════════════════════════════

@app.route("/api/predict", methods=["POST"])
def predict():
    """
    Compute model curves for the requested techniques (or all active ones)
    using the CURRENT stack + param values, overlay with experimental data
    if loaded, and report chi-squared per technique.
    """
    sess = _sess()
    if sess.stack is None:
        return jsonify({"error": "No model loaded."}), 400
    body = request.get_json(force=True) or {}
    requested = body.get("techniques") or [t for t in TECHNIQUES if sess.tech_active.get(t)]

    vp = {p.key: p.value for p in sess.params}
    n_free = sum(1 for p in sess.params if p.vary)
    out = {}
    for tech in requested:
        try:
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                out[tech] = _predict_one(sess, tech, vp, n_free)
                if not _is_json(out[tech]):
                    raise ValueError(f"The {tech} curve cannot be computed from this model. Check every layer: SE and SPR "
                                     "need n and k; XRR and NR need a formula and density, or an SLD.")
                if tech in sess.fitted and sess.fitted[tech]["state"] == _fit_state(sess, tech):
                    if out[tech].get("chi2") is None:
                        warnings.warn(f"The {tech} fit ended with no measured point inside its range, so its values are "
                                      "not a result. Check the fit range and the start values, then run it again.")
                    else:
                        out[tech]["fit"] = {"note": f"Preliminary {tech} fit \u2014 not independently validated.",
                                            "thickness": sess.fitted[tech]["thickness"]}
                if caught:
                    out[tech]["warnings"] = list(dict.fromkeys(str(w.message) for w in caught))
        except Exception as exc:
            out[tech] = {"error": str(exc)}
    return jsonify({"ok": True, "results": out})


def _is_json(x):
    """False for NaN or infinity: the browser cannot parse them, so one bad curve would blank every panel."""
    try:
        json.dumps(x, allow_nan=False)
        return True
    except ValueError:
        return False


def _fit_state(sess, tech):
    """Everything a fitted curve depends on. Any later change means the curve on screen is no longer that fit."""
    return json.dumps([sess.stack, {p.key: p.value for p in sess.params}, sess.tech_settings.get(tech),
                       sess.exp_data_meta.get(tech, {}).get("sha256")], sort_keys=True, default=str)


def _predict_one(sess, tech, vp, n_free=0):
    if sess.exp_data_meta.get(tech, {}).get("no_fit"):
        raise ValueError(sess.exp_data_meta[tech]["no_fit"])
    stack = sess.stack
    s = sess.tech_settings.get(tech, {})

    if tech == "SE":
        aoi = s.get("aoi", 70.0)
        fit_lo, fit_hi = s.get("fit_wl_min"), s.get("fit_wl_max")
        if tech in sess.exp_data:
            wl_d, psi_d, psi_err, wl_d2, del_d, del_err = sess.exp_data[tech]
            wl_nm = np.union1d(wl_d, wl_d2)
        else:
            wl_nm = np.linspace(s.get("wl_min", 200.0), s.get("wl_max", 1000.0),
                                int(s.get("n_pts", 300)))
        psi_m, del_m = P.compute_se(stack, wl_nm, aoi_deg=aoi, vary_params=vp)
        result = {
            "wavelength": wl_nm.tolist(),
            "psi": psi_m.tolist() if s.get("show_psi", True) else None,
            "delta": del_m.tolist() if s.get("show_delta", True) else None,
            "fit_range": [fit_lo, fit_hi],
        }
        if tech in sess.exp_data:
            wl_d, psi_d, psi_err, wl_d2, del_d, del_err = sess.exp_data[tech]
            m1 = P._range_mask(wl_d, fit_lo, fit_hi)
            m2 = P._range_mask(wl_d2, fit_lo, fit_hi)
            psi_m_i = np.interp(wl_d, wl_nm, psi_m)
            del_m_i = np.interp(wl_d2, wl_nm, del_m)
            r_psi, r_del, weighted = P.se_residuals(
                psi_m_i[m1], psi_d[m1], psi_err[m1] if psi_err is not None else None,
                del_m_i[m2], del_d[m2], del_err[m2] if del_err is not None else None)
            if r_psi.size:
                result["chi2_psi"] = P.reduced_chi2(r_psi)
            if r_del.size:
                result["chi2_delta"] = P.reduced_chi2(r_del)
            if r_psi.size or r_del.size:
                # One reduced chi^2 over psi and delta together, and the
                # Woollam-style MSE = sqrt(that) so it can be compared with
                # the number CompleteEASE / WVASE report for the same data.
                result["chi2"] = P.reduced_chi2(np.concatenate([r_psi, r_del]), n_free)
                result["mse"] = float(np.sqrt(result["chi2"]))
                result["chi2_weighted"] = weighted
            result["data"] = {"wavelength": wl_d.tolist(), "psi": psi_d.tolist(), "in_fit": m1.tolist(),
                              "wavelength2": wl_d2.tolist(), "delta": del_d.tolist(), "in_fit2": m2.tolist()}
        return result

    if tech in ("XRR", "NR"):
        is_x = tech == "XRR"
        fit_lo, fit_hi = s.get("fit_q_min"), s.get("fit_q_max")
        lam = s.get("wavelength_A", 1.5406 if is_x else 4.75)

        def _model(Q, dq=None):
            kw = dict(wavelength_A=lam, vary_params=vp,
                      use_material_sld=s.get("use_material_sld", True),
                      sample_length=s.get("sample_length", 10.0),
                      beam_height=s.get("beam_height", 0.05),
                      scale=s.get("scale", 1.0), dq=dq)
            if is_x:
                return P.compute_xrr(stack, Q, dtheta_deg=s.get("dtheta_deg", 0.03),
                                     bkg=s.get("bkg", 1e-9), **kw)
            return P.compute_nr(stack, Q, dq_percent=s.get("dq_percent", 5.0),
                                bkg=s.get("bkg", 1e-7), **kw)

        if tech in sess.exp_data:
            Q_d, R_d, R_err, dQ_d = P.unpack_refl(sess.exp_data[tech])
            dQ_d = P.refl_dq(dQ_d, s)
            R_m_at_d = _model(Q_d, dQ_d)
            result = {"Q": Q_d.tolist(), "R": R_m_at_d.tolist(), "fit_range": [fit_lo, fit_hi]}
            m = P._range_mask(Q_d, fit_lo, fit_hi)
            if m.any():
                sigma_Q = P.refl_sigma_Q(Q_d[m], lam, s.get("sigma_theta_deg", 0.004)) if is_x else None
                r, _, weighted = P.refl_residuals(
                    R_m_at_d[m], R_d[m], R_err[m] if R_err is not None else None,
                    s.get("log_scale", True), Q=Q_d[m], sigma_Q=sigma_Q,
                    err_floor_rel=s.get("err_floor_pct", 0.0) / 100.0)
                if r.size:
                    result["chi2"] = P.reduced_chi2(r, n_free)
                    result["chi2_weighted"] = weighted
            result["data"] = {"Q": Q_d.tolist(), "R": R_d.tolist(), "in_fit": m.tolist()}
        else:
            Q_arr = np.linspace(s.get("q_min", 0.01 if is_x else 0.005),
                                s.get("q_max", 0.6 if is_x else 0.3), int(s.get("n_pts", 400)))
            result = {"Q": Q_arr.tolist(), "R": _model(Q_arr).tolist(), "fit_range": [fit_lo, fit_hi]}
        return result

    if tech == "SPR":
        fit_lo, fit_hi = s.get("fit_aoi_min"), s.get("fit_aoi_max")
        wl_nm = s.get("wavelength_nm", 632.8)
        pol = s.get("polarization", 1.0)
        scale = s.get("scale", 1.0)
        offset = s.get("offset", 0.0)
        include_oil = s.get("include_oil", False)
        vp_spr = dict(vp)
        vp_spr.setdefault("__scale_spr__", scale)
        vp_spr.setdefault("__offset_spr__", offset)
        vp_spr.setdefault("__spr_resolution_deg__", s.get("resolution_deg", 0.0))
        if tech in sess.exp_data:
            aoi_d, R_d, R_err = sess.exp_data[tech]
            aoi_arr = aoi_d
        else:
            aoi_arr = np.linspace(s.get("aoi_min", 35.0), s.get("aoi_max", 65.0), int(s.get("n_pts", 400)))
        R_m = P.compute_spr(stack, aoi_arr, wavelength_nm=wl_nm, polarization=pol,
                            include_oil=include_oil, vary_params=vp_spr)
        result = {"angle": aoi_arr.tolist(), "R": R_m.tolist(), "fit_range": [fit_lo, fit_hi]}
        if tech in sess.exp_data:
            aoi_d, R_d, R_err = sess.exp_data[tech]
            m = P._range_mask(aoi_d, fit_lo, fit_hi)
            R_m_at_d = P.compute_spr(stack, aoi_d, wavelength_nm=wl_nm, polarization=pol,
                                     include_oil=include_oil, vary_params=vp_spr)
            if m.any():
                result["chi2"] = P.chi2(R_m_at_d[m], R_d[m], R_err[m] if R_err is not None else None)
            result["data"] = {"angle": aoi_d.tolist(), "R": R_d.tolist(), "in_fit": m.tolist()}
        return result

    if tech == "QCM":
        enabled_overtones = s.get("overtones") or [1, 3, 5, 7, 9, 11, 13, 15, 17]
        if tech in sess.exp_data:
            overtones = sorted(set(sess.exp_data[tech].keys()) & set(enabled_overtones))
            if not overtones:
                overtones = sorted(sess.exp_data[tech].keys())
        else:
            overtones = sorted(enabled_overtones)
        fit_df_min, fit_df_max = s.get("fit_df_min"), s.get("fit_df_max")
        res = P.compute_qcm(stack, f_fund=s.get("f_fund", 5e6), overtones=overtones,
                            C0=s.get("C0", P.SARK_C0_DEFAULT),
                            R1_base=s.get("R1_base", P.SARK_R1_DEFAULT),
                            f_span_rel=s.get("span", 2e-4),
                            vary_params=vp)
        result = {"overtones": {}, "fit_range_kHz": [fit_df_min, fit_df_max]}
        total_chi2, n_chi2 = 0.0, 0
        for n in overtones:
            if n not in res:
                continue
            r = res[n]
            entry = {
                "f_off_kHz": r["f_off"].tolist(),
                "G_mS": (r["G"] * 1e3).tolist() if s.get("show_G", True) else None,
                "B_mS": (r["B"] * 1e3).tolist() if s.get("show_B", True) else None,
                "f0_MHz": r["f0"] / 1e6,
            }
            if tech in sess.exp_data and n in sess.exp_data[tech]:
                f_d, G_d, B_d = sess.exp_data[tech][n]
                f0_data = r["f0"]
                df_d_kHz = (f_d - f0_data) * 1e-3
                m = P._range_mask(df_d_kHz, fit_df_min, fit_df_max)
                if m.any():
                    G_m_i = np.interp(f_d[m], r["f"], r["G"])
                    B_m_i = np.interp(f_d[m], r["f"], r["B"])
                    c2_g = P.chi2(G_m_i, G_d[m])
                    c2_b = P.chi2(B_m_i, B_d[m])
                    entry["chi2_G"] = c2_g
                    entry["chi2_B"] = c2_b
                    entry["chi2"] = (c2_g + c2_b) / 2.0
                    total_chi2 += entry["chi2"]
                    n_chi2 += 1
                entry["data"] = {
                    "f_off_kHz": df_d_kHz.tolist(),
                    "G_mS": (G_d * 1e3).tolist(),
                    "B_mS": (B_d * 1e3).tolist(),
                    "in_fit": m.tolist(),
                }
            result["overtones"][str(n)] = entry
        if n_chi2:
            result["chi2"] = total_chi2 / n_chi2
        return result

    raise ValueError(tech)


# ═══════════════════════════════════════════════════════════════════════════
# Fitting (background thread + polling)
# ═══════════════════════════════════════════════════════════════════════════

@app.route("/api/fit/start", methods=["POST"])
def fit_start():
    sess = _sess()
    if sess.stack is None:
        return jsonify({"error": "No model loaded."}), 400
    body = request.get_json(force=True) or {}
    algorithm = body.get("algorithm", "L-BFGS-B")
    n_steps = int(body.get("n_steps", 500))
    n_walkers = int(body.get("n_walkers", 32))

    with sess.lock:
        if sess.fit_running:
            return jsonify({"error": "A fit is already running for this session."}), 409
        vary_specs = [p for p in sess.params if p.vary]
        if not vary_specs:
            return jsonify({"error": "No parameters are toggled to vary."}), 400
        active = {t: bool(sess.tech_active.get(t)) for t in TECHNIQUES}
        if not any(active.get(t) and t in sess.exp_data for t in TECHNIQUES):
            return jsonify({"error": "No active technique has experimental data loaded."}), 400
        for t in TECHNIQUES:
            if active.get(t) and sess.exp_data_meta.get(t, {}).get("no_fit"):
                return jsonify({"error": sess.exp_data_meta[t]["no_fit"]}), 400

        sess.fit_running = True
        sess.fit_stop_flag = False
        sess.fit_log = []
        sess.fit_engine = None

        def _cb(msg):
            sess.fit_log.append(msg)
            if len(sess.fit_log) > 2000:
                sess.fit_log = sess.fit_log[-1000:]

        def _worker():
            try:
                engine = P.FitEngine(
                    sess.stack, sess.exp_data, sess.tech_active, sess.params,
                    se_settings=sess.tech_settings.get("SE", {}),
                    xrr_settings=sess.tech_settings.get("XRR", {}),
                    qcm_settings=sess.tech_settings.get("QCM", {}),
                    nr_settings=sess.tech_settings.get("NR", {}),
                    spr_settings=sess.tech_settings.get("SPR", {}),
                    callback=_cb, tech_weights=sess.tech_weights)
                sess.fit_engine = engine
                engine.run(algorithm=algorithm, n_walkers=n_walkers, n_steps=n_steps)
                best = engine.best_vary_params()
                for p in sess.params:
                    if p.key in best:
                        p.value = best[p.key]
                vp_final = {p.key: p.value for p in sess.params}
                sess.stack = P._apply_vary_params(sess.stack, vp_final)
                _params_to_settings(sess)     # fitted scale / dtheta / bkg -> settings panel
                thickness = [{"label": p.key[:-len(":thick")], "value_A": p.value} for p in vary_specs if p.key.endswith(":thick")]
                sess.fitted = {t: {"state": _fit_state(sess, t), "thickness": thickness}
                               for t in TECHNIQUES if active[t] and t in sess.exp_data}
            except Exception as exc:
                _cb(f"[ERROR] {exc}")
                _cb(traceback.format_exc())
            finally:
                sess.fit_running = False

        sess.fit_thread = threading.Thread(target=_worker, daemon=True)
        sess.fit_thread.start()

    return jsonify({"ok": True, "started": True})


@app.route("/api/fit/status", methods=["GET"])
def fit_status():
    sess = _sess()
    since = int(request.args.get("since", 0))
    live_seen = int(request.args.get("live", 0) or 0)
    log_slice = sess.fit_log[since:]
    payload = {
        "running": sess.fit_running,
        "log": log_slice,
        "log_len": len(sess.fit_log),
        "params": [p.to_dict() for p in sess.params],
        "tech_settings": sess.tech_settings,
    }
    if not sess.fit_running and sess.stack is not None:
        payload["stack"] = _stack_for_display(sess.stack)      # the Stack panel shows the fitted thickness
    # Live curves: only while the fit runs (the final state comes from a
    # normal /api/predict) and only when there is a newer best than the
    # client already drew.
    eng = getattr(sess, "fit_engine", None)
    snap = eng._snapshot if (eng is not None and sess.fit_running) else None
    if snap is not None and snap["version"] > live_seen:
        try:
            payload["live"] = {
                "version": snap["version"], "iter": snap["iter"],
                "chi2": _finite(snap["chi2"]), "params": snap["params"],
                "results": _live_results(sess, snap),
            }
        except Exception as exc:          # never break the status poll
            payload["live_error"] = str(exc)
    return jsonify(payload)


def _finite(v):
    v = float(v)
    return v if np.isfinite(v) else None


def _jl(a, scale=1.0):
    """numpy -> JSON list; NaN/inf -> null (bare NaN is invalid JSON and
    would make the browser's poll throw)."""
    a = np.asarray(a, dtype=float) * scale
    return [float(v) if np.isfinite(v) else None for v in a]


def _live_results(sess, snap):
    """Build /api/predict-shaped results from the fit's best snapshot --
    the model arrays the fit already computed, so no extra physics runs.
    Model curves cover the fit range only; the full-range prediction is
    redrawn by /api/predict when the fit ends."""
    out = {}
    for tech, t in snap["techs"].items():
        s = sess.tech_settings.get(tech, {})
        base = {"chi2": _finite(t["chi2"]), "chi2_weighted": t.get("weighted"), "live": True}
        if tech == "SE":
            wl_d, psi_d, _, wl_d2, del_d, _ = sess.exp_data["SE"]
            lo, hi = s.get("fit_wl_min"), s.get("fit_wl_max")
            out[tech] = {**base,
                "wavelength": _jl(t["wl"]),
                "psi": _jl(t["psi"]) if s.get("show_psi", True) else None,
                "delta": _jl(t["delta"]) if s.get("show_delta", True) else None,
                "fit_range": [lo, hi],
                "mse": _finite(np.sqrt(t["chi2"])),
                "data": {"wavelength": _jl(wl_d), "psi": _jl(psi_d),
                         "in_fit": P._range_mask(wl_d, lo, hi).tolist(),
                         "wavelength2": _jl(wl_d2), "delta": _jl(del_d),
                         "in_fit2": P._range_mask(wl_d2, lo, hi).tolist()}}
        elif tech in ("XRR", "NR"):
            Q_d, R_d, _, _ = P.unpack_refl(sess.exp_data[tech])
            lo, hi = s.get("fit_q_min"), s.get("fit_q_max")
            out[tech] = {**base, "Q": _jl(t["x"]), "R": _jl(t["R"]), "fit_range": [lo, hi],
                         "data": {"Q": _jl(Q_d), "R": _jl(R_d),
                                  "in_fit": P._range_mask(Q_d, lo, hi).tolist()}}
        elif tech == "SPR":
            aoi_d, R_d, _ = sess.exp_data[tech]
            lo, hi = s.get("fit_aoi_min"), s.get("fit_aoi_max")
            out[tech] = {**base, "angle": _jl(t["x"]), "R": _jl(t["R"]), "fit_range": [lo, hi],
                         "data": {"angle": _jl(aoi_d), "R": _jl(R_d),
                                  "in_fit": P._range_mask(aoi_d, lo, hi).tolist()}}
        elif tech == "QCM":
            lo, hi = s.get("fit_df_min"), s.get("fit_df_max")
            ovs = {}
            for n, r in t["res"].items():
                entry = {"f_off_kHz": _jl(r["f_off"]),
                         "G_mS": _jl(r["G"], 1e3) if s.get("show_G", True) else None,
                         "B_mS": _jl(r["B"], 1e3) if s.get("show_B", True) else None,
                         "f0_MHz": r["f0"] / 1e6}
                if n in sess.exp_data["QCM"]:
                    f_d, G_d, B_d = sess.exp_data["QCM"][n]
                    df_kHz = (f_d - r["f0"]) * 1e-3
                    entry["data"] = {"f_off_kHz": _jl(df_kHz), "G_mS": _jl(G_d, 1e3),
                                     "B_mS": _jl(B_d, 1e3),
                                     "in_fit": P._range_mask(df_kHz, lo, hi).tolist()}
                ovs[str(n)] = entry
            out[tech] = {**base, "overtones": ovs, "fit_range_kHz": [lo, hi]}
    return out


@app.route("/api/fit/stop", methods=["POST"])
def fit_stop():
    # Cooperative stop is not wired into every optimizer (scipy callbacks
    # vary); we simply mark the flag, the UI reflects best-effort.
    sess = _sess()
    sess.fit_stop_flag = True
    return jsonify({"ok": True})


# ═══════════════════════════════════════════════════════════════════════════
# Export
# ═══════════════════════════════════════════════════════════════════════════

@app.route("/api/model/export", methods=["GET"])
def model_export():
    sess = _sess()
    if sess.stack is None:
        return jsonify({"error": "No model loaded."}), 400
    payload = {
        **_model_meta_for_export(sess),
        "stack": _stack_for_display(sess.stack),
    }
    json_str = json.dumps(payload, indent=2)
    fmt = request.args.get("fmt", "download")
    if fmt == "json":
        # Return as JSON body so the browser's JS can trigger a save-file dialog
        # without a full page navigation (used by the Save Model dialog).
        return jsonify({"ok": True, "json": json_str,
                        "filename": f"{sess.model_meta.get('stack_id') or 'model'}_fitted.json"})
    buf = io.BytesIO(json_str.encode("utf-8"))
    buf.seek(0)
    fname = f"{sess.model_meta.get('stack_id') or 'model'}_fitted.json"
    return send_file(buf, mimetype="application/json", as_attachment=True, download_name=fname)


@app.route("/api/datafed/push_model", methods=["POST"])
def datafed_push_model():
    """Push the current model JSON to DataFed as a new dated child of the
    sample root node. Never overwrites: every push creates a fresh record
    with a datetime-stamped filename so all versions are preserved."""
    sess = _sess()
    sid = session["sid"]
    if sess.stack is None:
        return jsonify({"error": "No model loaded."}), 400
    body = request.get_json(force=True) or {}
    sample_id = (body.get("sample_id") or "").strip()
    if not sample_id:
        return jsonify({"error": "sample_id required"}), 400

    payload = {**_model_meta_for_export(sess), "stack": _stack_for_display(sess.stack)}
    tmp_dir = _sess_upload_dir(sid) / "model_push"
    tmp_dir.mkdir(parents=True, exist_ok=True)

    import datetime as _dt
    ts = _dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    stem = (sess.model_meta.get("stack_id") or "model")
    tmp_path = tmp_dir / f"{stem}_model_{ts}.json"
    tmp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    log = []
    try:
        new_id = DF.push_model_json(sample_id, tmp_path, progress_cb=log.append)
    except DF.DataFedError as exc:
        return jsonify({"error": str(exc), "log": log}), 400
    finally:
        try: tmp_path.unlink()
        except Exception: pass

    return jsonify({"ok": True, "new_id": new_id, "log": log})


# ═══════════════════════════════════════════════════════════════════════════
# DataFed
# ═══════════════════════════════════════════════════════════════════════════

# ═══════════════════════════════════════════════════════════════════════════
# Materials database (read-only snapshot -> modalfit_export -> session)
# ═══════════════════════════════════════════════════════════════════════════

@app.route("/api/about", methods=["GET"])
def about():
    """Which app build and database release this server is using."""
    db = MS.status()
    return jsonify({
        "app_release": APP_RELEASE,
        "app_dir": str(BASE_DIR),
        "data_dir": str(paths.DATA_DIR),
        "database_release": db.get("release"),
        "database_path": db.get("path") or db.get("configured_path"),
        "database_available": db.get("available"),
    })


@app.route("/api/materials/status", methods=["GET"])
def materials_status():
    return jsonify(MS.status())


@app.route("/api/materials/list", methods=["GET"])
def materials_list():
    try:
        return jsonify({"materials": MS.list_materials(request.args.get("q", ""))})
    except MS.MaterialsUnavailable as exc:
        return jsonify({"error": str(exc)}), 503


@app.route("/api/materials/substrates", methods=["GET"])
def materials_substrates():
    return jsonify(MS.substrate_options())


@app.route("/api/materials/variants", methods=["GET"])
def materials_variants():
    name = (request.args.get("name") or "").strip()
    if not name:
        return jsonify({"error": "name required"}), 400
    try:
        return jsonify(MS.variants(name))
    except MS.MaterialsUnavailable as exc:
        return jsonify({"error": str(exc)}), 503
    except MS.MaterialsInputError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/materials/search", methods=["GET"])
def materials_search():
    """Name or formula search for the model builder's picker. Each result
    is labelled 'Name - Formula' and carries its per-technique tags."""
    try:
        return jsonify(MS.search_materials(request.args.get("q", ""),
                                           limit=request.args.get("limit", 50)))
    except MS.MaterialsUnavailable as exc:
        return jsonify({"error": str(exc)}), 503
    except (TypeError, ValueError):
        return jsonify({"error": "limit must be an integer"}), 400


@app.route("/api/materials/layer", methods=["POST"])
def materials_layer():
    """One material -> one layer, in one reply: the layer, the flat list
    of datasets to switch between, completeness per technique, the
    database's flags, notes, and per-property provenance.

    Body: {material_id | name, dataset_label?, role?, label?,
           thickness_a?, roughness_a?, ...}
    Does not touch the session -- the builder decides what to keep."""
    body = request.get_json(force=True, silent=True) or {}
    try:
        return jsonify(MS.material_layer(body))
    except MS.MaterialsUnavailable as exc:
        return jsonify({"error": str(exc)}), 503
    except MS.MaterialsInputError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/materials/substrate_picker", methods=["GET"])
def materials_substrate_picker():
    """Common substrates for the top of the substrate picker: ModalFit's
    substrate library, then common database materials."""
    return jsonify(MS.substrate_picker_options())


@app.route("/api/materials/build_stack", methods=["POST"])
def materials_build_stack():
    """Build a slab model from the materials database and load it, exactly
    as if it had been uploaded. The exported JSON + CSVs are kept in the
    session directory for reference; the loaded model has its n,k inlined."""
    sess = _sess()
    sid = session["sid"]
    body = request.get_json(force=True) or {}
    out_dir = _sess_upload_dir(sid) / "materials" / uuid.uuid4().hex[:12]
    try:
        stack, log = MS.build_stack(body, out_dir)
    except MS.MaterialsUnavailable as exc:
        return jsonify({"error": str(exc)}), 503
    except MS.MaterialsInputError as exc:
        shutil.rmtree(out_dir, ignore_errors=True)
        return jsonify({"error": str(exc)}), 400
    try:
        log += _apply_model_payload(sess, stack, filename="materials database",
                                    json_dir=out_dir)
    except Exception as exc:
        return jsonify({"error": f"Built stack could not be loaded: {exc}"}), 500
    return jsonify(_model_state_payload(sess, log))


@app.route("/api/datafed/available", methods=["GET"])
def datafed_available():
    return jsonify({"available": DF.is_available()})


@app.route("/api/datafed/scan", methods=["POST"])
def datafed_scan():
    body = request.get_json(force=True) or {}
    sample_id = (body.get("sample_id") or "").strip()
    if not sample_id:
        return jsonify({"error": "sample_id required"}), 400
    try:
        tree = DF.scan_sample(sample_id)
    except DF.DataFedError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"ok": True, "tree": tree})


@app.route("/api/datafed/pull", methods=["POST"])
def datafed_pull():
    sess = _sess()
    sid = session["sid"]
    body = request.get_json(force=True) or {}
    sample_id = (body.get("sample_id") or "").strip()
    techniques = body.get("techniques")  # optional list
    if not sample_id:
        return jsonify({"error": "sample_id required"}), 400

    out_dir = _sess_upload_dir(sid) / "datafed" / sample_id.replace("/", "_")
    log = []
    try:
        result = DF.pull_sample(sample_id, out_dir,
                                technique_filter=techniques, progress_cb=log.append)
    except DF.DataFedError as exc:
        return jsonify({"error": str(exc), "log": log}), 400

    # Auto-load each pulled technique's data into the session, mirroring
    # the manual /api/data/upload flow (including XRR wavelength auto-fill).
    loaded = {}
    for tech, paths in result.items():
        if not paths:
            continue
        try:
            loaded[tech] = _load_technique_file_into_session(sess, tech, paths)
        except Exception as exc:
            log.append(f"[ERROR] loading {tech} into session: {exc}")

    return jsonify({
        "ok": True,
        "pulled": {t: [str(p.name) for p in paths] for t, paths in result.items()},
        "loaded": loaded,
        "tech_active": sess.tech_active,
        "tech_settings": sess.tech_settings,
        "log": log,
    })


@app.route("/api/datafed/fetch", methods=["POST"])
def datafed_fetch():
    """
    One-shot DataFed action: scan the sample tree AND immediately pull +
    load every linked SE/XRR/QCM/NR experiment, in a single request. This
    is what the UI calls for "Fetch sample" -- the user never has to scan,
    review, and then separately click pull; entering a Sample ID and
    submitting is the whole interaction.
    """
    sess = _sess()
    sid = session["sid"]
    body = request.get_json(force=True) or {}
    sample_id = (body.get("sample_id") or "").strip()
    if not sample_id:
        return jsonify({"error": "sample_id required"}), 400

    try:
        tree = DF.scan_sample(sample_id)
    except DF.DataFedError as exc:
        return jsonify({"error": str(exc)}), 400

    wanted = sorted({e.get("technique") for e in tree["experiments"]
                     if e.get("technique") in TECHNIQUES})

    out_dir = _sess_upload_dir(sid) / "datafed" / sample_id.replace("/", "_")
    log = []

    # ── Auto-pull model JSON from root node ──────────────────────────────
    # Scan the sample root for .json files (not under any experiment node)
    # and load the most recent one as the current slab model.
    model_loaded = False
    try:
        model_rec = DF.find_model_json(sample_id)
        if model_rec:
            log.append(f"Found model JSON on root: {model_rec['name']} ({model_rec['id']})")
            model_dir = out_dir / "model"
            model_path = DF.pull_model_json(model_rec["id"], model_dir)
            log.append(f"Downloaded model JSON: {model_path.name}")
            with open(model_path, "r", encoding="utf-8") as fh:
                model_payload = json.load(fh)
            log += _apply_model_payload(sess, model_payload,
                                        filename=model_path.name, json_dir=model_path.parent)
            model_loaded = True
            log.append("Model loaded into session.")
        else:
            log.append("No model JSON found on sample root node.")
    except DF.DataFedError as exc:
        log.append(f"[WARN] Model JSON pull failed: {exc}")
    except Exception as exc:
        log.append(f"[WARN] Could not load model JSON: {exc}")

    # ── Pull experiment data ─────────────────────────────────────────────
    if not wanted:
        return jsonify({
            "ok": True, "tree": tree, "pulled": {}, "loaded": {},
            "model_loaded": model_loaded,
            "model_state": (_model_state_payload(sess) if model_loaded else None),
            "log": log + ["No SE/XRR/QCM/NR experiments found under this sample."],
        })

    try:
        result = DF.pull_sample(sample_id, out_dir,
                                technique_filter=wanted, progress_cb=log.append)
    except DF.DataFedError as exc:
        return jsonify({"error": str(exc), "tree": tree, "log": log}), 400

    loaded = {}
    for tech, paths in result.items():
        if not paths:
            continue
        try:
            loaded[tech] = _load_technique_file_into_session(sess, tech, paths)
        except Exception as exc:
            log.append(f"[ERROR] loading {tech} into session: {exc}")

    return jsonify({
        "ok": True,
        "tree": tree,
        "pulled": {t: [str(p.name) for p in paths] for t, paths in result.items()},
        "loaded": loaded,
        "model_loaded": model_loaded,
        "model_state": (_model_state_payload(sess) if model_loaded else None),
        "tech_active": sess.tech_active,
        "tech_settings": sess.tech_settings,
        "log": log,
    })


@app.route("/api/datafed/qr_decode", methods=["POST"])
def datafed_qr_decode():
    """Decode a QR code image (uploaded from a phone/scanner) into a sample ID string."""
    f = request.files.get("file")
    if f is None:
        return jsonify({"error": "No file uploaded"}), 400
    try:
        from PIL import Image
    except ImportError:
        return jsonify({"error": "Pillow not installed on server."}), 500
    try:
        import cv2
        import numpy as _np
        img = Image.open(f.stream).convert("RGB")
        arr = _np.array(img)
        detector = cv2.QRCodeDetector()
        data, points, _ = detector.detectAndDecode(arr)
        if not data:
            return jsonify({"error": "No QR code detected in image."}), 400
        return jsonify({"ok": True, "sample_id": data})
    except ImportError:
        return jsonify({"error": "opencv-python not installed on server; "
                                  "type the Sample ID manually instead."}), 500
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400


# ═══════════════════════════════════════════════════════════════════════════
# AI assistant (agent_core: Ollama + MultiMULES/ModalFit tools)
# ═══════════════════════════════════════════════════════════════════════════

_agent_error = None


def _agent_module(name="agent_core.web"):
    """agent_core sits beside server.py when deployed, one level up locally.
    Imported on first use so ModalFit runs without it."""
    global _agent_error
    try:
        import importlib
        import sys
        for d in (BASE_DIR, BASE_DIR.parent):
            if (d / "agent_core").is_dir() and str(d) not in sys.path:
                sys.path.append(str(d))
                break
        return importlib.import_module(name)
    except Exception as exc:                 # missing openai/pyserial/multimules
        _agent_error = f"{type(exc).__name__}: {exc}"
        return None


@app.route("/api/chat", methods=["POST"])
def chat():
    """Streams NDJSON events: {"type": "text"|"tool_call"|"tool_result"|"error", ...}.
    Body: {"messages": [{"role": "user"|"assistant", "content": str}, ...], "model"?: str}"""
    W = _agent_module()
    if W is None:
        return jsonify({"error": f"AI assistant unavailable: {_agent_error}"}), 503
    why = _agent_module("agent_core.guard").refuse(request)       # the assistant can reach the instruments
    if why:
        return jsonify({"error": why}), 403
    try:
        history, model = W.parse_chat(request.get_json(silent=True) or {})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return Response(W.ndjson_events(history, model), mimetype="application/x-ndjson",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.route("/api/expert", methods=["POST"])
def expert():
    """Cited answers from indexed documents; no tools. NDJSON: {"type": "stage"|"expert"|"error", ...}.
    Body: {"question": str, "model"?: str, "request"?: {...}, "inputs"?: {...}}"""
    W = _agent_module("agent_core.expert.web")
    if W is None:
        return jsonify({"error": f"Expert mode unavailable: {_agent_error}"}), 503
    why = _agent_module("agent_core.guard").refuse(request)
    if why:
        return jsonify({"error": why}), 403
    try:
        args = W.parse(request.get_json(silent=True))     # JSON content type only: no cross-site form posts
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return Response(W.events(args), mimetype="application/x-ndjson",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.route("/api/expert/view.js")
def expert_view():
    W = _agent_module("agent_core.expert.web")
    return send_file(W.VIEW_JS) if W else ("", 503)


def _open_browser(url, delay=1.0):
    """Open the user's default browser to the app URL shortly after the
    server starts listening, mirroring refl1d's launch behavior. Runs in a
    background thread so it never blocks server startup."""
    import time
    import webbrowser

    def _go():
        time.sleep(delay)
        try:
            webbrowser.open(url)
        except Exception:
            pass  # headless / no display available -- just skip silently

    threading.Thread(target=_go, daemon=True).start()


if __name__ == "__main__":
    HOST = os.environ.get("MODALFIT_HOST", "127.0.0.1")
    PORT = int(os.environ.get("MODALFIT_PORT", "5000"))
    NO_BROWSER = os.environ.get("MODALFIT_NO_BROWSER", "").lower() in ("1", "true", "yes")
    # The Werkzeug debugger is an interactive Python console in the
    # browser: never on by default when other machines can reach us.
    _local = HOST in ("127.0.0.1", "localhost", "::1")
    DEBUG = os.environ.get("MODALFIT_DEBUG", "1" if _local else "0").lower() in ("1", "true", "yes")

    db = MS.status()
    print(f"ModalFit {APP_RELEASE}  (code: {BASE_DIR})")
    print(f"  data:     {paths.DATA_DIR}")
    print(f"  database: " + (f"{db['release']}  ({db['path']})" if db.get("available")
                             else f"unavailable -- {db.get('reason')}"))

    if not NO_BROWSER:
        # Always point the browser at localhost regardless of HOST (which
        # may be 0.0.0.0 to also accept LAN connections), since 0.0.0.0
        # isn't itself a browsable address.
        browser_host = "127.0.0.1" if HOST in ("0.0.0.0", "") else HOST
        _open_browser(f"http://{browser_host}:{PORT}/")

    app.run(host=HOST, port=PORT, debug=DEBUG, use_reloader=False)