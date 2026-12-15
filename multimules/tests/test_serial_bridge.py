#!/usr/bin/env python3
"""End-to-end test of the serial bridge, no hardware.

    [fake NanoVNA on a pty] <- SerialBridge -> TCP -> socket:// -> NanoVNA driver

The fake device speaks enough of the NanoVNA console protocol for the real
driver in imes_libs/nanovna.py to connect, identify and sweep, so the whole
path is exercised: pyserial on both ends, the bridge's byte pumping, the
one-client lock, and the driver's URL handling.
"""
import os
import pty
import re
import select
import sys
import time
import socket
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
# runs either from the package root or from tests/
for cand in (os.path.join(HERE, 'imes_libs'),
             os.path.join(os.path.dirname(HERE), 'imes_libs'), HERE):
    if os.path.isfile(os.path.join(cand, 'filexfer.py')):
        sys.path.insert(0, cand)
        break
import filexfer as FX
import nanovna as NV

ok, fail = [0], [0]


def check(label, cond, detail=''):
    if cond:
        ok[0] += 1
        print('  PASS  %s' % label)
    else:
        fail[0] += 1
        print('  FAIL  %s %s' % (label, detail))


# --------------------------------------------------------------- fake device
class FakeNanoVNA(threading.Thread):
    """Minimal DiSlord-style console on the master side of a pty."""

    HELP = ('Commands: version info help pause resume scan scan_bin '
            'sweep bandwidth cal data frequencies')

    def __init__(self):
        threading.Thread.__init__(self)
        self.daemon = True
        self.master, self.slave = pty.openpty()
        self.device = os.ttyname(self.slave)
        self.commands = []
        self._halt = threading.Event()     # not _stop: Thread uses that name
        self.points = 101

    def run(self):
        buf = b''
        while not self._halt.is_set():
            try:
                if not select.select([self.master], [], [], 0.1)[0]:
                    continue
                chunk = os.read(self.master, 1024)
            except OSError:
                break
            if not chunk:
                break
            buf += chunk
            while b'\r' in buf:
                line, buf = buf.split(b'\r', 1)
                self._handle(line.decode('ascii', 'replace').strip())

    def _say(self, text):
        os.write(self.master, text.encode('ascii'))

    def _handle(self, cmd):
        if cmd:
            self.commands.append(cmd)
        out = ''
        if cmd in ('version',):
            out = 'DiSlord 1.2.40\r\n'
        elif cmd == 'info':
            out = 'NanoVNA-H4\r\n'
        elif cmd == 'help':
            out = self.HELP + '\r\n'
        elif cmd.strip() == 'scan':
            # bare `scan` prints usage; the driver reads it to tell
            # DiSlord firmware from the older one
            out = 'usage: scan {start(Hz)} {stop(Hz)} [points] [outmask]\r\n'
        elif cmd.startswith('scan'):
            # "scan start stop points 3" -> one line per point: freq re im
            parts = cmd.split()
            n = int(parts[3]) if len(parts) > 3 else self.points
            start = float(parts[1]) if len(parts) > 1 else 4.9e6
            stop = float(parts[2]) if len(parts) > 2 else 5.1e6
            rows = []
            for i in range(n):
                f = start + (stop - start) * i / max(1, n - 1)
                rows.append('%d %.6f %.6f' % (int(f), 0.5 - i * 1e-4,
                                              0.01 + i * 1e-5))
            out = '\r\n'.join(rows) + '\r\n'
        self._say(out + 'ch> ')

    def stop(self):
        self._halt.set()
        self.join()     # macOS: closing the pty blocks while the thread still reads it
        try:
            os.close(self.master)
            os.close(self.slave)
        except OSError:
            pass


def free_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    p = s.getsockname()[1]
    s.close()
    return p


print('serial bridge end-to-end test')

dev = FakeNanoVNA()
dev.start()
print('  fake NanoVNA on %s' % dev.device)

port = free_port()
bridge = FX.SerialBridge(dev.device, log=lambda m: None)
t = threading.Thread(target=bridge.serve_forever, args=('127.0.0.1', port))
t.daemon = True
t.start()
time.sleep(0.4)

url = 'socket://127.0.0.1:%d' % port

# 1. the driver connects through the bridge and identifies the instrument
try:
    vna = NV.NanoVNA(url, use_pc_cal=False)
    check('driver connected over TCP', True)
    check('version read through the bridge', 'DiSlord' in vna.version(),
          vna.version())
    check('feature detection worked (bandwidth found)', vna.has_bandwidth)
except Exception as e:
    import traceback
    traceback.print_exc()
    check('driver connected over TCP', False, repr(e))
    vna = None

# 2. a sweep comes back with the right shape
if vna is not None:
    try:
        freqs, s11 = vna.scan(4.9e6, 5.1e6, 101)
        check('sweep returned 101 points', len(freqs) == 101 == len(s11),
              '%d / %d' % (len(freqs), len(s11)))
        check('first/last frequency correct',
              abs(freqs[0] - 4.9e6) < 1 and abs(freqs[-1] - 5.1e6) < 1,
              '%s .. %s' % (freqs[0], freqs[-1]))
        check('S11 is complex and finite',
              hasattr(s11[0], 'real') and abs(s11[0]) < 10, s11[0])
    except Exception as e:
        import traceback
        traceback.print_exc()
        check('sweep over the bridge', False, repr(e))

# 3. a second session is refused while the first holds the port
try:
    NV.NanoVNA(url, use_pc_cal=False)
    check('second session refused', False, '(it was allowed in)')
except Exception as e:
    check('second session refused', 'already in use' in str(e), str(e)[:120])

# 4. after closing, a new session works (the port is released)
if vna is not None:
    vna.close()
    time.sleep(0.5)
    try:
        vna2 = NV.NanoVNA(url, use_pc_cal=False)
        check('reconnect after close', 'DiSlord' in vna2.version())
        vna2.close()
    except Exception as e:
        check('reconnect after close', False, repr(e))

# 5. the driver told the device to pause and resume, as it would locally
check('sent pause on connect', 'pause' in dev.commands, dev.commands[:4])
check('sent resume on close', 'resume' in dev.commands, dev.commands[-3:])

# 6. a wrong token is refused
time.sleep(0.3)
port2 = free_port()
bridge2 = FX.SerialBridge(dev.device, token='s3cret', log=lambda m: None)
t2 = threading.Thread(target=bridge2.serve_forever, args=('127.0.0.1', port2))
t2.daemon = True
t2.start()
time.sleep(0.4)
c = socket.socket()
c.connect(('127.0.0.1', port2))
c.sendall(b'Auth(wrong)\r\n')
c.settimeout(3)
try:
    reply = c.recv(200)
except socket.timeout:
    reply = b''
check('bad token refused', reply.startswith(b'Error'), reply)
c.close()

# 7. a device that does not exist gives a readable error, not a traceback
port3 = free_port()
bridge3 = FX.SerialBridge('/dev/does-not-exist', log=lambda m: None)
t3 = threading.Thread(target=bridge3.serve_forever, args=('127.0.0.1', port3))
t3.daemon = True
t3.start()
time.sleep(0.4)
try:
    NV.NanoVNA('socket://127.0.0.1:%d' % port3, use_pc_cal=False)
    check('missing device reported', False, '(no error raised)')
except Exception as e:
    check('missing device reported', True)

# 8. autodetect still works for a local path, and URLs bypass it
check('URL detected as URL', NV.NanoVNA.is_url('socket://host:4456'))
check('device path not treated as URL', not NV.NanoVNA.is_url('/dev/ttyACM0')
      and not NV.NanoVNA.is_url('COM5'))

dev.stop()
print('%d passed, %d failed' % (ok[0], fail[0]))
sys.exit(1 if fail[0] else 0)
