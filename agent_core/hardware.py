"""Dual-mode NanoVNA / CompleteEASE access on top of imes_libs.nanovna.

local:   a NanoVNA on this machine. macOS: /dev/cu.usbmodem* only -- the
         /dev/tty.* twin blocks on open waiting for carrier detect.
tunnel:  socket://127.0.0.1:4456, the filexfer.py --serve-serial bridge
         reached through `ssh -R 4456:localhost:4456` (ORNL modalfit-server).
auto:    NANOVNA_PORT, else a local NanoVNA, else the tunnel if it listens.

Never falls back to nanovna.SimulatedNanoVNA: no instrument, no data.
"""
import contextlib
import glob
import os
import socket
import sys
import threading
import time

from . import config
from imes_libs import nanovna as N

import serial.tools.list_ports as list_ports

assert not N.SIMULATE, "nanovna.SIMULATE must stay False for the agent"

_LOCK = threading.Lock()      # one owner of the VNA per process (sweep or calibration)


class HardwareError(RuntimeError):
    """Readable, actionable hardware problem (shown to the user as-is)."""


def check_port_allowed(port: str) -> str:
    port = (port or "").strip()
    if sys.platform == "darwin" and port.startswith("/dev/tty."):
        raise HardwareError(
            f"{port} is a macOS call-in device and hangs on open (carrier detect). "
            f"Use {port.replace('/dev/tty.', '/dev/cu.', 1)} instead.")
    return port


def list_local_vnas() -> list:
    """NanoVNA candidates on this machine; is_nanovna = USB 0483:5740 matched."""
    info = {p.device: p for p in list_ports.comports()}
    if sys.platform == "darwin":
        devices = sorted(glob.glob("/dev/cu.usbmodem*"))
    else:
        devices = sorted(d for d, p in info.items()
                         if (p.vid, p.pid) in N.NANOVNA_VID_PID or "ttyACM" in d)
    out = []
    for d in devices:
        p = info.get(d)
        vp = (p.vid, p.pid) if p and p.vid is not None else None
        out.append({"device": d,
                    "usb_id": "%04x:%04x" % vp if vp else None,
                    "is_nanovna": vp in N.NANOVNA_VID_PID if vp else None,
                    "description": p.description if p else None})
    return out


def tcp_listening(hostport: str, timeout=1.5) -> bool:
    host, _, port = hostport.replace("socket://", "").rpartition(":")
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except (OSError, ValueError):
        return False


def resolve_port(port=None) -> str:
    if port:
        return check_port_allowed(port)
    if os.environ.get("NANOVNA_PORT"):
        return check_port_allowed(os.environ["NANOVNA_PORT"])
    hw = config.CFG["hardware"]
    mode = hw.get("mode", "auto")
    if mode in ("auto", "local"):
        local = list_local_vnas()
        best = [c for c in local if c["is_nanovna"]] or [c for c in local if c["is_nanovna"] is None]
        if best:
            return best[0]["device"]
    if mode in ("auto", "tunnel") and tcp_listening(hw["tunnel_vna_url"]):
        return hw["tunnel_vna_url"]
    raise HardwareError(diagnose_missing(mode))


def diagnose_missing(mode) -> str:
    tunnel = config.CFG["hardware"]["tunnel_vna_url"]
    steps = ["No NanoVNA found (mode=%s)." % mode]
    if mode != "tunnel":
        steps.append("Local: plug the NanoVNA-H4 in with a DATA USB-C cable and switch it on; "
                     "on macOS it appears as /dev/cu.usbmodem* (ls /dev/cu.usbmodem*). "
                     "On Linux: sudo usermod -aG dialout $USER, then log out and back in.")
    if mode != "local":
        steps.append(f"ORNL server: nothing is listening on {tunnel}. On the laptop with the VNA run "
                     "`python multimules/filexfer.py --serve-serial` and keep the ssh session "
                     "with `-R 4456:localhost:4456` open.")
    return " ".join(steps)


@contextlib.contextmanager
def claim():
    """Exclusive use of the VNA within this process."""
    if not _LOCK.acquire(blocking=False):
        raise HardwareError("The NanoVNA is busy (a sweep or a calibration is in progress). "
                            "Wait for it, or cancel the calibration.")
    try:
        yield
    finally:
        _LOCK.release()


def open_vna(port=None, use_pc_cal=True):
    """Open the real NanoVNA. Caller must hold claim()."""
    port = resolve_port(port)
    # the bridge frees its one-client slot a moment after our previous close
    tries = 8 if N.NanoVNA.is_url(port) else 1
    for i in range(tries):
        try:
            return N.NanoVNA(port=port, use_pc_cal=use_pc_cal), port
        except Exception as e:
            busy = "already in use" in str(e)
            if i < tries - 1:     # BUSY or a reset while the bridge tears down the last session
                time.sleep(0.5)
                continue
            if busy:
                hint = (" Another session (a MultiMULES GUI or another user) holds the VNA; "
                        "disconnect it there first.")
            elif N.NanoVNA.is_url(port):
                hint = (" The tunnel port is open but no VNA answered: check that "
                        "`filexfer.py --serve-serial` is running on the laptop.")
            else:
                hint = ""
            raise HardwareError(f"Could not open NanoVNA on {port}: {e}.{hint}")


@contextlib.contextmanager
def vna_session(port=None, use_pc_cal=True):
    with claim():
        dev, port = open_vna(port, use_pc_cal)
        try:
            yield dev, port
        finally:
            dev.close()
