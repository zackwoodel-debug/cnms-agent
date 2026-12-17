"""Characterization & instrument expert (SPEC 4): SE, XRR, NR, QCM. MCP over streamable HTTP or stdio.
    python -m agent_core.instrument_server            # streamable HTTP on MCP_HOST:INSTRUMENT_MCP_PORT (127.0.0.1:8766)
    python -m agent_core.instrument_server --stdio
Reuses Expert mode (cited answers from the indexed manuals), its deterministic checks, and the agent's fit tools.
No tool here drives hardware; results are not written to the database (that is the explicit Save in layer B).
"""
import sys

from mcp.server.mcpserver import MCPServer

from agent_core import tools as T
from agent_core.expert import checks, se
from agent_core.expert_mcp import env, expert_tool

server = MCPServer("cnms-instrument", instructions="Characterization experts, one per technique: ask_se, ask_xrr, ask_nr, "
                   "ask_qcm give cited answers from that technique's manuals and SOPs (ask_instrument_rag for questions "
                   "spanning techniques); validate_instrument_params checks numbers "
                   "before a measurement or fit. Every tool answers {status, summary, data, provenance, warnings}.")

CHECKS = {"specular_q": checks.specular_q, "xrr_ras": checks.xrr_ras, "nr_data": checks.nr_data,
          "qcm_sauerbrey": checks.qcm_sauerbrey, "se_psi_delta": se.psi_delta, "se_forward": se.se_forward}


def _cited(r):
    return sorted({f"{c.get('title')} {c.get('locator') or ''}".strip() for c in r.get("citations", [])})


def _summary(r):
    return f"{r['state']}: {len(r['answer'])} statements, {len(r['citations'])} citations"


def _ask(query, technique=None):
    """Expert mode on one question; technique pins the documents and checks to SE, XRR, NR or QCM."""
    from agent_core.expert import workflow
    if not isinstance(query, str) or not 2 <= len(query) <= 2000:
        raise ValueError("query must be 2-2000 characters")
    for event in workflow.run(query, request={"technique": technique} if technique else None):
        if event["type"] == "error":
            return {"ok": False, "error": event["message"]}
        if event["type"] == "expert":
            r = event["result"]
            return {**r, "technique": technique,
                    "warnings": r.get("retrieval", {}).get("warnings", []) + ([r["notice"]] if r.get("notice") else [])}
    return {"ok": False, "error": "the expert gave no answer"}


def _technique_agent(tech, about):
    def agent(query: str) -> dict:
        return _ask(query, tech)
    agent.__name__ = f"ask_{tech.lower()}"
    agent.__doc__ = (f"Ask the {tech} expert ({about}). Answers only from the indexed {tech} manuals, SOPs and group "
                     f"guides, with citations, and runs the {tech} physics checks on any numbers in the question. "
                     "state is answered, blocked (a check failed or evidence is missing) or abstained (the documents "
                     "do not say). Takes up to a minute.")
    return expert_tool(server, summary=_summary, provenance=lambda r: {
        "technique": tech, "citations": _cited(r), "retrieval": r.get("retrieval", {}).get("mode")})(agent)


ask_se = _technique_agent("SE", "spectroscopic ellipsometry: CompleteEASE, Psi/Delta, optical models, n and k")
ask_xrr = _technique_agent("XRR", "X-ray reflectivity: Q, angles, footprint, density, roughness, Rigaku data")
ask_nr = _technique_agent("NR", "neutron reflectometry: SLD, Q resolution, refnx, beamline data")
ask_qcm = _technique_agent("QCM", "quartz crystal microbalance: Sauerbrey, overtones, dissipation, viscoelastic films")


@expert_tool(server, summary=_summary,
             provenance=lambda r: {"citations": _cited(r), "retrieval": r.get("retrieval", {}).get("mode")})
def ask_instrument_rag(query: str) -> dict:
    """Ask the instrument experts a question that spans several techniques (for example XRR and NR on one film);
    for one technique use ask_se, ask_xrr, ask_nr or ask_qcm. Cited answers and physics checks, as those do."""
    return _ask(query)


@expert_tool(server, summary=lambda r: f"{r.get('check')}: {r.get('status')}"
             + (f" ({'; '.join(r.get('reasons') or [])})" if r.get("reasons") else ""),
             provenance=lambda r: {"check": r.get("check"), "sources": r.get("sources")})
def validate_instrument_params(check: str, params: dict) -> dict:
    """Check measurement or fit parameters before using them. check is one of: specular_q (angle_deg,
    convention theta|2theta, wavelength_angstrom, optional claimed_q), xrr_ras, nr_data (columns, q_unit, dq,
    loader), qcm_sauerbrey (delta_f_hz, delta_f_kind, overtone, baseline, medium, film, dissipation,
    calibration), se_psi_delta (r_p, r_s, rho_convention), se_forward. Missing inputs are listed, never guessed.
    status is pass, warn, fail or insufficient_evidence."""
    if check not in CHECKS:
        raise ValueError(f"unknown check {check!r}; use one of {', '.join(CHECKS)}")
    if not isinstance(params, dict) or len(params) > 30:
        raise ValueError("params must be an object with at most 30 entries")
    r = CHECKS[check]({k: str(v) for k, v in params.items()})
    if r["status"] in ("fail", "insufficient_evidence"):
        return {**r, "ok": False, "error": f"{check}: {r['status']}: " + "; ".join(r.get("reasons") or [])}
    return {**r, "warnings": (r.get("reasons") or []) if r["status"] == "warn" else []}


@expert_tool(server, summary=lambda r: r.get("summary") or "growth fit done",
             provenance=lambda r: {"file": r.get("file"), "method": "ModalFit in-situ growth fit"})
def fit_qcm_growth(file_path: str, film: str, substrate: str, fit_density: bool = False) -> dict:
    """Fit film thickness (and optionally density) against time from a saved CompleteEASE .SE or .iSE file on
    this computer."""
    return T.track_insitu_growth(file_path, film, substrate, fit_density)


@expert_tool(server, summary=lambda r: r.get("summary") or "slab model built",
             provenance=lambda r: {"method": "ModalFit slab model"})
def build_slab_model(substrate_key: str = "library:quartz_at_cut", layers_json: str = "[]") -> dict:
    """Build or explain a thin-film slab model (substrate + layers with thickness, roughness, density, SLD, n/k)
    shared by the XRR, NR, QCM, SE and SPR fits."""
    return T.build_or_explain_slab_model(substrate_key, layers_json)


if __name__ == "__main__":
    if "--stdio" in sys.argv:
        server.run()
    else:
        server.run("streamable-http", host=env("MCP_HOST", "127.0.0.1"), port=int(env("INSTRUMENT_MCP_PORT", 8766)))
