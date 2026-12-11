#!/usr/bin/env python3
"""Terminal chat with the CNMS lab agent.

    python cli.py [--model qwen2.5:3b]

Slash commands run the tools directly (no LLM): /help lists them.
"""
import argparse
import json
import shlex
import sys

from agent_core import config, tools

HELP = """\
/scan                                  find the NanoVNA, firmware, calibration, CompleteEASE
/calibrate [port]                      guided Open -> Short -> Load SOL calibration (4.5-88 MHz)
/sweep START_MHZ STOP_MHZ [POINTS] [SUBDIR] [PORT]   real QCM sweep, saves .s1p/.csv/meta
/materials QUERY [SE|SPR|QCM|XRR|NR]  search the materials database
/model SUBSTRATE MATERIAL:THICK_A[,MATERIAL:THICK_A...]   build + explain a slab model
                                       e.g. /model quartz_at_cut Gold:500
/help [topic]                          this list, or lab setup help on a topic
/quit"""


def show(result):
    print(json.dumps(tools._shrink(result), indent=2, default=str))


def calibrate(port=None):
    r = tools.guided_sol_calibration(port, "start")
    show(r)
    if not r["ok"]:
        return
    step = r["next"]
    try:
        while step != "save":
            ans = input(f"\n>> {tools._CAL_STEPS[step]}. Press Enter to sweep (q to cancel): ")
            if ans.strip().lower() == "q":
                show(tools.guided_sol_calibration(step="cancel"))
                return
            r = tools.guided_sol_calibration(step=step)
            show(r)
            if r["ok"]:
                step = r["next"]
            elif "next" not in r:          # sweep failure ends the session
                return
        if input("\nSave this calibration (previous file is backed up)? [y/N] ").lower() == "y":
            show(tools.guided_sol_calibration(step="save"))
        else:
            show(tools.guided_sol_calibration(step="cancel"))
    except (KeyboardInterrupt, EOFError):
        show(tools.guided_sol_calibration(step="cancel"))


def slash(line):
    cmd, *a = shlex.split(line)
    if cmd == "/scan":
        show(tools.scan_hardware())
    elif cmd == "/calibrate":
        calibrate(a[0] if a else None)
    elif cmd == "/sweep":
        if len(a) < 2:
            return print("usage: /sweep START_MHZ STOP_MHZ [POINTS] [SUBDIR] [PORT]")
        show(tools.acquire_qcm_sweep(a[4] if len(a) > 4 else None, a[0], a[1],
                                     a[2] if len(a) > 2 else 401, a[3] if len(a) > 3 else None))
    elif cmd == "/materials":
        if not a:
            return print("usage: /materials QUERY [TECHNIQUE]")
        tech = a[-1].upper() if len(a) > 1 and a[-1].upper() in tools.TECHNIQUES else None
        show(tools.search_materials_db(" ".join(a[:-1] if tech else a), tech))
    elif cmd == "/model":
        if len(a) < 2:
            return print("usage: /model SUBSTRATE MATERIAL:THICK_A[,...]")
        layers = []
        for item in " ".join(a[1:]).split(","):
            name, _, thick = item.rpartition(":")
            layers.append({"material": name.strip(), "thickness_a": thick.strip()})
        show(tools.build_or_explain_slab_model(a[0], layers))
    elif cmd == "/help":
        print(HELP) if not a else show(tools.lab_setup_and_troubleshooting(" ".join(a)))
    elif cmd in ("/quit", "/exit"):
        sys.exit(0)
    else:
        print("unknown command; /help")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--model", help="Ollama model (default from config.yaml: %s)"
                    % config.CFG["llm"]["model"])
    args = ap.parse_args()
    from agent_core.agent import Agent
    agent = Agent(args.model)
    print(f"CNMS lab agent ({agent.model}). Type a question, or /help. Ctrl-D to quit.")
    history = []
    while True:
        try:
            line = input("\nyou> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if not line:
            continue
        if line.startswith("/"):
            try:
                slash(line)
            except ValueError as e:          # shlex: unbalanced quotes
                print(f"could not parse command: {e}")
            continue
        history.append({"role": "user", "content": line})
        answer = ""
        print("agent> ", end="", flush=True)
        for ev in agent.stream(history):
            if ev["type"] == "text":
                answer += ev["delta"]
                print(ev["delta"], end="", flush=True)
            elif ev["type"] == "tool_call":
                print(f"\n  [{ev['name']} {json.dumps(ev['args'])}]", flush=True)
            elif ev["type"] == "tool_result" and not ev["result"].get("ok", True):
                print(f"  [failed: {ev['result'].get('error')}]", flush=True)
            elif ev["type"] == "error":
                answer += ev["message"]
                print(ev["message"], end="")
        print()
        history.append({"role": "assistant", "content": answer})


if __name__ == "__main__":
    main()
