# Expert mode: supervised handoff

Expert mode is a page finder with a few built-in physics checks. A person who knows the instrument
must be present, and must open the cited page before acting on an answer.

| Verdict | State |
|---|---|
| Supervised SE demo on the development Mac | Ready, with the script below |
| CPU-only use on another computer | **Not verified.** Run the trial below |
| The CNMS instrument (model, CompleteEASE version, lab procedure) | **Not verified.** Nothing indexed describes it |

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

**Once, online.** Install [Miniconda](https://docs.conda.io/en/latest/miniconda.html),
[Ollama](https://ollama.com/download) and Poppler (`brew install poppler` or
`sudo apt install poppler-utils`). Then, in the project folder:

```bash
bash setup.sh          # Python packages, qwen2.5:3b (about 2 GB), nomic-embed-text (about 300 MB)
```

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
5. A CNMS procedure needs "CNMS" in its manifest title and `source_type: lab_procedure`. Without one,
   questions about "our" or the CNMS instrument are not answered.
