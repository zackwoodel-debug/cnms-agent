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
[Models](#models-cpu-only-friendly) · [Deployment](#deploy-modalfit--assistant-to-a-server) ·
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

## Three ways in

| | Start | For |
|---|---|---|
| **Dashboard** | `python web_ui.py`, then open http://localhost:8501 | Scan, calibrate, sweep and materials buttons, plus chat |
| **ModalFit** | `cd modalfit_chat && MODALFIT_PORT=5001 python server.py`, then open http://localhost:5001 and click **Assistant** (top right) | Asking about materials and models while you fit |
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
dashboard or with `cli.py --model`. Setup only downloads the default, so get the others yourself
first, e.g. `ollama pull llama3.2:3b`.

In our testing, `qwen2.5:3b` stuck closer to the tool results and the coder model sometimes misread
them. These are small models and they do get things wrong. Check the tool card or the raw result
before you rely on a number from chat.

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
2. Run `ollama serve` with `qwen2.5:3b` pulled.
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
web/          Quark dashboard (index.html, quark.css, quark.js)
web_ui.py     dashboard server (:8501)      cli.py   terminal chat
config.yaml   model, hardware mode, paths   tests/test_agent.py
modalfit_chat/  ModalFit + /api/chat + Assistant drawer (static/js/chat.js)
multimules/     MultiMULES instrument GUI    database/  materials DB (not in git)
```

## Tests

```bash
python tests/test_agent.py     # no hardware, no Ollama needed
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
