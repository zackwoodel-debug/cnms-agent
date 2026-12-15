# CNMS Lab Agent

This is a lab assistant for thin-film work at CNMS: QCM (quartz crystal microbalance), spectroscopic
ellipsometry and slab-model fitting. It runs on your own computer and ties together a NanoVNA-H4,
a materials database and the ModalFit fitting app. You can type questions in plain English or just
press the buttons.

It can:

- find the NanoVNA-H4 over USB or an SSH tunnel and check that it responds
- walk you through a SOL calibration (Open, Short, 50 Ω Load, 4.5–88 MHz)
- take a QCM sweep (f₀, D, Δf, ΔD) and save it as `.s1p` and `.csv`, plus a metadata file with checksums
- look up n, k, SLD and density in the materials database, and tell you when a value is missing
- build slab models for ModalFit and explain them
- help with the usual setup trouble: serial ports, CH340 drivers, the CompleteEASE network, SSH tunnels

The language model runs in [Ollama](https://ollama.com). With the default settings, your prompts and
data stay on your machine. The tools never simulate a measurement, so if no instrument is connected
you get instructions for connecting one.

## Contents

[Requirements](#requirements) · [Quick start](#quick-start) · [Three ways in](#three-ways-in) ·
[Finding the NanoVNA](#where-the-nanovna-is-found) · [Data and calibration](#data-and-calibration) ·
[Models](#models-cpu-only-friendly) · [Expert mode](#expert-mode) · [Deployment](#deploy-modalfit--assistant-to-a-server) ·
[Architecture](#architecture) · [Layout](#layout) · [Tests](#tests) · [Troubleshooting](#troubleshooting) ·
[Credits](#credits) · [License](#license)

More detail: [ModalFit](modalfit_chat/README.md) · [MultiMULES](multimules/README_MultiMULES.md)

## Requirements

- macOS or Linux, with [Miniconda](https://docs.conda.io/en/latest/miniconda.html)
- [Ollama](https://ollama.com/download) (the default model is about 2 GB)
- The materials database, `materials-db-v0.22.0.sqlite` (about 300 MB). **It is not in this
  repository**, so ask me for a copy. The apps start without it, but material searches and
  slab models that need the database won't work.
- A NanoVNA-H4, if you want to take measurements

## Quick start

```bash
git clone https://github.com/zackwoodel-debug/cnms-agent.git
cd cnms-agent
bash setup.sh                  # once: conda env "cnms-agent", packages, Ollama model

mkdir -p database              # then put materials-db-v0.22.0.sqlite in here
                               # (or set MODALFIT_MATERIALS_DB=/path/to/file.sqlite)

conda activate cnms-agent
python web_ui.py               # open http://localhost:8501
```

Plug the NanoVNA in before you click **Scan NanoVNA**.

## Ways in

| | Start | For |
|---|---|---|
| **Dashboard** | `python web_ui.py`, then open http://localhost:8501 | Scan, calibrate, sweep and materials buttons, plus chat |
| **ModalFit** | `cd modalfit_chat && MODALFIT_PORT=5001 python server.py`, then open http://localhost:5001 and click **Assistant** (top right) | Asking about materials and models while you fit |
| **Expert mode** | Checkbox in the dashboard and in ModalFit's Assistant, or `python -m agent_core.expert ask "..."` | Cited answers from your own papers and manuals ([details](#expert-mode)) |
| **Terminal** | `python cli.py [--model qwen2.5:3b]` | `/scan`, `/calibrate`, `/sweep 4.95 5.05`, `/materials PMMA XRR`, `/model quartz_at_cut Gold:500`, `/help tunnel` |

ModalFit normally uses port 5000, but on a Mac AirPlay Receiver has often taken it already. That's
why the command above uses 5001.

Buttons and slash commands skip the language model and call the tools directly, so they behave the
same way every time. Use chat when you have a question or want to combine steps.

In pseudocode, a request goes like this:

```
on button or /slash command:
    result = run_tool(args)                    # no LLM, same output every time
    show(result)

on chat message:
    history = last 12 turns + new message      # llm.max_history
    repeat up to 4 times:                      # llm.max_tool_rounds
        reply = ask_ollama(history)
        if reply has no tool call:
            show(reply); stop
        result = run_tool(reply.tool, reply.args)
        history += truncate(result, 2500 chars)    # llm.tool_result_chars
    show(whatever the model has so far)
```

## Where the NanoVNA is found

`hardware.mode` in `config.yaml` (default `auto`) picks the first of:

1. `NANOVNA_PORT` (e.g. `/dev/cu.usbmodem101`, `COM5`, `socket://127.0.0.1:4456`)
2. **Local USB**: on macOS only `/dev/cu.usbmodem*`. `/dev/tty.*` hangs, so the agent
   refuses it. The number after `usbmodem` changes, so it is never hard-coded.
3. **SSH tunnel**: `socket://127.0.0.1:4456`. On the laptop with the VNA (replace the
   capitalized placeholders):

   ```bash
   python multimules/imes_libs/filexfer.py --serve-serial      # keep running
   ssh -J YOUR_ORNL_ID@login1.ornl.gov -i ~/.ssh/YOUR_KEY.pem \
       -L 5000:localhost:5000 -L 6080:localhost:6080 -R 4456:localhost:4456 \
       USER@SERVER_IP
   ```

Only one program can use the VNA at a time. If the MultiMULES GUI or another user has it open, the
agent can't connect.

## Data and calibration

- Sweeps go to `$MULES_DATA_ROOT`, else `~/multimules/data`, else `./data`, in a
  `YYYYMMDD` folder. Each sweep writes `qcm_<time>.s1p`, `.csv` and `_meta.json`
  (SI units, firmware, port, calibration file + SHA-256, file SHA-256s).
- Δf and ΔD are relative to the **first sweep in the same folder** whose f₀ falls
  in the window, so measure the bare crystal first.
- Calibration file: `multimules/Calibrations/nanovna_sol_cal.npz` (override with
  `NANOVNA_CAL`). Saving a new calibration backs up the old one first
  (`*.YYYYmmdd-HHMMSS.bak.npz`). Sweeps outside its 4.5–88 MHz span are refused.

## Models (CPU-only friendly)

The default is `qwen2.5:3b` (`llm.model` in `config.yaml`). Allowed models are
`qwen2.5:3b`, `qwen2.5-coder:3b` and `llama3.2:3b`. Pick one from the menu at the bottom left of the
dashboard or with `cli.py --model`. Setup downloads only the default (and the small search model for Expert mode), so get the others yourself
first, e.g. `ollama pull llama3.2:3b`.

In our testing, `qwen2.5:3b` stuck closer to the tool results and the coder model sometimes misread
them. These are small models and they do get things wrong. Check the tool card or the raw result
before you rely on a number from chat.

## Who can send requests

The dashboard's actions and chat, and ModalFit's Assistant, refuse requests that come from other
websites. Open the pages by `localhost`, IP address or the computer's own name. To use another
name, set `CNMS_ALLOWED_HOSTS=name1,name2`. **This is not a login:** with `--host 0.0.0.0`, anyone
on that network can still use the instruments.

## Expert mode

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

### Set up and try the demo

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

### Add your documents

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

**This lab's own instrument.** Questions about the CNMS or "our" ellipsometer are answered only from
a source with CNMS or ORNL in its title. Until you index such a procedure, they get no answer. Steps
from another lab's `lab_procedure` always carry a warning that says so.

For refnx without a version, the installed version is used. If no version or model is recognized
in your question, the answer says which ones its sources are for. Read that line: unusual
spellings can be missed.

### What the checks cover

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
excerpt, share few words with it, or claim that a low MSE proves a result. Signs are not compared.

These checks cannot tell whether a sentence *means* the same as its source. In a first test on real
SE manuals, 3 of 6 new questions got a good answer, 2 a partial one and 1 a wrong one. Use the
literature answers to find the right page, then read the page. Built-in checks do not have this limit.
[HANDOFF.md](HANDOFF.md) lists the failures, a supervised demo and a CPU-only trial.

### Turn it off

Start either server with `CNMS_EXPERT_INDEX=/disabled`. Every Expert question then ends in an error on
the server, and the rest works as before. Unticking the box only changes one browser page.
Read [HANDOFF.md](HANDOFF.md) before you go back to a version without Expert mode: that also removes
the protection on the instrument buttons.

### SE smoke test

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

### Check that it runs on CPU and offline

1. Pull the models and index your documents while online.
2. Start Ollama with its cloud features off: `OLLAMA_NO_CLOUD=1 ollama serve`.
3. Turn off Wi-Fi and unplug Ethernet, then run demo commands 1 to 4 again.
4. While an answer is being written, `ollama ps` should show `100% CPU`.

Expert mode refuses any `llm.base_url` that is not this computer, ignores proxy settings and
redirects, and refuses Ollama cloud models. Offline, the dashboard uses fallback fonts, and
ModalFit's plots do not draw because Plotly comes from a CDN.

## Deploy ModalFit + assistant to a server

```bash
export ORNL_HOST=user@server                 # target machine
export ORNL_JUMP=your_id@login1.ornl.gov     # SSH jump host
export ORNL_KEY=~/.ssh/your_key.pem

bash deploy_to_ornl.sh         # dry run: lists what would be copied
bash deploy_to_ornl.sh --go    # copy to ~/modalfit/app/releases/chat_integration/
```

The script never deletes remote files and never copies the database or a site
`templates/index.html`. On the server:

1. `pip install openai pyyaml pyserial` in ModalFit's environment.
2. Run `ollama serve` with `qwen2.5:3b` pulled. For Expert mode also pull `nomic-embed-text`,
   install `poppler-utils`, and set `CNMS_EXPERT_INDEX` to a path outside the release folder.
3. Try the build with `modalfit --release chat_integration`.

Neither the dashboard nor ModalFit has a login, and the agent can drive instruments. Both listen on
`127.0.0.1` by default. Don't open them up beyond a lab network you trust.

## Architecture

Click the diagram to see it full size.

[![Architecture diagram: the dashboard, terminal chat and ModalFit use a shared agent core, which calls the local Ollama model, the NanoVNA driver and the materials database](docs/architecture.png)](docs/architecture.png)

Diagram generated with [GitDiagram](https://gitdiagram.com/zackwoodel-debug/cnms-agent).

## Layout

```
agent_core/   config.py  hardware.py  tools.py  agent.py  kb.py  web.py
agent_core/expert/  Expert mode: ingest, corpus, checks, workflow, ollama, web, view.js
examples/     demo corpus and manifest template for Expert mode
HANDOFF.md    supervised demo, off switch, rollback, CPU-only trial
web/          Quark dashboard (index.html, quark.css, quark.js)
web_ui.py     dashboard server (:8501)      cli.py   terminal chat
config.yaml   model, hardware mode, paths   tests/test_agent.py  test_expert.py
modalfit_chat/  ModalFit + /api/chat + Assistant drawer (static/js/chat.js)
multimules/     MultiMULES instrument GUI    database/  materials DB (not in git)
```

## Tests

```bash
python tests/test_agent.py     # no hardware, no Ollama needed; needs the materials database
python tests/test_expert.py    # Expert mode: synthetic documents, fake Ollama
```

You do need the materials database in place. The test puts a fake NanoVNA on a pseudo-terminal behind
the real serial bridge, then runs sweeps, the BVD fit and a full calibration through it, including
the backup of the old file. It also checks the saved checksums, the database tools and both web
servers.

## Troubleshooting

| Symptom | Fix |
|---|---|
| "No NanoVNA found" | Use a data USB-C cable, switch the VNA on, check `ls /dev/cu.usbmodem*`. Linux: `sudo usermod -aG dialout $USER`, then log back in |
| "already in use by another session" | Disconnect the MultiMULES QCM card or the other user |
| "Cannot reach Ollama" | `ollama serve`, then `ollama pull qwen2.5:3b` |
| Port 5000 already in use | On macOS, AirPlay Receiver uses it. Set `MODALFIT_PORT=5001` |
| "No materials database" | Put the `.sqlite` file in `database/`, or set `MODALFIT_MATERIALS_DB` |
| CompleteEASE unreachable | Add its address to `completeease_hosts` in `config.yaml` and make sure you're on the same subnet. Allow inbound TCP 4444–4446 and 4455 in its firewall. Ask the agent: *"CompleteEASE firewall"* |

## Credits

- **ModalFit** (`modalfit_chat/`) builds on [agauer/modalfit](https://github.com/agauer/modalfit).
- **MultiMULES** (`multimules/`) builds on the instrument modules in
  [IMES](https://github.com/ericmuckley/IMES) by Eric Muckley.
- `multimules/imes_libs/sark.py` includes code by Melchor Varela (EA4FRB) under the MIT License;
  its notice is kept in the file.
- Physics backends: [refnx](https://github.com/refnx/refnx),
  [refellips](https://github.com/refnx/refellips) and
  [PyMoosh](https://github.com/AnMoreau/PyMoosh).

## License

I haven't chosen a license for this repository yet. The ModalFit and IMES code belongs to its original
authors. Please ask before you reuse or redistribute any of it.
