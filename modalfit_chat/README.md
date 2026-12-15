# ModalFit

A web application for model prediction and refinement across five
characterization techniques on a shared slab-model description of a sample:

- **SE** — Spectroscopic Ellipsometry
- **SPR** — Surface Plasmon Resonance
- **QCM** — Quartz Crystal Microbalance
- **XRR** — X-ray Reflectometry
- **NR** — Neutron Reflectometry

You can load a slab model (JSON, produced by `slab_model_builder.py`), swap in
a standard substrate (Si wafer, QCM sensor variants, Au-coated fused silica)
without disturbing your deposited film layers, overlay experimental data, see
live chi-squared, toggle which parameters are free, and refine a single
technique or co-refine any subset of them together with a choice of five
optimization algorithms. A DataFed integration lets you pull all
technique-tagged experiment data for a sample by Sample ID (typed or scanned
from a QR code).

### Physics backends

Each technique's forward model is delegated to a purpose-built package,
rather than reimplemented from scratch:

| Technique | Package | What it computes |
|---|---|---|
| **SE** | [`refellips`](https://github.com/refnx/refellips) | Ψ/Δ from a multilayer optical-dispersion stack (transfer-matrix ellipsometry), same modeling family as `refnx`. |
| **SPR** | [`PyMoosh`](https://github.com/AnMoreau/PyMoosh) | R(angle) via a rigorous scattering-matrix electromagnetic solver, used here in a Kretschmann prism-coupling geometry. |
| **QCM** | none — implemented directly in `physics.py` | Butterworth-Van Dyke / small-load-approximation acoustic multilayer model (Δf, ΔΓ per overtone) built from `numpy`/`scipy` directly; there isn't an off-the-shelf Python QCM package this app depends on. |
| **XRR** | [`refnx`](https://github.com/refnx/refnx) | R(Q) via the Abelès/Parratt matrix method, with optional footprint correction (`ReflectModelTL`) when available. |
| **NR** | [`refnx`](https://github.com/refnx/refnx) | Same reflectometry engine as XRR (X-ray and neutron reflectivity share the same matrix-method physics; the difference is SLD source and Q-range conventions), including optional `MaterialSLD` composition-derived SLD. |

Two more packages sit underneath the app rather than any one technique:

- [`scipy.optimize`](https://docs.scipy.org/doc/scipy/reference/optimize.html)
  supplies four of the five refinement algorithms (`L-BFGS-B`,
  `Nelder-Mead`, `Differential Evolution`, `Basin-Hopping`); the fifth,
  `DREAM (emcee)`, uses [`emcee`](https://emcee.readthedocs.io/) for MCMC
  sampling, with [`corner`](https://corner.readthedocs.io/) available for
  posterior corner plots.
- [`periodictable`](https://periodictable.readthedocs.io/) resolves chemical
  formulas (via each layer's `molecular.formula`) to X-ray/neutron SLD when a
  model uses composition-derived SLD instead of a manually entered value.

`refnx`/`refellips` and `PyMoosh` are required for any XRR/NR/SE and SPR
prediction respectively — QCM has no such dependency and works with just
`numpy`/`scipy`. `emcee`/`corner` are only needed for the "DREAM (emcee)"
optimizer, and `periodictable` only when a model leans on composition-derived
SLD rather than manually entered SLD values.

---

## 1. Install

```bash
cd modalfit
pip install -r requirements.txt
```

`refnx`, `refellips`, and `PyMoosh` are required for every prediction. `emcee`/`corner` are only
needed for the "DREAM (emcee)" optimizer. `datafed` is only needed for the
DataFed panel. `opencv-python`/`Pillow` are only needed for the "Scan QR"
button — without them you can still type a Sample ID by hand.

## 2. Run

ModalFit lives entirely under `~/modalfit` (override with `MODALFIT_ROOT`).
Releases are named by date; a second release on the same day gets `.2`:

```
~/modalfit/
  app/releases/2026-09-22/          builds (server.py at the top of each)
  app/releases/current -> <date>    the stable build -- what `modalfit` runs
  database/releases/2026-09-22/     materials-db snapshots (one .db each)
  database/releases/current         the stable database -- found automatically
  data/                             uploads, DataFed pulls, session secret
  pyproject.toml, uv.lock, .venv/   Python environment (uv)
  modalfit.conf                     settings (see modalfit.conf.example)
  modalfit.sh                       installed launcher
```

Nothing is ever written into a release directory, so builds and database
snapshots can be swapped freely and user data survives every swap.

Install the command once (from any build):

```bash
bash ~/modalfit/app/releases/current/modalfit.sh install
```

This puts `alias modalfit='bash ~/modalfit/modalfit.sh'` in
`~/.bash_aliases` (or `~/.bashrc` / `~/.zshrc`), commenting out an older
hand-written `modalfit` alias (a backup is kept). Then:

```bash
modalfit                          # start the stable build
modalfit --release 2026-09-25     # try a build without promoting it
modalfit --lan                    # accept connections from other machines
modalfit status                   # build, database, data dir, Python env, port
modalfit releases                 # builds and database releases (* = current)
modalfit add-build build.zip      # install as releases/<today>; carries over files it lacks
modalfit use 2026-09-25           # promote a build (restart to take effect)
modalfit use-db 2026-09-22        # promote a database release (live, no restart)
modalfit publish-db /path/to/live.db --with-csvs   # new database release, dated today
```

Python: with `~/modalfit/pyproject.toml` the launcher runs
`uv run --project ~/modalfit` (synced from `uv.lock`) and warns when a build
needs a package the project lacks; otherwise it keeps `~/modalfit/.venv` in
step with the build's `requirements.txt` (with uv if installed, else pip).
Every build ships a default page (`templates/index.default.html`, plus the
slab builder and logo in `static/`); a site-specific `templates/index.html`
takes precedence when present, and `add-build` carries yours forward from
existing builds (or from `--from DIR`). The launcher refuses to promote or
start a build with no page at all, refuses a second copy on a busy port, and generates
a persistent session secret for `--lan`. The Werkzeug debugger is only
enabled for localhost (`MODALFIT_DEBUG` overrides).

Without the launcher:

```bash
python server.py
```

This starts the server **and automatically opens your default browser** to
the app (like `refl1d`'s launcher) — there's nothing to click or copy/paste.
If you don't want that (e.g. running headless on a remote lab machine you
access another way), set `MODALFIT_NO_BROWSER=1`. A few environment
variables control startup:

| Variable | Default | Purpose |
|---|---|---|
| `MODALFIT_HOST` | `127.0.0.1` | Bind address. Set to `0.0.0.0` to also accept connections from other machines on your lab network. |
| `MODALFIT_PORT` | `5000` | Port. |
| `MODALFIT_NO_BROWSER` | unset | Set to `1` to skip the automatic browser launch. |
| `MODALFIT_SECRET` | dev default | Flask session secret — set this to a real random value for any shared deployment. |
| `MODALFIT_ROOT` | `~/modalfit` | Root of builds, databases, data and venv. |
| `MODALFIT_DATA_DIR` | `~/modalfit/data` | Uploads, DataFed pulls, session secret. |
| `MODALFIT_DB_ROOT` | `~/modalfit/database` | Materials-db releases (`releases/current` is used). |
| `MODALFIT_USE_UV` | `1` | `0` = never use uv, even if installed. |
| `MODALFIT_MATERIALS_DB` | unset | One explicit `.db` file instead of `database/releases/current`. |
| `MODALFIT_MATERIALS_ENRICH_DIR` | the database's directory | Where the optional mp_id enrichment CSVs live. |
| `MODALFIT_DEBUG` | on for localhost only | Werkzeug debugger. |


The dev server in `server.py` is for local / lab-network use; for a shared
multi-user deployment, put it behind a real WSGI server (gunicorn/uWSGI) and
a reverse proxy instead.

## 3. DataFed setup (one-time, server-side)

The DataFed panel calls the `datafed` Python package on the server. Before it
will work, run DataFed's own one-time setup on the machine running
`server.py` (this writes local credentials/keys under `~/.datafed/`):

```bash
globus login
globus ep default set [UUID]
datafed setup
```

If this hasn't been done, the app degrades gracefully: `/api/datafed/available`
reports `false`, and the DataFed modal shows a clear message instead of
failing. The DataFed scan/pull logic assumes the tree shape:

```
Sample (root)
  └─ Experiment            metadata: {"instrument": "SE" | "XRR" | "QCM" | "SPR" | "NR"}
       └─ Data file(s)
```

**The DataFed panel is single-action.** Type or QR-scan a Sample ID and hit
"Fetch sample" (or just press Enter) — the app scans the sample's experiment
tree, identifies every linked SE/XRR/QCM/NR experiment by its `instrument`
metadata, pulls all of their data, and loads it straight into the fitter in
one request. There's no separate "select experiments, then click pull" step;
the experiment list shown is a live status readout (queued → fetching →
loaded) of what's already happening, not a form you need to act on again.
NXS/HDF5 containers are automatically unwrapped to the original instrument
file if DataFed stored them that way.

---

## 3b. Materials database (one-time, server-side)

The **Materials DB…** button builds a slab model directly from the
materials-db SQLite database: pick materials (by name or formula), their
phase/optical dataset, thicknesses and roughnesses, and a substrate; the
model loads exactly as if it had been uploaded. The conversion is done by
`modalfit_export.py`, vendored **unchanged**; `materials_service.py` wraps
it.

ModalFit never opens the live database. Publish an immutable snapshot:

```bash
modalfit publish-db /path/to/materials_oxide_test.db --with-csvs --keep 5
# -> ~/modalfit/database/releases/<date>/..., releases/current -> <date>
```

ModalFit uses the single `.db` in `~/modalfit/database/releases/current/`
with no configuration. The publish step snapshots with `VACUUM INTO`
(consistent even while the source is being written, single file, no WAL),
runs `integrity_check`, a schema check and an export smoke test, writes
`SHA256SUMS`, marks the files read-only and swaps `current` atomically
(`--no-promote` to stage a release; `modalfit use-db <date>` to promote or
roll back). The server resolves `current` on every request and opens the
file `mode=ro&immutable=1`, so promotions take effect without a restart.
If there is no database, the panel is disabled with the reason.

What the loaded model gets, beyond what the exporter writes:

- **Tabulated n,k is inlined** into the model JSON, so it survives
  `Export`, DataFed push, and re-load without the sidecar CSVs.
- **Density feeds XRR, NR and QCM.** The DB density (g/cm³) is mapped to
  `viscoelastic.density` (kg/m³), which is what the QCM model and the fit
  table read — without this, QCM used its 1200 kg/m³ default.
- **Verified densities are locked**: shown greyed out, never varied by a fit
  or by "All". Bulk-approximation densities (e.g. elemental films) are free
  within the exporter's asymmetric 70–102 % bounds.
- **Provenance** (release, SHA-256, exporter version) is kept in the model
  and in every export.

Substrates can come from the database or from ModalFit's own substrate
library (Si with native oxide, bare Si, BK7, fused silica, Au/Cr/BK7, AT-cut
quartz; constant n,k). The library is the default when the database has no
`Silicon`. For materials with several optical axes (o/e-ray, α/β/γ) the
phase menu lists each axis; the layer is modeled isotropically with the
chosen one.

Models made with the exporter's CLI can be uploaded as a **.zip** of the
JSON plus its CSVs through the normal "Load model…" button.

## 4. Slab model JSON

Models are produced by `slab_model_builder.py` (not included in this
package — see your existing tooling) and follow this shape:

```jsonc
{
  "stack_id": "20260101_mysample_v1",
  "sample_id": "mysample",
  "stack": [
    {"role": "ambient", "label": "air", ...},
    {"role": "layer", "label": "film_1", ...},
    {"role": "layer", "label": "film_2", ...},
    {"role": "substrate", "label": "silicon", ...}
  ]
}
```

Each entry carries the per-technique blocks the physics engine reads:
`structural` (thickness/roughness, each `{value, min, max}`), `optical`
(dispersion model + params, for SE), `xray`/`neutron` (SLD real/imag, for
XRR/NR), `viscoelastic` (density/modulus/viscosity, for QCM, and density is
shared with XRR/NR via `molecular.density` for `MaterialSLD`), and
`molecular` (chemical formula + density, lets XRR/NR derive SLD directly from
composition instead of a manually entered SLD value).

`min`/`max` on each parameter become that parameter's fit bounds; the value
becomes the starting point. Uploading a model via "Load model…" parses this
file and immediately extracts every fittable parameter into the right-hand
parameter table.

## 5. Substrate library

`app/substrates/library.json` is the local store of standard substrate
"undersides" that can be swapped onto any model without touching your
deposited film layers. Bundled:

| Key | Description |
|---|---|
| `silicon` | Si(100) wafer + thin native oxide |
| `qcm_sensor_CrAu` | AT-cut quartz, Cr (50 Å) / Au (500 Å) electrode |
| `qcm_sensor_TiAu` | AT-cut quartz, Ti (50 Å) / Au (500 Å) electrode |
| `qcm_sensor_CrAuSiO2` | as CrAu, + sputtered SiO₂ (500 Å) overlayer |
| `qcm_sensor_TiAuSiO2` | as TiAu, + sputtered SiO₂ (500 Å) overlayer |
| `gold_coated_fused_silica` | Au/Cr on fused silica (SPR-style coverslip; usable today for SE/XRR reference, will back the future PyMoosh SPR model) |

Quartz is treated as the semi-infinite bottom layer with ρ = 2.65 g/cm³ and
acoustic impedance Z = 8.80×10⁶ kg/m²/s, per the standard AT-cut convention.
"Apply substrate" replaces everything from the model's substrate boundary
down, and re-stacks your existing film layers on top — so the same deposited
film can be quickly evaluated as if it were measured on a Si wafer (NR), a
QCM sensor (QCM), or a Au-coated coverslip (SE/XRR reference) without
rebuilding the whole model each time.

⚠️ **Optical constants for Si/Au/Cr/Ti are placeholders**, not digitized
literature values — see `app/substrates/nk_data/README.md`. They make SE
predictions render out of the box, but should be swapped for real reference
data (from literature or your own measured n,k) before any SE fit
result from these substrates is treated as final.

## 6. Workflow

The app opens to a usable base screen with nothing loaded — there is no
required first step. Loading a model and loading experimental data are both
optional and can happen in any order, including not at all (e.g. you can
open the app just to browse the substrate library). A typical session looks
like:

1. **Load a model** — upload a slab-model JSON (or a .zip of JSON + n,k
   CSVs), or build one with **Materials DB…**. (Optional, but most other
   panels are inert until one is loaded, since there's no stack to predict
   from yet.)
2. **(optional) Apply substrate** — pick a standard substrate; your deposited
   film layers are preserved.
3. **Enable technique(s)** — toggle SE/XRR/QCM/NR on in the left rail. Each
   becomes a card in the center plot grid showing the model prediction.
4. **(optional) Load experimental data** per technique ("Load data…" on that
   technique's card) — predictions render from the model alone without it.
   Supported formats:
   - SE: JA Woollam VASE `.dat`, or raw CompleteEASE `.SE` / `.iSE`
     (decoded by `ce_convert.py`; the angle of incidence is taken from the
     file; for in-situ `.iSE` choose the time point, default = last
     spectrum; the CompleteEASE-format `.dat` it was converted to can be
     downloaded from the SE card)
   - XRR: Rigaku `.ras` or `.rasx` (one 2θ/ω scan; axis, units and wavelength must be recorded in the file), or generic whitespace/comma `Q R [dR]` text
   - QCM: IMES per-overtone CSVs (filenames ending `n1`, `n3`, …), or a
     single `frequency,Rs,Xs` CSV
   - NR: generic whitespace/comma `Q R [dR]` text
   Once loaded, the plot overlays data vs. model and chi-squared appears on
   the card and in the technique list.
5. **Toggle parameters** to vary in the right-hand parameter table (checkbox
   per parameter), and edit bounds inline if needed. "All" / "None" buttons
   bulk-toggle.
6. **(optional) Set co-refine weights** — the left-rail sliders set each
   active technique's relative contribution to the combined objective when
   refining more than one at once.
7. **Pick an algorithm and run refinement.** Available: `L-BFGS-B`,
   `Nelder-Mead`, `Differential Evolution`, `Basin-Hopping`,
   `DREAM (emcee)` (MCMC; exposes walker/step count). Fitting runs in a
   background thread; the log streams live and the parameter table /
   stack diagram update when it finishes.
8. **Export** the fitted model back to JSON at any point.

Refining is scoped to whichever techniques are both *active* (toggled on)
and have *data loaded* — so "refine SE alone," "co-refine XRR+NR," or
"co-refine all four" are all just a matter of which technique toggles and
data uploads are currently in place.

---

## 7. Project layout

```
app/
  server.py                 Flask app — all HTTP routes
  physics.py                 Forward models (SE/XRR/NR/QCM), chi-squared,
                              parameter extraction, FitEngine (5 optimizers),
                              substrate-apply logic
  loaders.py                  Experimental data file parsers
  datafed_integration.py      DataFed sample-tree scan / pull / NXS unwrap
  materials_service.py        Materials-db snapshot access + exporter wrapper + adapter
  modalfit_export.py           materials-db -> slab-model exporter (vendored, unchanged)
  ce_convert.py                CompleteEASE .SE/.iSE decoder (vendored)
  session_store.py            In-memory per-session state
  substrates/
    library.json               Substrate property library
    nk_data/                    Bundled placeholder optical constants
  templates/index.html        Single-page UI shell
  static/css/style.css        Design system
  static/js/app.js             Frontend logic (vanilla JS, no build step)
  static/js/materials_db.js    Materials DB panel (loaded by app.js)
tools/
  publish_materials_db.py      Snapshot + verify + publish a materials-db release
modalfit.sh                    `modalfit` launcher / alias installer
modalfit.conf.example          Launcher settings template
examples/
  example_PS_film_slab_model.json     A minimal model to try the app with
  example_synthetic_xrr_data.txt       Matching synthetic XRR data
uploads/                       Per-session uploaded files (runtime, gitignored)
requirements.txt
```

## 8. Notes on scope / known limitations

- **SPR does not currently apply layer roughness.** XRR/NR use Nevot-Croce
  roughness factors; the SPR/PyMoosh path does not, so roughness values set
  on a model's layers have no effect on SPR predictions today.
- **XRR/NR do not apply any angular-resolution (constant-dθ) smearing.**
  The underlying `refnx` model is constructed with `dq=0.0` (or, with the
  footprint-aware model, only beam-footprint intensity normalization is
  applied — a different effect from resolution smearing). Data loaders also
  don't read a dQ/dθ column even if one is present in a file. Fit results
  will show sharper features (e.g. Kiessig fringe contrast) than a real
  finite-divergence instrument would measure.
- **CompleteEASE multi-angle `.SE` files are rejected**, not guessed at:
  their record order has not been verified against a CompleteEASE export yet.
- **One optical axis per layer.** For anisotropic materials from the
  database, pick the axis in the phase dropdown; otherwise the exporter
  picks one (isotropic → o-ray → first axis) and says so in the load log.
- **Library substrates are constant-n,k placeholders**; BK7 is modeled as
  SiO₂ at BK7's density for X-ray/neutron SLDs.
- **The database has no viscoelastic moduli.** QCM layers built from it get
  density but not G′/G″/η; add those if the film is not rigid.
- **Session state is in-process memory**, keyed by a browser cookie — fine
  for a small lab/team tool on one machine, not a multi-worker production
  deployment. For that, move `session_store.py`'s state to Redis or a
  database and run behind a real WSGI server.
