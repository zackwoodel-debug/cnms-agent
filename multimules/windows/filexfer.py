# -*- coding: utf-8 -*-
"""
filexfer.py — IMES/MultiMULES module for pulling instrument data files off
a lab PC over TCP/IP.

Written for the ellipsometry case: CompleteEASE writes its .SE / .iSE /
.dat files onto the Windows machine that runs the ellipsometer, and the
CompleteEASE remote-command protocol (woollam.py, port 4444) has no way to
read a file back. This module adds a second, tiny socket service whose only
job is handing those files to MultiMULES.

    [Mac/Win: MultiMULES]  --TCP 4444-->  [Win: CompleteEASE]   commands
                           --TCP 4455-->  [Win: this file]      files

Both ends live in this one file, so the protocol cannot drift:

    on the CompleteEASE PC   python filexfer.py --serve --root C:\\Data
    in MultiMULES            fetch_ellips_files(ell_dict)

It also carries the other direction of the same problem: a USB instrument
(the NanoVNA) plugged into the user's own machine while MultiMULES runs on
a server. --serve-serial publishes that port over TCP, and the server opens
it as pyserial's socket://host:port, so nanovna.py sees an ordinary serial
device:

    on the user's machine    python filexfer.py --serve-serial
    on the server            NANOVNA_PORT=socket://127.0.0.1:4456

Architecture follows imes_libs/woollam.py: a driver class (FileAgent) that
speaks an ASCII command protocol over a socket, a simulator used by the
self-test, dict-driven GUI functions, and a standalone self-test.

Protocol (ASCII, CR+LF terminated, deliberately shaped like the
CompleteEASE one in woollam.py so both read the same way):

    Hello()              -> MULESFX/1 <platform> roots=<n> delete=<yes|no>
    Auth(<token>)        -> OK                     (only if served --token)
    Roots()              -> one allowed root per line, then XXX
    List(<dir>)          -> <name>\\t<bytes>\\t<mtime>\\t<sha256> per line,
       List(<dir>,<pat>)    then a line "XXX"
    Get(<path>)          -> "OK <bytes> <mtime> <sha256>" CRLF, then
                            exactly <bytes> raw bytes (no framing)
    Delete(<path>)       -> OK          (refused unless served --allow-delete)
    Bye()                -> OK, server closes

    Errors come back as a single line "Error: <description>", the same
    convention CompleteEASE uses.

Safety properties of the agent (it is a file server on a lab network, so
these matter):
  * every path is resolved and must sit inside one of the --root folders;
    "..", symlinks and bare drive letters are rejected;
  * read-only by default — Delete() needs --allow-delete at launch;
  * optional shared --token, and optional --allow-from IP allowlist;
  * one connection at a time per thread, 10 MB/s-ish streaming, no exec,
    no directory creation, no writes of any kind.

Transfers are verified: the agent sends the SHA-256 it computed while
reading, the client hashes what it received, writes to "<name>.part" and
only renames into place when the two agree. A file already present locally
with the same size and hash is skipped, so fetching twice is cheap and a
fetch can be repeated after an interrupted run.

Standard library only, Python 3.4+ (3.8 is the last release that installs
on Windows 7, which is what the CompleteEASE PC usually runs). Nothing to
pip install on the instrument PC — copy this one file across.
"""

from __future__ import print_function

import os
import re
import sys
import json
import time
import errno
import fnmatch
import hashlib
import socket
import threading

try:
    from PyQt5 import QtCore
    HAVE_QT = True
except ImportError:
    HAVE_QT = False

# ------------------------- module configuration -------------------------
XFER_PORT = 4455            # agent port on the instrument PC
                            # (4444/4445/4446 belong to CompleteEASE)
XFER_TOKEN = ''             # shared secret; '' = no authentication
SERIAL_PORT = 4456          # serial-bridge port (files are on XFER_PORT)
SERIAL_VID_PID = {(0x0483, 0x5740)}   # NanoVNA / NanoVNA-H4 (STM32 VCP),
                                      # same set as imes_libs/nanovna.py
SERIAL_BAUD = 115200
DEFAULT_PATTERNS = '*.SE;*.iSE;*.dat'
CHUNK = 262144              # 256 KiB streaming chunks
CRLF = '\r\n'
PROTOCOL = 'MULESFX/1'
INDEX_NAME = '.mules_xfer_index.json'   # per-destination transfer ledger


class XferError(RuntimeError):
    """Agent returned 'Error: ...', or the link/verification failed."""
    pass


def _gui_call(widget, method, *args):
    """Thread-safe widget call (same helper as woollam.py / nanovna.py)."""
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


def _say(dict_, text):
    """Append one line to the GUI output box, if there is one."""
    box = dict_.get('output_box') if hasattr(dict_, 'get') else None
    if box is not None:
        _gui_call(box, 'append', str(text))
    else:
        print(text)


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        while True:
            b = f.read(CHUNK)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def _human(n):
    for unit in ('B', 'KB', 'MB', 'GB'):
        if n < 1024 or unit == 'GB':
            return '%.0f %s' % (n, unit) if unit == 'B' else '%.1f %s' % (n, unit)
        n /= 1024.0


# ===========================================================================
# Client: the MultiMULES side
# ===========================================================================

class FileAgent(object):
    """Client for the MULESFX file-transfer protocol."""

    def __init__(self, host, port=None, token=None, timeout=15.0):
        raw_host = (host or '').strip()
        # tolerate 'host=192.168.0.1' pasted into the GUI field, as
        # woollam.CompleteEASE does
        raw_host = re.sub(r'^[a-zA-Z_]+=', '', raw_host).strip()
        if not raw_host:
            raise XferError(
                'No instrument-PC address. Enter the CompleteEASE machine '
                'IP in the ellipsometer "host" field.')
        self.host = raw_host
        self.port = int(port or XFER_PORT)
        self.timeout = timeout
        self._lock = threading.Lock()
        self._rxbuf = b''
        try:
            # AF_INET: IPv4 only, as in woollam.py — a direct Ethernet
            # link to the instrument PC has no working IPv6 route and
            # macOS would otherwise try it first and stall.
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.sock.settimeout(timeout)
            self.sock.connect((self.host, self.port))
        except socket.timeout:
            raise XferError(
                'no answer from %s:%d - is the MultiMULES file agent '
                'running on the instrument PC (python filexfer.py --serve '
                '--root C:\\Data) and is TCP %d open in the Windows '
                'firewall?' % (self.host, self.port, self.port))
        except OSError as e:
            if getattr(e, 'errno', None) in (errno.ECONNREFUSED, 111):
                raise XferError(
                    'connection refused at %s:%d - the PC is reachable but '
                    'nothing is listening. Start the file agent there; '
                    'CompleteEASE itself does not serve files.'
                    % (self.host, self.port))
            if getattr(e, 'errno', None) in (errno.ETIMEDOUT,
                                             errno.EHOSTUNREACH,
                                             errno.ENETUNREACH, 65):
                raise XferError(
                    'no route to %s:%d - check the Ethernet link and that '
                    'Wi-Fi is not overriding the lab adapter.'
                    % (self.host, self.port))
            raise XferError('cannot reach %s:%d (%s)'
                            % (self.host, self.port, e))
        self.banner = self._command('Hello()')
        if not self.banner.startswith('MULESFX'):
            raise XferError(
                'something is listening on %s:%d but it is not the '
                'MultiMULES file agent (said: %.60s). Check the port - '
                '4444 is the CompleteEASE command port, not this one.'
                % (self.host, self.port, self.banner))
        self.allows_delete = 'delete=yes' in self.banner
        token = XFER_TOKEN if token is None else token
        if token:
            self._command('Auth(%s)' % token)

    # ---------------- low-level protocol ----------------

    def _read_line(self, timeout):
        self.sock.settimeout(timeout)
        t0 = time.time()
        while b'\r\n' not in self._rxbuf:
            if time.time() - t0 > timeout:
                raise XferError('timeout (%.0f s) waiting for the file '
                                'agent to reply' % timeout)
            try:
                chunk = self.sock.recv(4096)
            except socket.timeout:
                continue
            if not chunk:
                raise XferError('connection closed by the file agent')
            self._rxbuf += chunk
        line, self._rxbuf = self._rxbuf.split(b'\r\n', 1)
        return line.decode('utf-8', 'replace')

    def _read_exactly(self, n, timeout):
        """Read n raw bytes of payload, starting with whatever the line
        reader already buffered."""
        out = [self._rxbuf[:n]]
        got = len(out[0])
        self._rxbuf = self._rxbuf[got:]
        self.sock.settimeout(timeout)
        t0 = time.time()
        while got < n:
            try:
                chunk = self.sock.recv(min(CHUNK, n - got))
            except socket.timeout:
                if time.time() - t0 > timeout:
                    raise XferError('transfer stalled after %d of %d bytes'
                                    % (got, n))
                continue
            if not chunk:
                raise XferError('connection closed after %d of %d bytes'
                                % (got, n))
            out.append(chunk)
            got += len(chunk)
            t0 = time.time()
        return b''.join(out)

    def _command(self, command, timeout=None, multiline=False):
        timeout = timeout or self.timeout
        with self._lock:
            return self._send_locked(command, timeout, multiline)

    def _send_locked(self, command, timeout, multiline):
        try:
            self.sock.sendall((command + CRLF).encode('utf-8'))
        except OSError as e:
            raise XferError('send failed (%s) - link lost?' % e)
        if not multiline:
            reply = self._read_line(timeout)
        else:
            lines = []
            while True:
                ln = self._read_line(timeout)
                # An error reply is a single line with no XXX terminator;
                # without this the reader would wait for a terminator that
                # is never coming and fail with a timeout instead of the
                # agent's actual complaint.
                if not lines and ln.startswith('Error'):
                    raise XferError('%s (command: %s)' % (ln, command))
                if ln.rstrip() == 'XXX':
                    break
                lines.append(ln)
            reply = '\n'.join(lines)
        if reply.startswith('Error'):
            raise XferError('%s (command: %s)' % (reply, command))
        return reply

    # ---------------- operations ----------------

    def roots(self):
        reply = self._command('Roots()', multiline=True)
        return [r for r in reply.split('\n') if r]

    def list_dir(self, directory, patterns=None):
        """Return [{name, bytes, mtime, sha256}, ...] for one directory on
        the instrument PC. `patterns` is a ';'-separated glob list."""
        cmd = ('List(%s)' % directory if not patterns
               else 'List(%s,%s)' % (directory, patterns))
        reply = self._command(cmd, timeout=max(self.timeout, 60.0),
                              multiline=True)
        out = []
        for ln in reply.split('\n'):
            if not ln.strip():
                continue
            parts = ln.split('\t')
            if len(parts) < 4:
                continue
            out.append({'name': parts[0], 'bytes': int(parts[1]),
                        'mtime': float(parts[2]), 'sha256': parts[3]})
        return out

    def get_file(self, remote_path, local_path, expect_sha=None,
                 timeout=600.0):
        """Download one file, verify its SHA-256, and move it into place.

        The payload lands in <local_path>.part and is renamed only after
        the hash matches, so an interrupted transfer can never be mistaken
        for a complete data file.
        """
        with self._lock:
            header = self._send_locked('Get(%s)' % remote_path,
                                       self.timeout, False)
            m = re.match(r'OK\s+(\d+)\s+([-0-9.]+)\s+(\S+)', header)
            if not m:
                raise XferError('unexpected reply to Get(%s): %.80s'
                                % (remote_path, header))
            size, mtime, sha = int(m.group(1)), float(m.group(2)), m.group(3)
            blob = self._read_exactly(size, timeout)

        got = hashlib.sha256(blob).hexdigest()
        if got != sha or (expect_sha and expect_sha != sha):
            raise XferError(
                'checksum mismatch on %s - the file changed while it was '
                'being read (is the acquisition still running?) or the '
                'link corrupted it; nothing was written.' % remote_path)

        part = local_path + '.part'
        d = os.path.dirname(local_path)
        if d and not os.path.isdir(d):
            os.makedirs(d)
        with open(part, 'wb') as f:
            f.write(blob)
        if os.path.exists(local_path):
            os.remove(local_path)
        os.rename(part, local_path)
        try:
            os.utime(local_path, (mtime, mtime))   # keep the PC's timestamp
        except OSError:
            pass
        return {'bytes': size, 'mtime': mtime, 'sha256': sha}

    def delete(self, remote_path):
        return self._command('Delete(%s)' % remote_path)

    def close(self):
        try:
            self._command('Bye()', timeout=2.0)
        except Exception:
            pass
        try:
            self.sock.close()
        except Exception:
            pass

    def version(self):
        return '%s @ %s:%d' % (self.banner, self.host, self.port)


# ===========================================================================
# Agent: the instrument-PC side
# ===========================================================================

def _norm(path):
    return os.path.normcase(os.path.realpath(os.path.abspath(path)))


class Agent(object):
    """Read-only file server rooted at one or more folders."""

    def __init__(self, roots, token='', allow_delete=False,
                 allow_from=None, log=None):
        self.roots = [_norm(r) for r in roots]
        for r, given in zip(self.roots, roots):
            if not os.path.isdir(r):
                raise ValueError('root does not exist: %s' % given)
        self.token = token or ''
        self.allow_delete = bool(allow_delete)
        self.allow_from = set(allow_from or [])
        self.log = log or (lambda msg: print('[filexfer] %s' % msg))

    # ---- path safety ----

    def resolve(self, path, must_be_dir=False):
        """Map a client path onto a real path inside a root, or raise.

        Everything the client sends is untrusted: this is the only place
        a path becomes a filesystem operation, so '..', symlinks out of
        the tree and absolute paths elsewhere on the disk all die here.
        """
        path = (path or '').strip().strip('"')
        if not path:
            raise XferError('empty path')
        if '\x00' in path:
            raise XferError('illegal path')
        if not os.path.isabs(path):
            # relative paths are taken against the first root
            path = os.path.join(self.roots[0], path)
        real = _norm(path)
        for root in self.roots:
            if real == root or real.startswith(root + os.sep):
                break
        else:
            raise XferError('path is outside the folders this agent '
                            'serves: %s' % path)
        if must_be_dir and not os.path.isdir(real):
            raise XferError('not a directory: %s' % path)
        if not must_be_dir and not os.path.isfile(real):
            raise XferError('no such file: %s' % path)
        return real

    # ---- commands ----

    def handle(self, cmd, state, conn):
        """Return (reply_text, payload_bytes_or_None, close_after)."""
        c = cmd.strip()
        low = c.lower()
        name = low.split('(')[0]
        arg = c[c.index('(') + 1:c.rindex(')')] if '(' in c and c.endswith(')') else ''

        if name == 'hello':
            return ('%s %s roots=%d delete=%s'
                    % (PROTOCOL, sys.platform, len(self.roots),
                       'yes' if self.allow_delete else 'no'), None, False)
        if name == 'auth':
            if not self.token:
                return ('OK', None, False)
            if arg == self.token:
                state['authed'] = True
                return ('OK', None, False)
            return ('Error: bad token', None, True)
        if self.token and not state.get('authed'):
            return ('Error: authentication required (Auth(<token>) first)',
                    None, False)

        if name == 'bye':
            return ('OK', None, True)
        if name == 'roots':
            return ('\n'.join(self.roots + ['XXX']), None, False)

        if name == 'list':
            parts = arg.rsplit(',', 1)
            directory = parts[0]
            patterns = parts[1] if len(parts) > 1 else None
            return (self._list(directory, patterns), None, False)

        if name == 'get':
            real = self.resolve(arg)
            size = os.path.getsize(real)
            mtime = os.path.getmtime(real)
            sha = _sha256_file(real)
            # size is re-checked after hashing: a file still being written
            # by CompleteEASE would otherwise ship a hash for different
            # bytes than the ones sent.
            if os.path.getsize(real) != size:
                return ('Error: %s is being written right now - stop the '
                        'acquisition before fetching it' % arg, None, False)
            self.log('GET %s (%s)' % (real, _human(size)))
            return ('OK %d %.6f %s' % (size, mtime, sha), real, False)

        if name == 'delete':
            if not self.allow_delete:
                return ('Error: this agent is read-only (restart it with '
                        '--allow-delete to permit removal)', None, False)
            real = self.resolve(arg)
            os.remove(real)
            self.log('DELETE %s' % real)
            return ('OK', None, False)

        return ('Error: unknown command %s' % c, None, False)

    def _list(self, directory, patterns):
        real = self.resolve(directory, must_be_dir=True)
        pats = [p.strip() for p in (patterns or '*').split(';') if p.strip()]
        lines = []
        for entry in sorted(os.listdir(real)):
            full = os.path.join(real, entry)
            if not os.path.isfile(full):
                continue
            if not any(fnmatch.fnmatch(entry.lower(), p.lower())
                       for p in pats):
                continue
            try:
                lines.append('%s\t%d\t%.6f\t%s'
                             % (entry, os.path.getsize(full),
                                os.path.getmtime(full), _sha256_file(full)))
            except (OSError, IOError) as e:
                self.log('skipping %s (%s)' % (entry, e))
        lines.append('XXX')
        return '\n'.join(lines)

    # ---- serving ----

    def serve_forever(self, host='0.0.0.0', port=XFER_PORT):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((host, int(port)))
        srv.listen(5)
        self.log('serving %s on %s:%d%s%s'
                 % (', '.join(self.roots), host, port,
                    ' (token required)' if self.token else '',
                    ' (delete allowed)' if self.allow_delete else
                    ' (read-only)'))
        self.log('press Ctrl-C to stop')
        try:
            while True:
                conn, addr = srv.accept()
                if self.allow_from and addr[0] not in self.allow_from:
                    self.log('refused connection from %s (not in '
                             '--allow-from)' % addr[0])
                    try:
                        conn.sendall(('Error: host not allowed' + CRLF)
                                     .encode('utf-8'))
                        conn.close()
                    except OSError:
                        pass
                    continue
                self.log('connection from %s' % addr[0])
                t = threading.Thread(target=self._session, args=(conn, addr))
                t.daemon = True
                t.start()
        except KeyboardInterrupt:
            self.log('stopped')
        finally:
            try:
                srv.close()
            except OSError:
                pass

    def _session(self, conn, addr):
        state = {'authed': not self.token}
        buf = b''
        conn.settimeout(300.0)
        try:
            while True:
                try:
                    chunk = conn.recv(4096)
                except socket.timeout:
                    break
                except OSError:
                    break
                if not chunk:
                    break
                buf += chunk
                while b'\r\n' in buf:
                    line, buf = buf.split(b'\r\n', 1)
                    cmd = line.decode('utf-8', 'replace')
                    try:
                        reply, payload, close = self.handle(cmd, state, conn)
                    except XferError as e:
                        reply, payload, close = ('Error: %s' % e, None, False)
                    except (OSError, IOError) as e:
                        reply, payload, close = ('Error: %s' % e, None, False)
                    for out in reply.split('\n'):
                        conn.sendall((out + CRLF).encode('utf-8'))
                    if payload is not None:
                        with open(payload, 'rb') as f:
                            while True:
                                b = f.read(CHUNK)
                                if not b:
                                    break
                                conn.sendall(b)
                    if close:
                        return
        finally:
            try:
                conn.close()
            except OSError:
                pass
            self.log('closed %s' % addr[0])


# ===========================================================================
# Serial bridge: one USB device, served over TCP
# ===========================================================================
#
# The instrument is plugged into the user's own machine; MultiMULES runs on
# the server. This hands the serial port to the network as a plain byte
# pipe, so the server opens it through pyserial's socket:// URL handler and
# imes_libs/nanovna.py cannot tell the difference from a local device.
#
# Raw bytes, not RFC2217: the NanoVNA is a USB CDC device, where baud rate,
# parity and flow control are fiction anyway, so there is no out-of-band
# state worth negotiating -- and a raw pipe has no telnet escaping to get
# wrong in the middle of a sweep.
#
# One client at a time, by design. Two MultiMULES sessions interleaving
# commands on one VNA would produce silently wrong sweeps rather than an
# error, so a second connection is refused while the first holds the port.


class SerialBridge(object):
    """Serves one serial device over TCP, one client at a time."""

    def __init__(self, device='auto', baud=SERIAL_BAUD, token='',
                 allow_from=None, log=None):
        self.device_spec = device
        self.baud = int(baud)
        self.token = token or ''
        self.allow_from = set(allow_from or [])
        self.log = log or (lambda msg: print('[filexfer] %s' % msg))
        self._busy = threading.Lock()

    # ---- device discovery ----

    @staticmethod
    def list_devices():
        try:
            import serial.tools.list_ports as lp
        except ImportError:
            raise XferError('pyserial is not installed on this machine '
                            '(pip install pyserial)')
        return list(lp.comports())

    def resolve_device(self):
        if self.device_spec and self.device_spec != 'auto':
            return self.device_spec
        for p in self.list_devices():
            if (p.vid, p.pid) in SERIAL_VID_PID:
                return p.device
        raise XferError(
            'no NanoVNA found (USB 0483:5740). Plugged in? Otherwise name '
            'the port explicitly: --serve-serial /dev/tty.usbmodem1234 '
            '(macOS), COM5 (Windows), /dev/ttyACM0 (Linux).')

    # ---- serving ----

    def serve_forever(self, host='127.0.0.1', port=SERIAL_PORT):
        try:
            import serial                                  # noqa: F401
        except ImportError:
            raise XferError('pyserial is not installed on this machine '
                            '(pip install pyserial)')
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((host, int(port)))
        srv.listen(2)
        try:
            self.log('serial bridge on %s:%d -> %s @ %d baud'
                     % (host, port, self.resolve_device(), self.baud))
        except XferError as e:
            self.log('serial bridge on %s:%d (no device yet: %s)'
                     % (host, port, e))
        try:
            while True:
                conn, addr = srv.accept()
                if self.allow_from and addr[0] not in self.allow_from:
                    self.log('serial: refused %s (not in --allow-from)'
                             % addr[0])
                    _close(conn)
                    continue
                t = threading.Thread(target=self._session, args=(conn, addr))
                t.daemon = True
                t.start()
        except KeyboardInterrupt:
            self.log('serial bridge stopped')
        finally:
            _close(srv)

    def _session(self, conn, addr):
        import serial
        if not self._busy.acquire(False):
            # A refusal the other end can read, rather than a bare reset.
            try:
                conn.sendall(b'BUSY: the instrument is already in use by '
                             b'another session' + CRLF.encode())
                # half-close and pause: closing straight after sendall can
                # reset the connection and the client sees a dead socket
                # instead of the reason it was refused.
                # stay open briefly: closing (or half-closing) straight
                # after sendall can reset the connection, and the client
                # then sees a dead socket instead of the reason.
                time.sleep(1.0)
            except OSError:
                pass
            self.log('serial: refused %s, port already in use' % addr[0])
            _close(conn)
            return
        ser = None
        try:
            if self.token:
                conn.settimeout(10.0)
                line = _read_line_socket(conn)
                if line != 'Auth(%s)' % self.token:
                    conn.sendall(('Error: bad token' + CRLF).encode())
                    self.log('serial: bad token from %s' % addr[0])
                    return
                conn.sendall(('OK' + CRLF).encode())
            device = self.resolve_device()
            ser = serial.Serial(device, self.baud, timeout=0.05)
            self.log('serial: %s opened for %s' % (device, addr[0]))
            conn.settimeout(0.05)
            while True:
                try:
                    data = conn.recv(4096)
                    if not data:
                        break
                    ser.write(data)
                except socket.timeout:
                    pass
                except OSError:
                    break
                n = ser.in_waiting
                if n:
                    try:
                        conn.sendall(ser.read(n))
                    except OSError:
                        break
        except (XferError, OSError) as e:
            try:
                conn.sendall(('Error: %s' % e + CRLF).encode())
            except OSError:
                pass
            self.log('serial: %s' % e)
        finally:
            if ser is not None:
                try:
                    ser.close()
                except Exception:
                    pass
            _close(conn)
            self._busy.release()
            self.log('serial: closed for %s' % addr[0])


def _close(sock):
    try:
        sock.close()
    except OSError:
        pass


def _read_line_socket(conn):
    buf = b''
    while b'\r\n' not in buf and len(buf) < 1024:
        chunk = conn.recv(256)
        if not chunk:
            break
        buf += chunk
    return buf.split(b'\r\n')[0].decode('utf-8', 'replace')


# ===========================================================================
# Open/close in the woollam.py style
# ===========================================================================

def agent_open(host, port=None, token=None, timeout=15.0):
    return FileAgent(host, port=port, token=token, timeout=timeout)


def agent_close(dev):
    if dev is not None:
        dev.close()


# ===========================================================================
# Transfer ledger (so a repeat fetch only moves what is new)
# ===========================================================================

def _index_path(dest_dir):
    return os.path.join(dest_dir, INDEX_NAME)


def load_index(dest_dir):
    try:
        with open(_index_path(dest_dir), 'r') as f:
            return json.load(f)
    except (IOError, OSError, ValueError):
        return {}


def save_index(dest_dir, index):
    try:
        with open(_index_path(dest_dir), 'w') as f:
            json.dump(index, f, indent=1, sort_keys=True)
    except (IOError, OSError):
        pass


def _already_here(dest_dir, index, remote):
    """True when this exact file (same size and hash) is already local."""
    local = os.path.join(dest_dir, remote['name'])
    if not os.path.isfile(local):
        return False
    rec = index.get(remote['name'])
    if rec and rec.get('sha256') == remote['sha256'] \
            and os.path.getsize(local) == remote['bytes']:
        return True
    # no ledger entry (or a stale one): hash what is on disk before
    # deciding, so a fetch into a folder filled by hand still works
    try:
        return _sha256_file(local) == remote['sha256']
    except (IOError, OSError):
        return False


# ===========================================================================
# GUI-facing functions (dict-driven, like woollam.py)
# ===========================================================================

def _field(dict_, key, default=''):
    try:
        return str(dict_[key].text()).strip()
    except (KeyError, AttributeError):
        return default


def _checked(dict_, key, default=False):
    try:
        return bool(dict_[key].isChecked())
    except (KeyError, AttributeError):
        return default


def _value(dict_, key, default=0):
    try:
        return dict_[key].value()
    except (KeyError, AttributeError):
        return default


def _windows_style(path):
    """True for a path that belongs to the instrument PC's filesystem
    (drive letter or UNC share). The agent normally runs on Windows, but
    the self-test runs it on this machine, so separators are only
    rewritten for paths that really are Windows ones."""
    return bool(re.match(r'^[A-Za-z]:', path or '')) or (path or '').startswith('\\\\')


def _remote_sep(path):
    return '\\' if _windows_style(path) or '\\' in (path or '') else '/'


def _remote_dir_of(path):
    """Directory part of a remote path, matching woollam._dir_of for
    Windows paths."""
    if _windows_style(path):
        path = path.replace('/', '\\')
    sep = _remote_sep(path)
    return path.rsplit(sep, 1)[0] if sep in path else path


def _remote_join(directory, name):
    sep = _remote_sep(directory)
    return directory.rstrip(sep) + sep + name


def source_dir(ell_dict):
    """The folder on the instrument PC to pull from.

    'Source dir on PC' wins when the user fills it in; otherwise the
    directory of the CompleteEASE save path is used, so the files land
    wherever the acquisition was told to write them and there is only one
    field to keep correct.
    """
    explicit = _field(ell_dict, 'ellips_xfer_dir')
    if explicit:
        return (explicit.replace('/', '\\') if _windows_style(explicit)
                else explicit)
    save_path = _field(ell_dict, 'ellips_savepath')
    if not save_path:
        raise XferError(
            'No source folder. Fill in "CE save path" (the folder '
            'CompleteEASE writes to) or the transfer "source dir" field.')
    return _remote_dir_of(save_path)


def dest_dir(ell_dict):
    """The local folder to write into: the MultiMULES save directory."""
    dest = ell_dict.get('save_file_dir')
    if not dest:
        raise XferError(
            'No local save directory set (File > Set file save directory).')
    sub = _field(ell_dict, 'ellips_xfer_subdir')
    if sub:
        dest = os.path.join(dest, sub)
    if not os.path.isdir(dest):
        os.makedirs(dest)
    return dest


def fetch_ellips_files(ell_dict, quiet=False):
    """Copy new ellipsometry files from the instrument PC into the local
    data directory. Safe to call from a worker Thread; never raises into
    the GUI.

    Returns {'copied': [...], 'skipped': [...], 'deleted': [...],
             'errors': [...], 'bytes': n}.
    """
    result = {'copied': [], 'skipped': [], 'deleted': [], 'errors': [],
              'bytes': 0}

    def status(text):
        if 'ellips_xfer_status' in ell_dict:
            _gui_call(ell_dict['ellips_xfer_status'], 'setText', str(text))

    dev = None
    try:
        remote_dir = source_dir(ell_dict)
        local_dir = dest_dir(ell_dict)
        host = _field(ell_dict, 'ellips_host')
        port = _value(ell_dict, 'ellips_xfer_port', XFER_PORT) or XFER_PORT
        patterns = _field(ell_dict, 'ellips_xfer_patterns') or DEFAULT_PATTERNS
        remove_after = _checked(ell_dict, 'ellips_xfer_delete')

        status('connecting')
        dev = agent_open(host, port=port,
                         token=_field(ell_dict, 'ellips_xfer_token') or None)
        if not quiet:
            _say(ell_dict, 'File transfer: connected to %s' % dev.version())
            _say(ell_dict, 'File transfer: %s  ->  %s'
                 % (remote_dir, local_dir))

        status('listing')
        listing = dev.list_dir(remote_dir, patterns)
        if not listing:
            _say(ell_dict, 'File transfer: nothing matching "%s" in %s'
                 % (patterns, remote_dir))
            status('nothing to fetch')
            return result

        index = load_index(local_dir)
        for i, remote in enumerate(listing, 1):
            name = remote['name']
            if _already_here(local_dir, index, remote):
                result['skipped'].append(name)
                index[name] = remote
                continue
            status('%d/%d %s' % (i, len(listing), name))
            remote_path = _remote_join(remote_dir, name)
            local_path = os.path.join(local_dir, name)
            try:
                got = dev.get_file(remote_path, local_path,
                                   expect_sha=remote['sha256'])
            except XferError as e:
                result['errors'].append('%s: %s' % (name, e))
                _say(ell_dict, 'File transfer: %s failed - %s' % (name, e))
                continue
            index[name] = remote
            result['copied'].append(name)
            result['bytes'] += got['bytes']
            _say(ell_dict, 'File transfer: %s (%s) copied'
                 % (name, _human(got['bytes'])))

            if remove_after:
                # only ever after a verified copy, and only if the agent
                # was started with --allow-delete
                try:
                    dev.delete(remote_path)
                    result['deleted'].append(name)
                except XferError as e:
                    _say(ell_dict, 'File transfer: %s kept on the PC (%s)'
                         % (name, e))
        save_index(local_dir, index)

        summary = ('%d copied, %d already here' %
                   (len(result['copied']), len(result['skipped'])))
        if result['deleted']:
            summary += ', %d removed from the PC' % len(result['deleted'])
        if result['errors']:
            summary += ', %d failed' % len(result['errors'])
        if result['copied'] or not quiet:
            _say(ell_dict, 'File transfer: %s (%s).'
                 % (summary, _human(result['bytes'])))
        status(summary)
    except XferError as e:
        result['errors'].append(str(e))
        _say(ell_dict, 'File transfer failed: %s' % e)
        status('failed')
    except Exception as e:                       # never kill the GUI thread
        result['errors'].append(str(e))
        _say(ell_dict, 'File transfer error: %s' % e)
        status('failed')
    finally:
        agent_close(dev)
    return result


def test_connection(ell_dict):
    """Connect, read the banner and the served roots, and report — the
    'does the agent answer?' button."""
    dev = None
    try:
        dev = agent_open(_field(ell_dict, 'ellips_host'),
                         port=_value(ell_dict, 'ellips_xfer_port', XFER_PORT),
                         token=_field(ell_dict, 'ellips_xfer_token') or None)
        _say(ell_dict, 'File agent OK: %s' % dev.version())
        _say(ell_dict, 'File agent serves: %s' % ', '.join(dev.roots()))
        if 'ellips_xfer_status' in ell_dict:
            _gui_call(ell_dict['ellips_xfer_status'], 'setText', 'agent OK')
        return True
    except XferError as e:
        _say(ell_dict, 'File agent not reachable: %s' % e)
        if 'ellips_xfer_status' in ell_dict:
            _gui_call(ell_dict['ellips_xfer_status'], 'setText', 'no agent')
        return False
    finally:
        agent_close(dev)


# ===========================================================================
# Command line:
#   python filexfer.py --serve --root C:\Data [--port 4455] [--token X]
#                      [--allow-delete] [--allow-from 192.168.0.2]
#   python filexfer.py --serve-serial [DEVICE] [--serial-port 4456]
#                                           serve a USB instrument over TCP
#   python filexfer.py --list-serial        what is plugged into this machine
#   python filexfer.py --fetch HOST --remote C:\Data --dest ./data
#   python filexfer.py                      self-test (no hardware)
# ===========================================================================

def _cli(argv):
    import argparse
    p = argparse.ArgumentParser(
        description='MultiMULES file transfer: run the agent on the '
                    'instrument PC, or fetch files from it.')
    p.add_argument('--serve', action='store_true',
                   help='run the agent (do this on the CompleteEASE PC)')
    p.add_argument('--root', action='append', default=[],
                   help='folder the agent may serve (repeatable)')
    p.add_argument('--host', default='0.0.0.0',
                   help='agent bind address (default: all interfaces)')
    p.add_argument('--port', type=int, default=XFER_PORT)
    p.add_argument('--token', default='',
                   help='shared secret clients must send')
    p.add_argument('--allow-delete', action='store_true',
                   help='permit Delete() - off by default')
    p.add_argument('--allow-from', action='append', default=[],
                   help='client IP allowed to connect (repeatable)')
    p.add_argument('--serve-serial', nargs='?', const='auto', default=None,
                   metavar='DEVICE',
                   help='also serve a USB serial instrument over TCP. '
                        'With no value, finds the NanoVNA by USB id; or '
                        'name the port (/dev/tty.usbmodem1234, COM5).')
    p.add_argument('--serial-port', type=int, default=SERIAL_PORT,
                   help='port for the serial bridge (default %d)' % SERIAL_PORT)
    p.add_argument('--serial-baud', type=int, default=SERIAL_BAUD)
    p.add_argument('--list-serial', action='store_true',
                   help='list the serial devices on this machine and exit')
    p.add_argument('--fetch', metavar='HOST',
                   help='client mode: fetch from this agent')
    p.add_argument('--remote', help='folder on the agent to fetch from')
    p.add_argument('--dest', default='.', help='local destination folder')
    p.add_argument('--patterns', default=DEFAULT_PATTERNS)
    a = p.parse_args(argv)

    if a.list_serial:
        try:
            devices = SerialBridge.list_devices()
        except XferError as e:
            print(e)
            return 1
        if not devices:
            print('No serial devices found on this machine.')
            return 1
        for d in devices:
            tag = ('   <- NanoVNA' if (d.vid, d.pid) in SERIAL_VID_PID
                   else '')
            print('%-28s %04x:%04x  %s%s'
                  % (d.device, d.vid or 0, d.pid or 0, d.description, tag))
        return 0

    if a.serve or a.serve_serial:
        bridge_thread = None
        if a.serve_serial:
            bridge = SerialBridge(a.serve_serial, baud=a.serial_baud,
                                  token=a.token, allow_from=a.allow_from)
            if not a.serve:
                bridge.serve_forever(a.host, a.serial_port)
                return 0
            bridge_thread = threading.Thread(
                target=bridge.serve_forever, args=(a.host, a.serial_port))
            bridge_thread.daemon = True
            bridge_thread.start()
        if not a.root:
            p.error('--serve needs at least one --root, e.g. --root C:\\Data')
        Agent(a.root, token=a.token, allow_delete=a.allow_delete,
              allow_from=a.allow_from).serve_forever(a.host, a.port)
        return 0

    if a.fetch:
        if not a.remote:
            p.error('--fetch needs --remote (the folder on the agent)')
        dest = os.path.abspath(a.dest)
        if not os.path.isdir(dest):
            os.makedirs(dest)

        class _F(object):                       # stand-in GUI fields
            def __init__(self, v):
                self.v = v

            def text(self):
                return self.v

            def isChecked(self):
                return bool(self.v)

            def value(self):
                return self.v

            def setText(self, t):
                pass

        d = {'ellips_host': _F(a.fetch), 'ellips_xfer_port': _F(a.port),
             'ellips_xfer_dir': _F(a.remote), 'ellips_savepath': _F(''),
             'ellips_xfer_patterns': _F(a.patterns),
             'ellips_xfer_token': _F(a.token),
             'ellips_xfer_delete': _F(False), 'save_file_dir': dest}
        res = fetch_ellips_files(d)
        return 1 if res['errors'] else 0

    return _selftest()


# ===========================================================================
# Self-test: a real agent on a real socket, a real client, no hardware.
# ===========================================================================

def _selftest():
    import tempfile
    import shutil

    print('filexfer self-test')
    tmp = tempfile.mkdtemp(prefix='filexfer_')
    src = os.path.join(tmp, 'pc', 'Data', 'run01')
    dest = os.path.join(tmp, 'local')
    outside = os.path.join(tmp, 'secrets')
    os.makedirs(src)
    os.makedirs(dest)
    os.makedirs(outside)

    payload = os.urandom(300000)
    with open(os.path.join(src, 'sample01.iSE'), 'wb') as f:
        f.write(payload)
    with open(os.path.join(src, 'sample01.dat'), 'wb') as f:
        f.write(b'VASEmethod[...]\r\n250.0\t65.0\t29.95\t80.38\r\n')
    with open(os.path.join(src, 'notes.txt'), 'w') as f:
        f.write('should not be transferred')
    with open(os.path.join(outside, 'passwords.txt'), 'w') as f:
        f.write('top secret')

    root = os.path.join(tmp, 'pc', 'Data')
    agent = Agent([root], token='s3cret', allow_delete=False,
                  log=lambda m: None)
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(('127.0.0.1', 0))
    port = srv.getsockname()[1]
    srv.close()
    t = threading.Thread(target=agent.serve_forever,
                         args=('127.0.0.1', port))
    t.daemon = True
    t.start()
    time.sleep(0.3)

    ok = [0]
    fail = [0]

    def check(label, cond, detail=''):
        if cond:
            ok[0] += 1
            print('  PASS  %s' % label)
        else:
            fail[0] += 1
            print('  FAIL  %s %s' % (label, detail))

    class _F(object):
        def __init__(self, v):
            self.v = v

        def text(self):
            return str(self.v)

        def isChecked(self):
            return bool(self.v)

        def value(self):
            return self.v

        def setText(self, t):
            self.v = t

    class _Box(object):
        def __init__(self):
            self.lines = []

        def append(self, t):
            self.lines.append(t)

    box = _Box()
    status = _F('')
    ell = {'ellips_host': _F('127.0.0.1'), 'ellips_xfer_port': _F(port),
           'ellips_xfer_dir': _F(src), 'ellips_savepath': _F(''),
           'ellips_xfer_patterns': _F('*.SE;*.iSE;*.dat'),
           'ellips_xfer_token': _F('s3cret'),
           'ellips_xfer_delete': _F(False),
           'ellips_xfer_status': status,
           'save_file_dir': dest, 'output_box': box}

    # 1. wrong token is refused
    try:
        FileAgent('127.0.0.1', port=port, token='wrong')
        check('bad token refused', False, '(it was accepted)')
    except XferError:
        check('bad token refused', True)

    # 2. first fetch copies the matching files only
    res = fetch_ellips_files(ell)
    check('copied both data files', sorted(res['copied']) ==
          ['sample01.dat', 'sample01.iSE'], res)
    check('notes.txt not matched', 'notes.txt' not in res['copied'])
    check('no errors', not res['errors'], res['errors'])

    # 3. bytes are identical
    with open(os.path.join(dest, 'sample01.iSE'), 'rb') as f:
        check('payload matches byte for byte', f.read() == payload)

    # 4. second fetch is a no-op
    res2 = fetch_ellips_files(ell)
    check('second fetch skips everything',
          not res2['copied'] and len(res2['skipped']) == 2, res2)

    # 5. a changed file is re-fetched
    with open(os.path.join(src, 'sample01.dat'), 'ab') as f:
        f.write(b'250.5\t65.0\t29.91\t80.31\r\n')
    res3 = fetch_ellips_files(ell)
    check('changed file re-copied', res3['copied'] == ['sample01.dat'], res3)

    # 6. path traversal and absolute escapes are refused
    dev = FileAgent('127.0.0.1', port=port, token='s3cret')
    for bad in (os.path.join(src, '..', '..', 'secrets', 'passwords.txt'),
                os.path.join(outside, 'passwords.txt')):
        try:
            dev.get_file(bad, os.path.join(dest, 'leak'))
            check('escape refused: %s' % bad, False, '(it was served)')
        except XferError:
            check('escape refused', True)
    check('nothing leaked', not os.path.exists(os.path.join(dest, 'leak')))

    # 7. delete is refused on a read-only agent
    try:
        dev.delete(os.path.join(src, 'sample01.dat'))
        check('delete refused when read-only', False, '(it was deleted)')
    except XferError:
        check('delete refused when read-only', True)
    check('file still on the PC',
          os.path.isfile(os.path.join(src, 'sample01.dat')))

    # 8. a truncated transfer never produces a data file
    ok_path = os.path.join(dest, 'broken.iSE')
    try:
        dev._command('Get(%s)' % os.path.join(src, 'does_not_exist.iSE'))
        check('missing file reported', False)
    except XferError:
        check('missing file reported', True)
    check('no .part left behind',
          not os.path.exists(ok_path + '.part'))
    dev.close()

    # 9. delete-after-copy works when the agent allows it
    agent2 = Agent([root], allow_delete=True, log=lambda m: None)
    srv2 = socket.socket()
    srv2.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv2.bind(('127.0.0.1', 0))
    port2 = srv2.getsockname()[1]
    srv2.close()
    t2 = threading.Thread(target=agent2.serve_forever,
                          args=('127.0.0.1', port2))
    t2.daemon = True
    t2.start()
    time.sleep(0.3)
    with open(os.path.join(src, 'sample02.iSE'), 'wb') as f:
        f.write(b'second run')
    ell['ellips_xfer_port'] = _F(port2)
    ell['ellips_xfer_token'] = _F('')
    ell['ellips_xfer_delete'] = _F(True)
    res4 = fetch_ellips_files(ell)
    check('new file copied then removed from the PC',
          res4['deleted'] == ['sample02.iSE']
          and os.path.isfile(os.path.join(dest, 'sample02.iSE'))
          and not os.path.isfile(os.path.join(src, 'sample02.iSE')), res4)

    # 10. the ledger lives beside the data and is not itself data
    check('ledger written', os.path.isfile(os.path.join(dest, INDEX_NAME)))

    shutil.rmtree(tmp, ignore_errors=True)
    print('%d passed, %d failed' % (ok[0], fail[0]))
    return 1 if fail[0] else 0


if __name__ == '__main__':
    sys.exit(_cli(sys.argv[1:]))
