#!/usr/bin/env python3
"""
publish_materials_db.py -- publish a materials-db snapshot for ModalFit
=======================================================================

    python tools/publish_materials_db.py SOURCE.db [--name 2026-09-18]
        [--root ~/modalfit/database] [--with-csvs] [--strict] [--keep 5]
        [--no-promote]
    (or, with the launcher:  modalfit publish-db SOURCE.db ...)

Turns the LIVE materials database (which maintainers keep writing to) into
an immutable, verified release that ModalFit opens read-only:

    ~/modalfit/database/releases/
        2026-09-18/<SOURCE name>.db     single-file, rollback journal
        2026-09-18/*.csv                (--with-csvs: mp_id enrichment)
        2026-09-18/SHA256SUMS
        2026-09-18/PUBLISHED.json       what/when/from where
        current -> 2026-09-18           the STABLE database; swapped atomically

ModalFit finds the database there by itself (paths.py); nothing to
configure. --no-promote publishes the release without moving `current`
(promote later with: modalfit use-db 2026-09-18).

Steps, each of which aborts the publish (leaving `current` untouched):
  1. Online backup into a staging dir -- a consistent snapshot even while
     the source is being written. (Not VACUUM INTO: it breaks on the
     GENERATED columns in optical_dispersion on common SQLite builds.)
  2. journal_mode=DELETE (single file, no -wal/-shm: a WAL database on a
     read-only mount can fail to open at all), PRAGMA integrity_check.
  3. Schema check against what modalfit_export.py reads.
  4. Smoke test: export every material with modalfit_export.export_all_layers
     (--strict: the skip set must equal KNOWN_EXCLUSIONS exactly).
  5. SHA256SUMS, files made read-only, staging dir renamed into releases/,
     `current` swapped with os.replace (atomic on POSIX).
"""

import argparse
import traceback
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
# A release keeps the modules either flat beside tools/ or under app/.
for _cand in (HERE.parent / "app", HERE.parent):
    if (_cand / "materials_service.py").is_file():
        sys.path.insert(0, str(_cand))
        break
import modalfit_export as MX          # noqa: E402
import materials_service as MS        # noqa: E402
import paths                          # noqa: E402


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fail(msg):
    print(f"publish: ERROR: {msg}", file=sys.stderr)
    sys.exit(1)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1],
                                 formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog=__doc__)
    ap.add_argument("source", type=Path, help="live materials SQLite database")
    ap.add_argument("--root", type=Path, default=paths.DB_ROOT,
                    help=f"database root (default: {paths.DB_ROOT})")
    ap.add_argument("--no-promote", action="store_true",
                    help="publish without pointing releases/current at it")
    ap.add_argument("--name", default=None,
                    help="release name, a date YYYY-MM-DD (default: today; "
                         "today.2, today.3 ... if today is taken)")
    ap.add_argument("--with-csvs", action="store_true",
                    help="also copy *.csv beside the source (mp_id enrichment)")
    ap.add_argument("--allow-failures", action="store_true",
                    help="publish even if some materials raised an "
                         "unexpected exception during the export smoke "
                         "test (they are omitted from the export)")
    ap.add_argument("--strict", action="store_true",
                    help="require the export skip set to equal KNOWN_EXCLUSIONS")
    ap.add_argument("--keep", type=int, default=0,
                    help="delete all but the newest N releases (0 = keep all)")
    a = ap.parse_args(argv)

    src = a.source.resolve()
    a.root = a.root.resolve()
    if not src.is_file():
        fail(f"source database not found: {src}")
    releases = a.root / "releases"
    if a.name is None:
        base = dt.date.today().isoformat()
        a.name, n = base, 2
        while (releases / a.name).exists():
            a.name, n = f"{base}.{n}", n + 1
    if not re.match(r"^\d{4}-\d{2}-\d{2}([._-][0-9A-Za-z]+)?$", a.name):
        fail(f"release name must be a date, YYYY-MM-DD (got {a.name!r})")
    final = releases / a.name
    if final.exists() or final.is_symlink():
        fail(f"release {final} already exists -- releases are immutable; use --name {a.name}.2")
    releases.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=f".{a.name}.", dir=releases))
    db_out = stage / src.name

    try:
        # 1. consistent snapshot
        print(f"[1/5] snapshot  {src} -> {db_out.name}")
        # Online-backup API rather than VACUUM INTO: VACUUM INTO fails on
        # tables with GENERATED columns in many SQLite builds ("table has N
        # columns but M values were supplied"), and materials-db's
        # optical_dispersion has two (eps_real, eps_imag). backup() copies
        # pages, so it is exact, and it is a consistent snapshot even while
        # the source is being written.
        con = sqlite3.connect(f"{src.as_uri()}?mode=ro", uri=True)
        dst = sqlite3.connect(str(db_out))
        try:
            con.backup(dst)
        finally:
            dst.close()
            con.close()

        # 2. single-file journal + integrity
        con = sqlite3.connect(str(db_out))
        try:
            con.execute("PRAGMA journal_mode=DELETE")
            ok = con.execute("PRAGMA integrity_check").fetchone()[0]
            if ok != "ok":
                fail(f"integrity_check: {ok}")
            print("[2/5] integrity ok, journal_mode=DELETE")
            # 3. schema
            problems = MS.check_schema(con)
            if problems:
                fail("schema: " + "; ".join(problems))
            n_mat = con.execute("SELECT COUNT(*) FROM materials").fetchone()[0]
            print(f"[3/5] schema ok, {n_mat} materials")
        finally:
            con.close()

        if a.with_csvs:
            for csv_path in sorted(src.parent.glob("*.csv")):
                shutil.copy2(csv_path, stage / csv_path.name)

        # 4. smoke test the exporter against the snapshot
        with tempfile.TemporaryDirectory() as tmp:
            summary = MX.export_all_layers(db_out, Path(tmp) / "smoke", strict=a.strict)
            # The report is the only record of WHY each material was
            # skipped, and it died with the temp directory the moment
            # the smoke test passed -- leaving PUBLISHED.json's list of
            # bare names as the sole trace. Copy it in here, before the
            # checksum step below, so it is covered by SHA256SUMS like
            # every other file in the release.
            shutil.copy2(summary["report_path"], stage / "export_report.csv")
        print(f"[4/5] export smoke test: {summary['n_ok']}/{summary['n_total']} ok, "
              f"{summary['n_skipped']} skipped")
        hard_failures = [r for r in summary["results"]
                         if r["status"] == "FAILED"]
        for r in hard_failures:
            print("      FAILED  %s: %s" % (r["name"], r["error"][:160]))
        if hard_failures and not a.allow_failures:
            fail("%d material(s) raised an unexpected exception during "
                 "export (listed above). These are bugs in the exporter "
                 "or gaps in the data, not expected exclusions. Fix them, "
                 "or re-run with --allow-failures to publish without "
                 "them." % len(hard_failures))
        for r in summary["results"]:
            if r["status"] == "SKIPPED":
                print(f"      skipped {r['name']}: {r['error'][:110]}")
        print(f"      per-material detail: {a.name}/export_report.csv")
        if summary["n_ok"] == 0:
            fail("no material could be exported")

        # 5. checksums, provenance, read-only, atomic swap
        files = sorted(p for p in stage.iterdir() if p.is_file())
        (stage / "SHA256SUMS").write_text(
            "".join(f"{sha256(p)}  {p.name}\n" for p in files))
        (stage / "PUBLISHED.json").write_text(json.dumps({
            "release": a.name, "source": str(src),
            "published_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "published_by": os.environ.get("USER", "?"),
            "n_materials": n_mat, "export_ok": summary["n_ok"],
            "export_skipped": [r["name"] for r in summary["results"] if r["status"] == "SKIPPED"],
            "exporter_version": MX.__version__,
        }, indent=2))
        for p in stage.iterdir():
            p.chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
        stage.chmod(0o755)
        stage.rename(final)
    except SystemExit:
        shutil.rmtree(stage, ignore_errors=True)
        raise
    except Exception as exc:
        shutil.rmtree(stage, ignore_errors=True)
        # str(exc) alone produced errors like "expected string or
        # bytes-like object" with no file, line, or material name --
        # unactionable. The traceback costs nothing on a path that is
        # already aborting.
        traceback.print_exc()
        fail("%s: %s" % (type(exc).__name__, exc))

    current = releases / paths.CURRENT_LINK
    if a.no_promote:
        print(f"[5/5] published {final}  (not promoted; current -> "
              f"{os.readlink(current) if current.is_symlink() else 'unset'})")
    else:
        tmp_link = releases / f".current.{os.getpid()}"
        os.symlink(a.name, tmp_link)            # relative: survives moving ~/modalfit
        os.replace(tmp_link, current)
        print(f"[5/5] published {final}\n      current -> {os.readlink(current)}")

    if a.keep > 0:
        stable = current.resolve() if current.exists() else None
        old = sorted((p for p in releases.iterdir()
                      if p.is_dir() and not p.is_symlink() and not p.name.startswith(".")),
                     key=lambda p: p.name)[:-a.keep]
        for p in old:
            if p.resolve() in (final.resolve(), stable):
                continue                         # never prune what is live
            for f in p.iterdir():
                f.chmod(stat.S_IWUSR | stat.S_IRUSR)
            shutil.rmtree(p)
            print(f"      pruned {p.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
