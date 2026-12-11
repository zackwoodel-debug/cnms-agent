"""
paths.py -- the one place ModalFit decides where things live
============================================================

Everything is rooted in the user's home directory, never in the directory
the code happens to be running from (a release directory is replaceable
and must stay read-only):

    ~/modalfit/
        app/releases/2026-09-22/       application builds (dated)
        app/releases/current  ->  2026-09-22    the STABLE build (what runs)
        database/releases/2026-09-22/  materials-db snapshots (dated)
        database/releases/current  ->  2026-09-22  the STABLE database
        data/uploads/<session>/        uploads, DataFed pulls, exports
        data/.secret                   persistent session secret (--lan)
        pyproject.toml, uv.lock        dependencies (when managed with uv)
        .venv/                         Python environment shared by builds
        modalfit.conf                  launcher / server settings

Overrides (environment):
    MODALFIT_ROOT        the ~/modalfit directory itself
    MODALFIT_DB_ROOT     the database/ directory
    MODALFIT_DATA_DIR    the data/ directory
    MODALFIT_MATERIALS_DB  one specific .db file (skips discovery)

`current` symlinks are resolved when used, not at import, so promoting a
database release takes effect on the next request without a restart.
"""
from __future__ import annotations

import os
from pathlib import Path


def _env_path(var: str, default: Path) -> Path:
    raw = os.environ.get(var, "").strip()
    return Path(raw).expanduser() if raw else default


ROOT = _env_path("MODALFIT_ROOT", Path.home() / "modalfit")

APP_RELEASES = ROOT / "app" / "releases"
APP_CURRENT = APP_RELEASES / "current"

DB_ROOT = _env_path("MODALFIT_DB_ROOT", ROOT / "database")
DB_RELEASES = DB_ROOT / "releases"
DB_CURRENT = DB_RELEASES / "current"

DATA_DIR = _env_path("MODALFIT_DATA_DIR", ROOT / "data")
UPLOAD_DIR = DATA_DIR / "uploads"

CURRENT_LINK = "current"


def release_name(path: Path) -> str:
    """Version name of the release directory containing `path`."""
    rp = Path(path).resolve()
    for parent in [rp, *rp.parents]:
        if parent.parent.name == "releases":
            return parent.name
    return rp.parent.name


def running_app_release() -> str:
    """Which app build this process is (e.g. '2026-09-22'), or 'dev' when run
    outside ~/modalfit/app/releases."""
    here = Path(__file__).resolve()
    try:
        here.relative_to(APP_RELEASES.resolve())
    except (ValueError, OSError):
        return "dev"
    return release_name(here)
