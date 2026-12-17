#!/usr/bin/env python3
"""agent_core end-to-end test, no hardware, no Ollama.

    python tests/test_agent.py

A fake NanoVNA on a pty (answering with nanovna.SimulatedNanoVNA's crystal,
or with ideal SOL standards) is published by the real filexfer.SerialBridge,
so tools reach it exactly as on the ORNL server: socket://127.0.0.1:<port>.
The fake device exists only here; agent_core never simulates.
"""
import json
import os
import pty
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="cnms_agent_test_"))
os.environ["NANOVNA_CAL"] = str(TMP / "cal" / "nanovna_sol_cal.npz")   # starts absent
os.environ["MULES_DATA_ROOT"] = str(TMP / "data")
os.environ["MODALFIT_DATA_DIR"] = str(TMP / "modalfit_data")   # server.py mkdirs uploads at import
os.environ.pop("NANOVNA_PORT", None)
sys.path.insert(0, str(ROOT))

from agent_core import config, tools as T, hardware as HW, agent as AG  # noqa: E402
from imes_libs import nanovna as N, filexfer as FX                     # noqa: E402

ok, fail = [0], [0]


def check(label, cond, detail=""):
    (ok if cond else fail)[0] += 1
    print(("  PASS  " if cond else "  FAIL  ") + label + ("" if cond else f"  {detail}"))


class FakeVNA(threading.Thread):
    """DiSlord-style console. mode: 'crystal' | 'open' | 'short' | 'load'."""

    def __init__(self):
        super().__init__(daemon=True)
        self.master, self.slave = pty.openpty()
        self.device = os.ttyname(self.slave)
        self.mode, self.sim = "crystal", N.SimulatedNanoVNA(noise=0)

    def run(self):
        buf = b""
        while True:
            try:
                chunk = os.read(self.master, 1024)
            except OSError:
                return
            buf += chunk
            while b"\r" in buf:
                line, buf = buf.split(b"\r", 1)
                os.write(self.master, (self.reply(line.decode().strip()) + "ch> ").encode())

    def reply(self, cmd):
        if cmd == "version":
            return "DiSlord 1.2.40\r\n"
        if cmd == "help":
            return "Commands: version info help pause resume scan bandwidth cal data frequencies\r\n"
        if cmd == "scan":
            return "usage: scan {start(Hz)} {stop(Hz)} [points] [outmask]\r\n"
        if cmd == "bandwidth":
            return "usage: bandwidth {0-511}|{10 33 50 100 333 1000 2000 Hz}\r\n"
        if cmd.startswith("scan "):
            _, a, b, n, *_ = cmd.split()
            f, s = self.sim.scan(float(a), float(b), int(n))
            if self.mode != "crystal":
                s = s * 0 + {"open": 1.0, "short": -1.0, "load": 0.02}[self.mode]
            return "".join("%d %.9f %.9f\r\n" % (fi, si.real, si.imag) for fi, si in zip(f, s))
        return ""


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


print("agent_core tests  (tmp: %s)" % TMP)

# ── guards that need no device ───────────────────────────────────────────────
config.CFG["hardware"].update(mode="tunnel", tunnel_vna_url="socket://127.0.0.1:%d" % free_port())
r = T.acquire_qcm_sweep(None, 4.95, 5.05, 101)
check("no instrument -> error, not data", not r["ok"] and "No NanoVNA" in r["error"], r)
check("no instrument -> no files written", not any((TMP / "data").rglob("*.s1p")))
if sys.platform == "darwin":
    r = T.acquire_qcm_sweep("/dev/tty.usbmodem1", 4.95, 5.05, 101)
    check("macOS /dev/tty.* refused with cu suggestion", "/dev/cu.usbmodem1" in r["error"], r)
check("save_dir traversal refused", not T.acquire_qcm_sweep(None, 4.9, 5.1, 11, "../../x")["ok"])
check("bad range refused", not T.acquire_qcm_sweep(None, 5.1, 4.9, 11)["ok"])

# ── fake VNA behind the real serial bridge (tunnel mode) ─────────────────────
dev = FakeVNA()
dev.start()
port = free_port()
threading.Thread(target=FX.SerialBridge(dev.device, log=lambda m: None).serve_forever,
                 args=("127.0.0.1", port), daemon=True).start()
time.sleep(0.4)
config.CFG["hardware"]["tunnel_vna_url"] = "socket://127.0.0.1:%d" % port

r = T.scan_hardware()
check("scan_hardware finds VNA through tunnel", r["nanovna"]["ok"] and r["tunnel"]["listening"], r)
check("scan_hardware reports missing calibration", not r["calibration"]["ok"])

f_true = N.SimulatedNanoVNA().branches[0][0]
r = T.acquire_qcm_sweep(None, 5.0000, 5.0007, 701, "run1")
check("sweep ok (uncalibrated flagged)", r["ok"] and not r["calibrated"], r)
check("f0 within 5 Hz of the crystal", r["ok"] and abs(r["f0_hz"] - f_true) < 5,
      (r.get("f0_hz"), f_true))
check("D fitted, plausible for Q~2e5", r["ok"] and r["D"] and 1e-6 < r["D"] < 2e-5, r.get("D"))
if r["ok"]:
    meta = json.loads(Path(r["files"][2]).read_text())
    s1p = Path(r["files"][0])
    check("s1p header + 701 rows", s1p.read_text().splitlines()[1] == "# Hz S RI R 50"
          and len(s1p.read_text().splitlines()) == 703)
    check("metadata SHA-256 matches files",
          all(T._sha256(Path(r["files"][0]).parent / n) == v["sha256"]
              for n, v in meta["files"].items()))
    check("first sweep is its own baseline", meta["baseline"] is None and meta["delta_f_hz"] == 0)
    time.sleep(1.1)                               # distinct timestamp
    r2 = T.acquire_qcm_sweep(None, 5.0000, 5.0007, 701, "run1")
    check("second sweep uses first as baseline", r2["ok"] and r2["baseline"].startswith("qcm_"), r2)

# ── guided calibration through the same tunnel ──────────────────────────────
cal_path = Path(N.CAL_FILE)
cal_path.parent.mkdir(parents=True, exist_ok=True)
cal_path.write_bytes(b"old calibration")          # must survive as a backup
check("cal: start", T.guided_sol_calibration(None, "start")["next"] == "open")
check("cal: sweep refused while calibrating", not T.acquire_qcm_sweep(None, 5, 5.001, 11)["ok"])
check("cal: out-of-order step refused", not T.guided_sol_calibration(None, "load")["ok"])
dev.mode = "load"
r = T.guided_sol_calibration(None, "open")
check("cal: wrong standard rejected by sanity bounds", not r["ok"] and r.get("next") == "open", r)
for std in ("open", "short", "load"):
    dev.mode = std
    r = T.guided_sol_calibration(None, std)
    check(f"cal: {std} accepted", r["ok"], r)
r = T.guided_sol_calibration(None, "save")
check("cal: saved + reloadable", r["ok"] and N.SOLCalibration.from_file(str(cal_path)).is_valid(), r)
check("cal: previous file backed up",
      r.get("backup_of_previous") and Path(r["backup_of_previous"]).read_bytes() == b"old calibration")
check("cal: lock released after save", T.guided_sol_calibration(None, "status")["active"] is False)
dev.mode = "crystal"
r = T.acquire_qcm_sweep(None, 5.0000, 5.0007, 701, "run2")
check("sweep after cal is calibrated", r["ok"] and r["calibrated"], r)
check("sweep outside cal range refused", not T.acquire_qcm_sweep(None, 90, 91, 11)["ok"])

# ── database, model, KB, plumbing ───────────────────────────────────────────
r = T.search_materials_db("trichlorobenzene", "QCM")
d = r["top_match_detail"]
check("incomplete material reported, not invented",
      d["density_kg_m3"] is None and isinstance(d["nk_at_632.8nm"], str)
      and "missing density" in r["results"][0]["status"], r)
r = T.build_or_explain_slab_model("quartz_at_cut", '[{"material":"Gold","thickness_a":500}]')
check("library substrate has a name", r["stack"][-1]["label"] == "Quartz", r["stack"][-1])
check("slab model built, Au:thick present", r["ok"] and any(p["key"] == "Au:thick"
                                                           for p in r["fit_parameters"]["film"]))
check("unknown material -> error", not T.build_or_explain_slab_model("Silicon", [{"material": "Unobtainium", "thickness_a": 1}])["ok"])
check("KB: tty question -> ports", "ports" in T.lab_setup_and_troubleshooting("tty hangs on mac"))
r = T.explain_error("Could not open NanoVNA: the instrument is already in use by another session")
check("explain_error finds the nanovna.py source line", r["found_in_code"]
      and any("nanovna.py" in m["where"] for m in r["matches"]), r)
r = T.explain_error("Built stack could not be loaded: boom")
check("explain_error finds a ModalFit server.py message", r["found_in_code"]
      and any("server.py" in m["where"] for m in r["matches"]), r)
check("explain_error: nonsense is not matched", not T.explain_error("purple monkey dishwasher banana")["found_in_code"])
if T._universe_db().is_file():
    r = T.search_calculated_db("AlN")
    check("calculated DB: AlN found, labelled as calculated", r["ok"] and "mp" in r["records_per_source"]
          and "not measurements" in r["summary"] and r["measured_optical_datasets"], r)
    check("calculated DB: element system works", T.search_calculated_db("N-Al")["ok"])
    for f in ("MgO", "AlN", "Ga2O3", "SiO2", "TiO2", "Si-O"):        # a cut-off JSON result makes qwen2.5:14b answer in Thai
        n = len(T.compact(T.search_calculated_db(f)))
        check(f"calculated DB: {f} result fits the model's limit whole ({n} chars)", n < config.CFG["llm"]["tool_result_chars"])
check("calculated DB: SQL-like input refused", not T.search_calculated_db("AlN' or 1=1 --")["ok"])
check("misfit warning: first rise after a good fit, not a poor start",
      T._misfit_rise([0, 1, 2, 3], [3.9, 0.5, 0.4, 2.0]) == 3 and T._misfit_rise([0, 1], [3, 3]) is None
      and T._misfit_rise([0, 1], [0.5, 0.6]) is None)
check("stability sentence for a GNoME-only record",
      "negative means stable" in T._top_sentence(("gnome", "x1", "AB", 1, None, None, -0.02), {}))
check("growth: non-ellipsometry file refused", not T.track_insitu_growth(__file__, "a", "b")["ok"])
if T._universe_db().is_file():
    import glob
    se = (glob.glob(str(Path.home() / "**/*.SE"), recursive=False) or [None])[0]
    r = T.track_insitu_growth(se or "/nonexistent/x.SE", "Unobtainium/nk/x", "Si/nk/Franta-25C")
    check("growth: unknown optical key is an error, not an exit", not r["ok"], r)
check("growth: missing file refused", not T.track_insitu_growth("/nonexistent/run.iSE", "a", "b")["ok"])
os.environ["CNMS_VLLM_API_KEY"] = "test-key"
check("chat sends the CNMS server key from the environment", AG.Agent().client.api_key == "test-key")
del os.environ["CNMS_VLLM_API_KEY"]
check("chat without a key still works with local Ollama", AG.Agent().client.api_key == "ollama")
check("compact truncates", len(T.compact({"x": "y" * 9000}, 500)) <= 520)
check("text tool calls parsed", len(AG._text_tool_calls(
    '{"name":"scan_hardware","arguments":{}}\n{"name":"scan_hardware","argu')) == 1)

# ── /api/chat route (agent stubbed; no Ollama needed) ───────────────────────
sys.path.insert(0, str(config.MODALFIT_DIR))
import server                                            # noqa: E402


class _Stub:
    def __init__(self, model=None):
        pass

    def stream(self, history):
        yield {"type": "text", "delta": "echo:" + history[-1]["content"]}


AG.Agent = _Stub
c = server.app.test_client()
check("/api/chat rejects empty", c.post("/api/chat", json={}).status_code == 400)
check("/api/chat rejects unknown model",
      c.post("/api/chat", json={"messages": [{"role": "user", "content": "x"}],
                                "model": "qwen3:14b"}).status_code == 400)
resp = c.post("/api/chat", json={"messages": [{"role": "user", "content": "hi"}]})
check("/api/chat streams NDJSON", resp.status_code == 200 and
      json.loads(resp.data.decode().splitlines()[0])["delta"] == "echo:hi", resp.data[:200])
check("index page has the drawer", b'id="chat-drawer"' in c.get("/").data)

# ── Quark dashboard (web_ui.py) ─────────────────────────────────────────────
import web_ui                                            # noqa: E402
d = web_ui.app.test_client()
check("dashboard page + assets served", b"Quark" in d.get("/").data
      and d.get("/static/quark.js").status_code == 200)
check("dashboard rejects unknown tool", d.post("/api/tool", json={"name": "rm", "args": {}}).status_code == 400)
r = d.post("/api/tool", json={"name": "lab_setup_and_troubleshooting", "args": {"topic": "ch340"}}).get_json()
check("dashboard runs a tool", r["ok"] and "ch340" in r)
st = d.get("/api/status").get_json()
check("dashboard status lists allowed models", st["models"] == config.CFG["llm"]["allowed_models"])
resp = d.post("/api/chat", json={"messages": [{"role": "user", "content": "yo"}]})
check("dashboard chat streams", json.loads(resp.data.decode().splitlines()[0])["delta"] == "echo:yo")

# ── materials DB on Postgres (SPEC.md): same answers, SQLite fallback, stale copy ignored ──
import sqlite3                                                            # noqa: E402
import materials_service as MS                                           # noqa: E402
def _search():
    r = T.search_materials_db("trichlorobenzene", "QCM")
    return [(h["material_id"], h.get("name")) for h in r.get("results", [])], r.get("top_match_detail")
os.environ["CNMS_PG_DSN"] = "off"
lite = _search()
check("pg off: search uses SQLite", isinstance(MS.connect(), sqlite3.Connection))
os.environ["CNMS_PG_DSN"] = "host=127.0.0.1 port=1 dbname=cnms connect_timeout=2"
check("pg unreachable: falls back to SQLite", isinstance(MS.connect(), sqlite3.Connection) and _search() == lite)
with tempfile.NamedTemporaryFile(suffix=".sqlite") as f:
    sqlite3.connect(f.name).close()
    os.environ["CNMS_PG_DSN"] = "dbname=cnms"
    check("pg copy of another release is not used", isinstance(MS.connect(Path(f.name)), sqlite3.Connection))
try:
    import psycopg
    psycopg.connect(MS.PG_DEFAULT, connect_timeout=2).close()
    pg_up = True
except Exception as e:                                                   # no driver or no server: say so, do not fail
    pg_up, why = False, e
def _no_time(x):                                                         # set_at is the clock, not the data
    return ({k: _no_time(v) for k, v in x.items() if k != "set_at"} if isinstance(x, dict)
            else [_no_time(v) for v in x] if isinstance(x, list) else x)
def _fresh(dsn):                                                          # empty the caches so each backend really answers
    os.environ["CNMS_PG_DSN"] = dsn
    MS._CATALOG.clear(); MS._CACHE.clear()
    cat = MS._catalog()
    ids = sorted(cat["by_id"])[:: max(1, len(cat["by_id"]) // 5)][:5]
    return {"search": _search(), "catalog": cat["by_id"], "order": MS._snapshot_info(MS.resolved_path()).get("materials"),
            "variants": [MS.variants(cat["by_id"][i]["name"]) for i in ids],
            "layers": _no_time([MS.material_layer({"material_id": i}) for i in ids]), "substrate": MS.default_substrate()}
if pg_up:
    c = MS.connect()
    check("pg on: search uses Postgres", not isinstance(c, sqlite3.Connection)); c.close()
    on, off = _fresh(MS.PG_DEFAULT), _fresh("off")
    for k in on:
        check("pg on: same %s as SQLite" % k, on[k] == off[k], k)
    os.environ["CNMS_PG_DSN"] = MS.PG_DEFAULT
    c = MS.connect()
    try:
        c.execute("SELECT no_such_column FROM materials")
        check("pg: bad query raises sqlite3.DatabaseError", False)
    except sqlite3.DatabaseError:
        check("pg: bad query raises sqlite3.DatabaseError", True)
    lite_cols = [r[1] for r in sqlite3.connect(MS.resolved_path().as_uri() + "?mode=ro", uri=True).execute("PRAGMA table_info(materials)")]
    check("pg: PRAGMA table_info gives SQLite's columns", sorted(r[1] for r in c.execute("PRAGMA table_info(materials)")) == sorted(lite_cols))
    check("pg: PRAGMA on a missing table is empty", not c.execute("PRAGMA table_info(no_such_table)").fetchall())
    c.close()
else:
    print("SKIP  Postgres half of the materials tests: %s" % why)
os.environ.pop("CNMS_PG_DSN")

# ── catalog + Quantum ESPRESSO tools (shared with agent_core/mcp_server.py) ──
os.environ.setdefault("QE_RUN_DIR", str(TMP / "qe_runs"))
names = {s_["function"]["name"] for s_ in T.SCHEMAS}
check("qe tools have schemas", {"search_catalog", "run_scf"} <= names and {"search_catalog", "run_scf"} <= set(T.TOOLS))
check("technique agents have schemas", {"ask_se", "ask_xrr", "ask_nr", "ask_qcm"} <= names and
      {"ask_se", "ask_xrr", "ask_nr", "ask_qcm"} <= set(T.TOOLS))
check("expert tools have schemas", {"ask_dft_docs", "validate_instrument_params"} <= names <= set(T.TOOLS) | names
      and {"ask_dft_docs", "validate_instrument_params"} <= set(T.TOOLS))
r = T.run_tool("validate_instrument_params", {"check": "specular_q", "params": {"angle_deg": 1, "convention": "theta",
                                                                                "wavelength_angstrom": 1.5406}})
check("validate_instrument_params through the agent computes Q", abs(float(r.get("values", {}).get("q_inv_angstrom", 0)) - 0.14234) < 1e-3, r)
r = T.run_tool("recommended_cutoffs", {"formula": "ZnO"})
check("recommended_cutoffs through the agent", r.get("ecutwfc_ry") == 84, r)
r = T.run_tool("ask_dft_docs", {"query": "ecutrho default"})
check("ask_dft_docs through the agent returns cited excerpts", r.get("excerpts") and r["excerpts"][0].get("title"), r)
r = T.run_tool("search_catalog", {"formula": "BeO", "limit": 50})
check("search_catalog finds BeO structures", r.get("ok") and any(x["origin"] == "oxides" for x in r["results"]), r)
r = T.run_tool("run_scf", {"source": "MP", "source_id": "mp-1018659"})
check("run_scf refusal comes back as an error, not a crash", r.get("ok") is False and "Ce" in str(r), r)
r = T.run_tool("run_scf", {"formula": "BeO", "ecutwfc": 30, "ecutrho": 240})
check("run_scf through the agent converges", r.get("converged") is True and r.get("energy_ry", 0) < 0, r)
import psycopg                                                            # noqa: E402
with psycopg.connect("dbname=cnms", autocommit=True) as _c:               # this test's run is stored; remove it
    _c.execute("DELETE FROM computed.qe_runs WHERE run_dir LIKE %s", (str(TMP) + "%",))

print("%d passed, %d failed" % (ok[0], fail[0]))
sys.stdout.flush()
os._exit(1 if fail[0] else 0)          # bridge threads block a normal exit
