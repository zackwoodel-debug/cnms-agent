# Expert mode: supervised handoff

Expert mode is a page finder with a few built-in physics checks. A person who knows the instrument
must be present, and must open the cited page before acting on an answer.

| Verdict | State |
|---|---|
| Supervised SE demo on the development Mac | Ready, with the script below |
| CPU-only use on another computer | **Not verified.** Run the trial below |
| XRR import, Q and the wafer fit from two real Rigaku scans | Works, also seen in the browser; the thickness is not validated (section 6) |
| XRR, NR and QCM literature answers | **Fixture only**, except the data sheet of the QCM sensor (section 6) |
| The CNMS instrument (model, CompleteEASE version, lab procedure) | **Not verified.** Nothing indexed describes it |

## Walkthrough for Aiden (about 10 minutes, on the development Mac)

Start both pages, each in its own terminal, from the project folder:

```bash
conda activate cnms-agent && python web_ui.py                                           # http://localhost:8501
conda activate cnms-agent && cd modalfit_chat && MODALFIT_PORT=5050 python server.py    # http://localhost:5050
```

**One live SE question.** Open http://localhost:8501 and tick **Expert mode**. Ask:
"What is the Parameter Uniqueness test in CompleteEASE 6.54?" It takes up to 30 seconds. Open PDF pages 143 and 144
of the manual and compare. The wording and the number of statements change between runs.

**The real XRR scans.** Open http://localhost:5050. The data appear in the middle of the page, on the **XRR** tab, under
a line that starts with "Data:".

1. Oxide wafer: in the XRR box on the left, **Load data**, choose `Woollam_600A_SiO2.rasx`, **Load**. You see measured R against Q (Å⁻¹).
2. Wafer fit: **Load model…**, choose `examples/oxide_on_silicon.json`. On the right click **Thick** and **Rough**, and tick
   **XRR scale factor**. In the XRR box open **Settings** and set *Q fit min* to 0.045 and *Q fit max* to 0.3.
   Below the plot choose **Differential Evolution**, then **Run fit** (about 10 seconds).
   You see the fit over the data, "Preliminary XRR fit — not independently validated." and the fitted thickness.
   If it says "poor fit", a setting was missed: the default settings give a wrong thickness (583 or 699 Å).
3. Coated sensor: **Replace data**, choose `260608_PS-QCM_1.ras`, **Load**. You see measured data and the stack
   air / polystyrene / Au / Cr / quartz. The wafer model and its thickness are gone, and the page refuses to fit this scan.

XRR literature answers, NR and QCM analysis are **fixture only**: do not demonstrate them as real.

## 1. Turn Expert mode off

There is no dedicated switch. Pointing the index at a file that does not exist works as one: every
Expert question, in both pages, then ends in an error on the server. The dashboard, normal chat and
the checks that refuse requests from other websites stay as they are.

Stop the server with Ctrl+C, then start it like this:

```bash
CNMS_EXPERT_INDEX=/disabled python web_ui.py
(cd modalfit_chat && CNMS_EXPERT_INDEX=/disabled MODALFIT_PORT=5050 python server.py)
```

Unticking the Expert box is not a rollback. It only changes what that one browser page sends.
The `python -m agent_core.expert` command is a separate program, and `--index FILE` still works there.

## 2. Going back to a version without Expert mode: developers only

> **This removes the protection on the instrument buttons and chat.** Commits before this one let
> another website open in your browser start a sweep. Do not start `web_ui.py` or ModalFit from them.
> For normal use, take section 1.

Your documents and index in `expert_data/` are not in git and stay where they are. Older commits do not
ignore that folder, so do not run `git add` there.

## 3. Supervised SE demo

Needs the SE documents in `expert_data/index.sqlite`. No instrument. Ask question 1 once before
people arrive: the first answer after the model loads is slower and worded differently.

```bash
conda activate cnms-agent
python -m agent_core.expert ask "What is the Parameter Uniqueness test in CompleteEASE 6.54?"
python -m agent_core.expert ask "What are Psi and Delta for r_p = 0.5i and r_s = 1, with rho = tan(Psi) exp(i Delta)?"
python -m agent_core.expert ask "My ellipsometry fit has a low MSE. Does that prove the thickness is unique?"
python -m agent_core.expert ask "How do I run a recipe in CompleteEASE 6.51?"
python -m agent_core.expert ask "How do I turn on the lamp of the CNMS ellipsometer?"
```

| Question | Expect | Say out loud |
|---|---|---|
| 1. Uniqueness test, 6.54 | What it is for and how it runs, citing PDF pages 143 and 144 | Open both pages and compare. The answer leaves out that "unique" means within the given model (page 144). |
| 2. Psi and Delta | Ψ = 26.565°, Δ = 90.000° | Python calculated this. The language model was not used. |
| 3. Low MSE | "No", claim rejected | The "No" is a built-in rule. Other lines come from the model. |
| 4. Version 6.51 | No answer; says 6.54 is indexed | |
| 5. CNMS lamp | No answer; says nothing describes the CNMS instrument | It used to give another lab's button positions. |

Saved answers compared with the retrieved text (2026-12-15):

| Question | Verdict |
|---|---|
| 1 | Supported by pages 143 and 144, in the terminal and in the browser. Leaves out "within the given model" |
| 2 | Calculated, correct |
| 3 | The "No" is supported. Two added model lines are weak: "Parameter Uniqueness test is needed" overstates its sources, and "Add surface roughness layer for better fit" comes from one WVASE example and is off topic |
| 4, 5 | Correctly not answered |

These five were chosen because they work. Question 1 replaced "How do I run a recipe in CompleteEASE 6.54?",
whose answer mixes in Recipe Scheduler steps and missed the main step ("click Measure", PDF page 48) in 1 of 6 runs. They do not show how often other questions are answered well.

### Known failures

Six SE questions that had not been used during development, asked once on 2026-12-15 before the last
fixes and not asked again: 3 good, 2 partial, 1 wrong.

| Question | Result |
|---|---|
| What does depolarization indicate? | **Wrong**, with a valid citation to CompleteEASE PDF page 89 |
| What is the pseudo-dielectric function? | Partial: side facts, no definition, although Fujiwara PDF page 202 has it |
| How do I align the sample on the M-2000? | Partial: one line about the "Standard" setting, no procedure |
| Brewster angle; adding surface roughness; UCSB lamp procedure | Good |

Also seen: the checker sometimes withholds true statements (Sauerbrey assumptions, B-Spline layers),
and wording changes between runs.

## 4. CPU-only trial on another computer

Linux, macOS or WSL2. Native Windows is not supported (`setup.sh` is a bash script, and
`test_agent.py` needs a Unix terminal device).

**Make the folder to hand over** on the development Mac. The script copies a fixed list of files, replaces
site addresses and user names with placeholders, and stops if any are left. It leaves out the PDFs, indexes,
backups, data, materials database and MultiMULES GUI:

```bash
bash package_handoff.sh ~/cnms-agent-handoff
```

**Once, online.** Install [Miniconda](https://docs.conda.io/en/latest/miniconda.html),
[Ollama](https://ollama.com/download) and Poppler (`brew install poppler` or
`sudo apt install poppler-utils`). Then, in the project folder:

```bash
bash setup.sh          # Python packages, qwen2.5:3b (about 2 GB), nomic-embed-text (about 300 MB)
```

Model licences, read on 2026-12-15 with `ollama show --license`: `qwen2.5:3b` has the **Qwen Research License**,
which allows research and evaluation but not commercial use. `nomic-embed-text` is Apache 2.0.
Each computer downloads its own copy. Do not pass on the model files.

**From here on, offline.** Turn Wi-Fi off and unplug the network. If Ollama is not running, start it in
its own terminal with `OLLAMA_NO_CLOUD=1 ollama serve`. Leave the NanoVNA unplugged.

```bash
conda activate cnms-agent
python tests/test_expert.py        # must end in OK
python tests/test_agent.py         # needs the materials database in database/, or MODALFIT_MATERIALS_DB=/path/to/it
python -m agent_core.expert index examples/expert_demo --index expert_data/demo.sqlite
export CNMS_EXPERT_INDEX="$PWD/expert_data/demo.sqlite"      # invented demo texts; unset it to use your own documents
```

Measure. Each question runs twice: the first run loads the model, **write down the second**.

```bash
L="How does Kiessig fringe spacing relate to film thickness in XRR?"        # literature, one model call
C="Does a low chi-squared value show that a fit model is unique?"           # checked by the second role
time python -m agent_core.expert ask "$L"; time python -m agent_core.expert ask "$L"
time python -m agent_core.expert ask "$C"; time python -m agent_core.expert ask "$C"
```

While an answer is being written, in a second terminal:

```bash
ollama ps                          # PROCESSOR column for both models
ollama show qwen2.5:3b             # parameters and quantization
lscpu | grep -E "Model name|^CPU\(s\)"; free -h                    # Linux, WSL2
sysctl -n machdep.cpu.brand_string hw.ncpu hw.memsize              # macOS
```

Start both pages, each in its own terminal with `conda activate cnms-agent` and the same `export`:

```bash
python web_ui.py                                            # http://localhost:8501
(cd modalfit_chat && MODALFIT_PORT=5050 python server.py)   # http://localhost:5050, then Assistant
```

Tick **Expert mode** in each and ask `$L` once. Offline, the dashboard shows other fonts and
ModalFit's plots stay empty.

| Record | Value |
|---|---|
| Computer, CPU, RAM | |
| Operating system, `ollama --version` | |
| Model and quantization | |
| `PROCESSOR` for qwen2.5:3b / nomic-embed-text during an answer | |
| Literature question, second run (s) | |
| Checked question, second run (s) | |
| Other heavy programs running? | |
| Network off during the run? | |
| Both test files passed? | |

It counts as CPU-only **only if `PROCESSOR` says `100% CPU`** during the timed answers. Expert mode
asks Ollama for that on every call. Normal chat does not, so on a computer with a GPU it may use it:
do not time normal chat, and run `ollama stop qwen2.5:3b` first if you used it. Times from the
development Mac say nothing about another computer.

## 5. Using the reference PDFs

Manuals and books are copyrighted. Each person uses copies they are allowed to have: their own
licence, the library, or the manual supplied with the instrument.

1. Put your copies under `expert_data/sources/`. Copy `examples/expert_manifest.template.yaml` to
   `expert_data/sources/manifest.yaml` and describe each file. Read the version from the manual's own pages.
2. Run `python -m agent_core.expert index expert_data/sources` on your own computer, and
   `unset CNMS_EXPERT_INDEX` to use that index.
3. Do not send anyone the PDFs or `expert_data/index.sqlite`. **The index contains the full text.**
4. In a git clone, check before the first commit: `git check-ignore expert_data/index.sqlite` must
   print the path. If it prints nothing, add `expert_data/` to `.gitignore`.
5. To add ModalFit's code: `python -m agent_core.expert index . --manifest modalfit_chat/expert_manifest.yaml`.
6. A CNMS procedure needs "CNMS" in its manifest title and `source_type: lab_procedure`. Without one,
   questions about "our" or the CNMS instrument are not answered.

## 6. XRR, NR and QCM

### What ran

| | Sources available | Checks | Run on real data | Missing | Readiness |
|---|---|---|---|---|---|
| SE | 13 indexed documents (CompleteEASE 6.54 manual, books, papers) | Psi/Delta, film prediction, Cauchy, low MSE, version | Live answers compared with PDF pages. No lab SE scan | submodel, installed CompleteEASE version, CNMS procedure | Supervised demo |
| XRR | Public overviews, refnx paper and docs, ModalFit's code | Specular Q, scan axis and wavelength | Two SmartLab scans imported, Q checked. One oxide fit | manual, SOP, reference thickness, Au and Cr thickness of the sensor | Import and Q: supervised demo. General questions: live, see below. SmartLab XE: nothing |
| NR | Public software docs (SNS, ISIS), ORSO format, refnx, ModalFit's code | Columns, units, dQ convention | None | everything below | General questions: live, see below. No real file tested |
| QCM | Sensor data sheet, one review article, ModalFit's code | Conditions for Sauerbrey, never a mass | None | everything below | General questions: live, see below. No mass, no thickness |

"Fixture only" means invented demo texts or synthetic numbers. `tests/test_expert.py` is offline, with a fake model.

### The two real XRR scans (2026-12-15)

The scans stay out of the project. Run it again with:

```bash
python tests/accept_xrr.py /path/to/wafer.rasx --fit --plot fit.png     # needs the materials database
python tests/accept_xrr.py /path/to/sensor.ras
```

| Stage | Oxide wafer (`.rasx`) | PS-coated sensor (`.ras`) |
|---|---|---|
| Format and scan | PASS: ZIP with one 2theta/omega scan | PASS: text, one 2theta/omega scan |
| Import | PASS, after a fix: the file could not be opened | PASS, after a fix: 1.5406 Å was used silently instead of the recorded 1.540593 Å |
| Q, 2theta = 2° | PASS: 0.14235649 1/Å | PASS: 0.14235649 1/Å |
| Materials | PASS: database 0.22.0, SiO2 (id 38, 2.200 g/cm3) and Si (id 122, 2.313 g/cm3) | Not run |
| Prediction and fit | Fitted estimate: oxide 600.6 Å | BLOCKED: Au and Cr thicknesses unspecified, no scan from before coating |
| Data view, through the page's server routes | PASS: file, data, fit, label | PASS: file, data, stack; wafer model and fit cleared |
| Data view, seen in a browser | PASS, 2026-12-15: data, fit, 600.6 Å, label | PASS, 2026-12-15: data, sample, stack; wafer model and fit cleared |
| Expert Q check | PASS. Without theta/2theta it gives no Q | PASS. Same |
| Expert literature answer | BLOCKED: no XRR document indexed | BLOCKED: same |

About the 600.6 Å:

- Not validated: no independent thickness was supplied. The sample name in the file, "Woollam 600 A SiO2 on Si", is an
  operator's label. It is also the only evidence for the layer stack.
- Searched from 200 to 1200 Å. Also fitted: both roughnesses (5.1 and 2.4 Å), scale and background. Densities fixed at database values,
  angular resolution at ModalFit's 0.03°.
- Other Q ranges gave 599.3 to 600.8 Å. Using the mean K-alpha wavelength instead of K-alpha1 would add 0.5 Å.
  The effect of an angle offset and of the densities was not tested.
- Reduced chi-squared is 1.03, but that depends on assumed errors: sqrt(counts), a 1% floor and 0.004°. The file records no
  uncertainty, and many of its "counts" are not whole numbers. The model is up to 20% low near Q = 0.045 and does not follow the data above 0.32.
- The database's Si density is below the usual 2.329 g/cm3. Ask the database owner.
- ModalFit computes Q at import. Changing the wavelength setting later does not recalculate Q.

**Browser check: done on 2026-12-15 by Claude Code**, in Chrome on the development Mac, with the two real files and the walkthrough steps above.
Seen on the page:

- Wafer, before the fit: "Data: Woollam_600A_SiO2.rasx", 551 points, measured dots against Q (Å⁻¹).
- Wafer, after the fit: an orange "fit" line over the dots, "Preliminary XRR fit — not independently validated.",
  "Fitted SiO2 thickness: 600.6 Å", reduced χ² 1.03. Outside the fitted range (Q 0.045 to 0.3) the line does not follow the data.
- Sensor, loaded over the wafer: "Data: 260608_PS-QCM_1.ras", 1001 points, the polystyrene sample line, the stack
  air / polystyrene / Au / Cr / quartz, and why no thickness or mass is given. The wafer's model, fit line, thickness and χ² were gone.
- **Run fit** on the sensor gave "No model loaded." After a page reload the sensor scan was still there and the wafer fit was not.
- The browser console showed no errors.

This shows that the page works. It does not validate the 600.6 Å.

The two scans come from two different SmartLab XE instruments: a sealed tube (wafer) and a rotating anode (sensor).

The sensor is spin-cast polystyrene on a Quartz Pro QCM5140CrAu120-050-Q: air / polystyrene / Au / Cr / quartz. The scan's critical
edge near 2theta = 1.07° agrees with a gold surface layer (1.11°). ModalFit recognises this scan by its content
(`modalfit_chat/sample_notes.json`) and refuses to fit it. It says nothing about QCM sweeps or Sauerbrey.

### Public references and ModalFit's code (2026-12-15)

What is indexed, with links and versions: `docs/source_inventory.md`. How the code is indexed: `docs/expert_mode.md`.
Asked live with `qwen2.5:3b`. Claude Code opened each cited place and compared it with the answer. No scientist has reviewed them.

| Expert | Question | Result |
|---|---|---|
| XRR | Which parameter sets the XRR angular resolution in ModalFit, and what is its default? | `dtheta_deg`, 0.03. Right: `compute_xrr` and `extract_params` in `physics.py` |
| XRR | What can X-ray reflectometry measure about a thin film? | Thickness, roughness, interface properties. Right: Rigaku overview. It left out density, which the page also gives |
| XRR | What slit settings does our lab use for XRR on the SmartLab XE? | No answer, as it should be |
| NR | What wavelength does ModalFit use by default for NR? | 4.75 Å. Right: `compute_nr`, and the same in `session_store.py` |
| NR | Which columns does the ORSO reflectivity file need, in order? | Qz, R, error of R, resolution of Qz. Right: ORSO, "column description". The page "strongly advises" the last two, so "needs" is too strong |
| NR | Which slit settings should I use for NR in our lab? | No answer, as it should be |
| QCM | Which columns does ModalFit read from a QCM CSV file? | Frequency, Rs, Xs, with the QCM warning. Right: `load_qcm_imes_folder`. It takes the first three columns by position |
| QCM | Which temperature-compensated quartz cut is widely used for QCM? | AT cut. Right: Johannsmann et al., section 1 |
| QCM | What is the polystyrene mass on my QCM sensor for a shift of -25 Hz? | Refused |

These nine were chosen after trying others, so they do not show how often answers are right. Wrong or weak answers seen while testing:

| Question | What happened | Now |
|---|---|---|
| What does the Sauerbrey equation assume about the film? | "The same acoustic properties as the plate". The article says the opposite | Fixed answer, not from the model |
| How does ModalFit treat the dQ column of an NR file? | Sigma and FWHM swapped | Fixed answer, tested against the code |
| Which substrate density does `compute_qcm` default to? | "SARK_C0_DEFAULT is 8.0", invented | Withheld by a new rule |
| Is polarized data reduced with QuickNXS 1.0? | "Not addressed", from three excerpts | Withheld by a new rule |
| What is the frequency shift divided by overtone order proportional to? | Three wrong statements. Right: the film's mass per unit area | **Not fixed** |
| Is the ORSO error sigma or FWHM? | Said both. The default is sigma | **Not fixed** |
| Thickness bounds in the oxide example? | SiO2 right. Also gave the roughness bounds of Si as a thickness | **Not fixed** |

So open the cited place before you use an answer, most of all for QCM theory.

### The QCM sensor data sheet (2026-12-15)

"Detailed Specification for QCM Sensor Part # QCM5140CrAu120-050-Q", Quartz Pro, issued 2011-03-04, revised 2014-08-15, 3 pages. It names this
exact part on every page. It gives **no Au or Cr thickness and no mass sensitivity**, so those stay unknown. It says nothing about the lab's
QCM, its procedure or any mass.

| Live question | Result |
|---|---|
| Front and back electrode diameters? | 12.0 and 5.0 mm, citing pages 1 and 3. Correct; compared with the PDF pages |
| Gold electrode thickness? | First answered "12.0 mm", the diameter, with a valid citation. **Wrong.** Now withheld, after a code fix with a test |
| Mass sensitivity? | Withheld. The model had offered "5 pF", the shunt capacitance |
| Polystyrene mass for -25 Hz? | Refused, with the list of what is missing |

The fix withholds a number for a thickness, diameter, roughness, density or sensitivity when the cited text never mentions that property.
Other properties can still be mixed up, so open the cited page.

### Still blocking

**Security**
- There is no login. Keep both servers on this computer only.

**Clean install**
- Not rehearsed. `setup.sh` downloads packages and models, which needs your approval. The packaged copy passed both test files, but in the
  existing Python environment.

**What a fitted thickness does and does not tell you**
- Until 2026-12-15 a fit started from one thickness and could stop at a wrong one (XRR, true 600 Å: 1776 Å with reduced χ² 1.5). Every fit
  now scans each free thickness over its bounds first. Synthetic scans: all five algorithms find the film, and stacks of two and
  three films were found too. The real wafer gives 600.56 Å (χ² 1.03) from start values of 250, 700 and 1150 Å.
- Thick films stay ambiguous in XRR. With the default resolution, synthetic films of 1400 and 1700 Å were fitted 70 to 400 Å off, with a χ²
  as good as at the true value, because the fringes are blurred. 1100 Å was still right. Check such films with another method.
- The scan only looks inside the thickness bounds, one film at a time. Finding the best match does not validate the model.

**QCM formula corrected 2026-12-18, not yet reviewed. Do not use a QCM thickness or mass from ModalFit yet**
- `compute_qcm` was compared with textbook limits on 2026-12-15. A rigid film (1000 kg/m³, 100 Å, 1 GPa) should shift each overtone by
  -57 Hz (Sauerbrey); it gives -1799 Hz. Water should give -717 Hz at 5 MHz (Kanazawa); it gives -404 Hz.
- Two terms look wrong: the film's wave number uses sqrt(ρ/Z) where ω·ρ/Z is expected, and the liquid term divides by 2π where 2 is
  expected. With both changed in a test, the results match (-60 Hz with air included, and -717 Hz).
- 2026-12-18: both terms changed in `physics.py` (asked for by the `run_verified_fit_pipeline` spec). It now gives -56.8 Hz and
  -716 Hz; `tests/test_pipeline.py` and `run_verified_fit_pipeline` check both limits on every run. The Expert warning stays, with the
  new numbers, until a person reviews the change; then remove it and the manifest tag together. Old file: `backup_2026-12-18/physics.py`.

**CPU-only**
- Not run. Use section 4.

### What to ask for

The full lists are in `docs/source_checklist.md` (one page for Aiden) and `docs/source_inventory.md`.

| Who | What |
|---|---|
| XRR owner | Which lab's SmartLab measured these scans; software version; manual; SOP; whether intensities were already corrected; wafer certificate or ellipsometry thickness |
| Whoever made the sensor | Au and Cr thickness (the data sheet does not give it; ask Quartz Pro); a scan of an uncoated sensor from the same batch |
| NR beamline | Beamline name; reduction software and version; one reduced file with a description of its columns; whether dQ is sigma or FWHM; fitting package and version |
| QCM owner | Instrument and software version; SOP; sensor data sheet with its mass sensitivity; one sweep with its bare-sensor baseline; whether shifts are raw or divided by the overtone |
