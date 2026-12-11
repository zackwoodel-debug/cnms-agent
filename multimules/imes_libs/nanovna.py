# -*- coding: utf-8 -*-
"""
nanovna.py — Drop-in replacement for imes_libs/sark.py that uses a
NanoVNA-H4 (USB serial) instead of a SARK-110 (USB HID) for QCM
impedance measurements in IMES.

Integration (one line in IMES.py):
    from imes_libs import sark          # old
    from imes_libs import nanovna as sark   # new

Every public function keeps the exact name and signature that IMES.py
calls (checked, sark_close, find_resonances, measure_bands, plot_deltaf,
plot_deltad, plot_qcm_spectra), and measure_band() returns the identical
(N x 3) array of [frequency_Hz, Rs_ohm, Xs_ohm], so the BVD fitting,
CSV logging and plotting pipeline downstream is untouched.

How the hardware layer differs from the SARK-110 version:
  * Transport: USB CDC serial (pyserial) instead of pywinusb HID.
    Cross-platform; no Windows-only dependency.
  * Device: NanoVNA-H4, USB VID:PID 0483:5740, DiSlord-style firmware.
  * The VNA measures S11 (reflection); impedance is recovered as
        Z = 50 * (1 + S11) / (1 - S11),   Rs = Re(Z), Xs = Im(Z).
  * Sweeps use the synchronous `scan start stop points 3` console
    command, stitched in segments of <= 101 points.
  * Averaging (GUI "averaging" spinbox) repeats each segment scan and
    averages complex S11.
  * Calibration: perform SOL (open/short/load) calibration AT THE
    CRYSTAL FIXTURE PLANE from the NanoVNA CAL menu (or console) and
    save it (e.g. slot 0) before measuring; `scan` returns corrected
    data when cal is enabled on the device.

Set SIMULATE = True (or pass simulate=True to sark_open) to run the
whole pipeline against a synthetic 5 MHz BVD crystal with no hardware —
useful for testing IMES integration on any machine.

Original IMES SARK-110 module by Eric Muckley (ericmuckley@gmail.com);
this adaptation preserves his GUI/data-handling logic.
"""

import os
import re
import time
import math
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
from matplotlib import cm
from scipy.optimize import curve_fit

try:
    import serial
    import serial.tools.list_ports
    HAVE_SERIAL = True
except ImportError:
    HAVE_SERIAL = False

try:
    from PyQt5 import QtCore
    HAVE_QT = True
except ImportError:
    HAVE_QT = False


def _gui_call(widget, method, *args):
    """Invoke a widget slot from any thread.

    find_resonances/measure_bands run in a worker Thread (IMES design),
    but Qt widgets may only be touched from the GUI thread - direct calls
    crash with SIGABRT on macOS (NSMenu assertion). Queue the call onto
    the widget's own (GUI) thread instead. Non-Qt mocks (self-test) are
    called directly."""
    if HAVE_QT and isinstance(widget, QtCore.QObject):
        qargs = []
        for a in args:
            if isinstance(a, bool):
                qargs.append(QtCore.Q_ARG(bool, a))
            elif isinstance(a, int):
                qargs.append(QtCore.Q_ARG(int, a))
            else:
                qargs.append(QtCore.Q_ARG(str, str(a)))
        QtCore.QMetaObject.invokeMethod(
            widget, method, QtCore.Qt.QueuedConnection, *qargs)
    else:
        getattr(widget, method)(*args)

Z0 = 50.0
NANOVNA_VID_PID = {(0x0483, 0x5740)}   # NanoVNA / NanoVNA-H4 (STM32 VCP)
MAX_POINTS_PER_SCAN = 101              # points per single `scan` command
SIMULATE = False                       # True -> synthetic crystal, no hardware

# DiSlord firmware takes a register value, not Hz (from NanoVNA-Saver):
# bandwidth_Hz -> register.  ttrftech-style firmware takes Hz directly.
DISLORD_BW = {10: 363, 33: 117, 50: 78, 100: 39, 200: 19, 250: 15,
              333: 11, 500: 7, 1000: 3, 2000: 1, 4000: 0}

# PC-side SOL calibration file. NANOVNA_CAL wins, which is how a server
# install keeps the calibration beside the data instead of inside a
# release directory (releases are replaceable; a calibration is not).
CAL_FILE = os.environ.get('NANOVNA_CAL') or os.path.normpath(os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    '..', '..', 'Calibrations', 'nanovna_sol_cal.npz'))


# ===========================================================================
# PC-side 1-port SOL calibration (math from NanoVNA-Saver Calibration.py)
# ===========================================================================

class SOLCalibration:
    """Software open/short/load calibration applied to raw device S11.

    The device's own cal is bypassed (`cal off`): raw sweeps of the three
    standards give the 1-port error terms e00 (directivity), e11 (source
    match) and delta_e at every cal frequency, using the same equations
    as NanoVNA-Saver's Calibration._calc_port_1 with ideal standards
    (open = +1, short = -1, load = 0). Corrected reflection:

        S11 = (S11m - e00) / (S11m * e11 - delta_e)

    Terms are linearly interpolated (real & imag parts) at the measured
    frequencies. Correction outside the calibrated frequency range
    raises instead of silently extrapolating."""

    STANDARDS = ('open', 'short', 'load')

    def __init__(self):
        self.freqs = None
        self.gm = {}                       # standard -> measured S11 array
        self.e00 = self.e11 = self.delta_e = None

    def add_standard(self, name, freqs, s11):
        if name not in self.STANDARDS:
            raise ValueError('unknown standard %r' % name)
        freqs = np.asarray(freqs, float)
        s11 = np.asarray(s11, complex)
        if self.freqs is None:
            self.freqs = freqs
        elif len(freqs) != len(self.freqs) or np.any(freqs != self.freqs):
            raise ValueError('standard %r was swept on a different '
                             'frequency grid' % name)
        self.gm[name] = s11

    def compute(self):
        missing = [s for s in self.STANDARDS if s not in self.gm]
        if missing:
            raise RuntimeError('missing standards: %s' % ', '.join(missing))
        g1, g2, g3 = -1.0, 1.0, 0.0        # ideal short, open, load
        gm1, gm2, gm3 = (self.gm['short'], self.gm['open'], self.gm['load'])
        denominator = (g1 * (g2 - g3) * gm1
                       + g2 * g3 * gm2 - g2 * g3 * gm3
                       - (g2 * gm2 - g3 * gm3) * g1)
        if np.any(np.abs(denominator) < 1e-9):
            raise RuntimeError(
                'degenerate calibration: open and short measured '
                '(nearly) identical values - standards were not actually '
                'swapped, or one was not making contact.')
        self.e00 = -((g2 * gm3 - g3 * gm3) * g1 * gm2
                     - (g2 * g3 * gm2 - g2 * g3 * gm3
                        - (g3 * gm2 - g2 * gm3) * g1) * gm1) / denominator
        self.e11 = ((g2 - g3) * gm1 - g1 * (gm2 - gm3)
                    + g3 * gm2 - g2 * gm3) / denominator
        self.delta_e = -((g1 * (gm2 - gm3) - g2 * gm2 + g3 * gm3) * gm1
                         + (g2 * gm3 - g3 * gm3) * gm2) / denominator

    def is_valid(self):
        return self.e00 is not None

    def _interp(self, term, f):
        return (np.interp(f, self.freqs, term.real)
                + 1j * np.interp(f, self.freqs, term.imag))

    def correct(self, f, s11m):
        if not self.is_valid():
            raise RuntimeError('calibration terms not computed')
        f = np.asarray(f, float)
        tol = 1e3   # Hz of grace beyond the calibrated range
        if f.min() < self.freqs[0] - tol or f.max() > self.freqs[-1] + tol:
            raise RuntimeError(
                'measurement %.3f-%.3f MHz is outside the calibrated '
                'range %.3f-%.3f MHz - recalibrate with a wider span.' %
                (f.min() / 1e6, f.max() / 1e6,
                 self.freqs[0] / 1e6, self.freqs[-1] / 1e6))
        e00 = self._interp(self.e00, f)
        e11 = self._interp(self.e11, f)
        delta_e = self._interp(self.delta_e, f)
        return (s11m - e00) / (s11m * e11 - delta_e)

    def save(self, path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        np.savez(path,
                 freqs=self.freqs,
                 gm_open=self.gm['open'],
                 gm_short=self.gm['short'],
                 gm_load=self.gm['load'],
                 created=np.array(time.strftime('%Y-%m-%d %H:%M:%S')))

    @classmethod
    def from_file(cls, path):
        raw = np.load(path)
        cal = cls()
        for name in cls.STANDARDS:
            cal.add_standard(name, raw['freqs'], raw['gm_' + name])
        cal.compute()
        cal.created = str(raw['created']) if 'created' in raw else '?'
        return cal

    def describe(self):
        return ('SOL cal: %.2f-%.2f MHz, %d pts, taken %s' %
                (self.freqs[0] / 1e6, self.freqs[-1] / 1e6,
                 len(self.freqs), getattr(self, 'created', 'now')))


def robust_mean_s11(stack):
    """Average sweeps; with >=3 sweeps, drop the worst outlier per
    frequency point first (NanoVNA-Saver's 'truncate' averaging)."""
    stack = np.asarray(stack)
    if stack.shape[0] < 3:
        return stack.mean(axis=0)
    mu = stack.mean(axis=0)
    worst = np.argmax(np.abs(stack - mu), axis=0)
    mask = np.ones(stack.shape, bool)
    mask[worst, np.arange(stack.shape[1])] = False
    return (stack * mask).sum(axis=0) / mask.sum(axis=0)


# ===========================================================================
# Hardware layer: NanoVNA-H4 serial driver
# ===========================================================================

class NanoVNA:
    """Minimal driver for the NanoVNA text console protocol."""

    def __init__(self, port=None, baud=115200, use_pc_cal=True):
        if not HAVE_SERIAL:
            raise RuntimeError("pyserial is not installed "
                               "(pip install pyserial)")
        # A port may be a local device ("/dev/ttyACM0", "COM5") or a URL
        # pyserial understands. The URL case is how MultiMULES reaches a
        # VNA plugged into someone else's machine: the agent there
        # (imes_libs/filexfer.py --serve-serial) publishes the port, and
        # "socket://host:4456" opens it as if it were local. NANOVNA_PORT
        # sets it without touching the GUI.
        self.port = port or os.environ.get("NANOVNA_PORT") or \
            self._autodetect()
        try:
            self.ser = serial.serial_for_url(self.port, baudrate=baud,
                                             timeout=0.5)
            self._check_remote_greeting()
        except Exception as e:
            if getattr(e, 'errno', None) == 13 or 'ermission' in str(e):
                raise RuntimeError(
                    'no permission to open %s. On Linux add your user to '
                    'the serial group and LOG OUT AND BACK IN:  '
                    'sudo usermod -aG dialout $USER   '
                    '(temporary fix until re-plug: sudo chmod 666 %s)'
                    % (self.port, self.port))
            raise
        self._write("\r")
        self._read_until_prompt(timeout=2, quiet=True)
        self.cmd("pause")              # stop display sweeps during control
        self._scan_mode = None         # detected on first scan()
        # feature detection, same approach as NanoVNA-Saver: a command
        # exists iff `help` lists it (fw 0.5.0 has no `bandwidth`)
        self._commands = set(
            " ".join(self.cmd("help", timeout=5))
            .replace("Commands:", "").split())
        self.has_bandwidth = "bandwidth" in self._commands
        # PC-side SOL calibration: if a cal file exists, use it and turn
        # the (less accurate, possibly stale) on-device correction off
        self.pc_cal = None
        if use_pc_cal and os.path.isfile(CAL_FILE):
            self.pc_cal = SOLCalibration.from_file(CAL_FILE)
            self.cmd("cal off")
        self.points_per_sec = None     # measured sweep rate (EMA)

    def _update_rate(self, points, dt):
        # skip tiny sweeps: fixed per-command overhead dominates them and
        # would poison the rate estimate for real (segmented) sweeps
        if dt <= 0 or points < 50:
            return
        rate = points / dt
        self.points_per_sec = (rate if self.points_per_sec is None
                               else 0.7 * self.points_per_sec + 0.3 * rate)

    @staticmethod
    def is_url(port):
        """True for a pyserial URL (socket://, rfc2217://, loop://, ...)
        rather than a device path."""
        return bool(re.match(r"^[a-z0-9+.-]+://", str(port or ""),
                             re.IGNORECASE))

    def _check_remote_greeting(self):
        """A bridge that refuses the connection answers in text before any
        instrument bytes arrive. Without this the refusal would look like
        a NanoVNA that never sends a prompt, i.e. a 10 s timeout and a
        misleading 'no prompt' error."""
        if not self.is_url(self.port):
            return
        # read() rather than in_waiting: if the bridge has already hung up,
        # in_waiting can throw away bytes that are still buffered, and the
        # refusal message is exactly what we want to see.
        old_timeout = self.ser.timeout
        try:
            self.ser.timeout = 0.6
            head = self.ser.read(64)
        except Exception as e:
            raise RuntimeError(
                "the serial bridge at %s closed the connection immediately "
                "(%s). Usually that means the instrument is already in use "
                "by another session, or the token does not match."
                % (self.port, e))
        finally:
            try:
                self.ser.timeout = old_timeout
            except Exception:
                pass
        if not head:
            return
        for marker, msg in ((b"BUSY:", "the instrument is already in use "
                                       "by another session"),
                            (b"Error:", None)):
            if head.startswith(marker):
                text = head.decode("ascii", "replace").strip()
                raise RuntimeError(msg or text)
        # not a bridge message: put it back where the protocol reader
        # expects it
        self._pushback = head

    @staticmethod
    def _autodetect():
        for p in serial.tools.list_ports.comports():
            if (p.vid, p.pid) in NANOVNA_VID_PID:
                return p.device
        raise RuntimeError(
            "No NanoVNA found (USB VID:PID 0483:5740). Is it plugged into "
            "THIS machine? On a server it will not be: run "
            "'python filexfer.py --serve-serial' on the machine the VNA is "
            "attached to and set NANOVNA_PORT=socket://<that host>:4456 "
            "(or fill in the QCM card's device field). On Linux, a local "
            "device also needs the dialout group.")

    def _write(self, s):
        self.ser.write(s.encode("ascii"))

    def _read_until_prompt(self, timeout=10.0, quiet=False):
        buf = getattr(self, "_pushback", b"")
        self._pushback = b""
        t0 = time.time()
        while time.time() - t0 < timeout:
            n = self.ser.in_waiting
            chunk = self.ser.read(n if n else 1)
            if chunk:
                buf += chunk
                if buf.rstrip().endswith(b"ch>"):
                    return buf
        if quiet:
            return buf
        raise TimeoutError("NanoVNA gave no prompt within "
                           f"{timeout}s ({len(buf)} bytes received)")

    def cmd(self, command, timeout=10.0):
        self.ser.reset_input_buffer()
        self._write(command + "\r")
        raw = self._read_until_prompt(timeout)
        text = raw.decode("ascii", errors="replace").replace("\r", "")
        lines = [ln.strip() for ln in text.split("\n")]
        return [ln for ln in lines
                if ln and ln != command and not ln.startswith("ch>")]

    def version(self):
        for c in ("version", "info"):
            try:
                out = self.cmd(c, timeout=3)
                if out:
                    return " | ".join(out)
            except Exception:
                pass
        return "unknown firmware"

    def set_bandwidth(self, hz):
        """Set the IF (measurement) bandwidth in Hz, if the firmware can.

        Lower bandwidth = less noise but slower sweeps. Follows
        NanoVNA-Saver: DiSlord firmware wants a register value (its
        `bandwidth` usage string contains 'Hz)'), ttrftech-style
        firmware takes Hz directly. Raises on firmware without the
        command (e.g. 0.5.0) instead of silently doing nothing."""
        if not self.has_bandwidth:
            raise RuntimeError(
                "this firmware has no 'bandwidth' command - IF bandwidth "
                "is fixed. Use averaging instead, or upgrade to DiSlord "
                "firmware.")
        usage = " ".join(self.cmd("bandwidth", timeout=3))
        if "Hz)" in usage:   # DiSlord: nearest supported value's register
            hz_near = min(DISLORD_BW, key=lambda k: abs(k - hz))
            self.cmd("bandwidth %d" % DISLORD_BW[hz_near])
            return hz_near
        self.cmd("bandwidth %d" % int(hz))
        return int(hz)

    def _detect_scan_mode(self):
        """DiSlord firmware: `scan start stop points outmask` prints data.
        Older firmware (e.g. 0.5.0 on NanoVNA-H4): `scan start stop points`
        sweeps silently; results are read back with `frequencies`/`data 0`.
        The bare `scan` usage string tells them apart without sweeping."""
        usage = " ".join(self.cmd("scan", timeout=5))
        self._scan_mode = "dislord" if "outmask" in usage else "legacy"

    def scan(self, start, stop, points, timeout=45.0):
        """One sweep. Returns (freq_Hz array, complex S11 array),
        PC-side SOL corrected when a calibration is loaded."""
        points = int(points)
        if self._scan_mode is None:
            self._detect_scan_mode()
        t0 = time.time()
        if self._scan_mode == "legacy":
            f, s = self._scan_legacy(start, stop, points, timeout)
            self._update_rate(points, time.time() - t0)
            if self.pc_cal is not None:
                s = self.pc_cal.correct(f, s)
            return f, s
        lines = self.cmd(
            "scan %d %d %d 3" % (int(round(start)), int(round(stop)), points),
            timeout=timeout)
        f, s = [], []
        for ln in lines:
            parts = ln.split()
            if len(parts) < 3:
                continue
            try:
                f.append(float(parts[0]))
                s.append(complex(float(parts[1]), float(parts[2])))
            except ValueError:
                continue
        if len(f) < max(3, points // 2):
            raise RuntimeError(
                "scan returned %d/%d points - firmware may use a different "
                "scan syntax; run 'help' on the device console." %
                (len(f), points))
        f, s = np.asarray(f, float), np.asarray(s, complex)
        self._update_rate(points, time.time() - t0)
        if self.pc_cal is not None:
            s = self.pc_cal.correct(f, s)
        return f, s

    def _read_frequencies(self):
        f = []
        for ln in self.cmd("frequencies", timeout=10):
            try:
                f.append(float(ln.split()[0]))
            except (ValueError, IndexError):
                continue
        return f

    def _read_data0(self):
        s = []
        for ln in self.cmd("data 0", timeout=10):
            parts = ln.split()
            if len(parts) < 2:
                continue
            try:
                s.append(complex(float(parts[0]), float(parts[1])))
            except ValueError:
                continue
        return s

    def _scan_legacy(self, start, stop, points, timeout):
        """Sweep on pre-DiSlord firmware (e.g. 0.5.0 on the NanoVNA-H4).

        On this firmware `scan start stop points` performs the sweep
        synchronously (the prompt returns only after the sweep is done),
        and `data 0` always dumps the full 101-slot buffer: for sweeps of
        fewer points only the first `points` entries are fresh, the tail
        is garbage from earlier sweeps and must be discarded."""
        start, stop = int(round(start)), int(round(stop))
        step = max((stop - start) / max(points - 1, 1), 1.0)
        self.cmd("scan %d %d %d" % (start, stop, points), timeout=timeout)

        f = self._read_frequencies()
        if len(f) != points:
            raise RuntimeError(
                "requested %d points but device swept %d (firmware 0.5.0 "
                "caps sweeps at %d points per scan command)." %
                (points, len(f), MAX_POINTS_PER_SCAN))
        if abs(f[0] - start) > step or abs(f[-1] - stop) > step:
            raise RuntimeError(
                "sweep range %.0f-%.0f Hz does not match requested "
                "%d-%d Hz - sweep parameters were not accepted." %
                (f[0], f[-1], start, stop))

        s = self._read_data0()
        if len(s) < points:
            raise RuntimeError(
                "data 0 returned %d points, expected at least %d - "
                "aborting instead of interpolating." % (len(s), points))
        s = np.asarray(s[:points], complex)   # discard stale tail slots

        f = np.asarray(f, float)
        if np.any(np.diff(f) <= 0):
            raise RuntimeError("returned frequencies are not "
                               "monotonically increasing.")
        if np.any(~np.isfinite(s)):
            raise RuntimeError("sweep data contains NaN/Inf values.")
        return f, s

    def close(self):
        try:
            self.cmd("resume", timeout=3)
        except Exception:
            pass
        try:
            self.ser.close()
        except Exception:
            pass


class SimulatedNanoVNA:
    """Synthetic 5 MHz AT-cut crystal (BVD: shared C0, one motional branch
    per odd overtone) so the full IMES pipeline runs with no hardware."""

    def __init__(self, f1=5.000123e6, c0=3.2e-12, noise=1e-4):
        self.c0, self.noise, self.branches = c0, noise, []
        for n in range(1, 19, 2):
            fs = f1 * n * (1.0 + 60e-6 * math.log(n + 1))
            q = 2.0e5 / math.sqrt(n)
            rm = 12.0 * n ** 1.4
            lm = q * rm / (2 * math.pi * fs)
            cmot = 1.0 / ((2 * math.pi * fs) ** 2 * lm)
            self.branches.append((fs, rm, lm, cmot))

    def scan(self, start, stop, points, timeout=None):
        f = np.linspace(start, stop, int(points))
        w = 2 * np.pi * f
        y = 1j * w * self.c0
        for fs, rm, lm, cmot in self.branches:
            y = y + 1.0 / (rm + 1j * (w * lm - 1.0 / (w * cmot)))
        z = 1.0 / y
        s = (z - Z0) / (z + Z0)
        s = s + (np.random.randn(len(f)) +
                 1j * np.random.randn(len(f))) * self.noise
        return f, s

    def version(self):
        return "SIMULATED NanoVNA (BVD crystal model)"

    def close(self):
        pass


# ===========================================================================
# API-compatible open/close (names kept so IMES.py works unchanged)
# ===========================================================================

def sark_open(simulate=None, port=None):
    """Open the NanoVNA (or the simulator). Name kept for compatibility.

    `port` may be a local device or a pyserial URL; blank means the
    NANOVNA_PORT environment variable, then USB auto-detection."""
    if simulate is None:
        simulate = SIMULATE
    return SimulatedNanoVNA() if simulate else NanoVNA(port=port or None)


def sark_close(device):
    """Close the device. Name kept for compatibility."""
    if device is not None:
        device.close()


def s11_to_rx(s11):
    """S11 -> (Rs, Xs) in a 50-ohm system."""
    with np.errstate(divide="ignore", invalid="ignore"):
        z = Z0 * (1.0 + s11) / (1.0 - s11)
    z = np.nan_to_num(z, nan=0.0, posinf=1e9, neginf=-1e9)
    return z.real, z.imag


# ===========================================================================
# GUI-facing functions (same behavior as sark.py)
# ===========================================================================

def checked(sark_dict):
    """Triggered when the QCM analyzer checkbox changes state."""
    if sark_dict['sark_on'].isChecked():
        try:
            device = ''
            if 'qcm_device' in sark_dict:
                try:
                    device = str(sark_dict['qcm_device'].text()).strip()
                except AttributeError:
                    device = ''
            sark_dict['sark_dev'] = sark_open(port=device or None)
            sark_dict['qcm_box'].setEnabled(True)
            sark_dict['output_box'].append(
                'NanoVNA-H4 connected: ' + sark_dict['sark_dev'].version())
            pc_cal = getattr(sark_dict['sark_dev'], 'pc_cal', None)
            if pc_cal is not None:
                sark_dict['output_box'].append(
                    'PC-side ' + pc_cal.describe() +
                    ' loaded; device cal bypassed.')
            else:
                sark_dict['output_box'].append(
                    'No PC-side SOL cal found (%s). Rs/Xs are '
                    'uncalibrated unless the device itself is calibrated. '
                    'Run: python imes_libs/nanovna.py --calibrate'
                    % CAL_FILE)
            if getattr(sark_dict['sark_dev'], 'has_bandwidth', False):
                bw = sark_dict['sark_dev'].set_bandwidth(100)
                sark_dict['output_box'].append(
                    'IF bandwidth set to %d Hz.' % bw)
            else:
                sark_dict['output_box'].append(
                    'Note: this firmware has no IF-bandwidth control '
                    '(fixed BW). Use the averaging spinbox to reduce '
                    'noise, or upgrade to DiSlord firmware.')
        except Exception as e:
            sark_dict['sark_on'].setChecked(False)
            sark_dict['output_box'].append(
                'NanoVNA-H4 could not connect: %s' % e)
    if not sark_dict['sark_on'].isChecked():
        try:
            sark_close(sark_dict['sark_dev'])
            sark_dict['sark_dev'] = None
            sark_dict['sark_busy'] = False
            sark_dict['qcm_box'].setEnabled(False)
            sark_dict['output_box'].append('NanoVNA-H4 disconnected.')
        except Exception:
            pass


def get_selected_harmonics(sark_dict):
    """List of harmonics selected on the GUI (unchanged from sark.py)."""
    n_selected = []
    for n0 in sark_dict['n_on_fields']:
        if sark_dict['n_on_fields'][n0].isChecked():
            n_selected.append(int(n0))
    return n_selected


def measure_band(sark_dict, band_center, band_width):
    """Measure the Rs/Xs spectrum across one frequency band.

    Returns the same (band_points x 3) array [freq, Rs, Xs] as the
    SARK-110 version, updating sark_dict['new_data'] progressively so
    the real-time plot in IMES keeps working.
    """
    device = sark_dict['sark_dev']
    band_points = int(sark_dict['set_band_points'].value())
    if band_points < 2:
        band_points = 2

    # the synthesizer tunes on an integer-Hz grid: more points than Hz of
    # span makes the device emit duplicate frequencies (sweep rejected).
    # Cap points so the step is >= 1 Hz.
    max_points = max(2, int(band_width) + 1)
    if band_points > max_points:
        band_points = max_points
        if 'output_box' in sark_dict:
            _gui_call(sark_dict['output_box'], 'append',
                      'Band points capped to %d (1 Hz steps over the '
                      '%d Hz bandwidth).' % (band_points, int(band_width)))

    avg = max(1, int(sark_dict['set_qcm_averaging'].value()))

    f_start = band_center - band_width / 2.0
    f_stop = band_center + band_width / 2.0
    # full band extent in plot units (MHz), so the live plot can pin its
    # x-axis up front instead of stretching as chunks arrive
    sark_dict['band_range'] = (f_start / 1e6, f_stop / 1e6)

    spec = np.zeros((band_points, 3))
    spec[:, 0] = np.linspace(f_start, f_stop, band_points).astype(int)

    # split the band into <=101-point segments for the `scan` command
    n_seg = max(1, int(math.ceil(band_points / float(MAX_POINTS_PER_SCAN))))
    idx_edges = np.linspace(0, band_points, n_seg + 1).astype(int)

    # sweep-time estimate from the measured device rate (known after the
    # first sweep of the session)
    if 'output_box' in sark_dict:
        # (False for the simulator: no rate attribute, no log spam)
        rate = getattr(device, 'points_per_sec', False)
        if rate:
            est = band_points * avg / rate
            est_txt = ('~%.0f s' % est if est < 90
                       else '~%.1f min' % (est / 60))
            _gui_call(sark_dict['output_box'], 'append',
                      'Sweeping %d points%s, %s.'
                      % (band_points,
                         ' x %d avg' % avg if avg > 1 else '', est_txt))
        elif rate is None:
            _gui_call(sark_dict['output_box'], 'append',
                      'Sweeping %d points%s (first sweep - time estimates '
                      'start after this band).'
                      % (band_points, ' x %d avg' % avg if avg > 1 else ''))

    for k in range(n_seg):
        i0, i1 = idx_edges[k], idx_edges[k + 1]
        if i1 - i0 < 2:
            continue
        seg_start, seg_stop = spec[i0, 0], spec[i1 - 1, 0]
        pts = i1 - i0

        sweeps = []
        for _ in range(avg):
            f_seg, s_seg = device.scan(seg_start, seg_stop, pts)
            sweeps.append(s_seg)
        # >=3 sweeps: drop the worst outlier per point before averaging
        s_seg = robust_mean_s11(sweeps)

        rs, xs = s11_to_rx(s_seg)
        m = min(len(f_seg), pts)
        spec[i0:i0 + m, 0] = f_seg[:m]
        spec[i0:i0 + m, 1] = rs[:m]
        spec[i0:i0 + m, 2] = xs[:m]

        # real-time plot: only points measured so far (the zero-filled
        # tail of `spec` would wreck autoscaling), converted to the
        # units on the IMES graph axes: freq in MHz vs conductance in mS
        filled = spec[:i0 + m]
        g_ms = 1e3 * get_conductance(filled)
        sark_dict['new_data'] = np.column_stack(
            (filled[:, 0] / 1e6, g_ms))
        try:
            _gui_call(sark_dict['qcm_rs'], 'setText',
                      str(np.round(rs[m - 1], decimals=5)))
            _gui_call(sark_dict['qcm_xs'], 'setText',
                      str(np.round(xs[m - 1], decimals=5)))
            _gui_call(sark_dict['actual_frequency'], 'setText',
                      str(np.round(f_seg[m - 1] / 1e6, decimals=4)))
        except Exception:
            pass

    for key in ('actual_frequency', 'qcm_rs', 'qcm_xs'):
        try:
            _gui_call(sark_dict[key], 'setText', '--')
        except Exception:
            pass
    return spec


def _correlate_with_ellipsometer(sark_dict, run_results):
    """Optional QCM <-> ellipsometry correlation: if IMES has attached a
    connected woollam.py dict as sark_dict['ellips_dict'], push this
    run's f0/D values into the CompleteEASE in-situ data file (AddParm)
    and log one ellipsometry row carrying the same QCM values, so both
    instruments' files contain the joint data point.
    Skipped when the 'Sync w/ QCM' checkbox in the ellipsometer panel
    is unchecked."""
    ell = sark_dict.get('ellips_dict')
    if not ell or ell.get('ellips_dev') is None:
        return
    # If a correlated sequence is driving the ellipsometry trigger itself,
    # skip the hook to avoid firing a second trigger per QCM run.
    if sark_dict.get('_suppress_ellips_correlation'):
        return
    # respect the 'Sync w/ QCM' checkbox on the GUI
    sync_widget = ell.get('ellips_with_qcm')
    if sync_widget is not None and not sync_widget.isChecked():
        return
    try:
        from imes_libs import woollam
        woollam.push_qcm_results(ell, run_results)
        extra = {}
        for n, (f0, D) in sorted(run_results.items()):
            extra['f_%d' % n] = '%.1f' % float(f0)
            extra['d_%d' % n] = '%.4g' % float(D)
        woollam.measure_point(ell, extra=extra)
    except Exception as e:
        _gui_call(sark_dict['output_box'], 'append',
                  'QCM-ellipsometry correlation failed: %s' % e)


def find_resonances(sark_dict):
    """Find resonance frequencies at selected QCM harmonics.

    The first band is seeded from the nominal f0 on the GUI, exactly as
    the SARK-110 version (center n*f0 - 50 kHz*n, width 200 kHz*n).
    Once a peak has been found, the measured fundamental (f0_found/n)
    seeds every following harmonic at measured_f1 * n with a much
    narrower window, so overtone searches track the crystal's actual
    frequency (e.g. a 4.93 MHz crystal is searched at 14.79 MHz for
    n=3, not 14.85) and get finer frequency resolution per point."""
    n_list = get_selected_harmonics(sark_dict)
    sark_dict['sark_busy'] = True
    _gui_call(sark_dict['measure_bands'], 'setEnabled', False)
    _gui_call(sark_dict['find_resonances'], 'setEnabled', False)
    measure_time = time.strftime('%Y-%m-%d_%H-%M-%S_')

    f0_nominal = int(sark_dict['set_f0'].value()) * 1e6
    f1_measured = None                 # running estimate of the fundamental
    run_timestamp = time.strftime('%Y-%m-%d %H:%M:%S')
    run_results = {}                   # {n: (f0, D)} collected this run

    try:
        _find_resonances_loop(sark_dict, n_list, f0_nominal, f1_measured,
                              measure_time, run_results)
        _gui_call(sark_dict['output_box'], 'append',
                  'Resonance search complete.')
    except Exception as e:
        _gui_call(sark_dict['output_box'], 'append',
                  'ERROR - resonance search stopped: %s' % e)
    finally:
        # log whatever was measured, even if the run stopped early
        if run_results:
            append_qcm_params(sark_dict, run_timestamp, run_results)
            _correlate_with_ellipsometer(sark_dict, run_results)
            sark_dict['_last_run_results'] = run_results
        sark_dict['sark_busy'] = False
        _gui_call(sark_dict['measure_bands'], 'setEnabled', True)
        _gui_call(sark_dict['find_resonances'], 'setEnabled', True)
        for key in ('actual_frequency', 'qcm_rs', 'qcm_xs'):
            _gui_call(sark_dict[key], 'setText', '--')


def _rescan_if_undersampled(sark_dict, spec, n, max_rescans=2):
    """Re-measure a narrower band when the conductance peak is too sharp
    for the sweep grid. High-Q crystals can have FWHM below the Hz/point
    of the wide search band (e.g. 33 Hz FWHM vs 133 Hz/pt), leaving the
    peak as a 1-point spike that no BVD fit can use."""
    for _ in range(max_rescans):
        freq = spec[:, 0]
        g = get_conductance(spec)
        step = float(np.median(np.diff(freq)))
        gmin, gmax = float(np.amin(g)), float(np.amax(g))
        above = freq[g >= gmin + 0.5 * (gmax - gmin)]
        fwhm_est = max(float(above.max() - above.min())
                       if len(above) > 1 else 0.0, step)
        if fwhm_est >= 8.0 * step:
            break               # >= ~8 points across the peak: fit-able
        center = float(freq[np.argmax(g)])
        span = max(20.0 * fwhm_est, 2000.0)
        _gui_call(sark_dict['output_box'], 'append',
                  'n = %d peak too sharp for the %.0f Hz/pt grid - '
                  're-scanning %.0f Hz around %.4f MHz...'
                  % (n, step, span, center / 1e6))
        spec = measure_band(sark_dict, center, span)
    return spec


def _find_resonances_loop(sark_dict, n_list, f0_nominal, f1_measured,
                          measure_time, run_results):
    for n in n_list:
        band_start_time = time.time()
        if f1_measured is None:
            # no peak found yet: wide search around the nominal f0
            bandcenter = f0_nominal * n - (5e4 * n)
            bandwidth = 200000 * n
        else:
            # track the measured fundamental; +-10 kHz*n (min +-50 kHz)
            # absorbs overtone dispersion while staying ~10x narrower
            # than the nominal search band
            bandcenter = f1_measured * n
            bandwidth = max(100000, 20000 * n)
        _gui_call(sark_dict['output_box'], 'append',
                  'Searching for n = ' + str(n) + ' peak near ' +
                  str(np.round(bandcenter / 1e6, 4)) + ' MHz...')

        spec = measure_band(sark_dict, bandcenter, bandwidth)
        spec = _rescan_if_undersampled(sark_dict, spec, n)
        f0, D = save_qcm_data(sark_dict, measure_time, n, spec)
        run_results[n] = (f0, D)

        # accept as fundamental estimate if physically plausible
        # (within 5% of nominal for this harmonic)
        if abs(f0 / n - f0_nominal) < 0.05 * f0_nominal:
            f1_measured = f0 / n
        else:
            _gui_call(sark_dict['output_box'], 'append',
                      'n = ' + str(n) + ' peak at ' + str(int(f0)) +
                      ' Hz is >5% from nominal - not used to seed '
                      'later bands.')

        _gui_call(sark_dict['output_box'], 'append',
                  'n = ' + str(n) + ' resonance found at ' +
                  str(int(f0)) + ' Hz')
        _gui_call(sark_dict['bc_fields'][str(n)], 'setValue', int(f0))
        _gui_call(sark_dict['f0_displays'][str(n)], 'setText', str(int(f0)))
        band_time = int(time.time() - band_start_time)
        _gui_call(sark_dict['sec_per_band'], 'setText', str(band_time))


def measure_bands(sark_dict):
    """Measure across the frequency bands set on the GUI
    (logic identical to the SARK-110 version)."""
    n_list = get_selected_harmonics(sark_dict)
    sark_dict['sark_busy'] = True
    _gui_call(sark_dict['measure_bands'], 'setEnabled', False)
    _gui_call(sark_dict['find_resonances'], 'setEnabled', False)
    measure_time = time.strftime('%Y-%m-%d_%H-%M-%S_')
    run_timestamp = time.strftime('%Y-%m-%d %H:%M:%S')
    run_results = {}                   # {n: (f0, D)} collected this run

    try:
        for n in n_list:
            band_start_time = time.time()
            _gui_call(sark_dict['output_box'], 'append',
                      'Measuring n=' + str(n) + ' band...')
            bandcenter = int(sark_dict['bc_fields'][str(n)].value())
            bandwidth = int(sark_dict['bw_fields'][str(n)].value())
            spec = measure_band(sark_dict, bandcenter, bandwidth)

            f0, D = save_qcm_data(sark_dict, measure_time, n, spec)
            run_results[n] = (f0, D)

            _gui_call(sark_dict['output_box'], 'append',
                      'Measurement at n=' + str(n) + ' band complete.')
            _gui_call(sark_dict['f0_displays'][str(n)], 'setText',
                      str(int(f0)))
            band_time = int(time.time() - band_start_time)
            _gui_call(sark_dict['sec_per_band'], 'setText', str(band_time))
            if sark_dict['dynamic_bc'].isChecked():
                _gui_call(sark_dict['bc_fields'][str(n)], 'setValue', int(f0))

        _gui_call(sark_dict['output_box'], 'append',
                  'Multi-band measurement complete.')
        sark_dict['nth_qcm_loop'] += 1
    except Exception as e:
        _gui_call(sark_dict['output_box'], 'append',
                  'ERROR - band measurement stopped: %s' % e)
    finally:
        # log whatever was measured, even if the run stopped early
        if run_results:
            append_qcm_params(sark_dict, run_timestamp, run_results)
            _correlate_with_ellipsometer(sark_dict, run_results)
            sark_dict['_last_run_results'] = run_results
        sark_dict['sark_busy'] = False
        _gui_call(sark_dict['measure_bands'], 'setEnabled', True)
        _gui_call(sark_dict['find_resonances'], 'setEnabled', True)
        for key in ('actual_frequency', 'qcm_rs', 'qcm_xs'):
            _gui_call(sark_dict[key], 'setText', '--')


# ===========================================================================
# Analysis + persistence (unchanged math from sark.py)
# ===========================================================================

def get_conductance(spec):
    """Conductance G from Rs/Xs columns of a spectrum."""
    Z = np.add(spec[:, 1], 1j * spec[:, 2])
    with np.errstate(divide="ignore", invalid="ignore"):
        Y = np.reciprocal(Z)
    return np.nan_to_num(np.real(Y))


def bvd_peak(freq, Gp, Cp, Gmax, D, f0):
    """Conductance of a single BVD peak (Yoon, Cho, Kanazawa 2009, Eq. 2)."""
    peak = Gmax / (1 + (1j / D) * ((freq / f0) - (f0 / freq)))
    Y = Gp + peak + 1j * 2 * np.pi * freq * Cp
    return np.real(Y)


def normalize_vec(vec):
    vec2 = vec - min(vec)
    return vec2 / max(vec2)


def perform_bvd_fit(freq, g, guess):
    # Cp contributes nothing to conductance (Re[j*2*pi*f*Cp] = 0), so it
    # is unidentifiable and lets curve_fit wander to maxfev on sharp
    # peaks. Fit the 4 live parameters and re-insert Cp=0 so callers see
    # the same 5-element popt layout as the SARK-110 version.
    def _g_only(freq, Gp, Gmax, D, f0):
        return bvd_peak(freq, Gp, 0.0, Gmax, D, f0)

    p4, _ = curve_fit(_g_only, freq, g,
                      p0=[guess[0], guess[2], guess[3], guess[4]])
    popt = np.array([p4[0], 0.0, p4[1], p4[2], p4[3]])
    return popt, bvd_peak(freq, *popt)


def get_file_prefix(sark_dict):
    """User-defined file name from the GUI field (the repurposed notes
    line), sanitized for the filesystem; falls back to the application
    start date if the field is empty."""
    try:
        name = str(sark_dict['sample_name'].text()).strip()
    except (KeyError, AttributeError):
        name = ''
    name = re.sub(r'[^A-Za-z0-9_\-.]+', '_', name).strip('_.')
    if name == '':
        name = str(sark_dict['start_date']).strip('_')
    return name


def append_qcm_params(sark_dict, timestamp, results):
    """Append one row to the params csv: timestamp | f_1..f_17 | d_1..d_17.
    'results' is {n: (f0, D)} for one measurement run. The row is
    appended (concatenated) so results accumulate across runs and
    program restarts instead of the file being rewritten."""
    n_all = list(range(1, 19, 2))
    cols = (['time'] + ['f_' + str(n) for n in n_all]
            + ['d_' + str(n) for n in n_all])
    row = {'time': timestamp}
    for n in n_all:
        if n in results:
            row['f_' + str(n)] = str(int(results[n][0]))
            row['d_' + str(n)] = str(float(results[n][1]))
        else:
            row['f_' + str(n)] = ''
            row['d_' + str(n)] = ''
    row_df = pd.DataFrame([row], columns=cols)
    params_filename = os.path.join(
        sark_dict['save_file_dir'],
        get_file_prefix(sark_dict) + '_qcm_params.csv')
    write_header = not os.path.isfile(params_filename)
    row_df.to_csv(params_filename, mode='a', header=write_header,
                  index=False)
    return params_filename


def save_qcm_data(sark_dict, measure_time, n, spec):
    """Extract f0 and dissipation, log spectrum + params to CSV
    (identical to the SARK-110 version, with a conductance-based f0
    which is more robust for reflection data)."""
    freq = spec[:, 0]
    g = get_conductance(spec)

    # resonant frequency: conductance maximum (series resonance)
    f0 = freq[np.argmax(g)]
    xs = spec[:, 2]

    # dissipation guess #1: half-max width of the conductance peak
    # (FWHM = f0 * D for a BVD peak) - much closer than the Xs-based
    # guess when the band is narrow, which keeps curve_fit stable
    gmin, gmax = np.amin(g), np.amax(g)
    above = freq[g >= gmin + 0.5 * (gmax - gmin)]
    fstep = float(np.median(np.diff(freq)))
    fwhm_g = max(float(above.max() - above.min()) if len(above) > 1 else 0.0,
                 fstep)
    # dissipation guess #2 (legacy fallback): Xs-peak offset
    fwhm_xs = 2 * np.abs(f0 - freq[np.argmax(xs)])

    D = 0
    for fwhm in (fwhm_g, fwhm_xs):
        guess = np.array([0, 0, gmax, max(fwhm / f0, 1e-7), f0])
        try:
            popt, fit = perform_bvd_fit(freq, g, guess)
            D = np.abs(popt[3])
            f0 = float(np.abs(popt[4]))   # fitted peak position
            # smoothed measured spectrum for the 'QCM fitting' graph
            sark_dict['new_fit_data'] = np.column_stack(
                (freq / 1e6, 1e3 * fit))
            _gui_call(sark_dict['output_box'], 'append',
                      'Dissipation at n=' + str(n) + ' found: ' + str(D))
            break
        except Exception:
            continue
    if D == 0:
        _gui_call(sark_dict['output_box'], 'append',
                  'Dissipation fit at n=' + str(n) + ' failed.')
    else:
        span = float(freq[-1] - freq[0])
        if D * f0 > 0.5 * span:
            _gui_call(sark_dict['output_box'], 'append',
                      'WARNING n=%d: peak FWHM (%.0f Hz) fills most of '
                      'the %.0f Hz band - the wings are clipped; widen '
                      'the bandwidth for a reliable D fit.'
                      % (n, D * f0, span))

    # write spectrum columns (pandas>=2 safe: no chained assignment);
    # if two runs start within the same second their timestamps collide,
    # so add a suffix to keep every measurement's columns
    df_n = sark_dict['qcm_data'][str(n)]
    stamp = measure_time
    k = 2
    while 'freq__' + stamp in df_n.columns:
        stamp = measure_time + 'run' + str(k) + '_'
        k += 1
    for cname, vals in (('freq__' + stamp, spec[:, 0]),
                        ('rs__' + stamp, spec[:, 1]),
                        ('xs__' + stamp, spec[:, 2])):
        col = np.full(10000, '', dtype=object)
        col[:len(spec)] = vals.astype(str)
        df_n[cname] = col

    spec_filename = os.path.join(
        sark_dict['save_file_dir'],
        get_file_prefix(sark_dict) + '_qcm_n=' + str(n).zfill(1)
        + '_spectra.csv')
    df_n.to_csv(spec_filename, index=False)

    # NOTE: f0/D parameters are collected across the whole run and
    # appended to the params file in one row by append_qcm_params(),
    # called from find_resonances() and measure_bands().

    return f0, D


# ===========================================================================
# Plotting (same as sark.py, with matplotlib deprecation guards)
# ===========================================================================

def _set_window_title(fig, title):
    try:
        fig.canvas.manager.set_window_title(title)
    except Exception:
        try:
            fig.canvas.set_window_title(title)
        except Exception:
            pass


def plot_deltaf(sark_dict):
    """View delta-F parameters over time."""
    params_filename = os.path.join(
        sark_dict['save_file_dir'],
        get_file_prefix(sark_dict) + '_qcm_params.csv')
    try:
        df0 = pd.read_csv(params_filename)
        df = df0[['time', 'f_1', 'f_3', 'f_5', 'f_7', 'f_9',
                  'f_11', 'f_13', 'f_15', 'f_17']]
        plt.ion
        fig_qcm = plt.figure(102)
        fig_qcm.clf()
        for col in df.iloc[:, 1:]:
            n = int(col.split('_')[1])
            param_list0 = df[df[col].notnull()][col].astype(float)
            time_list0 = df[df[col].notnull()]['time']
            if len(param_list0) > 0:
                param_list = np.subtract(
                    param_list0, np.amin(param_list0)) / n / 1e3
                plt.plot(time_list0, param_list, marker='o',
                         label='n=' + str(n))
        plt.legend()
        plt.xticks(rotation=90)
        plt.xlabel('Time', fontsize=12)
        plt.ylabel('Delta f/n (kHz/cm$^2$)', fontsize=12)
        plt.title('Delta f over time', fontsize=12)
        _set_window_title(fig_qcm, 'QCM Delta F')
        plt.tight_layout()
        plt.draw()
    except Exception:
        sark_dict['output_box'].append('No QCM data file found.')


def plot_deltad(sark_dict):
    """View delta-D parameters over time."""
    params_filename = os.path.join(
        sark_dict['save_file_dir'],
        get_file_prefix(sark_dict) + '_qcm_params.csv')
    try:
        df0 = pd.read_csv(params_filename)
        df = df0[['time', 'd_1', 'd_3', 'd_5', 'd_7', 'd_9',
                  'd_11', 'd_13', 'd_15', 'd_17']]
        plt.ion
        fig_qcm = plt.figure(101)
        fig_qcm.clf()
        for col in df.iloc[:, 1:]:
            n = int(col.split('_')[1])
            param_list0 = df[df[col].notnull()][col].astype(float)
            time_list0 = df[df[col].notnull()]['time']
            if len(param_list0) > 0:
                param_list = np.subtract(
                    param_list0, np.amin(param_list0)) / n
                plt.plot(time_list0, param_list, marker='o',
                         label='n=' + str(n))
        plt.legend()
        plt.xticks(rotation=90)
        plt.xlabel('Time', fontsize=12)
        plt.ylabel('Delta D/n (x 1e6)', fontsize=12)
        plt.title('Delta D over time', fontsize=12)
        _set_window_title(fig_qcm, 'QCM Delta D')
        plt.tight_layout()
        plt.draw()
    except Exception:
        sark_dict['output_box'].append('No QCM data file found.')


def plot_qcm_spectra(sark_dict):
    """Plot all measured QCM spectra, one panel per harmonic."""
    n_list = [1, 3, 5, 7, 9, 11, 13, 15, 17]
    fig, ax = plt.subplots(3, 3, figsize=(8, 6))
    ax = ax.ravel()
    for n_i, n in enumerate(n_list):
        spec_df = sark_dict['qcm_data'][str(n)]
        spec_num = int(len(list(spec_df)) / 3)
        if spec_num > 0:
            colors = cm.jet(np.linspace(0, 1, spec_num))
            plt.ion
            for i in range(0, spec_num * 3, 3):
                spec0 = spec_df.iloc[:, i:i + 2]
                spec0 = spec0[spec0 != '']
                spec0 = spec0.dropna().values.astype(float)
                ax[n_i].plot(spec0[:, 0] / 1e6, spec0[:, 1],
                             lw=1, label=str(int(i / 3)),
                             c=colors[int(i / 3)])
    _set_window_title(fig, 'QCM spectra')
    plt.draw()


# ===========================================================================
# Guided PC-side SOL calibration (interactive CLI)
# ===========================================================================

def _cal_sweep(dev, f_start, f_stop, seg_points, n_seg):
    """Dense stitched raw sweep for calibration standards."""
    edges = np.linspace(f_start, f_stop, n_seg + 1)
    fa, sa = [], []
    for k in range(n_seg):
        f, s = dev.scan(edges[k], edges[k + 1], seg_points)
        # drop duplicated edge point between segments
        if k > 0:
            f, s = f[1:], s[1:]
        fa.append(f)
        sa.append(s)
        print('    segment %d/%d (%.2f-%.2f MHz) done'
              % (k + 1, n_seg, edges[k] / 1e6, edges[k + 1] / 1e6))
    return np.concatenate(fa), np.concatenate(sa)


def _validate_standard(name, s11, gm_open=None):
    """Sanity limits for raw standard sweeps; returns error string or None.
    Open/short reflect nearly everything (|S11| ~ 1); load should absorb
    most (|S11| well below the open/short); short must differ from open."""
    mag = float(np.mean(np.abs(s11)))
    if name in ('open', 'short') and not 0.6 < mag < 1.3:
        return ('mean |S11| = %.3f, expected ~1 for an %s - check that '
                'the fixture is really %s and contacts are clean.'
                % (mag, name, name))
    if name == 'load':
        if mag > 0.6:
            return ('mean |S11| = %.3f - that is not a 50-ohm load '
                    '(should be < ~0.5 through a short cable). Check the '
                    'resistor value and its contact.' % mag)
    if name == 'short' and gm_open is not None:
        sep = float(np.mean(np.abs(gm_open - s11)))
        if sep < 0.8:
            return ('short differs from open by only %.3f (expect ~2). '
                    'The short is not making contact, or the fixture was '
                    'not changed between steps.' % sep)
    return None


def run_calibration(f_start=4.5e6, f_stop=88e6, seg_points=101, n_seg=20,
                    path=CAL_FILE):
    print('PC-side SOL calibration, %.2f-%.2f MHz, %d points'
          % (f_start / 1e6, f_stop / 1e6, n_seg * seg_points - n_seg + 1))
    dev = NanoVNA(use_pc_cal=False)
    print('Device:', dev.version())
    dev.cmd('cal off')          # raw data only
    cal = SOLCalibration()
    try:
        for name, instruction in (
                ('open', 'EMPTY fixture (no crystal, nothing across '
                         'the contacts)'),
                ('short', 'SHORT: wire/strip firmly across the contacts'),
                ('load', '50-ohm LOAD across the contacts')):
            while True:
                input('\n>> Set up the %s, then press Enter...'
                      % instruction)
                print('  sweeping %s...' % name)
                f, s11 = _cal_sweep(dev, f_start, f_stop, seg_points, n_seg)
                err = _validate_standard(name, s11, cal.gm.get('open'))
                if err is None:
                    cal.add_standard(name, f, s11)
                    print('  %s OK (mean |S11| = %.3f)'
                          % (name, float(np.mean(np.abs(s11)))))
                    break
                print('  PROBLEM with %s: %s\n  Fix it and retry.'
                      % (name, err))
        cal.compute()
        # self-check: correcting the load standard must give ~50 ohm
        resid = cal.correct(cal.freqs, cal.gm['load'])
        worst = float(np.max(np.abs(resid)))
        print('\nself-check: corrected load residual |S11| max = %.2e '
              '(should be ~0)' % worst)
        cal.save(path)
        print('saved: %s' % path)
        print(cal.describe())
    finally:
        dev.close()


def _test_cal_math():
    """Round-trip test of the SOL math against a synthetic error network:
    forward-model gm = (e00 - G*delta_e) / (1 - G*e11), recover terms
    from ideal standards, then correct an arbitrary reflection."""
    rng = np.random.RandomState(7)
    n = 40
    freqs = np.linspace(4e6, 90e6, n)
    e00 = 0.1 * (rng.randn(n) + 1j * rng.randn(n))
    e11 = 0.2 * (rng.randn(n) + 1j * rng.randn(n))
    delta_e = -(0.8 + 0.05 * rng.randn(n)) * np.exp(
        1j * 2 * np.pi * freqs / 200e6) + e00 * e11

    def forward(gamma):
        return (e00 - gamma * delta_e) / (1.0 - gamma * e11)

    cal = SOLCalibration()
    cal.add_standard('open', freqs, forward(1.0))
    cal.add_standard('short', freqs, forward(-1.0))
    cal.add_standard('load', freqs, forward(0.0))
    cal.compute()
    gamma_true = 0.3 - 0.7j
    err = np.max(np.abs(cal.correct(freqs, forward(gamma_true))
                        - gamma_true))
    assert err < 1e-9, 'SOL math round-trip failed: err=%g' % err
    print('SOL math round-trip OK (max error %.1e)' % err)


# ===========================================================================
# Standalone self-test:  python imes_libs/nanovna.py [--live | --calibrate]
# Runs the full find_resonances pipeline with mock GUI widgets, using the
# simulator by default (no Qt, no hardware), real hardware with --live,
# or the guided PC-side SOL calibration with --calibrate.
# ===========================================================================

if __name__ == '__main__':
    import sys
    import tempfile

    class _W:
        """Mock Qt widget: value/checkbox/text/log all-in-one."""
        def __init__(self, v=0, on=True):
            self.v, self.on = v, on
        def value(self):
            return self.v
        def setValue(self, v):
            self.v = v
        def isChecked(self):
            return self.on
        def setChecked(self, x):
            self.on = x
        def setEnabled(self, x):
            pass
        def setText(self, t):
            pass
        def text(self):
            return str(self.v)
        def append(self, t):
            print('   [GUI]', t)

    _test_cal_math()
    if '--calibrate' in sys.argv:
        run_calibration()
        sys.exit(0)

    live = '--live' in sys.argv
    harmonics = ['1', '3', '5', '7', '9', '11', '13', '15', '17']
    tmp = tempfile.mkdtemp()

    d = {
        'new_data': None, 'nth_qcm_loop': 0, 'sark_busy': False,
        'sark_dev': sark_open(simulate=not live),
        'sark_on': _W(on=True), 'qcm_box': _W(),
        'qcm_rs': _W(), 'qcm_xs': _W(), 'set_f0': _W(v=5),
        'output_box': _W(), 'start_date': 'selftest',
        'sample_name': _W(v='nanovna_selftest'),
        'dynamic_bc': _W(on=False), 'save_file_dir': tmp,
        'sec_per_band': _W(), 'measure_bands': _W(),
        'find_resonances': _W(), 'set_band_points': _W(v=400),
        'actual_frequency': _W(), 'set_qcm_averaging': _W(v=1),
        'bc_fields': {n: _W() for n in harmonics},
        'bw_fields': {n: _W(v=20000) for n in harmonics},
        'n_on_fields': {n: _W(on=n in ('1', '3', '5', '7', '9'))
                        for n in harmonics},
        'f0_displays': {n: _W() for n in harmonics},
        'qcm_data': {n: pd.DataFrame() for n in harmonics},
    }
    d['qcm_data']['params'] = pd.DataFrame(
        data=np.full((10000, 19), ''),
        columns=['time', 'f_1', 'f_3', 'f_5', 'f_7', 'f_9',
                 'f_11', 'f_13', 'f_15', 'f_17',
                 'd_1', 'd_3', 'd_5', 'd_7', 'd_9',
                 'd_11', 'd_13', 'd_15', 'd_17'])

    print('Device:', d['sark_dev'].version())
    print('Running find_resonances() on harmonics 1,3,5,7,9 ...')
    find_resonances(d)
    print('\nThen measure_bands() around the found peaks ...')
    for n in ('1', '3', '5', '7', '9'):
        d['bw_fields'][n].setValue(20000 * int(n) // 5 + 5000)
    measure_bands(d)
    print('\nCSV files written to:', tmp)
    print('SELF-TEST COMPLETE')
    sark_close(d['sark_dev'])
