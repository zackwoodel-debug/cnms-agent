"""Built-in lab setup / troubleshooting notes (lab_setup_and_troubleshooting)."""

SSH_TUNNEL = ("ssh -J YOUR_ORNL_ID@login1.ornl.gov -i ~/.ssh/YOUR_KEY.pem "
              "-L 5000:localhost:5000 -L 6080:localhost:6080 "
              "-R 4456:localhost:4456 USER@SERVER_IP")

KB = {
    "ports": {
        "keywords": ["port", "tty", "cu", "usbmodem", "serial", "hang", "mac", "macos", "device"],
        "text": (
            "macOS lists every serial device twice: /dev/tty.X and /dev/cu.X. ALWAYS use /dev/cu.* "
            "for the NanoVNA. /dev/tty.* waits for carrier detect and the open call hangs forever. "
            "Find it with: ls /dev/cu.usbmodem*. The number after usbmodem changes between USB "
            "ports and reboots, so never hard-code it; leave the port blank and the agent "
            "auto-detects USB 0483:5740. Linux: /dev/ttyACM0, needs `sudo usermod -aG dialout "
            "$USER` and a re-login. Windows: COMx in Device Manager."),
    },
    "ch340": {
        "keywords": ["ch340", "ch341", "driver", "wch", "usbserial", "clone"],
        "text": (
            "The NanoVNA-H4 is an STM32 USB-CDC device (0483:5740) and needs NO driver on macOS "
            "or Linux; it shows as /dev/cu.usbmodem*. If a clone/adapter shows up as "
            "/dev/cu.usbserial-* or /dev/cu.wchusbserial*, it uses a WCH CH340/CH341 bridge: "
            "on macOS 11+ the Apple driver usually works; otherwise install the signed WCH "
            "driver (wch-ic.com, CH34XSER_MAC), approve it in System Settings > Privacy & "
            "Security, and replug. Nothing appears at all? Try another cable: many USB-C cables "
            "are charge-only."),
    },
    "completeease": {
        "keywords": ["completeease", "woollam", "ellipsometer", "4444", "4445", "firewall",
                     "subnet", "ellips"],
        "text": (
            "CompleteEASE (Woollam) runs the TCP server; MultiMULES (imes_libs/woollam.py) is the "
            "client. Command port 4444, auto-report 4445 (always port+1), parameter queries 4446, "
            "file agent (filexfer.py --serve) 4455. In CompleteEASE: Options > Edit "
            "Configuration > Show Advanced > Remote Communications: TCP/IP, port 4444. The "
            "CompleteEASE PC's address is site-specific (COMPLETEEASE_IP below); your machine must be on "
            "the same lab subnet or routed to it. Open inbound TCP 4444, 4445 and 4455 in the Windows "
            "firewall (netsh advfirewall firewall add rule name=\"CompleteEASE\" dir=in "
            "action=allow protocol=TCP localport=4444-4446). Test: nc -vz COMPLETEEASE_IP 4444. "
            "From the ORNL server, reach it via reverse tunnels: ssh -R 4444:COMPLETEEASE_IP:4444 "
            "-R 4445:COMPLETEEASE_IP:4445 -R 4455:COMPLETEEASE_IP:4455 ... and use host 127.0.0.1. "
            "Keep the port numbers identical on both ends."),
    },
    "tunnel": {
        "keywords": ["ssh", "tunnel", "ornl", "server", "remote", "4456", "5000", "6080", "login1",
                     "cloud", "modalfit-server", "vpn"],
        "text": (
            "One command from your laptop gives you ModalFit (:5000), the MultiMULES web desktop "
            "(:6080/vnc.html) and lends the server your NanoVNA (:4456):\n  " + SSH_TUNNEL + "\n"
            "Before that, on the laptop with the VNA plugged in: "
            "`python multimules/filexfer.py --serve-serial` (keep it running). On the server the "
            "VNA is then socket://127.0.0.1:4456. Only one session can use the VNA at a time. "
            "Sweeps are slower over the tunnel; for timing-critical runs measure locally."),
    },
    "calibration": {
        "keywords": ["calibration", "calibrate", "sol", "open", "short", "load", "npz", "50"],
        "text": (
            "PC-side SOL calibration lives in multimules/Calibrations/nanovna_sol_cal.npz "
            "(override: NANOVNA_CAL). It covers 4.5-88 MHz, so every QCM sweep must stay inside "
            "that span. Calibrate AT THE CRYSTAL FIXTURE: 1) Open = empty fixture, 2) Short = "
            "wire/strip across the contacts, 3) Load = 50 ohm resistor across the contacts. Each "
            "standard is sanity-checked (|S11| ~ 1 for open/short, < 0.6 for load, short must "
            "differ from open) before saving; the previous file is backed up. Recalibrate after "
            "changing cables, fixtures, or when the load no longer reads ~50 ohm."),
    },
    "qcm": {
        "keywords": ["qcm", "sweep", "resonance", "harmonic", "dissipation", "delta", "overtone",
                     "crystal", "5 mhz", "bvd"],
        "text": (
            "A 5 MHz AT-cut crystal resonates near n x 5 MHz (n = 1, 3, 5, ...). Sweep a window "
            "around one harmonic, e.g. 4.95-5.05 MHz for n=1, 14.85-15.05 MHz for n=3. f0 is the "
            "conductance peak refined by a BVD fit; D = FWHM / f0. Delta-f and Delta-D are "
            "relative to the first matching sweep in the same save folder (measure the bare "
            "crystal first). Sauerbrey: Delta-m = -17.7 ng/cm^2/Hz x Delta-f/n."),
    },
    "ollama": {
        "keywords": ["ollama", "model", "llm", "slow", "gpu", "cpu", "qwen", "llama"],
        "text": (
            "The agent talks to Ollama at http://localhost:11434. Start it with `ollama serve`, "
            "then `ollama pull qwen2.5-coder:3b`. The ORNL VM is CPU-only: stay on 3B models "
            "(qwen2.5-coder:3b, qwen2.5:3b, llama3.2:3b); 14B+ models stall. Pick another with "
            "`python cli.py --model qwen2.5:3b` or in config.yaml."),
    },
}


def lookup(topic: str) -> dict:
    t = (topic or "").lower()
    words = set(t.replace("/", " ").replace(",", " ").replace(".", " ").replace("?", " ").split())
    # short keywords ("cu", "50") must match a whole word; long ones may match inside text
    scored = sorted(((sum(1 for k in e["keywords"] if k in words or (len(k) > 4 and k in t)), name)
                     for name, e in KB.items()), reverse=True)
    hits = [name for score, name in scored if score > 0][:2]
    if not hits:
        return {"topics": sorted(KB), "note": "No exact match; ask about one of these topics."}
    return {name: KB[name]["text"] for name in hits}
