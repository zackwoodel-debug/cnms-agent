"""Streaming tool-calling loop over Ollama's OpenAI-compatible API.

Agent(model).stream(history) yields events:
  {"type": "text", "delta": str}
  {"type": "tool_call", "name": str, "args": dict}
  {"type": "tool_result", "name": str, "result": dict}
  {"type": "error", "message": str}
history = [{"role": "user"|"assistant", "content": str}, ...]
"""
import json
import os
import re

from . import config, tools

SYSTEM = (
    "You are the CNMS lab assistant at ORNL for MultiMULES (NanoVNA-H4 QCM sweeps, SOL "
    "calibration) and ModalFit (materials database, slab models for SE/SPR/QCM/XRR/NR). "
    "Use a tool for every hardware action, measurement, material property or setup fact. "
    "When the user pastes an error message or traceback, call explain_error with it, then say what "
    "raised it, why, and the fix. "
    "Never invent measurement values or material data; if a tool reports an error, explain it "
    "and give its fix steps. Only run calibration standards after the user confirms the "
    "standard is connected. Greetings and 'what can you do' need no tool: say you can scan "
    "for the NanoVNA, run SOL calibration, take QCM sweeps, search the materials database, "
    "build slab models, look up calculated band gaps and stability, follow film thickness in a saved "
    "ellipsometry file and help with lab setup. "
    "To compute a total energy with Quantum ESPRESSO, call run_scf with the formula, only when the user asks to "
    "run a calculation; report the energy, convergence, k-grid, which structure it used and every warning. "
    "For how-to, settings or interpretation questions about one technique call its expert: ask_se, ask_xrr, "
    "ask_nr or ask_qcm, and cite what it returns. "
    "When the user asks to build and fit a stack, run the whole workflow, verify a model or test the solver, "
    "call run_verified_fit_pipeline once with the substrate and layers; then give its summary, every failed check "
    "with what it means, and the experts' main points. For a later 'why is this value justified' question, answer "
    "from the [pipeline report] in the conversation and cite its checks and expert citations. "
    "For 'what growth conditions worked' or 'has anyone grown X on Y' questions call find_growth_precedent; give its "
    "status, each precedent's source and measured evidence, failed runs, the fields that did not match, and the "
    "evidence requests. Never turn precedents into a recipe or a range, and say the application FOM is not scored. "
    "For cutoffs call recommended_cutoffs; for other QE input settings call ask_dft_docs and quote it. To check an angle, wavelength, Q or QCM "
    "frequency shift call validate_instrument_params. Never state a constant or setting no tool returned. "
    "For calculated band gap, stability or permittivity of a formula, call search_calculated_db and say the "
    "values are calculated, not measured. For thickness or growth rate from a saved .SE or .iSE file, call "
    "track_insitu_growth with the file path and the film and substrate optical dataset keys. "
    "What each technique measures: SE (ellipsometry) gives n, k and film thickness; SPR, XRR and "
    "NR give thickness, SLD and density; QCM (the NanoVNA here) measures mass and viscoelastic "
    "loading of a quartz crystal (f0, dissipation) and can NOT measure refractive index. For "
    "'what is the n, k or density of X', call search_materials_db and quote only numbers from its "
    "result, never from memory. Questions like 'how do I', 'set up' or 'plan an experiment' "
    "are answered in words: do NOT call acquire_qcm_sweep, guided_sol_calibration or "
    "scan_hardware unless the user clearly asks to run, take, scan or calibrate now. For "
    "refractive index of a material, suggest SE and look it up in the materials database. "
    "Never write JSON, code blocks or tool names in your answer text: either call the tool, or "
    "answer in at most 4 plain sentences and offer the next step. Answer briefly, with units. "
    # qwen2.5:14b otherwise often writes a garbled Thai preamble before a tool call (seen in half of runs, 2026-12-16)
    "Always write in English. Do not write anything before calling a tool."
)

# one call per line; the name may be unquoted (seen from qwen2.5-coder:3b)
_CALL_RE = re.compile(r'"name"\s*:\s*"?(\w+)"?\s*(?:,\s*"(?:arguments|parameters)"\s*:\s*'
                      r'(\{.*\}))?\s*\}\s*$', re.M)


def _text_tool_calls(text):
    """Small models sometimes print calls as JSON-ish text (one per line, maybe
    fenced) instead of using tool_calls. Returns {i: call} or {}.
    Lines cut off by max_tokens simply don't match."""
    body = re.sub(r"```(?:json)?", "", text or "")
    calls = {}
    for name, args in _CALL_RE.findall(body):
        if name not in tools.TOOLS:
            return {}
        try:
            args = json.dumps(json.loads(args or "{}"))
        except ValueError:
            args = "{}"
        calls[len(calls)] = {"id": f"text-call-{len(calls)}", "name": name, "args": args}
        break           # a list of calls in text is the model rambling, not a plan: take one
    return calls


def _render(results):
    """Plain-text fallback when the model cannot phrase an answer itself."""
    lines = []
    for r in results:
        if r.get("error"):
            lines.append("Problem: " + str(r["error"]))
        for k, v in r.items():
            if k not in ("ok", "error"):
                lines.append(f"{k}: {v if isinstance(v, str) else json.dumps(v, default=str)}")
    return "\n".join(lines)


def _key(call):
    try:
        return call["name"], json.dumps(json.loads(call["args"] or "{}"), sort_keys=True)
    except ValueError:
        return call["name"], call["args"]


class Agent:
    def __init__(self, model=None):
        from openai import OpenAI          # lazy: ModalFit must start without it
        llm = config.CFG["llm"]
        self.cfg = llm
        self.model = model or llm["model"]
        # key for an approved server such as CNMS vLLM; Ollama ignores it
        self.client = OpenAI(base_url=llm["base_url"], api_key=os.environ.get("CNMS_VLLM_API_KEY") or "ollama")

    def stream(self, history):
        import openai
        messages = [{"role": "system", "content": SYSTEM}] + list(history)[-self.cfg["max_history"]:]
        seen, allow_tools, results = set(), True, []
        for rnd in range(int(self.cfg["max_tool_rounds"]) + 1):
            # last round, or the model repeated itself: answer from what it has
            allow_tools = allow_tools and rnd < int(self.cfg["max_tool_rounds"])
            extra = {"tools": tools.SCHEMAS} if allow_tools else {}
            text, calls = "", {}
            held = None             # buffer text that may turn out to be a JSON tool call
            try:
                resp = self.client.chat.completions.create(
                    model=self.model, messages=messages, temperature=self.cfg["temperature"],
                    max_tokens=int(self.cfg.get("max_tokens", 700)), stream=True, **extra)
                for chunk in resp:
                    if not chunk.choices:
                        continue
                    d = chunk.choices[0].delta
                    if d.content:
                        text += d.content
                        if held is None and text.lstrip()[:1] in ("{", "`"):
                            held = True
                        if not held:
                            yield {"type": "text", "delta": d.content}
                    for tc in d.tool_calls or []:
                        i = tc.index if tc.index is not None else len(calls)
                        c = calls.setdefault(i, {"id": "", "name": "", "args": ""})
                        c["id"] = tc.id or c["id"] or f"call_{i}"
                        if tc.function and tc.function.name:
                            c["name"] += tc.function.name
                        if tc.function and tc.function.arguments:
                            c["args"] += tc.function.arguments
            except openai.APIConnectionError:
                yield {"type": "error", "message":
                       f"Cannot reach Ollama at {self.cfg['base_url']}. Start it with "
                       f"`ollama serve` (and `ollama pull {self.model}`)."}
                return
            except openai.NotFoundError:
                yield {"type": "error", "message":
                       f"Model {self.model} is not installed: run `ollama pull {self.model}`."}
                return
            except openai.APIError as e:
                yield {"type": "error", "message": f"LLM error: {e}"}
                return
            if not calls and held:
                calls = _text_tool_calls(text)
                if calls:
                    text = ""
                else:                    # plain text, or the tool JSON echoed back
                    try:
                        obj = json.loads(re.sub(r"```(?:json)?", "", text).strip())
                    except ValueError:
                        obj = None
                    yield {"type": "text", "delta": _render([obj]) if isinstance(obj, dict) else text}
            if not calls:
                return
            if not allow_tools:          # model still emits calls with tools off: stop here
                yield {"type": "text", "delta": _render(results) if results else
                       "Sorry, I could not work that out; try rephrasing or a / command."}
                return
            fresh = {i: c for i, c in calls.items() if _key(c) not in seen}
            if not fresh:                # same call again: small models loop here
                allow_tools = False
                continue
            calls = dict(list(fresh.items())[:3])
            seen.update(_key(c) for c in calls.values())
            messages.append({"role": "assistant", "content": text or "", "tool_calls": [
                {"id": c["id"], "type": "function",
                 "function": {"name": c["name"], "arguments": c["args"] or "{}"}}
                for c in calls.values()]})
            for c in calls.values():
                try:
                    args = json.loads(c["args"] or "{}")
                except ValueError:
                    args = {}
                yield {"type": "tool_call", "name": c["name"], "args": args}
                result = tools.run_tool(c["name"], args)
                yield {"type": "tool_result", "name": c["name"], "result": result}
                results.append(result)
                messages.append({"role": "tool", "tool_call_id": c["id"],
                                 "content": tools.compact(result)})
