# MultiMULES — tkinter GUI

A tkinter port of the IMES controller, rebranded as **MultiMULES**
(MultiModal Unified Laboratory Equipment System), with a ModalFit-style
layout: a left rail of technique toggles, a centre grid of **modular
technique cards**, and a shared output log.

The instrument logic is your existing `imes_libs` package, **unchanged**.
A small Qt shim (`multimules/qt_shim.py`) registers a fake `PyQt5` in
`sys.modules` before `imes_libs` is imported; its widget classes expose the
same API the modules call (`value()`, `isChecked()`, `setText()`,
`QTableWidgetItem`, `QFileDialog`, `QSettings`, `Q_ARG`/`invokeMethod`, ...)
but are backed by plain Python state plus tkinter views. Setters are safe
from instrument worker threads (updates flow through a queue drained by the
main loop), so nothing in `imes_libs` needed to change.

## Files

    MultiMULES.py               launcher (run this)
    MultiMULES_logo.png         branding logo shown in the header
    multimules/qt_shim.py       fake PyQt5 + thread-safe widget models
    multimules/tk_views.py      tkinter views bound to models, theme,
                                embedded matplotlib live plots
    multimules/cards.py         Card / CardGrid (drag & drop) + one
                                builder per technique (CARD_SPECS registry)
    multimules/app.py           main window; IMES.py logic ported to a
                                root.after main loop
    imes_libs/filexfer.py       TCP file transfer: the agent that runs on
                                the instrument PC AND the client that pulls
                                files into the local data folder
    windows/start_mules_fileserver.bat
                                double-click launcher for the agent, to be
                                copied to the CompleteEASE PC
    tests/test_filexfer_wiring.py
                                headless check of the transfer + data path

## Install & run

Place this folder so that `imes_libs/` (your existing instrument modules)
sits next to `MultiMULES.py`, or is otherwise importable, then:

    pip install "pandas<3" numpy matplotlib pillow pyserial
    python MultiMULES.py

`pandas<3` matters: the instrument modules write data with chained
assignment (`df['col'].iloc[i] = x`), which pandas 3 silently ignores.
PyQt5 and pyqtgraph are **not** required. Per-instrument driver packages
(nidaqmx, pyvisa, pymeasure, seabreeze, hidapi, ...) are only needed for
the instruments you actually use — if one is missing, only that card
reports itself unavailable and everything else keeps running.

## Running on your own machine with the launcher

`multimules.sh` works on macOS and Linux alike; on macOS it opens an
ordinary window (no X11, no Xvfb) and needs nothing beyond uv:

    bash multimules.sh install
    multimules deps            # prints the uv commands for this machine
    multimules add-build ~/Instrumentation/MultiMULES
    multimules use <date>
    multimules check           # lists the serial ports it can see
    multimules

`multimules check` enumerates USB serial devices and flags whether a
NanoVNA (USB 0483:5740) is among them, which is the quickest way to tell
a detection problem from a driver or cable problem.

Keep MultiMULES on the machine the instruments are plugged into. USB does
not travel over SSH: on a cloud VM `lsusb` shows only QEMU devices and the
QCM card will never find a VNA. The ellipsometer is the exception, because
it speaks TCP.

## Running on a server (ORC / any headless Linux box)

`multimules.sh` is the counterpart of ModalFit's `modalfit.sh`: dated
releases, a `multimules` alias, and uv for the environment.

    bash multimules.sh install          # alias + ~/multimules layout
    multimules deps                     # prints the apt/uv commands to run
    multimules add-build ~/multimules/app/MultiMULES
    multimules use 2026-10-19
    multimules                          # start it

    ~/multimules/app/releases/<date>/   builds (MultiMULES.py at the top)
    ~/multimules/app/releases/current   the stable build
    ~/multimules/data/<YYYYMMDD>/       data, one folder a day
    ~/multimules/.venv, pyproject.toml  uv environment
    ~/multimules/multimules.conf        settings

`add-build` drops `__pycache__`, `*.pyc` and `.DS_Store`, which an
`scp -r` from a Mac otherwise carries along — stale bytecode for another
Python version is a classic source of confusing import errors.

### The GUI is not a web page

ModalFit is a Flask app, so `ssh -L 5000:localhost:5000` is all it needs.
MultiMULES is a tkinter desktop application: there is no page to forward.
The launcher therefore supplies a screen as well:

* **`--web` (default when headless)** runs the GUI on a virtual X display
  (Xvfb), exports it with x11vnc, and serves it through noVNC on
  127.0.0.1:6080. You forward that port exactly like ModalFit's 5000 and
  open `http://localhost:6080/vnc.html`. The VNC port never leaves the
  server (`-localhost`), and a password is generated once into
  `~/multimules/.vncpass`.
* **`--x11`** draws on the display from `ssh -X` (XQuartz on a Mac).
  Simpler, but every widget redraw crosses the network, so the live plots
  feel slow.

### The instrument link runs the other way

The file transfer and the CompleteEASE command link are **outbound from
MultiMULES to the instrument PC**. A cloud VM has no route to the lab
network, and `-L` from your laptop does not give the server one. The fix
is a reverse tunnel from a machine that can already see the instrument
PC — `multimules tunnel` prints it for this host:

    ssh -R 4444:<ellipsometer-pc>:4444 \
        -R 4445:<ellipsometer-pc>:4445 \
        -R 4455:<ellipsometer-pc>:4455 cloud@<server>

Then set the ellipsometer card's **host** field to `127.0.0.1`. Keep the
port numbers identical on both ends: `woollam.py` derives the auto-report
port from the command port (`port + 1`), so 4444 and 4445 must map
one-to-one. 4455 is the file agent.

`multimules check` reports whether the display stack, the Python
environment and those instrument ports are actually reachable.

### What works remotely, and what does not

The server has no USB, serial or DAQ hardware, so the QCM (NanoVNA),
RH-200, vacuum, EIS, Keithley and spectrometer cards will report
themselves unavailable. The ellipsometer card works over TCP, including
the file transfer, which makes a server instance useful for ellipsometry
and for reviewing data — but a full correlated QCM + ellipsometry run
still belongs on the lab PC.

## USB instruments on a remote MultiMULES (the agent)

USB does not travel over SSH, so a NanoVNA plugged into someone's laptop is
invisible to MultiMULES running on a server. The same agent that serves
ellipsometry files also publishes a serial port over TCP, and pyserial's
`socket://` URL handler makes it look local to `imes_libs/nanovna.py`:

    on the user's machine   python filexfer.py --serve-serial
    in the QCM card         device: socket://127.0.0.1:4456

### On the user's machine

    python filexfer.py --list-serial          what is plugged in here
    python filexfer.py --serve-serial         find the NanoVNA by USB id
    python filexfer.py --serve-serial COM5    or name the port
    python filexfer.py --serve --root C:\Data --serve-serial
                                              files and instrument together

The bridge binds to 127.0.0.1 by default, so the link rides the same SSH
tunnel as everything else:

    ssh -R 4456:localhost:4456 <user>@<server>

`--token` and `--allow-from` work here exactly as they do for files.

### In MultiMULES

The QCM card has a **device** field. Blank means "find the NanoVNA on this
machine by USB id", which is what a laptop run wants. Otherwise it takes a
device path (`/dev/tty.usbmodem1234`, `COM5`) or a bridge URL
(`socket://host:4456`). `NANOVNA_PORT` sets the same thing from the
environment, which is how a per-user server session is configured.

### What the bridge does and does not do

It is a byte pipe, not a protocol: the sweep, the SOL calibration and the
fitting all still run in `nanovna.py` on the server. Raw bytes rather than
RFC2217, because a USB CDC device has no real baud rate or flow control to
negotiate and a raw pipe has no telnet escaping to get wrong mid-sweep.

**One client at a time, deliberately.** Two sessions interleaving commands
on one VNA produce silently wrong sweeps rather than an error, so a second
connection is refused with a message the driver reports as "the instrument
is already in use by another session".

**It must be running.** A VNA that cannot be found usually means the agent
is not started, not that the hardware is broken.

**Sweeps are slower than local** by the round-trip latency, and a
correlated QCM + ellipsometry sequence times its two triggers against each
other. On campus the difference is small; over a VPN from home it is not.
When the measurement timing matters, run MultiMULES on the machine the
instruments are attached to.

`tests/test_serial_bridge.py` exercises the whole path against a fake
NanoVNA on a pty: connect, identify, sweep, refuse a second session,
reconnect, bad token, missing device.

## Where data is saved

By default MultiMULES writes to **`../data/<YYYYMMDD>`** relative to this
folder — e.g. `Instrumentation/data/20260101` — creating today's folder on
startup. There is no file dialog to clear before the main loop starts.

* **Change it for a run:** File > Set file save directory (or the "Set save
  directory…" button). Every instrument follows immediately.
* **Change the default:** set `MULES_DATA_ROOT` to replace the `../data`
  part; the `<YYYYMMDD>` folder is still added under it.

The folder is shown in the header and on the ellipsometer card, and is
where transferred ellipsometry files land.

## Ellipsometry file transfer (TCP/IP)

CompleteEASE writes its `.SE` / `.iSE` / `.dat` files onto the Windows PC
that runs the ellipsometer, and its remote-command protocol (port 4444,
`imes_libs/woollam.py`) has no command for reading a file back. A second
tiny socket service closes that gap, so spectra end up beside the QCM and
RH data instead of being fetched by hand on a USB stick.

Both ends live in `imes_libs/filexfer.py`, so the protocol cannot drift.

### On the CompleteEASE PC (one-time)

1. Install Python 3 (3.8 is the last release that installs on Windows 7).
   The agent uses the standard library only.
2. Copy `imes_libs/filexfer.py` and `windows/start_mules_fileserver.bat`
   onto that PC, into the same folder.
3. Edit `DATA_DIR` in the .bat to the folder CompleteEASE saves into (the
   same place the "CE save path" field points at, or its parent).
4. Open inbound TCP 4455 in the Windows firewall:

        netsh advfirewall firewall add rule name="MultiMULES file agent" ^
             dir=in action=allow protocol=TCP localport=4455

5. Double-click the .bat and leave the window open while measuring.
   Equivalently, by hand:

        python filexfer.py --serve --root C:\Data [--port 4455]
                           [--token SECRET] [--allow-from 192.168.0.2]
                           [--allow-delete]

The agent is **read-only** unless started with `--allow-delete`: it lists
and sends files and does nothing else. Every path is resolved and must sit
inside a `--root` folder, so `..`, symlinks and other drives are refused.

### In MultiMULES

The ellipsometer card gained a **FILE TRANSFER (TCP/IP)** section:

* **Agent port / token** — must match how the agent was started.
* **Source dir on PC** — leave blank to use the folder from "CE save path",
  so there is only one field to keep correct.
* **File types** — `*.SE;*.iSE;*.dat` by default.
* **Subfolder** — optional folder under the local data path, e.g.
  `ellipsometry`, to keep spectra apart from the CSV logs.
* **Fetch now / Test agent / Open data folder** buttons.
* **Fetch automatically when an acquisition ends** (on by default) — runs
  after Stop in-situ and after a correlated sequence finishes, never
  during acquisition.
* **Delete from the PC after a verified copy** (off by default, and the
  agent must have been started with `--allow-delete`).

Transfers are SHA-256 verified end to end: the file is written as
`<name>.part` and only renamed into place once the hash matches, so an
interrupted copy can never be mistaken for data. Files already present are
skipped, a file that changed on the PC is fetched again, and a file whose
size changes while the agent reads it (an acquisition still running) is
refused with a clear message. What has been transferred is recorded in
`.mules_xfer_index.json` in the destination folder.

The same module works from a terminal, which is the quickest way to prove
the link before a run:

    python imes_libs/filexfer.py --fetch 192.168.0.1 --remote C:\Data\exp1 \
                                 --dest ../data/20260101

and `python imes_libs/filexfer.py` on its own runs a self-test (a real
agent on a real socket, no hardware).

## Using the modular cards

* **Add / remove:** tick a technique in the left rail (or the Modules
  menu) to add its card; untick, or click the card's ✕, to remove it.
  Removing a card never disturbs the instrument — every control is a view
  onto a persistent model, so a running sequence keeps running and the
  card comes back with its state intact.
* **Reposition:** drag a card by its header; cards reflow into a masonry
  grid. The visible-card order is remembered between sessions
  (`~/.multimules_layout.ini`).
* **Sequence tables:** as in IMES, a row whose *hold time* is 0 is
  ignored; Clear resets rows to 0. Column 0 is always hold time.

## Workflow (unchanged from IMES / the MultiMULES docs)

1. Connect instruments with each card's connect checkbox. The save
   directory already defaults to today's `../data/<YYYYMMDD>` folder;
   change it from the File menu if this run belongs somewhere else.
2. Configure detectors (QCM harmonics + Find resonances, ellipsometer
   host + in-situ recipe, EIS frequencies, ...).
3. Program the driver timeline (RH or pressure sequence table).
4. Tick which detectors fire during the sequence; the correlated
   QCM + ellipsometry interval on the ellipsometer card is independent of
   the RH step times.
5. Run the sequence; everything logs to the shared time-stamped CSV.

## Adding a new instrument card

1. Write the instrument module following the existing imes_libs pattern.
2. Create its widgets as qt_shim models in `App._build_models`, its
   settings dict in `App._build_dicts`, and its main-loop hook in
   `App._main_loop_body`.
3. Add a builder function in `multimules/cards.py` and register it in
   `CARD_SPECS` / `CARD_ORDER` / `RAIL_TITLES`. The rail toggle, drag &
   drop, and layout persistence come for free.
