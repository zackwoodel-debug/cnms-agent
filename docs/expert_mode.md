# Expert mode

Back to the [README](../README.md). All commands run from the project folder.

Expert mode answers questions from documents you index, and shows the source for each
statement. It has two roles that share one local Ollama model:

| Role | Reads | Does |
|---|---|---|
| **Literature Expert** | sources marked `collection: literature` | drafts short statements, each tied to an excerpt |
| **Physics & Software Checker** | sources marked `collection: physics_software`, plus built-in Python checks | passes, warns about or blocks those statements |

It has no tools: it cannot reach the NanoVNA, write data or run commands. Each question
stands alone, so follow-ups need their full context. Normal chat is unchanged and stays the default.

```
on expert question:
    scope  = technique, instrument, package, version named in the question
    checks = run_python_checks(numbers in the question)        # no LLM
    if a calculation was checked:       show result or problem; stop   # no LLM
    if no source matches the scope:     say what is missing; stop
    draft  = literature_expert(literature excerpts)            # LLM call 1
    if the question needs checking:
        review = checker(draft, checks, checker excerpts)      # LLM call 2
    show statements with valid sources; keep warnings; list what was withheld
```

## Set up and try the demo

Needs a download once: Ollama, `qwen2.5:3b` (about 2 GB) and `nomic-embed-text` (about
300 MB). PDFs also need Poppler (`brew install poppler`, or `sudo apt install poppler-utils`).
`bash setup.sh` pulls both models.

```bash
conda activate cnms-agent
ollama pull qwen2.5:3b && ollama pull nomic-embed-text      # skip if setup.sh did it

python -m agent_core.expert index examples/expert_demo --index expert_data/demo.sqlite

# 1. sourced literature answer
python -m agent_core.expert ask "How does Kiessig fringe spacing relate to film thickness in XRR?" --index expert_data/demo.sqlite
# 2. XRR check: Q = 0.14235584 1/angstrom
python -m agent_core.expert ask "What is Q for XRR at 2theta=2° with wavelength 1.5406 Å?" --index expert_data/demo.sqlite
# 3. blocked, not enough information
python -m agent_core.expert ask "My QCM shows a frequency shift of -25 Hz. What mass is that?" --index expert_data/demo.sqlite
# 4. no matching manual, so no answer
python -m agent_core.expert ask "How do I align a wafer on the Woollam M-2000?" --index expert_data/demo.sqlite
```

The demo texts were written for testing. They are not references, and the DEMO-100 and
DemoFit do not exist. To use the demo in the dashboard:
`CNMS_EXPERT_INDEX=expert_data/demo.sqlite python web_ui.py`, then tick **Expert mode**.
For ModalFit: `cd modalfit_chat && CNMS_EXPERT_INDEX=../expert_data/demo.sqlite python server.py`.

## Add your documents

```bash
mkdir -p expert_data/sources/{xrr,nr,qcm,se,woollam,checker}
cp examples/expert_manifest.template.yaml expert_data/sources/manifest.yaml   # then edit it
python -m agent_core.expert index expert_data/sources      # run again after any change
python -m agent_core.expert sources                        # list what is indexed
```

| Put here | Collection | What |
|---|---|---|
| `xrr/`, `nr/`, `qcm/`, `se/` | `literature` | reviews, textbooks, lab procedures |
| `woollam/m2000/` | `literature` | M-2000 manuals, with `instrument_model: M-2000` |
| `woollam/completeease/<version>/` | `literature` | CompleteEASE manuals |
| `checker/` | `physics_software` | equation references, saved refnx docs (one folder per version) |

Folder names are only for you. **The manifest decides** what each file is, and files it does
not list are reported and skipped. PDF (with text), Markdown, plain text and saved HTML work.
Scanned, damaged or locked PDFs are reported and not indexed.

The update re-reads only changed files and re-embeds only changed text. Sources you remove
from the manifest leave the index. `--rebuild` redoes everything in that folder. Everything
in `expert_data/` is ignored by git. If you move the sources folder, delete `expert_data/index.sqlite` and index again.

Equations in PDFs often lose Greek letters and symbols when the text is extracted. Check any
equation against the PDF page itself.

**Keeping Woollam versions apart.** Give every CompleteEASE version its own manifest entry,
with its own `id` and a quoted `software_version: "6.50"`. Then:

- "CompleteEASE 6.51" uses only sources marked exactly `6.51`. `6.5` and `6.50` do not match.
  "CompleteEASE 6" accepts any 6.x.
- "CompleteEASE" without a version is refused if several versions are indexed.
- "M-2000V" is not answered from a manual marked `M-2000`. If one manual covers several
  models, list them: `instrument_model: [M-2000, M-2000V]`.

**This lab's own instrument.** Questions about the CNMS or "our" instrument are answered only from
a source with CNMS in its title. Until you index such a procedure, they get no answer. An ORNL title is enough only
for a question that names ORNL and not CNMS or "our": a beamline manual is not this lab's procedure. Steps
from another lab's `lab_procedure` always carry a warning that says so.

## ModalFit's own code as a source

```bash
python -m agent_core.expert index . --manifest modalfit_chat/expert_manifest.yaml     # run again after ModalFit changes
```

This adds the functions, settings, help text, example model and notes listed in
[expert_manifest.yaml](../modalfit_chat/expert_manifest.yaml), as text. Nothing is run. Citations give the file, function and lines.

- A question that names ModalFit is answered only from these sources, and the answer is marked **ModalFit implementation**.
- Any other question never sees them, and its answer is marked **Technique reference**.
- If a file has changed since it was indexed, the answer says so.

**QCM.** ModalFit's QCM formula is a known defect that nobody has reviewed ([HANDOFF.md](../HANDOFF.md), section 6). So:

- asking whether it is right, or for a thickness or mass from it, gets a fixed "do not rely on" answer without the model
- every other ModalFit QCM answer carries that warning, and a statement that calls the formula correct is withheld
- a polystyrene mass or thickness is refused, whatever numbers you give

For refnx without a version, the installed version is used. If no version or model is recognized
in your question, the answer says which ones its sources are for. Read that line: unusual
spellings can be missed.

## What the checks cover

Give values in the question, as `key=value`, or with `--input key=value`. A calculation question
gets only the check's result, so ask for explanations separately.

| Check | Needs | Pass means | Does not show |
|---|---|---|---|
| Specular Q | `theta` or `2theta` in degrees, wavelength in Å | the arithmetic of Q = 4π sin(θ)/λ is right | alignment, offsets, anything about a fit |
| Rigaku `.ras`/`.rasx` scan | `scan_axis=2theta/omega`, `wavelength_angstrom` | the axis and wavelength you declared are what ModalFit's loader accepts | what the file really contains |
| NR file layout | `loader=modalfit` or `refnx`, `columns=Q,R,dR,dQ`, `q_unit=1/angstrom`, `dq=fwhm` or `sigma`, `dr=sigma` | the layout you declared matches that loader | that the file really looks like that |
| QCM Sauerbrey conditions | `delta_f_hz`, `delta_f_kind=raw` or `normalized`, `overtone`, `baseline`, `medium`, `film`, `dissipation`, `calibration="<number> ng/cm2/Hz, <sensor data sheet>"` | every condition was stated | that they are true, or any mass |
| Psi and Delta | `r_p`, `r_s` and `rho = tan(Psi) exp(i Delta)` (or `exp(-i Delta)`) in the question | the arithmetic is right, with 0° ≤ Δ < 360° | that your r_p and r_s are right |
| SE prediction | `wavelength_nm`, `aoi_deg`, `ambient_n`, `film_n`, `film_k`, `film_thickness_nm`, `substrate_n`, `substrate_k` | ModalFit's SE model and a separate analytic formula agree within 1e-6° for one flat film | that the numbers describe your sample |
| Cauchy | the word Cauchy | you said the film is transparent | where it really absorbs |
| What Sauerbrey assumes | a question about it | a fixed answer from one review article | that your film meets the assumptions |
| ModalFit and dQ | ModalFit and `dQ` in the question | a fixed answer, compared with the code by the tests | which convention your file uses |
| Low MSE means unique | a question that claims it | never passes: the claim is rejected | whether your thickness is right |
| Software version | a package name | docs for that version are indexed | that the docs are right |

The equations, their source pages, units and test cases are in `agent_core/expert/equations.py`.
They were compared with the PDF pages by an AI assistant, so a person should review them once.
Until someone fills in `human_review` for a record, each result that uses it says it is provisional.
SE predictions use the n and k you type. They are not looked up, and k ≥ 0 means absorption.

Anything missing gives `insufficient_evidence`, never a guess. Fit questions always carry a
warning, because no check here can show that a model is right or unique. Statements marked
"model reading of checker sources" come from the LLM, so open the excerpt and check.

A citation shows where a statement came from, not that it is right: a small model can misread
its source. Statements are withheld if they contain a number (or unit) that the cited excerpt does
not state, name a different technique, contain an equation that is not word for word in the
excerpt, share few words with it, claim that a low MSE proves a result, or claim that a document does not
mention something. For code, a setting and its value must stand on the same line. Signs are not compared.

These checks cannot tell whether a sentence *means* the same as its source. In a first test on real
SE manuals, 3 of 6 new questions got a good answer, 2 a partial one and 1 a wrong one. Use the
literature answers to find the right page, then read the page. Built-in checks do not have this limit.
[HANDOFF.md](../HANDOFF.md) lists the failures, a supervised demo and a CPU-only trial.

## Turn it off

Start either server with `CNMS_EXPERT_INDEX=/disabled`. Every Expert question then ends in an error on
the server, and the rest works as before. Unticking the box only changes one browser page.
Read [HANDOFF.md](../HANDOFF.md) before you go back to a version without Expert mode: that also removes
the protection on the instrument buttons.

## SE smoke test

Needs your own SE documents in the index. Expected results are in brackets.

```bash
python -m agent_core.expert ask "What are Psi and Delta for r_p = 0.5i and r_s = 1, with rho = tan(Psi) exp(i Delta)?"   # [26.565°, 90°]
python -m agent_core.expert ask "Predict Psi and Delta: wavelength_nm=632.8 aoi_deg=70 ambient_n=1 film_n=1.46 film_k=0 film_thickness_nm=100 substrate_n=3.88 substrate_k=0.02"   # [41.226°, 79.527°]
python -m agent_core.expert ask "My ellipsometry fit has a low MSE. Does that prove the thickness is unique?"   # [No, claim rejected]
python -m agent_core.expert ask "How do I run a recipe in CompleteEASE 6.54?"   # [cites the 6.54 manual]
python -m agent_core.expert ask "How do I run a recipe in CompleteEASE 6.51?"   # [no answer, 6.51 is not indexed]
```

Indexing can be stopped with Ctrl+C at any time. Run the same `index` command to continue;
finished excerpts are kept.

## Check that it runs on CPU and offline

1. Pull the models and index your documents while online.
2. Start Ollama with its cloud features off: `OLLAMA_NO_CLOUD=1 ollama serve`.
3. Turn off Wi-Fi and unplug Ethernet, then run demo commands 1 to 4 again.
4. While an answer is being written, `ollama ps` should show `100% CPU`.

Expert mode refuses any `llm.base_url` that is not this computer, ignores proxy settings and
redirects, and refuses Ollama cloud models. Offline, the dashboard uses fallback fonts, and
ModalFit's plots do not draw because Plotly comes from a CDN.
