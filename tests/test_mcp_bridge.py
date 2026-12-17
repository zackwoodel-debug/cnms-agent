"""MCP bridge (SPEC 4): a ModalFit tool registry gains the expert servers' tools. Needs ./manage_experts.sh start.
    python tests/test_mcp_bridge.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent_core import mcp_bridge as B  # noqa: E402

ok, fail = [0], [0]


def check(name, cond, info=""):
    (ok if cond else fail)[0] += 1
    print(("  ok    " if cond else "  FAIL  ") + name + ("" if cond else f"  {str(info)[:300]}"))


TOOLS, SCHEMAS = {"run_scf": lambda: "local"}, []
added = B.register(TOOLS, SCHEMAS, "http://127.0.0.1:8765/mcp, http://127.0.0.1:8766/mcp, http://127.0.0.1:9/mcp")
check("tools from both servers added", {"search_materials", "recommended_cutoffs", "ask_instrument_rag",
                                        "validate_instrument_params"} <= set(added), added)
check("an existing local tool is not replaced", TOOLS["run_scf"]() == "local" and "run_scf" not in added, added)
check("schemas are chat-completions function schemas", all(s["type"] == "function" and s["function"]["parameters"]
                                                          for s in SCHEMAS) and len(SCHEMAS) == len(added), SCHEMAS[:1])
r = TOOLS["recommended_cutoffs"](formula="ZnO")
check("calling a bridged tool returns the expert envelope", r.get("status") == "ok" and r["data"]["ecutwfc_ry"] == 84, r)
r = TOOLS["search_materials"](formula="not a formula")
check("bad input comes back as status error", r.get("status") == "error", r)
check("an unreachable server is skipped, not fatal", any("127.0.0.1:9" in w for w in B.WARNINGS), B.WARNINGS)
print("%d passed, %d failed" % (ok[0], fail[0]))
sys.exit(1 if fail[0] else 0)
