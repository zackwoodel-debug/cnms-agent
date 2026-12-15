# CNMS Lab Agent

A lab assistant for thin-film work at CNMS. It runs on your own computer and connects three things we
use a lot: a NanoVNA-H4 for QCM (quartz crystal microbalance) sweeps, a materials database, and the
ModalFit fitting app. Ask it questions in plain English, or just press the buttons.

It can:

- find the NanoVNA over USB or an SSH tunnel, and walk you through a SOL calibration
- take a QCM sweep (f₀, D, Δf, ΔD) and save it as `.s1p` and `.csv`, with checksums
- look up n, k, SLD and density, and tell you when a value is missing
- build slab models for ModalFit
- answer questions from your own manuals and papers, with the page it used ([Expert mode](#expert-mode))

The language model runs locally in [Ollama](https://ollama.com), so with the default settings your
prompts and data stay on your machine. The tools never make up a measurement. If no instrument is
connected, you get instructions for connecting one.

[Install](#install) · [Run](#run) · [Configure](#configure) · [NanoVNA](#connect-the-nanovna) ·
[Data](#data-and-calibration) · [Expert mode](#expert-mode) · [Security](#security) ·
[Troubleshooting](#troubleshooting) · [How it works](#how-it-works) · [Tests](#tests) · [License](#license)

## Install

### What you need

| | Notes |
|---|---|
| macOS or Linux | WSL2 should work too. Native Windows won't, because setup is a bash script |
| [Miniconda](https://docs.conda.io/en/latest/miniconda.html) | Setup makes its own Python 3.11 environment |
| [Ollama](https://ollama.com/download) | Runs the language model. No GPU needed |
| Disk space | About 2.5 GB for the two models and 300 MB for the database, plus the Python packages |
| Materials database | `materials-db-v0.22.0.sqlite`. It isn't in this repository, so ask me for a copy |
| Poppler | Only for reading PDFs in Expert mode: `brew install poppler` or `sudo apt install poppler-utils` |
| NanoVNA-H4 | Only if you want to take measurements |

### Set it up

1. Get the code and run the setup script. It creates a conda environment called `cnms-agent`, installs
   the packages and downloads the models. You can run it again later without harm.

   ```bash
   git clone https://github.com/zackwoodel-debug/cnms-agent.git
   cd cnms-agent
   bash setup.sh
   ```

2. Put the database in place.

   ```bash
   mkdir -p database
   cp /path/to/materials-db-v0.22.0.sqlite database/
   ```

   The apps start without it, but material searches and any slab model that needs it won't work.

3. Check the install. Neither test needs an instrument or Ollama, and both should finish without failures.

   ```bash
   conda activate cnms-agent
   python tests/test_expert.py
   python tests/test_agent.py      # needs the database from step 2
   ```

4. Start the dashboard and open http://localhost:8501.

   ```bash
   python web_ui.py
   ```

To update later, run `git pull` and then `bash setup.sh`.

## Run

Activate the environment first (`conda activate cnms-agent`), then start whichever one you need from the
project folder.

| | Command | Good for |
|---|---|---|
| Dashboard | `python web_ui.py`, then http://localhost:8501 | Scanning, calibrating, sweeping, material searches and chat |
| ModalFit | `cd modalfit_chat && MODALFIT_PORT=5001 python server.py`, then http://localhost:5001 | Fitting. The Assistant button is at the top right |
| Terminal | `python cli.py` | `/scan`, `/calibrate`, `/sweep 4.95 5.05`, `/materials PMMA XRR`, `/model quartz_at_cut Gold:500` |

ModalFit's own default is port 5000, but AirPlay Receiver usually has that one on a Mac.

Buttons and slash commands skip the language model and call the tools directly, so they do the same
thing every time. Chat is better when you have a question or want to combine steps. The models are
small and do get things wrong, so check the tool card before you rely on a number from chat.

## Configure

Most people won't need to change anything. Settings are in `config.yaml`; these are the ones that come up:

| To change | Set |
|---|---|
| Language model | `llm.model`: `qwen2.5:3b` (default), `qwen2.5-coder:3b` or `llama3.2:3b` |
| Location of the database | `paths.materials_db`, or `MODALFIT_MATERIALS_DB=/path/to/file.sqlite` |
| Where sweeps are saved | `paths.data_dir`, or `MULES_DATA_ROOT=/path/to/folder` |
| NanoVNA port | `NANOVNA_PORT=/dev/cu.usbmodem101` |
| CompleteEASE computer | `hardware.completeease_hosts` |

Setup only downloads the default model. Get the others with, for example, `ollama pull llama3.2:3b`. In our
testing `qwen2.5:3b` stuck closest to the tool results.

## Connect the NanoVNA

Plug it in with a USB cable that carries data, switch it on, and click **Scan NanoVNA**. The agent
tries these in order and uses the first one it finds:

1. The port in `NANOVNA_PORT`, such as `/dev/cu.usbmodem101`, `COM5` or `socket://127.0.0.1:4456`.
2. Local USB. On macOS it only uses `/dev/cu.usbmodem*`, because opening the `/dev/tty.*` version hangs.
3. An SSH tunnel at `socket://127.0.0.1:4456`, for when the agent runs on a server and the VNA is
   plugged into your laptop.

For the tunnel, run these on the laptop and replace the names in capitals:

```bash
python multimules/imes_libs/filexfer.py --serve-serial      # keep this running
ssh -J YOUR_ORNL_ID@login1.ornl.gov -i ~/.ssh/YOUR_KEY.pem \
    -L 5000:localhost:5000 -L 6080:localhost:6080 -R 4456:localhost:4456 \
    USER@SERVER_IP
```

Only one program can use the VNA at a time. If the MultiMULES GUI has it open, the agent can't connect.

## Data and calibration

Sweeps are saved in a `YYYYMMDD` folder under `~/multimules/data` if that exists, otherwise `./data`.
Each one writes a `.s1p`, a `.csv` and a `_meta.json` with the units, firmware, port, calibration file
and checksums.

Measure the bare crystal first. Δf and ΔD are calculated against the first sweep in the same folder whose
f₀ falls in the window, so if that one wasn't the bare crystal, the shifts won't mean what you think.

The calibration is in `multimules/Calibrations/nanovna_sol_cal.npz` and covers 4.5 to 88 MHz. The agent
refuses sweeps outside that range. Saving a new calibration backs up the old one.

## Expert mode

Expert mode answers from documents you give it and shows the page behind each statement. Python code, not
the language model, does the calculations it supports, such as Q from an XRR angle. It can't reach the
instruments. Turn it on with the checkbox in the dashboard or in ModalFit's Assistant.

No manuals or papers are included, so try it with the small demo set first:

```bash
python -m agent_core.expert index examples/expert_demo --index expert_data/demo.sqlite
python -m agent_core.expert ask "How does Kiessig fringe spacing relate to film thickness in XRR?" --index expert_data/demo.sqlite
```

Treat it as a way to find the right page, then read the page. In a first test on real ellipsometry manuals,
3 of 6 new questions got a good answer, 2 a partial one and 1 a wrong one. There are no real XRR or NR
documents behind it yet, and for QCM only one sensor data sheet has been tried.

- [docs/expert_mode.md](docs/expert_mode.md): adding documents, what each check covers, offline use
- [HANDOFF.md](HANDOFF.md): a supervised walkthrough, known wrong answers, open items
- [docs/source_checklist.md](docs/source_checklist.md): the documents we still need

## Security

There is no login, and the agent can drive instruments. Both servers listen only on your own computer by
default. Starting one with `--host 0.0.0.0` lets anyone on that network use the instruments, so only do
that on a lab network you trust.

Requests from other websites are refused. If you open the pages under a name other than `localhost`, an IP
address or the computer's own name, add it with `CNMS_ALLOWED_HOSTS=name1,name2`.

## Troubleshooting

| What you see | What to do |
|---|---|
| "No NanoVNA found" | Try another USB cable (many only charge), switch the VNA on, and look for it with `ls /dev/cu.usbmodem*`. On Linux, run `sudo usermod -aG dialout $USER` and log in again |
| "already in use by another session" | Disconnect the MultiMULES QCM card, or ask whoever is using it |
| "Cannot reach Ollama" | Run `ollama serve`, then `ollama pull qwen2.5:3b` |
| Port 5000 already in use | Set `MODALFIT_PORT=5001` |
| "No materials database" | Put the `.sqlite` file in `database/`, or set `MODALFIT_MATERIALS_DB` |
| CompleteEASE unreachable | Add its address to `completeease_hosts` in `config.yaml`, check that both computers are on the same subnet, and allow inbound TCP 4444-4446 and 4455 in its firewall |

## How it works

[![Architecture diagram: the dashboard, terminal chat and ModalFit use a shared agent core, which calls the local Ollama model, the NanoVNA driver and the materials database](docs/architecture.png)](docs/architecture.png)

Diagram generated with [GitDiagram](https://gitdiagram.com/zackwoodel-debug/cnms-agent).

Diagram made with [GitDiagram](https://gitdiagram.com/zackwoodel-debug/cnms-agent). Click it for full size. It doesn't
show Expert mode.

A request goes like this:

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

| Folder or file | Contents |
|---|---|
| `agent_core/` | The agent, its tools and the NanoVNA and database access. Expert mode is in `agent_core/expert/` |
| `web_ui.py`, `web/` | Dashboard server and page |
| `cli.py` | Terminal chat |
| `modalfit_chat/` | ModalFit with the Assistant ([README](modalfit_chat/README.md)) |
| `multimules/` | MultiMULES instrument GUI ([README](multimules/README_MultiMULES.md)) |
| `examples/` | Expert mode demo set, manifest template and a starting model for XRR |
| `database/`, `expert_data/` | Your database and documents. Git ignores both |

## Deploy to a server

`deploy_to_ornl.sh` copies ModalFit and the assistant to a server over SSH. Without `--go` it only lists
what it would copy.

```bash
export ORNL_HOST=user@server
export ORNL_JUMP=your_id@login1.ornl.gov     # SSH jump host
export ORNL_KEY=~/.ssh/your_key.pem

bash deploy_to_ornl.sh
bash deploy_to_ornl.sh --go      # copies to ~/modalfit/app/releases/chat_integration/
```

It never deletes files on the server, and it leaves out the database and any site-specific
`templates/index.html`. Then, on the server:

1. Run `pip install openai pyyaml pyserial` in ModalFit's environment.
2. Run `ollama serve` and pull `qwen2.5:3b`. For Expert mode, also pull `nomic-embed-text`, install
   `poppler-utils`, and set `CNMS_EXPERT_INDEX` to a path outside the release folder.
3. Try it with `modalfit --release chat_integration`.

Read [Security](#security) before you make it reachable by anyone else.

## Tests

```bash
python tests/test_agent.py     # needs the materials database
python tests/test_expert.py
```

`test_agent.py` puts a fake NanoVNA behind the real serial code and runs sweeps, the resonance fit and a
full calibration through it. `test_expert.py` uses made-up documents and a fake model. So passing tests
don't tell you how good the live answers are.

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
