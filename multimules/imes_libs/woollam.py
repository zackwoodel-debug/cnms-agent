# -*- coding: utf-8 -*-
"""
woollam.py — IMES module for controlling a J.A. Woollam ellipsometer
through the CompleteEASE remote-command interface (TCP/IP), for
correlated QCM + ellipsometry experiments.

Architecture follows imes_libs/nanovna.py: a hardware driver class, a
simulator, dict-driven GUI functions, appending CSV logs named from the
GUI "File name" field, and a standalone self-test.

Physical setup:
    [Win11: IMES + this module]  --Ethernet/LAN-->  [Win7: CompleteEASE
                                                     + ellipsometer]

Protocol (CompleteEASE manual, Appendix 14.8):
  * CompleteEASE is the TCP server; this module is the client.
  * ASCII commands, each terminated with CR+LF ("\\r\\n").
  * Responses are CR+LF terminated, EXCEPT ReportParameters(), whose
    multi-line reply is terminated by a line ending in "XXX".
  * Errors come back as "Error: <description>".
  * Command port: 4444 by default. Asynchronous auto-reports of fit
    results arrive on port+1 (4445). Parameter queries use port+2.

One-time setup on the Win7 CompleteEASE machine:
  1. Options tab -> 'Edit Configuration' -> check "Show Advanced
     Configuration Options" -> "Remote Communications" section:
     set "Communication Type" = TCP/IP, note the "TCP/IP Port #"
     (default 4444). Optionally set "Auto Report" = on for
     asynchronous fit-result streaming on port 4445.
  2. Allow the port through the Windows 7 firewall (inbound TCP 4444
     and 4445), or disable the firewall on the lab-only interface.
  3. Find the machine's IP with `ipconfig` and set ELLIPS_HOST below
     (or type it in the GUI host field if one is wired in).
  4. Test from this machine first with the CommTest.exe program or:
     python imes_libs/woollam.py --live 192.168.1.50

Correlated QCM + ellipsometry:
  * pull direction: measure_point()/log_snapshot() read fit parameters
    (thickness, MSE, ...) and append them to <name>_ellips_params.csv
    with a timestamp, matching the QCM params-file convention, so the
    two CSVs merge on timestamp.
  * push direction: push_parm() sends AddParm(name, value) so IMES
    quantities (RH, QCM delta-f/delta-D) are recorded as dynamic
    parameters INSIDE the CompleteEASE in-situ data file.
"""

import os
import re
import time
import socket
import threading
import numpy as np
import pandas as pd

try:
    from PyQt5 import QtCore
    HAVE_QT = True
except ImportError:
    HAVE_QT = False

# ------------------------- module configuration -------------------------
ELLIPS_HOST = '192.168.0.1'    # IP of the Win7 CompleteEASE computer
ELLIPS_PORT = 4444             # "TCP/IP Port #" in CompleteEASE config
SIMULATE = False               # True -> local simulator, no hardware
CRLF = '\r\n'

# fit parameters polled by measure_point()/log_snapshot() when the GUI
# dict does not provide a 'watch_parms' list. Names must match the fit
# parameters of the active CompleteEASE model (see GetModelParms()).
# Empty by default: CompleteEASE has no fit parameters to read
# during pure data-collection experiments (no model loaded).
# Populate this list only when a model is active and you want
# to read fitted values e.g. ['Thickness # 1', 'MSE'].
DEFAULT_WATCH_PARMS = []


class WoollamError(RuntimeError):
    """Raised when CompleteEASE returns 'Error: ...' or the link fails."""
    pass


def _gui_call(widget, method, *args):
    """Thread-safe widget call (same helper as nanovna.py): measurement
    functions run in worker Threads, but Qt widgets may only be touched
    from the GUI thread. Non-Qt mocks are called directly."""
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


# ===========================================================================
# Driver: CompleteEASE TCP/IP client
# ===========================================================================

class CompleteEASE:
    """Client for the CompleteEASE ASCII remote-command protocol."""

    def __init__(self, host=None, port=None, timeout=10.0):
        # strip any accidental 'host=' or 'ip=' prefix the user may have
        # typed into the GUI field (e.g. 'host=192.168.0.1' -> '192.168.0.1')
        raw_host = (host or ELLIPS_HOST).strip()
        raw_host = re.sub(r'^[a-zA-Z_]+=', '', raw_host).strip()
        self.host = raw_host
        self.port = int(port or ELLIPS_PORT)
        self.timeout = timeout
        self._lock = threading.Lock()   # one command in flight at a time
        print('woollam: connecting to %s:%d' % (self.host, self.port))
        try:
            # AF_INET forces IPv4 — avoids macOS trying IPv6 first
            # and timing out on direct Ethernet links.
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.sock.settimeout(timeout)
            self.sock.connect((self.host, self.port))
        except socket.timeout:
            raise WoollamError(
                'no answer from %s:%d - is CompleteEASE running with '
                'Communication Type = TCP/IP, and is the Windows 7 '
                'firewall allowing inbound TCP %d?'
                % (self.host, self.port, self.port))
        except OSError as e:
            import errno as _errno
            if e.errno in (_errno.ECONNREFUSED, 111):
                raise WoollamError(
                    'connection refused at %s:%d - CompleteEASE is '
                    'reachable but not accepting connections on this '
                    'port. Confirm TCP/IP port # in CompleteEASE '
                    'config and restart CompleteEASE.'
                    % (self.host, self.port))
            if e.errno in (_errno.ETIMEDOUT, _errno.EHOSTUNREACH,
                           _errno.ENETUNREACH, 65):
                raise WoollamError(
                    'no route to %s:%d - check Ethernet cable, '
                    'static IP settings, and that Wi-Fi is not '
                    'overriding the Ethernet adapter.'
                    % (self.host, self.port))
            raise WoollamError(
                'cannot reach %s:%d (errno %s: %s) - check the IP '
                'address and network link.'
                % (self.host, self.port, e.errno, e.strerror))
        self.sock.settimeout(timeout)
        self._rxbuf = b''

    # ---------------- low-level protocol ----------------


    def _read_line(self, timeout):
        """Read one CR/LF-terminated line."""
        self.sock.settimeout(timeout)
        t0 = time.time()
        while b'\r\n' not in self._rxbuf:
            if time.time() - t0 > timeout:
                raise WoollamError(
                    'timeout (%.0f s) waiting for reply from '
                    'CompleteEASE' % timeout)
            try:
                chunk = self.sock.recv(4096)
            except socket.timeout:
                continue
            if not chunk:
                raise WoollamError('connection closed by CompleteEASE')
            self._rxbuf += chunk
        line, self._rxbuf = self._rxbuf.split(b'\r\n', 1)
        return line.decode('ascii', errors='replace')

    def send(self, command, timeout=None, multiline=False):
        """Send one command; return the reply string.

        multiline=True reads lines until one ends with 'XXX' (the
        ReportParameters() terminator) and returns them joined with
        newlines (the XXX marker removed). Raises WoollamError on an
        'Error:' reply."""
        timeout = timeout or self.timeout
        with self._lock:
            try:
                self.sock.sendall((command + CRLF).encode('ascii'))
            except OSError as e:
                raise WoollamError('send failed (%s) - link lost?' % e)
            if not multiline:
                reply = self._read_line(timeout)
            else:
                lines = []
                while True:
                    ln = self._read_line(timeout)
                    if ln.rstrip().endswith('XXX'):
                        tail = ln.rstrip()[:-3].rstrip()
                        if tail:
                            lines.append(tail)
                        break
                    lines.append(ln)
                reply = '\n'.join(lines)
        if reply.startswith('Error'):
            raise WoollamError('%s (command: %s)' % (reply, command))
        return reply

    def close(self):
        try:
            self.sock.close()
        except Exception:
            pass

    # ---------------- measurement control (Table 14-2) ----------------

    def start_acq(self, file_name):
        return self.send('StartAcq(%s)' % file_name)

    def stop_acq(self):
        return self.send('StopAcq()')

    def pause_acq(self):
        return self.send('PauseAcq()')

    def resume_acq(self):
        return self.send('ResumeAcq()')

    def trigger(self, timeout=120.0):
        # one data point in Triggered mode; allow a slow acquisition
        return self.send('Trigger()', timeout=timeout)

    def std_acq(self):
        return self.send('StdAcq()')

    def fast_acq(self):
        return self.send('FastAcq()')

    def dc_offset(self, timeout=120.0):
        return self.send('DCOffset()', timeout=timeout)

    def get_align(self, timeout=60.0):
        return self.send('GetAlign()', timeout=timeout)

    def get_align2(self, timeout=60.0):
        return self.send('GetAlign2()', timeout=timeout)

    def set_acq_mode(self, mode):
        # e.g. 'Standard' or 'Trigger'
        return self.send('SetAcqMode(%s)' % mode)

    def set_model(self, model_name, acq_setting=None, timeout=None):
        """SetModel(name) in Standard mode; in Trigger mode an optional
        acq_setting of 'targetthick=#' (angstrom), 'time=#' (s) or
        'pts=#' starts acquisition. With time=/pts= CompleteEASE blocks
        until done, so pass a generous timeout for those."""
        if acq_setting:
            return self.send('SetModel(%s,%s)' % (model_name, acq_setting),
                             timeout=timeout or 600.0)
        return self.send('SetModel(%s)' % model_name)

    def set_target(self, angstroms):
        return self.send('SetTarget(%s)' % float(angstroms))

    def add_parm(self, name, value):
        """Record an external value (RH, QCM delta-f, ...) as a dynamic
        parameter inside the CompleteEASE in-situ data file."""
        return self.send('AddParm(%s,%s)' % (name, value))

    def add_log(self, text):
        return self.send('AddLog(%s)' % text)

    # ---------------- information queries ----------------

    def ready(self):
        try:
            return self.send('Ready()') == 'OK'
        except WoollamError:
            return False

    def status(self):
        return self.send('Status()')

    def init_status(self):
        return self.send('InitStatus()')

    def get(self, parameter):
        return self.send('Get(%s)' % parameter)

    def get_rt(self, parameter):
        return self.send('GetRT(%s)' % parameter)

    def get_smooth(self, parameter):
        return self.send('GetSmooth(%s)' % parameter)

    def get_init(self, parameter):
        return self.send('GetInit(%s)' % parameter)

    def get_final(self, parameter):
        return self.send('GetFinal(%s)' % parameter)

    def set_rt_parms(self, pts_to_fit):
        return self.send('SetRTParms(%d)' % int(pts_to_fit))

    def set_smooth_parms(self, pts_to_avg):
        return self.send('SetSmoothParms(%d)' % int(pts_to_avg))

    def set_final_parms(self, pts_from_end, pts_to_avg):
        return self.send('SetFinalParms(%d,%d)'
                         % (int(pts_from_end), int(pts_to_avg)))

    def get_all(self):
        return self.send('GetAll()')

    def report_parameters(self, timeout=30.0):
        # multi-line reply terminated by XXX
        return self.send('ReportParameters()', timeout=timeout,
                         multiline=True)

    def get_current_model(self):
        return self.send('GetCurrentModel()')

    def get_models(self):
        return self.send('GetModels()')

    def get_model_parms(self):
        return self.send('GetModelParms()')

    def get_common_models(self):
        return self.send('GetCommonModels()')

    def set_common_model(self, file_name):
        return self.send('SetCommonModel(%s)' % file_name)

    # ---------------- ex-situ recipes (Table 14-3) ----------------

    def list_recipes(self):
        # forward-slash separated list
        reply = self.send('ListRecipes()')
        return [r for r in reply.split('/') if r]

    def get_recipe_info(self, recipe_name):
        return self.send('GetRecipeInfo(%s)' % recipe_name)

    def load_recipe(self, recipe_name):
        return self.send('LoadRecipe(%s)' % recipe_name)

    def run_recipe(self, recipe_name, file_name=None, timeout=3600.0):
        """Blocking recipe run; returns the results string. Cannot be
        canceled and no other command can be sent until it finishes -
        prefer run_recipe_async() + poll_status() from the GUI."""
        arg = recipe_name if not file_name else (
            recipe_name + '/' + file_name)
        return self.send('RunRecipe(%s)' % arg, timeout=timeout)

    def run_recipe_async(self, recipe_name, file_name=None):
        arg = recipe_name if not file_name else (
            recipe_name + '/' + file_name)
        return self.send('RunRecipeAsync(%s)' % arg)

    def cancel_recipe_async(self):
        return self.send('CancelRecipeAsync()')

    # ---------------- specialized hardware (Table 14-4) ----------------

    def lamp_on(self, timeout=60.0):
        return self.send('SystemLampOn()', timeout=timeout)

    def lamp_off(self):
        return self.send('SystemLampOff()')

    def lamp_is_on(self):
        return self.send('SystemLampIsOn()')

    def shutter_open(self):
        return self.send('SystemLampShutterOpen()')

    def shutter_close(self):
        # (manual notes the command name is a misnomer: it CLOSES it)
        return self.send('SystemLampShutterClosed()')

    def yellow_filter_on(self):
        return self.send('SystemYellowFilterOn()')

    def yellow_filter_off(self):
        return self.send('SystemYellowFilterOff()')

    def move_to_sample_load(self, timeout=120.0):
        return self.send('SystemMoveToSampleLoad()', timeout=timeout)

    def get_current_angle(self):
        return float(self.send('SystemGetCurrentAngle()'))

    def version(self):
        # protocol has no version command; identify by status instead
        try:
            return 'CompleteEASE @ %s:%d (%s)' % (
                self.host, self.port, self.status())
        except WoollamError as e:
            return 'CompleteEASE @ %s:%d (status query failed: %s)' % (
                self.host, self.port, e)


class AsyncReporter(threading.Thread):
    """Listener for CompleteEASE asynchronous auto-reports (port+1).

    Requires 'Auto Report' turned on in the Remote Communications
    configuration. Each fit-result line received is stored as
    .latest and passed to the optional callback(line)."""

    def __init__(self, host, port, callback=None):
        super(AsyncReporter, self).__init__(daemon=True)
        self.host, self.port = host, int(port)
        self.callback = callback
        self.latest = None
        self.n_received = 0
        self._stop = threading.Event()

    def run(self):
        buf = b''
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(10)
            s.connect((self.host, self.port))
        except OSError:
            return          # auto-report not enabled / port closed
        s.settimeout(0.5)
        while not self._stop.is_set():
            try:
                chunk = s.recv(4096)
                if not chunk:
                    break
                buf += chunk
                while b'\r\n' in buf:
                    line, buf = buf.split(b'\r\n', 1)
                    self.latest = line.decode('ascii', errors='replace')
                    self.n_received += 1
                    if self.callback:
                        try:
                            self.callback(self.latest)
                        except Exception:
                            pass
            except socket.timeout:
                continue
            except OSError:
                break
        try:
            s.close()
        except Exception:
            pass

    def stop(self):
        self._stop.set()


# ===========================================================================
# Simulator: CompleteEASE protocol served over a real localhost socket,
# so the self-test exercises the actual client/transport code.
# ===========================================================================

class _SimEngine:
    """Fake ellipsometer state: a film growing at 0.5 A/s."""

    def __init__(self):
        self.t0 = time.time()
        self.model = 'MODEL 1'
        self.acquiring = False
        self.file = None
        self.added = []          # AddParm records

    def thickness(self):
        return 120.0 + 0.5 * (time.time() - self.t0)

    def mse(self):
        return 1.5 + 0.2 * np.random.rand()

    def handle(self, cmd):
        c = cmd.strip()
        low = c.lower()
        if low == 'ready()':
            return 'OK'
        if low == 'status()':
            return ('Acquiring Data' if self.acquiring
                    else 'Waiting To Acquire Data')
        if low.startswith('startacq('):
            self.acquiring, self.file = True, c[9:-1]
            return 'OK'
        if low in ('stopacq()', 'pauseacq()'):
            self.acquiring = False
            return 'OK'
        if low == 'resumeacq()':
            self.acquiring = True
            return 'OK'
        if low.startswith('setacqmode('):
            self.acq_mode = c[11:-1]
            return 'OK'
        if low == 'trigger()':
            time.sleep(0.05)
            return 'OK'
        if low.startswith('setmodel('):
            self.model = c[9:-1].split(',')[0]
            return 'OK'
        if low == 'getcurrentmodel()':
            return self.model
        if low == 'getmodels()':
            return 'MODEL 1/MODEL 2/SiO2 on Si'
        if low.startswith('addparm('):
            self.added.append(c[8:-1])
            return 'OK'
        if low.startswith('addlog('):
            self.added.append('LOG:' + c[7:-1])
            return 'OK'
        if low.startswith('get(') or low.startswith('getrt(') \
                or low.startswith('getsmooth('):
            p = c[c.index('(') + 1:-1].lower()
            if 'thick' in p:
                return '%.3f' % self.thickness()
            if 'mse' in p:
                return '%.3f' % self.mse()
            if 'angle' in p:
                return '65.02'
            return 'Error: unknown parameter'
        if low == 'reportparameters()':
            return ('Thickness # 1 = %.3f A\nMSE = %.3f\nXXX'
                    % (self.thickness(), self.mse()))
        if low == 'listrecipes()':
            return 'SiO2_standard/quick_scan'
        if low.startswith('runrecipe('):
            time.sleep(0.1)
            return 'Thickness=%.2f A; MSE=%.2f' % (self.thickness(),
                                                   self.mse())
        if low == 'systemgetcurrentangle()':
            return '65.02'
        if low == 'systemlampison()':
            return 'Yes'
        if low.endswith('()'):
            return 'OK'
        return 'Error: unknown command'


class _SimServer(threading.Thread):
    """Serves _SimEngine over TCP on 127.0.0.1 (command port and a
    minimal auto-report port one above it)."""

    def __init__(self):
        super(_SimServer, self).__init__(daemon=True)
        self.engine = _SimEngine()
        self.cmd_srv = socket.socket()
        self.cmd_srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.cmd_srv.bind(('127.0.0.1', 0))
        self.port = self.cmd_srv.getsockname()[1]
        self.cmd_srv.listen(1)
        # auto-report companion port (port+1 may be taken; try, else skip)
        self.rep_srv = None
        try:
            self.rep_srv = socket.socket()
            self.rep_srv.setsockopt(socket.SOL_SOCKET,
                                    socket.SO_REUSEADDR, 1)
            self.rep_srv.bind(('127.0.0.1', self.port + 1))
            self.rep_srv.listen(1)
        except OSError:
            self.rep_srv = None
        self._stop = threading.Event()

    def run(self):
        self.cmd_srv.settimeout(0.5)
        rep_conn = [None]

        def rep_accept():
            if self.rep_srv is None:
                return
            self.rep_srv.settimeout(0.5)
            while not self._stop.is_set():
                try:
                    conn, _ = self.rep_srv.accept()
                    rep_conn[0] = conn
                except socket.timeout:
                    continue
        threading.Thread(target=rep_accept, daemon=True).start()

        while not self._stop.is_set():
            try:
                conn, _ = self.cmd_srv.accept()
            except socket.timeout:
                continue
            conn.settimeout(0.5)
            buf = b''
            while not self._stop.is_set():
                try:
                    chunk = conn.recv(4096)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if not chunk:
                    break
                buf += chunk
                while b'\r\n' in buf:
                    line, buf = buf.split(b'\r\n', 1)
                    cmd = line.decode('ascii', errors='replace')
                    reply = self.engine.handle(cmd)
                    for out in reply.split('\n'):
                        conn.sendall((out + CRLF).encode('ascii'))
                    # push an async report after each trigger
                    if cmd.strip().lower() == 'trigger()' and rep_conn[0]:
                        try:
                            rep_conn[0].sendall((
                                'Thickness # 1 = %.3f A; MSE = %.3f'
                                % (self.engine.thickness(),
                                   self.engine.mse()) + CRLF
                            ).encode('ascii'))
                        except OSError:
                            rep_conn[0] = None
            try:
                conn.close()
            except Exception:
                pass

    def stop(self):
        self._stop.set()


class SimulatedCompleteEASE(CompleteEASE):
    """CompleteEASE client connected to the local simulator server -
    the full socket/protocol path is exercised, no hardware needed."""

    def __init__(self):
        self._server = _SimServer()
        self._server.start()
        time.sleep(0.1)
        CompleteEASE.__init__(self, host='127.0.0.1',
                              port=self._server.port, timeout=10.0)

    def close(self):
        CompleteEASE.close(self)
        self._server.stop()


# ===========================================================================
# Open/close in the nanovna.py style
# ===========================================================================

def ell_open(host=None, port=None, simulate=None):
    """Open the connection to CompleteEASE (or the simulator)."""
    if simulate is None:
        simulate = SIMULATE
    if simulate:
        return SimulatedCompleteEASE()
    return CompleteEASE(host=host, port=port)


def ell_close(device):
    if device is not None:
        device.close()


# ===========================================================================
# File naming + appending logs (same conventions as nanovna.py)
# ===========================================================================

def get_file_prefix(ell_dict):
    """User-defined file name from the GUI 'File name' field, sanitized;
    falls back to the application start date."""
    try:
        name = str(ell_dict['sample_name'].text()).strip()
    except (KeyError, AttributeError):
        name = ''
    name = re.sub(r'[^A-Za-z0-9_\-.]+', '_', name).strip('_.')
    if name == '':
        name = str(ell_dict.get('start_date', 'ellips')).strip('_')
    return name


def parse_report(text):
    """Parse 'name = value' / 'name: value' lines from GetAll() or
    ReportParameters() output into an ordered dict of {name: value}."""
    out = {}
    for ln in str(text).replace(';', '\n').split('\n'):
        m = re.match(r'\s*(.+?)\s*[=:]\s*([-+0-9.eE]+)', ln)
        if m:
            out[m.group(1).strip()] = m.group(2)
    return out


def append_ellips_row(ell_dict, timestamp, values):
    """Append one row (timestamp | parameter values) to
    <name>_ellips_params.csv. Columns adapt to the parameter names in
    'values'; rows accumulate across runs and restarts. If the existing
    file has different columns, the union is used and the file is
    rewritten once to align them."""
    fname = os.path.join(
        ell_dict['save_file_dir'],
        get_file_prefix(ell_dict) + '_ellips_params.csv')
    row = {'time': timestamp}
    row.update({k: str(v) for k, v in values.items()})
    row_df = pd.DataFrame([row])
    if os.path.isfile(fname):
        try:
            old = pd.read_csv(fname, dtype=str)
        except Exception:
            old = pd.DataFrame()
        if list(old.columns) == list(row_df.columns):
            row_df.to_csv(fname, mode='a', header=False, index=False)
            return fname
        merged = pd.concat([old, row_df], ignore_index=True, sort=False)
        merged.to_csv(fname, index=False)
        return fname
    row_df.to_csv(fname, index=False)
    return fname


# ===========================================================================
# GUI-facing functions (dict-driven, like nanovna.py / eis.py)
# ===========================================================================

def _update_displays(ell_dict, status=None, thickness=None, mse=None):
    """Update the ellipsometer status/thickness/MSE labels on the GUI.
    Each argument is optional; pass None to leave that label unchanged."""
    for key, val in (('ellips_status', status),
                     ('ellips_thickness', thickness),
                     ('ellips_mse', mse)):
        if val is not None and key in ell_dict:
            _gui_call(ell_dict[key], 'setText', str(val))


def checked(ell_dict):
    """Triggered when the ellipsometer checkbox changes state."""
    if ell_dict['ellips_on'].isChecked():
        try:
            host = None
            if 'ellips_host' in ell_dict:
                raw = str(ell_dict['ellips_host'].text()).strip()
                # strip any 'host=' or 'ip=' prefix the user may have typed
                raw = re.sub(r'^[a-zA-Z_]+=', '', raw).strip()
                host = raw or None
            ell_dict['ellips_dev'] = ell_open(host=host)
            _update_displays(ell_dict, status='Connected')
            _gui_call(ell_dict['output_box'], 'append',
                      'Ellipsometer connected: '
                      + ell_dict['ellips_dev'].version())
            # optional asynchronous fit-result listener (port+1)
            dev = ell_dict['ellips_dev']
            rep = AsyncReporter(dev.host, dev.port + 1)
            rep.start()
            ell_dict['ellips_reporter'] = rep
        except Exception as e:
            try:
                ell_dict['ellips_on'].setChecked(False)
            except Exception:
                pass
            _gui_call(ell_dict['output_box'], 'append',
                      'Ellipsometer could not connect: %s' % e)
    if not ell_dict['ellips_on'].isChecked():
        try:
            if ell_dict.get('ellips_reporter') is not None:
                ell_dict['ellips_reporter'].stop()
                ell_dict['ellips_reporter'] = None
            ell_close(ell_dict.get('ellips_dev'))
            ell_dict['ellips_dev'] = None
            ell_dict['ellips_busy'] = False
            _update_displays(ell_dict, status='--',
                             thickness='--', mse='--')
            _gui_call(ell_dict['output_box'], 'append',
                      'Ellipsometer disconnected.')
        except Exception:
            pass


def log_snapshot(ell_dict, extra=None, use_rt=False):
    """Append one timestamped row to <name>_ellips_params.csv.

    When watch_parms is empty (default, pure data-collection mode),
    only the timestamp and any 'extra' values (QCM f0/D, RH) are
    logged. The ellipsometry data lives in the file CompleteEASE is
    writing on the Win7 machine and is correlated by timestamp after
    the experiment.

    When watch_parms is populated (model-fitting mode), each named
    parameter is read from CompleteEASE via Get() and included in
    the row alongside the extra values.

    Returns the values dict that was logged."""
    dev = ell_dict['ellips_dev']
    parms = ell_dict.get('watch_parms', DEFAULT_WATCH_PARMS)
    values = {}

    if parms:
        # Model-fitting mode: read fit parameters from CompleteEASE.
        # Guard against calling Get() when no acquisition is running
        # since it returns an error with no fitted data available.
        try:
            status = dev.status()
        except WoollamError:
            status = ''
        if 'cquir' not in status.lower():
            _gui_call(ell_dict['output_box'], 'append',
                      'Ellipsometer: skipping parameter read - no '
                      'acquisition running (status: %s).' % status)
        else:
            getter = dev.get_rt if use_rt else dev.get
            for p in parms:
                key = re.sub(r'[^A-Za-z0-9]+', '_', p).strip('_').lower()
                try:
                    values[key] = getter(p)
                except WoollamError as e:
                    values[key] = ''
                    _gui_call(ell_dict['output_box'], 'append',
                              'Ellipsometer: could not read "%s" (%s). '
                              'Check GetModelParms() for correct names.'
                              % (p, e))
    if extra:
        values.update(extra)
    append_ellips_row(ell_dict, time.strftime('%Y-%m-%d %H:%M:%S'),
                      values)
    # update GUI display labels with the most recently read values
    _update_displays(ell_dict,
                     thickness=values.get('thickness_1', values.get('thickness', '--')),
                     mse=values.get('mse', '--'))
    return values


def push_parm(ell_dict, name, value):
    """Send one IMES value into the CompleteEASE in-situ data file as a
    dynamic parameter (AddParm). Call repeatedly (e.g. every main-loop
    tick or after each QCM run) to record its time evolution alongside
    the ellipsometry data."""
    try:
        ell_dict['ellips_dev'].add_parm(name, value)
    except Exception as e:
        _gui_call(ell_dict['output_box'], 'append',
                  'Ellipsometer AddParm(%s) failed: %s' % (name, e))


def push_qcm_results(ell_dict, run_results):
    """Push a QCM run's {n: (f0, D)} dictionary (as produced in
    nanovna.py) into the CompleteEASE data file, one dynamic parameter
    per harmonic: QCM_f_n and QCM_D_n."""
    for n, (f0, D) in sorted(run_results.items()):
        push_parm(ell_dict, 'QCM_f_%d' % n, '%.1f' % float(f0))
        push_parm(ell_dict, 'QCM_D_%d' % n, '%.4g' % float(D))


def _get_ce_save_path(ell_dict, file_name=None):
    """Build the full CompleteEASE save path to hand to StartAcq().

    The 'CE save path' GUI field holds the FULL path exactly as it should
    be passed to StartAcq — e.g. C:\\Data\\experiment1\\run01. This is the
    same string that worked when tested directly with
    StartAcq(C:\\...\\...).

    If the field ends in a path separator (C:\\Data\\ ), it is treated as
    a directory and the File name field is appended as the base name.
    Otherwise the field is used verbatim as the full path. This lets the
    user either point at a fixed file, or point at a folder and let the
    IMES file name drive the base name.

    Raises WoollamError if the field is empty.
    """
    try:
        raw = str(ell_dict['ellips_savepath'].text()).strip()
    except (KeyError, AttributeError):
        raw = ''

    if not raw:
        raise WoollamError(
            'CompleteEASE save path is empty. Enter the full Windows path '
            'in the "CE save path" field, e.g. C:\\Data\\experiment1\\run01 '
            '(or a folder ending in \\ to auto-append the File name).')

    # normalise forward slashes to backslashes for the Win7 filesystem
    path = raw.replace('/', '\\')

    if path.endswith('\\'):
        # directory given: append the IMES file name as the base name
        base = file_name or get_file_prefix(ell_dict)
        full_path = path + base
    else:
        # full path given verbatim (this is the form that tested working)
        full_path = path
    return full_path


def _dir_of(path):
    """Return the directory portion of a Windows path (everything before
    the last backslash)."""
    return path.rsplit('\\', 1)[0] if '\\' in path else path


def check_ce_path(dev, full_path):
    """Verify the save directory exists on the CompleteEASE machine BEFORE
    starting the real acquisition.

    CompleteEASE has no 'directory exists' command, so this probes by
    attempting StartAcq() then immediately StopAcq(). If the directory is
    missing, StartAcq returns an Error mentioning the path; that Error is
    raised as WoollamError. If StartAcq succeeds, the probe acquisition is
    stopped straight away, leaving the instrument ready for the real start.

    Returns True if the path is writable. Raises WoollamError otherwise.
    NOTE: this briefly starts and stops an acquisition, which is harmless
    but does create/overwrite the target file — acceptable since the real
    StartAcq would do the same.
    """
    directory = _dir_of(full_path)
    try:
        reply = dev.start_acq(full_path)
    except WoollamError as e:
        msg = str(e).lower()
        if 'path' in msg or 'directory' in msg or 'not found' in msg \
                or 'cannot' in msg or 'invalid' in msg:
            raise WoollamError(
                'CompleteEASE save directory does not exist or is not '
                'writable: %s  (create the folder on the Win7 machine, '
                'or fix the "CE save path" field). Raw error: %s'
                % (directory, e))
        # different error (e.g. hardware/model) - surface it as-is
        raise
    # StartAcq succeeded — stop the probe acquisition immediately
    try:
        dev.stop_acq()
    except WoollamError:
        pass
    return True


def start_insitu(ell_dict, file_name=None, validate=True):
    """Start an in-situ acquisition on the ellipsometer.

    The full save path comes from the 'CE save path' field (see
    _get_ce_save_path). When validate=True (default), the directory is
    checked for existence on the Win7 machine before the real acquisition
    starts, and a clear error is shown if it is missing.

    On any failure the reason is printed to the IMES output box and the
    function returns without starting — it never raises into the GUI
    thread."""
    dev = ell_dict.get('ellips_dev')
    if dev is None:
        _gui_call(ell_dict['output_box'], 'append',
                  'Ellipsometer not connected — check the Ellipsometer '
                  'box first.')
        return

    # 1. build and validate the path string
    try:
        full_path = _get_ce_save_path(ell_dict, file_name)
    except WoollamError as e:
        _gui_call(ell_dict['output_box'], 'append',
                  'Ellipsometer start failed: %s' % e)
        return

    _gui_call(ell_dict['output_box'], 'append',
              'Ellipsometer: save path -> %s' % full_path)

    # 2. verify the directory exists on the Win7 machine
    if validate:
        try:
            check_ce_path(dev, full_path)
            _gui_call(ell_dict['output_box'], 'append',
                      'Ellipsometer: save directory verified.')
        except WoollamError as e:
            _gui_call(ell_dict['output_box'], 'append',
                      'Ellipsometer start aborted: %s' % e)
            return

    # 3. start the real acquisition
    try:
        reply = dev.start_acq(full_path)
    except WoollamError as e:
        _gui_call(ell_dict['output_box'], 'append',
                  'Ellipsometer StartAcq failed: %s' % e)
        return
    # Put CompleteEASE into Triggered acquisition mode so that each
    # measure_point() -> Trigger() records one discrete spectrum. Without
    # this, the acquisition free-runs and Trigger() has no effect.
    try:
        dev.set_acq_mode('Trigger')
        _gui_call(ell_dict['output_box'], 'append',
                  'Ellipsometer: acquisition mode set to Triggered.')
    except WoollamError as e:
        _gui_call(ell_dict['output_box'], 'append',
                  'Ellipsometer: could not set Triggered mode (%s). '
                  'Points may free-run instead of triggering per QCM.' % e)
    ell_dict['ellips_busy'] = True
    ell_dict['meas_count'] = 0   # reset per-measurement counter for new run
    _update_displays(ell_dict, status='Acquiring')
    _gui_call(ell_dict['output_box'], 'append',
              'Ellipsometer acquisition started: %s' % reply)


def stop_insitu(ell_dict):
    dev = ell_dict['ellips_dev']
    reply = dev.stop_acq()
    ell_dict['ellips_busy'] = False
    _gui_call(ell_dict['output_box'], 'append',
              'Ellipsometer acquisition stopped: %s' % reply)


def measure_point(ell_dict, extra=None):
    """Trigger ONE discrete ellipsometry measurement and log it.

    This is the single-measurement primitive used by the correlated
    sequence: each time the QCM measures, one ellipsometry spectrum is
    acquired via Trigger().

    Requirements:
      * The ellipsometer must be connected.
      * An in-situ acquisition must be running (Start in-situ), because
        Trigger() records a point into the open acquisition file. If no
        acquisition is running, Trigger() has nothing to write to and
        the point is not captured — this function warns and still logs
        the QCM/RH context row so the data is not lost.

    'extra' merges QCM f0/D and RH values into the logged row so both
    instruments' data share one timestamped record.

    Returns the values dict that was logged.
    """
    dev = ell_dict.get('ellips_dev')
    if dev is None:
        _gui_call(ell_dict['output_box'], 'append',
                  'Ellipsometer not connected — cannot measure point.')
        return {}

    ell_dict['ellips_busy'] = True
    try:
        # Confirm an acquisition is running; Trigger() only records into
        # an open acquisition file.
        try:
            status = dev.status()
        except WoollamError:
            status = ''
        acq_running = 'cquir' in status.lower()

        if not acq_running:
            _gui_call(ell_dict['output_box'], 'append',
                      'Ellipsometer: no in-situ acquisition running — '
                      'click "Start in-situ" first. Logging QCM/RH row '
                      'only (no ellipsometry point captured).')
            values = dict(extra) if extra else {}
            append_ellips_row(ell_dict,
                              time.strftime('%Y-%m-%d %H:%M:%S'), values)
            return values

        # Fire one discrete measurement. Trigger() blocks until the point
        # is acquired and returns 'OK' (or an Error).
        try:
            # Write a header line into the CompleteEASE data file BEFORE the
            # trigger so that the concatenated .dat export has a delimiter
            # marking each measurement. Otherwise all points run together
            # with no per-measurement header.
            meas_num = ell_dict.get('meas_count', 0) + 1
            ell_dict['meas_count'] = meas_num
            start_time = time.strftime('%Y-%m-%d %H:%M:%S')
            try:
                dev.add_log('Measurement Number=%d, Measurement Start Time=%s'
                            % (meas_num, start_time))
            except WoollamError as e:
                _gui_call(ell_dict['output_box'], 'append',
                          'Ellipsometer: AddLog header failed (%s).' % e)

            reply = dev.trigger()
            _gui_call(ell_dict['output_box'], 'append',
                      'Ellipsometer: measurement %d triggered (%s).'
                      % (meas_num, reply))
        except WoollamError as e:
            # Not in Triggered mode, or hardware busy. Report it clearly
            # rather than silently swallowing, since this is the whole
            # point of the correlated measurement.
            _gui_call(ell_dict['output_box'], 'append',
                      'Ellipsometer: Trigger() failed (%s). Ensure '
                      'CompleteEASE acquisition mode is set to Triggered.'
                      % e)

        # Log the row (reads watch_parms if any are set, plus QCM/RH extra)
        values = log_snapshot(ell_dict, extra=extra)
        disp = ', '.join('%s=%s' % kv for kv in list(values.items())[:3])
        _gui_call(ell_dict['output_box'], 'append',
                  'Ellipsometer point logged: ' + disp)
        return values
    except Exception as e:
        _gui_call(ell_dict['output_box'], 'append',
                  'Ellipsometer measurement failed: %s' % e)
        return {}
    finally:
        ell_dict['ellips_busy'] = False


def run_recipe(ell_dict, recipe_name, file_name=None):
    """Run an ex-situ recipe (blocking; use from a worker Thread) and
    log its result string to the output box and the params CSV."""
    dev = ell_dict['ellips_dev']
    ell_dict['ellips_busy'] = True
    try:
        _gui_call(ell_dict['output_box'], 'append',
                  'Running ellipsometer recipe "%s"...' % recipe_name)
        result = dev.run_recipe(recipe_name, file_name=file_name)
        _gui_call(ell_dict['output_box'], 'append',
                  'Recipe result: ' + result)
        values = parse_report(result)
        values['recipe'] = recipe_name
        append_ellips_row(ell_dict, time.strftime('%Y-%m-%d %H:%M:%S'),
                          values)
        return result
    except Exception as e:
        _gui_call(ell_dict['output_box'], 'append',
                  'Ellipsometer recipe failed: %s' % e)
        return ''
    finally:
        ell_dict['ellips_busy'] = False


# ===========================================================================
# Automated correlated QCM + ellipsometry sequence
# ===========================================================================

def run_correlated_sequence(ell_dict, sark_dict, interval_s, duration_min,
                             on_measurement=None):
    """Run an automated correlated experiment: one QCM sweep + one
    ellipsometry measurement every interval_s seconds, for duration_min
    minutes total. Designed to be called from a worker Thread.

    Parameters
    ----------
    ell_dict      : woollam ell_dict (ellipsometer must be connected and
                    in-situ acquisition already started with start_insitu)
    sark_dict     : nanovna sark_dict (NanoVNA must be connected)
    interval_s    : seconds between measurements (minimum ~10 s)
    duration_min  : total experiment duration in minutes
    on_measurement: optional callback(n, elapsed_s, total_s) called after
                    each measurement point, e.g. to update a progress bar

    The sequence:
      1. Wait until interval_s has elapsed since the last measurement
      2. Run one QCM measure_bands() sweep
      3. Log one ellipsometry snapshot (AddParm QCM results + timestamp)
      4. Repeat until duration_min has elapsed or stop is requested

    Stop the sequence by setting ell_dict['seq_running'] = False from
    any thread (the Stop sequence button does this).
    """
    from imes_libs import nanovna as _sark

    total_s = duration_min * 60.0
    n_planned = max(1, int(total_s / interval_s))

    ell_dict['seq_running'] = True
    ell_dict['seq_count'] = 0
    # Suppress the auto-correlation hook inside measure_bands for the
    # duration of the sequence: the sequence loop drives the ellipsometry
    # trigger itself, so the hook would otherwise fire a SECOND trigger
    # per cycle (~interval-independent, a few seconds after the first).
    sark_dict['_suppress_ellips_correlation'] = True

    _gui_call(ell_dict['output_box'], 'append',
              'Correlated sequence started: %d measurements planned, '
              'every %d s for %.0f min.'
              % (n_planned, interval_s, duration_min))
    _gui_call(ell_dict['ellips_seq_progress'], 'setText',
              '0 / %d' % n_planned)

    seq_start = time.time()
    last_meas  = seq_start - interval_s   # trigger immediately on first loop

    while ell_dict['seq_running']:
        now = time.time()
        elapsed = now - seq_start
        if elapsed >= total_s:
            break

        since_last = now - last_meas
        if since_last < interval_s:
            time.sleep(0.5)
            continue

        # ---- one correlated measurement point ----
        last_meas = time.time()
        n = ell_dict['seq_count'] + 1

        _gui_call(ell_dict['output_box'], 'append',
                  'Sequence measurement %d / %d  (%.1f min elapsed)'
                  % (n, n_planned, elapsed / 60.0))

        # Build the ellipsometry 'extra' payload from the most recent QCM
        # run up front (used as-is in simultaneous mode; refreshed after
        # the sweep in sequential mode).
        extra = {}
        run_results = sark_dict.get('_last_run_results', {})
        for hn, (f0, D) in sorted(run_results.items()):
            extra['f_%d' % hn] = '%.1f' % float(f0)
            extra['d_%d' % hn] = '%.4g' % float(D)
        if sark_dict.get('rh_dict') and sark_dict['rh_dict'].get('current_rh'):
            extra['rh'] = '%.2f' % sark_dict['rh_dict']['current_rh']

        have_qcm = sark_dict.get('sark_dev') is not None
        have_ell = ell_dict.get('ellips_dev') is not None

        if ell_dict.get('simultaneous', True) and have_qcm and have_ell:
            # ---- SIMULTANEOUS: start both, then wait for both ----
            # The ellipsometry Trigger() runs in its own thread so it fires
            # at the same instant the QCM sweep begins. In this mode the QCM
            # f0/D embedded in the ellipsometry row come from the PREVIOUS
            # cycle (the current sweep is still running); both instruments
            # sample the same physical instant.
            def _fire_ellips():
                measure_point(ell_dict, extra=extra)

            ell_thread = threading.Thread(target=_fire_ellips, daemon=True)
            _gui_call(ell_dict['output_box'], 'append',
                      'Sequence: triggering QCM + ellipsometry '
                      'simultaneously.')
            ell_thread.start()                 # ellipsometry starts now
            _sark.measure_bands(sark_dict)     # QCM sweep starts now
            _wait_for_qcm(sark_dict, timeout=interval_s * 0.9)
            ell_thread.join(timeout=interval_s)

        elif have_qcm or have_ell:
            # ---- SEQUENTIAL (original behaviour) ----
            if have_qcm:
                _sark.measure_bands(sark_dict)
                _wait_for_qcm(sark_dict, timeout=interval_s * 0.9)
            else:
                _gui_call(ell_dict['output_box'], 'append',
                          'Sequence: NanoVNA not connected, skipping QCM.')

            if have_ell:
                # refresh extra with THIS cycle's QCM results
                extra = {}
                run_results = sark_dict.get('_last_run_results', {})
                for hn, (f0, D) in sorted(run_results.items()):
                    extra['f_%d' % hn] = '%.1f' % float(f0)
                    extra['d_%d' % hn] = '%.4g' % float(D)
                if sark_dict.get('rh_dict') and \
                        sark_dict['rh_dict'].get('current_rh'):
                    extra['rh'] = '%.2f' % sark_dict['rh_dict']['current_rh']
                measure_point(ell_dict, extra=extra)
            else:
                _gui_call(ell_dict['output_box'], 'append',
                      'Sequence: ellipsometer not connected, skipping snap.')

        ell_dict['seq_count'] = n
        remaining_min = max(0.0, (total_s - (time.time() - seq_start)) / 60.0)
        _gui_call(ell_dict['ellips_seq_progress'], 'setText',
                  '%d / %d  (%.1f min left)' % (n, n_planned, remaining_min))

        if on_measurement:
            try:
                on_measurement(n, time.time() - seq_start, total_s)
            except Exception:
                pass

    # ---- sequence complete ----
    ell_dict['seq_running'] = False
    sark_dict['_suppress_ellips_correlation'] = False   # re-enable the hook
    total_taken = ell_dict.get('seq_count', 0)
    _gui_call(ell_dict['output_box'], 'append',
              'Correlated sequence complete: %d measurements taken.'
              % total_taken)
    _gui_call(ell_dict['ellips_seq_progress'], 'setText',
              'Done (%d pts)' % total_taken)


def _wait_for_qcm(sark_dict, timeout=300.0):
    """Block until the QCM measure_bands worker thread finishes or
    timeout is reached. measure_bands() sets sark_busy=True for the
    duration of the sweep."""
    t0 = time.time()
    time.sleep(0.5)   # give the thread a moment to start
    while sark_dict.get('sark_busy', False):
        if time.time() - t0 > timeout:
            break
        time.sleep(0.5)


def stop_correlated_sequence(ell_dict):
    """Signal the running sequence to stop after the current measurement."""
    ell_dict['seq_running'] = False
    _gui_call(ell_dict['output_box'], 'append',
              'Correlated sequence stop requested.')



# ===========================================================================
# Standalone self-test / live shell:
#   python imes_libs/woollam.py                  simulator self-test
#   python imes_libs/woollam.py --live HOST[:PORT]   check a real system
# ===========================================================================

if __name__ == '__main__':
    import sys
    import tempfile

    class _W:
        def __init__(self, v='', on=True):
            self.v, self.on = v, on
        def text(self):
            return str(self.v)
        def isChecked(self):
            return self.on
        def setChecked(self, x):
            self.on = x
        def append(self, t):
            print('   [GUI]', t)

    live = None
    for a in sys.argv[1:]:
        if a != '--live':
            live = a
    if '--live' in sys.argv and live is None:
        live = ELLIPS_HOST

    tmp = tempfile.mkdtemp()
    d = {'ellips_on': _W(on=True), 'ellips_dev': None,
         'ellips_busy': False, 'output_box': _W(),
         'sample_name': _W(v='ellips_selftest'),
         'start_date': 'selftest', 'save_file_dir': tmp,
         'watch_parms': ['Thickness # 1', 'MSE']}

    if live:
        host, _, port = live.partition(':')
        print('Connecting to CompleteEASE at %s:%s ...'
              % (host, port or ELLIPS_PORT))
        d['ellips_dev'] = ell_open(host=host, port=port or None,
                                   simulate=False)
        dev = d['ellips_dev']
        print('status      :', dev.status())
        print('ready       :', dev.ready())
        try:
            print('models      :', dev.get_models())
            print('current     :', dev.get_current_model())
        except WoollamError as e:
            print('model query :', e)
        try:
            print('recipes     :', dev.list_recipes())
        except WoollamError as e:
            print('recipes     :', e)
        dev.close()
        print('LIVE CHECK COMPLETE')
        sys.exit(0)

    print('--- simulator self-test (full TCP round trip) ---')
    d['ellips_dev'] = ell_open(simulate=True)
    dev = d['ellips_dev']
    print('version:', dev.version())
    assert dev.ready()
    assert dev.status() == 'Waiting To Acquire Data'

    # async reporter on port+1
    rep = AsyncReporter(dev.host, dev.port + 1)
    rep.start()
    time.sleep(0.2)

    # error handling: unknown parameter must raise
    try:
        dev.get('bogus_parameter')
        raise AssertionError('expected WoollamError')
    except WoollamError:
        print('error reply correctly raised WoollamError')

    # multi-line ReportParameters (XXX terminator)
    rpt = dev.report_parameters()
    assert 'XXX' not in rpt and 'Thickness' in rpt
    print('ReportParameters parsed:', parse_report(rpt))

    # correlated in-situ run: start, 3 triggered points with fake QCM
    # results pushed in, thickness logged out
    start_insitu(d)
    for i in range(3):
        push_qcm_results(d, {1: (4998871.0 + i, 1.2e-5),
                             3: (14996613.0 + 3 * i, 3.1e-5)})
        measure_point(d, extra={'rh': 40 + 5 * i})
        time.sleep(0.3)
    stop_insitu(d)

    # blocking ex-situ recipe
    run_recipe(d, 'SiO2_standard', file_name='test001')

    time.sleep(0.3)
    print('async reports received:', rep.n_received, '| latest:',
          rep.latest)
    assert rep.n_received >= 3
    print('AddParm records at server:',
          dev._server.engine.added[:4], '...')
    assert any(a.startswith('QCM_f_1') for a in dev._server.engine.added)

    rep.stop()
    ell_close(dev)

    import pandas as _pd
    f = os.path.join(tmp, 'ellips_selftest_ellips_params.csv')
    df = _pd.read_csv(f)
    print('\nlogged CSV (%s):' % f)
    print(df.to_string(index=False))
    assert len(df) == 4 and 'thickness_1' in df.columns
    print('\nSELF-TEST COMPLETE')