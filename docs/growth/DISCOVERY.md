# Growth extension: discovery (2026-12-18)

Question the extension must answer for a grower:

> For this target film structure, what growth conditions have actually worked in a comparable context, how was success
> measured, and what is missing before I can apply the evidence to my system?

FOM chain: **process → realized structure → measured property → function**. Growth feasibility (the first two links) is
kept apart from the application FOM (the last link). Calculated compatibility, a literature precedent or a good fit
is not proof that a recipe will work on another instrument.

Discovery only. Nothing in source, tests, databases or dependencies was changed to write this. Inspected:
`~/cnms-agent` (agent, ModalFit, Expert mode; not a git repository) and `~/Desktop/OX` (`universe/growth.py`,
`materials_universe.db`, the Stage 7 FOM code). OX has no `docs/` directory, so this file lives here.

Status words used below:
- **tested**: implemented, and a test in this checkout exercises the behaviour.
- **unverified**: implemented, but no test or reproducible artifact here exercises the claimed behaviour.
- **not found**: no code here.

---

## 1. Repository evidence

### 1.1 Capabilities

| Capability | Where | Status | Evidence and limits |
|---|---|---|---|
| CompleteEASE .SE/.iSE reader | `modalfit_chat/ce_convert.py:106 read_ce` | unverified | No test in `tests/` imports it. Single-angle only: multi-angle files raise `CeFormatError` (line 133). Returns `kind`, `header`, `wavelength`, `angles`, `time`, `data`, `dynamic`. |
| In situ thickness tracker | OX `universe/growth.py:59 track`, `:97 track_file` | tested on synthetic data only | `growth.py:109 selftest` (run today: "thickness within 0.12 A; misfit 0.08 deg good film, 1.11 deg 15% less dense"). It is a script self-test, not part of any test suite. One layer, no roughness, first angle only. |
| Time-unit guess (minutes vs seconds) | `growth.py:91 time_unit` | tested (selftest asserts) | Heuristic: time gaps smaller than `AcqTime` are taken as minutes. |
| Film void fraction (Bruggeman film + void) | `growth.py:53 with_voids` | tested on synthetic data only | This is film density, **not** a surface-roughness EMA layer. |
| Agent tool for in situ growth | `agent_core/tools.py:633 track_insitu_growth` | unverified on real data | `tests/test_agent.py:189-195` covers error paths only. The glob in line 192 is non-recursive (`~/*.SE`), so no real file is ever read. |
| Misfit-rise event | `tools.py:613 _misfit_rise` | tested (`test_agent.py:184`) | Synthetic lists only. The 1° threshold has never been calibrated on a real growth. |
| Measured optical datasets | OX `materials_universe.db`: `optical_pages`, `optical_nk` | tested (`test_agent.py:176` via `search_calculated_db`) | Keying problems: see 1.4. |
| Calculated records (MP, Alexandria, GNoME, JARVIS) | `tools.py:555 search_calculated_db` | tested | DFT values, labelled as calculated in the answer. |
| Synthetic fit and physics audit | `agent_core/pipeline.py:365 run_verified_fit_pipeline` | tested (`tests/test_pipeline.py`, 14 checks) | Synthetic forward-and-recover only. It proves the model and solver agree with themselves, not growth evidence. |
| Expert answers with source provenance | `agent_core/expert/workflow.py:585 cite`, `ingest.py:33` | tested (`tests/test_expert.py`, 223 tests) | 51 indexed sources: SE, XRR, NR, QCM documents and ModalFit code. **None about growth.** |
| Evidence request / NOT_SCORED pattern | OX `src/oxidedb/analysis/stage7b.py:380 evidence_request`; `stage7a.py:257 fom_status` | tested in OX | Reusable as-is for "missing evidence" and for keeping the application FOM unscored. |
| DataFed sample records | `modalfit_chat/datafed_integration.py:68 scan_sample`, `:206 push_model_json` | unverified here | Stores ModalFit model JSON per sample ID. A possible home for raw files; not used for growth. |
| Run, sample or recipe records (setpoints, logs, outcomes) | (none) | not found | No schema, table or file format anywhere. |
| Growth expert (`ask_growth`) and growth documents | (none) | not found | No PLD, MBE, epitaxy or nitride-growth source in the expert index. |
| PLD pulse log, MBE flux/BEP log, RHEED, XRD, Raman, AFM readers | (none) | not found | |
| Strain and critical-thickness planner (Matthews–Blakeslee, CTE) | (none) | not found | |
| Growth presets ("AlN on Si(111) at 800 °C") | (none) | not found | |

### 1.2 Fixtures and raw data

- **No .SE or .iSE file exists in either repository.** No `tests/fixtures` directory exists.
- One real file on this machine, outside both repos and uploaded through ModalFit:
  `~/modalfit/data/uploads/4adf1a10471e4af381de0d11e0bbf7e0/SE/Calibration-65_10s.SE`, plus an identical copy in
  another upload. It is **static** (one spectrum, 65°, 209.7–1691.8 nm, 702 wavelengths). Its header holds only
  `EllipsometerType`, `CompleteEASE 3.28` and `AcqTime 9.987`, with **no sample identity, material or process**.
- The diamond-on-Si growth files (Cardiff, doi 10.17035/d.2022.0221979270) named in `universe/GUIDE.md` are **not on
  this machine**.
- No XRR file supports the GUIDE's "XRR gives about 600 Å" for the calibration scan.
- No PLD or MBE log, and no RHEED, XRD, Raman or AFM file.

### 1.3 What the in situ fitter actually outputs

Per spectrum, `growth.track` returns `time_s, thickness_A, misfit_deg, void_fraction`. `misfit_deg` is the RMS of the
Ψ and Δ residuals together, in degrees. `void_fraction` is 0 unless `--voids` is given. `growth.py` writes these
columns to CSV (`growth.py:171`).

The agent tool (`tools.py:633`) adds four things:
- **`growth_rate_A_per_s`:** one straight-line slope over *all* fitted spectra. It includes any nucleation delay or
  pre-growth period, so it is not a growth-rate trajectory.
- **`misfit_rose_above_1deg_at_s`.**
- **Subsampling:** at most about 40 spectra. When it subsamples, `step_max` goes from 50 to 200 Å, which makes a jump
  to another interference order more likely. This has not been tested.
- **8 sample rows and a time-unit note.**

Not output anywhere: thickness uncertainty, fit convergence status, which optical datasets and code version were used,
a hash of the raw file, or the substrate temperature.

### 1.4 How optical datasets are keyed by temperature and context

`optical_pages(page, formula, form, temperature_C, wavelength_min_nm, wavelength_max_nm, maybe_calculated, divider,
comments, conditions_json, reference)`.

- **Temperature is one scalar, and it is missing for 840 of 1151 datasets (73%).** Only 39 are above 100 °C, and all of
  those are Si (Šik 250–850 °C, Franta, Karaman). Nitrides and 2D materials have **no** high-temperature dataset.
- **Process context exists only as free text in `comments`.** Examples:
  - AlN `Kischkat`: "297-nm single layer on Si substrate … room temperature reactive sputter deposition … 2.0 SCCM N2 … 300 W".
  - GaN `Lin-wurtzite`: "grown on (0001) sapphire … plasma-enhanced molecular beam epitaxy".
- **Inconsistent keying:**
  - GaN `Barker-e` says "300 K (27 °C)" in `comments`, but `temperature_C` and `conditions_json` are null. Its
    ordinary-ray twin `Barker-o` has 26.85 °C.
  - GaN `Lin-wurtzite` and `Lin-zincblende` are `form = 'bulk'`, but the comment says MBE films.
- **`maybe_calculated` is a keyword guess** (`GUIDE.md`). For example, GaN `Kawashima` = 1.

### 1.5 How expert answers retain provenance

Each indexed source carries `id, file, title, source_type, collection, technique, revision, software_package,
software_version, instrument_model, manufacturer` in `sources.meta`, plus a `fingerprint` (file hash).
`ingest.py:338` compares fingerprints, and `workflow.py:567` warns when a cited file has changed since indexing.

Every answer statement carries `origin` (literature, implementation, checker), `citations` (title, locator,
`review_status`) and a `warning`. Statements without support are withheld with a reason. This is a sound base for
growth documents.

**Stale index:** today's edits to `HANDOFF.md` and `physics.py` mean QCM citations will warn until the index is rebuilt.

---

## 2. Contradictions to the current plan

1. **"Phase 1 works now with your .iSE files."** False: there is no .iSE file on this machine. Phase 1 is blocked on data.
2. **"Checked on diamond-on-Si growth files."** The checks are not reproducible here: the files, the comparison script
   and the authors' fit values are absent. Treat it as an unverified claim.
3. **"One real scan: 601.9 Å, XRR about 600 Å."** The scan exists, but its header names no sample and no XRR file
   exists. The agreement is undocumented.
4. **"GaN 5 sets, AlN 5 …" presented as usable for growth.** All are room-temperature or unstated-temperature
   datasets, several from sputtered or bulk material. None are valid at growth temperature. Some `form` and
   `temperature_C` values contradict their own comments.
5. **"Growth rate" in the current tool.** It is a single slope over the whole file. Event timing and the rate
   trajectory are not computed.
6. **"Detection of the nucleation delay and roughening onset."** No such code exists. There is only a 1° misfit
   threshold, never calibrated, and misfit cannot tell roughening from wrong optics.
7. **"The degeneracy check catches ultrathin n–d problems."** True only inside `run_verified_fit_pipeline`. The in situ
   tracker fits thickness alone with fixed n,k, so it cannot detect the degeneracy; it hides it.
8. **The test suite does not cover the real-file path.** `test_agent.py:192` silently falls back to a nonexistent path.
9. **No growth documents exist**, so a growth expert would answer nothing today. That part of Phase 2 is blocked on
   documents.

---

## 3. Pilot selection: BLOCKED

The repository cannot justify one material stack and one growth method. The only stack with any artifacts is AlN on
Si: AlN optical sets, hot Si n,k, and the `growth.py` self-test. But those AlN sets are sputtered at room temperature,
and no AlN growth run of any method exists here. Choosing AlN/Si by PLD or MBE would be a guess.

To unblock, give one stack and one method, with:

| # | File or metadata | Why |
|---|---|---|
| P1 | 2–3 CompleteEASE `.iSE` files from real runs of that stack and method, with the CompleteEASE model file (`.mat` / model export) and the fit result that was trusted | Parser fixture; endpoint and trajectory comparison |
| P2 | For each run: setpoint log (substrate T and how it was measured; PLD: fluence, repetition rate, pulse count, target, pressure and gas; MBE: cell temperatures or BEP, V/III, plasma power) with timestamps | Process record; event timing |
| P3 | For each run's sample: one independent thickness (XRR or ex situ SE, with its fit) and one structural measurement (XRD θ-2θ/rocking curve, Raman or RHEED notes) | Endpoint and structural-identity claims |
| P4 | Failed or abandoned runs, with what failed and how it was judged | Recipe evidence needs negatives |
| P5 | n,k at growth temperature for the film and substrate, or the source the group uses | Without it, in situ thickness has an unknown bias |
| P6 | Consent to keep these files as test fixtures in this repository (or a stated private location) | Fixtures must be reproducible |

---

## 4. Proposed run-to-sample data model

Four kinds of quantity, never merged:

| Kind | Meaning | Example |
|---|---|---|
| `setpoint` | What the grower asked the tool to do | substrate heater 800 °C; laser 1.5 J/cm²; 6000 pulses |
| `observation` | What a sensor logged during the run, not interpreted | pyrometer 742 °C; chamber 1e-3 Torr N₂; raw Ψ,Δ spectra |
| `inference` | A value produced by a model from observations | thickness 412 Å at t = 600 s from `growth.track` |
| `measurement` | An independent characterization of the sample | XRR thickness 405 Å; XRD AlN(0002) FWHM 0.4° |

Entities, as flat SQLite tables (smallest store that can be queried; no new dependency):

```text
sample(sample_id, parent_sample_id, substrate, substrate_orientation, substrate_supplier_lot, notes)
run(run_id, sample_id, method[PLD|MBE|sputter|ALD|...], instrument_id, operator, started_at, status[completed|aborted],
    outcome[success|partial|failed|unknown], outcome_basis)          -- outcome_basis: which measurement decided it
file(file_id, run_id|sample_id, path_or_uri, sha256, kind[iSE|SE|XRR|XRD|log|...], instrument, software_version)
quantity(q_id, run_id|sample_id, kind[setpoint|observation|inference|measurement], name, value, unit,
         t_s, uncertainty_value, uncertainty_status[stated|estimated|unknown], uncertainty_basis,
         source_file_id, source_locator,              -- e.g. byte offset / CSV row / page
         model_id, model_version,                     -- for inference: code + optical datasets + git or file hash
         context_json)                                -- e.g. {"temperature_measured_by": "pyrometer, emissivity 0.6"}
source(source_id, kind[lab_run|literature|database], citation, locator, review_status)  -- literature precedents
```

Rules:
- `uncertainty_status = 'unknown'` stores `uncertainty_value = NULL`. **Unknown uncertainty is never 0.**
- An `inference` must name `model_id` and `model_version`. For `growth.track` that is the file hash of `growth.py`
  and `physics.py`, plus the two optical page keys.
- `run.outcome` must name its `outcome_basis` (a `measurement` q_id). An outcome based only on an inference is stored
  as `unknown`.
- Literature precedents use the same `quantity` rows, with `source_id` set and `run_id` null, so lab runs and papers
  can be compared field by field.
- The application FOM is **not** in this model. A grower-facing answer carries `application_fom: NOT_SCORED`, as in
  `stage7a.fom_status`.

---

## 5. Claims and the evidence each needs

| Claim | Validation evidence required | Available today |
|---|---|---|
| Parser correctness (.SE/.iSE read right) | Real files with CompleteEASE's own `.dat`/text export of the same data; values equal within float tolerance, times in the right unit | No (P1; the static calibration file could be compared with its existing `SE_converted/*.dat` once its use is approved) |
| Endpoint thickness | Final in situ thickness vs an independent ex situ measurement (XRR or ex situ SE) on the same sample, both with uncertainty | No (P1, P3) |
| Growth-rate trajectory | Rate vs time from in situ data compared with setpoint changes and with the endpoint; rate uncertainty from the thickness uncertainty | No; no trajectory code, only one slope |
| Event timing (nucleation delay, coalescence, roughening) | Inferred event time vs a logged or independent marker (shutter-open in the log, RHEED transition, AFM at interrupted runs) | No (P2, P3) |
| Structural identity (phase, orientation, polarity) | XRD, Raman or TEM on the sample. Optics and thickness can't establish it | No (P3) |
| Recipe transferability | The same recipe repeated on the target instrument, with the outcome measured the same way. Precedents from another instrument are context only | No; requires runs on the user's system |
| Application FOM | Measured device or property values under declared conditions | Out of scope; stays NOT_SCORED |

---

## 6. Evidence-first recipe query

**Input:** target structure: film, phase, orientation, thickness, substrate and orientation, plus optional method.
Application targets go in a separate field and are only passed through as NOT_SCORED.

**Steps:**
1. Retrieve candidate records: lab `run`s with that film, and `source`s (literature, optical-dataset comments)
   mentioning it.
2. Compare context field by field: film, phase, substrate, orientation, method, temperature (and how measured),
   pressure, rate, thickness, instrument. Mark each `match`, `differs` (with both values) or `unknown`. **No
   similarity score hides a mismatch.**
3. For each record, show its outcome and `outcome_basis`. Show failed attempts as prominently as successes.
4. Pick the status:
   - `SUPPORTED_PRECEDENT`: a lab run on the user's instrument with a measured outcome.
   - `CONTEXT_ONLY`: precedents exist but differ in method, instrument or substrate.
   - `NO_SUPPORTED_STARTING_CONDITIONS`: nothing comparable. Explain the gap and emit `evidence_request` records
     (OX `stage7b.py:380` pattern).
5. **Never interpolate or invent a process window.** Ranges are only those recorded, each with its source.

---

## 7. Proposed first PR (records and query only; no physics changes)

**Scope:** make the "no supported starting conditions" answer honest and testable, and give every future run a
place to live. No change to `growth.py`, `physics.py` or the fitters. No new dependency (sqlite3 and json are standard
library).

| File | Change |
|---|---|
| `agent_core/growth_evidence.py` (new) | Schema creation (section 4), `add_run`/`add_quantity` with validation (units required, an inference needs a model version, a NULL uncertainty value needs status `unknown`), `find_growth_precedent(target)` (section 6), `evidence_request` records |
| `agent_core/tools.py` | Register read-only `find_growth_precedent` with schema; nothing else |
| `agent_core/agent.py` | One sentence: call it for "what conditions worked" questions; quote its status and differing fields |
| `tests/test_growth_evidence.py` (new) | See below |
| `tests/fixtures/growth/synthetic_runs.json` (new) | Records **labelled `"synthetic": true`**: one successful, one failed, one with an unknown outcome |

Tests:
1. An empty store returns `NO_SUPPORTED_STARTING_CONDITIONS` with evidence requests and no numbers.
2. Precedents only from another method return `CONTEXT_ONLY`, with each differing field listed with both values.
3. A failed run is returned and shown as failed.
4. An outcome whose basis is only an inference is stored and shown as `unknown`.
5. A quantity with missing uncertainty is stored as `unknown`, never 0. A quantity without a unit is rejected.
6. An inference without `model_version` is rejected.
7. Every answer carries `application_fom: NOT_SCORED`.
8. Synthetic records are never reported as lab evidence: the label appears in every output row.

**Not in this PR:** a .iSE parser fixture or test (blocked on P1/P6), trajectory and event code, high-temperature
optics, readers for growth logs or XRD, and the growth expert documents.

**Separate one-line fix to propose (not in this PR):** `test_agent.py:192` silently skips the real-file path.

---

## 8. Worked example of the grower-facing output

Target: AlN, wurtzite, c-axis, 100 nm, on Si(111), by PLD. Precedents A and B are real text from
`materials_universe.db` `optical_pages.comments`, read today. Run S-1 is **SYNTHETIC** and only shows how a failed run
would display.

```text
Target: AlN (wurtzite, c-axis) 100 nm on Si(111), PLD
Status: NO_SUPPORTED_STARTING_CONDITIONS
Application FOM: NOT_SCORED (growth feasibility only)

Nearest evidence                                              outcome          how success was measured
A  Kischkat (optical dataset AlN/nk/Kischkat)                 film made        optical constants measured only
   297 nm AlN on Si, reactive sputtering, room temperature,
   Al target, 2.0 sccm N2, 300 W
B  Beliaev (AlN/nk/Beliaev1, Beliaev2)                        film made        optical constants measured only
   303 nm AlN, reactive sputtering
S-1 SYNTHETIC lab run (illustration only, not evidence)      FAILED           XRD: no AlN(0002) peak (synthetic)
   PLD, Si(111), heater 800 C (pyrometer: not logged)

Context vs target            A            B            S-1 (synthetic)
film AlN                     match        match        match
method PLD                   differs      differs      match
                             (sputter)    (sputter)
substrate Si(111)            partial      unknown      match
                             (Si, orient. not stated)
temperature                  differs (RT) unknown      unknown (setpoint only)
phase / orientation          unknown      unknown      failed
thickness 100 nm             differs      differs      unknown
                             (297 nm)     (303 nm)
instrument = yours           no           no           yes (synthetic)

Why no starting conditions: no record grows AlN by PLD, and none reports phase or orientation. A and B prove only
that sputtered AlN films exist with measured n,k; they say nothing about crystal quality or PLD.

Evidence needed (evidence_request):
1. A PLD AlN/Si(111) run on your system with setpoint log (fluence, rate, pulses, N2 pressure, T and how measured).
2. XRD of that sample (AlN(0002) position and rocking-curve FWHM): structural identity.
3. XRR or ex situ SE thickness: endpoint.
4. A literature PLD AlN/Si precedent with stated T, pressure, fluence and the structural result, as a cited document.
```

---

## 9. User inputs and scientific decisions blocking the pilot

**Inputs** (P1–P6 in section 3):
1. The one stack and one method for the pilot.
2. Real .iSE runs with their trusted CompleteEASE models.
3. Setpoint and observation logs with timestamps.
4. Independent thickness and structure measurements.
5. Failed runs.
6. High-temperature n,k.
7. Permission to keep the files as fixtures.
8. 5–10 growth documents (SOPs, logbook template, key papers) for any growth expert.

**Decisions** (only a scientist can make these):
1. **Success definition per stack:** which measurement decides "worked"? For example, an XRD FWHM limit, phase
   purity, or thickness within X% of target.
2. **Tolerances:** in situ vs ex situ thickness (endpoint claim), and event-time agreement.
3. **Which temperature counts as context:** thermocouple setpoint or pyrometer reading, and the emissivity used.
4. **Comparability:** which context fields must match before a precedent is "comparable" (method? instrument?
   substrate miscut?) and which may differ.
5. **Room-temperature optics:** whether they are acceptable for in situ fitting, or growth-temperature optics are
   required.
6. **Who reviews the physics,** including the 2026-12-18 `compute_qcm` correction, still unreviewed.
7. **Where raw files live:** in this repository, DataFed or a lab share. This determines how `file.path_or_uri` and
   `sha256` are filled.
