"""Settings + import paths. Imported first by every agent_core module.

Works in two layouts:
  local:     ~/cnms-agent/{agent_core, multimules, modalfit_chat, database}
  deployed:  ~/modalfit/app/releases/chat_integration/{server.py, agent_core}
             with MultiMULES at ~/multimules/app/releases/current
"""
import os
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
HOME = Path.home()

_DEFAULTS = {
    "llm": {"base_url": "http://localhost:11434/v1", "model": "qwen2.5-coder:3b",
            "allowed_models": ["qwen2.5-coder:3b", "qwen2.5:3b", "llama3.2:3b"],
            "temperature": 0.2, "max_tool_rounds": 4, "max_history": 12,
            "tool_result_chars": 2500},
    "hardware": {"mode": "auto", "tunnel_vna_url": "socket://127.0.0.1:4456",
                 "completeease_hosts": ["127.0.0.1:4444"]},
    "expert": {"embed_model": "nomic-embed-text", "min_similarity": 0.6, "ollama_url": "", "chat_base_url": "", "chat_model": ""},
    "paths": {"calibration": "", "materials_db": "", "data_dir": "", "expert_index": "", "materials_universe": ""},
}


def _load():
    cfg = {k: dict(v) for k, v in _DEFAULTS.items()}
    path = Path(os.environ.get("CNMS_AGENT_CONFIG", ROOT / "config.yaml"))
    if path.is_file():
        for section, values in (yaml.safe_load(path.read_text()) or {}).items():
            cfg.setdefault(section, {}).update(values or {})
    return cfg


CFG = _load()


def _first_dir(cands, marker):
    for c in cands:
        if c and (Path(c) / marker).is_file():
            return Path(c)
    return None


MULTIMULES_DIR = _first_dir(
    [os.environ.get("MULTIMULES_DIR"), ROOT / "multimules",
     HOME / "multimules" / "app" / "releases" / "current"], "imes_libs/nanovna.py")
MODALFIT_DIR = _first_dir(
    [os.environ.get("MODALFIT_APP_DIR"), ROOT / "modalfit_chat", ROOT,
     HOME / "modalfit" / "app" / "releases" / "current"], "materials_service.py")

for _d in (MULTIMULES_DIR, MODALFIT_DIR):
    if _d and str(_d) not in sys.path:
        sys.path.append(str(_d))

# nanovna.py reads NANOVNA_CAL at import; materials_service reads the DB env
# per request. Only fill them in when the operator has not.
os.environ.setdefault("MPLBACKEND", "Agg")      # nanovna imports pyplot; no GUI here
_cal = CFG["paths"].get("calibration") or (
    MULTIMULES_DIR and MULTIMULES_DIR / "Calibrations" / "nanovna_sol_cal.npz")
if _cal and "NANOVNA_CAL" not in os.environ:
    os.environ["NANOVNA_CAL"] = str(Path(_cal).expanduser())
_db = CFG["paths"].get("materials_db") or ROOT / "database" / "materials-db-v0.22.0.sqlite"
if "MODALFIT_MATERIALS_DB" not in os.environ and Path(_db).expanduser().is_file():
    os.environ["MODALFIT_MATERIALS_DB"] = str(Path(_db).expanduser())
# else: ModalFit's own discovery (~/modalfit/database/releases/current) applies


def data_root() -> Path:
    """Where sweeps go. Never inside a release directory (releases are replaceable)."""
    raw = CFG["paths"].get("data_dir") or os.environ.get("MULES_DATA_ROOT")
    if raw:
        return Path(raw).expanduser()
    if (HOME / "multimules" / "data").is_dir():
        return HOME / "multimules" / "data"
    # deployed (ROOT is a release dir): stay out of it
    return ROOT / "data" if (ROOT / "multimules").is_dir() else HOME / "cnms-agent-data"


def expert_index() -> Path:
    """Expert mode's document index (see agent_core/expert)."""
    raw = os.environ.get("CNMS_EXPERT_INDEX") or CFG["paths"].get("expert_index")
    return Path(raw).expanduser() if raw else ROOT / "expert_data" / "index.sqlite"
