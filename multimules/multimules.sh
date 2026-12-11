#!/usr/bin/env bash
# ============================================================================
# multimules.sh -- the `multimules` command (server deployment)
# ============================================================================
#
# Same shape as modalfit.sh, with one essential difference: ModalFit is a web
# app, MultiMULES is a tkinter DESKTOP app. There is no page to forward, so
# the launcher supplies the screen as well as the program:
#
#   --web   (default on a headless server)  runs the GUI on a virtual X
#           display and publishes it as a web desktop on 127.0.0.1:6080.
#           You reach it exactly like ModalFit:
#               ssh ... -L 6080:localhost:6080 cloud@<server>
#               open http://localhost:6080/vnc.html
#   --x11   draws on the X display you brought with `ssh -X` (DISPLAY set).
#   --native  just opens a window (macOS, or a Linux box with a desktop).
#             Chosen automatically on macOS, where tkinter uses Aqua and
#             there is no DISPLAY to set.
#
# Layout under ~/multimules (override with MULES_ROOT):
#
#   ~/multimules/app/releases/2026-10-19/   builds (MultiMULES.py at the top)
#   ~/multimules/app/releases/current       the STABLE build (what runs)
#   ~/multimules/data/<YYYYMMDD>/           instrument data, one folder a day
#   ~/multimules/pyproject.toml + uv.lock   dependencies (uv)
#   ~/multimules/.venv/                     Python environment
#   ~/multimules/multimules.conf            settings (KEY=value)
#   ~/multimules/multimules.sh              this launcher, installed copy
#
# SET UP (once):
#   bash multimules.sh install    copy launcher to ~/multimules; `alias
#                                 multimules` in ~/.bash_aliases
#   multimules deps               print the apt/uv commands this host needs
#
# RUN:
#   multimules                    start the stable build (web desktop)
#   multimules --x11              draw on the forwarded X display instead
#   multimules --port 6080        web-desktop port (what you SSH-forward)
#   multimules --release 2026-10-19 | --release latest
#
# MANAGE:
#   multimules status             build, data dir, Python env, display, ports
#   multimules releases           list builds (* = current)
#   multimules add-build SRC [--name DATE]
#                                 install a build from a folder or .zip
#   multimules use 2026-10-19     promote a build
#   multimules check              is everything needed actually installed
#   multimules tunnel             print the ssh commands for this host,
#                                 both the GUI forward and the instrument
#                                 reverse tunnels
#
# INSTRUMENTS: this server has no USB/serial/DAQ hardware, so the QCM,
# RH-200, vacuum, EIS, Keithley and spectrometer cards will report
# themselves unavailable. The ellipsometer is reachable because it speaks
# TCP -- but only if the CompleteEASE PC can be reached from here, which on
# a cloud VM means a reverse tunnel. `multimules tunnel` prints it.
#
# SETTINGS -- environment, or KEY=value lines in ~/multimules/multimules.conf
# (overrides /etc/multimules.conf; real environment variables win over both):
#   MULES_ROOT  MULES_DATA_ROOT  MULES_VENV  MULES_PYTHON  MULES_USE_UV
#   MULES_MODE (web|x11)  MULES_WEB_PORT  MULES_VNC_PORT  MULES_GEOMETRY
#   MULES_INSTRUMENT_HOST (the CompleteEASE PC, for `multimules tunnel`)
#   MULES_XFER_PORT (file agent port on that PC, default 4455)
# ============================================================================

set -Eeuo pipefail

SELF="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/$(basename "${BASH_SOURCE[0]}")"

if [ -t 1 ]; then c_dim=$'\e[2m'; c_ok=$'\e[32m'; c_warn=$'\e[33m'; c_err=$'\e[31m'; c_off=$'\e[0m'
else c_dim=; c_ok=; c_warn=; c_err=; c_off=; fi
say()  { printf '%s[multimules]%s %s\n' "$c_dim" "$c_off" "$*"; }
ok()   { printf '%s[multimules]%s %s%s%s\n' "$c_dim" "$c_off" "$c_ok" "$*" "$c_off"; }
warn() { printf '%s[multimules] %s%s\n' "$c_warn" "$*" "$c_off" >&2; }
die()  { printf '%s[multimules] ERROR: %s%s\n' "$c_err" "$*" "$c_off" >&2; exit 1; }

# ── Settings ────────────────────────────────────────────────────────────────
load_conf() {                       # KEY=value only; the file is never executed
    local f="$1" line key val
    [ -r "$f" ] || return 0
    while IFS= read -r line || [ -n "$line" ]; do
        [[ "$line" =~ ^[[:space:]]*(#|$) ]] && continue
        if [[ "$line" =~ ^[[:space:]]*(MULES_[A-Z_]+)[[:space:]]*=[[:space:]]*(.*)$ ]]; then
            key="${BASH_REMATCH[1]}"; val="${BASH_REMATCH[2]}"
            val="${val%\"}"; val="${val#\"}"; val="${val%\'}"; val="${val#\'}"
            case "$val" in "~"*) val="$HOME${val#\~}" ;; esac
            if [ -z "${!key+x}" ]; then export "$key=$val"; fi
        fi
    done < "$f"
}
load_conf "${MULES_ROOT:-$HOME/multimules}/multimules.conf"
load_conf /etc/multimules.conf

export MULES_ROOT="${MULES_ROOT:-$HOME/multimules}"
ROOT="$MULES_ROOT"
APP_RELEASES="$ROOT/app/releases"
DATA_ROOT="${MULES_DATA_ROOT:-$ROOT/data}"
VENV="${MULES_VENV:-$ROOT/.venv}"
BASE_PY="${MULES_PYTHON:-python3}"
WEB_PORT="${MULES_WEB_PORT:-6080}"
VNC_PORT="${MULES_VNC_PORT:-5901}"
GEOMETRY="${MULES_GEOMETRY:-1600x1000}"
XFER_PORT="${MULES_XFER_PORT:-4455}"
UV=""
if [ "${MULES_USE_UV:-1}" != 0 ]; then
    UV="$(command -v uv 2>/dev/null || true)"
    [ -z "$UV" ] && [ -x "$HOME/.local/bin/uv" ] && UV="$HOME/.local/bin/uv"
    [ -z "$UV" ] && [ -x "$HOME/.cargo/bin/uv" ] && UV="$HOME/.cargo/bin/uv"
fi
DATE_RE='^[0-9]{4}-[0-9]{2}-[0-9]{2}([._-][0-9A-Za-z]+)?$'

next_date_name() {
    local dir="$1" base n=2 name
    base="$(date +%Y-%m-%d)"; name="$base"
    while [ -e "$dir/$name" ]; do name="$base.$n"; n=$((n + 1)); done
    echo "$name"
}

# ── Release helpers ─────────────────────────────────────────────────────────
list_releases() {
    local dir="$1" d tmp="${TMPDIR:-/tmp}/multimules.rel.$$"
    [ -d "$dir" ] || return 0
    for d in "$dir"/*/; do
        [ -d "$d" ] || continue
        d="${d%/}"; d="${d##*/}"
        [ "$d" = current ] && continue
        [ -L "$dir/$d" ] && continue
        printf '%s\n' "$d"
    done > "$tmp"
    sort -V "$tmp" 2>/dev/null || sort "$tmp"
    rm -f "$tmp"
}

current_of() {
    local link="$1/current" t
    [ -L "$link" ] || { [ -d "$link" ] && echo "(directory, not a link)"; return 0; }
    t="$(readlink "$link")"; echo "${t%/}" | sed 's#.*/##'
}

app_dir_of() {                      # where MultiMULES.py sits inside a build
    local rel="$1"
    if   [ -f "$rel/MultiMULES.py" ];             then echo "$rel"
    elif [ -f "$rel/MultiMULES/MultiMULES.py" ];  then echo "$rel/MultiMULES"
    else return 1; fi
}

swap_current() {
    local dir="$1" target="$2"
    "$BASE_PY" - "$dir" "$target" <<'PY'
import os, sys
d, target = sys.argv[1], sys.argv[2]
tmp = os.path.join(d, ".current.%d" % os.getpid())
os.symlink(target, tmp)
os.replace(tmp, os.path.join(d, "current"))
PY
}

whoami_safe() { printf '%s' "${USER:-${LOGNAME:-$(id -un 2>/dev/null || echo user)}}"; }
server_ip() {
    local ip
    ip="$(hostname -I 2>/dev/null | awk '{print $1}')"
    printf '%s' "${ip:-<server-ip>}"
}

sha256_of() {
    if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" | cut -d' ' -f1
    else shasum -a 256 "$1" | cut -d' ' -f1; fi
}

REL_DIR=""; REL_NAME=""; APP_DIR=""
select_build() {
    local want="$1"
    [ -d "$APP_RELEASES" ] || die "no builds yet: $APP_RELEASES does not exist (multimules add-build <folder>)"
    case "$want" in
        ""|current)
            [ -e "$APP_RELEASES/current" ] || {
                local newest; newest="$(list_releases "$APP_RELEASES" | tail -n 1)"
                [ -n "$newest" ] || die "no builds in $APP_RELEASES (multimules add-build <folder>)"
                die "$APP_RELEASES/current is not set -- promote one: multimules use $newest"
            }
            REL_DIR="$APP_RELEASES/current"; REL_NAME="$(current_of "$APP_RELEASES")" ;;
        latest)
            REL_NAME="$(list_releases "$APP_RELEASES" | tail -n 1)"
            [ -n "$REL_NAME" ] || die "no builds in $APP_RELEASES"
            REL_DIR="$APP_RELEASES/$REL_NAME" ;;
        *)
            [ -d "$APP_RELEASES/$want" ] || die "no build '$want' (see: multimules releases)"
            REL_DIR="$APP_RELEASES/$want"; REL_NAME="$want" ;;
    esac
    APP_DIR="$(app_dir_of "$REL_DIR")" || die "build '$REL_NAME' has no MultiMULES.py ($REL_DIR)"
    [ -d "$APP_DIR/imes_libs" ] || warn "build '$REL_NAME' has no imes_libs/ -- every instrument card will be unavailable"
}

# ── Python environment ──────────────────────────────────────────────────────
PY=""; RUN=()
find_requirements() {
    local r
    for r in "$REL_DIR/requirements-multimules.txt" "$APP_DIR/requirements-multimules.txt" \
             "$REL_DIR/requirements.txt" "$APP_DIR/requirements.txt"; do
        [ -f "$r" ] && { echo "$r"; return 0; }
    done
    return 1
}

ensure_env() {
    if [ -n "$UV" ] && [ -f "$ROOT/pyproject.toml" ]; then
        RUN=("$UV" run --project "$ROOT" python)
        PY="$ROOT/.venv/bin/python"
        return 0
    fi
    local req stamp="$VENV/.multimules-requirements.sha256" want have
    if [ ! -x "$VENV/bin/python" ]; then
        say "creating Python environment $VENV"
        if [ -n "$UV" ]; then "$UV" venv --quiet --python "$BASE_PY" "$VENV" || die "uv venv failed"
        else "$BASE_PY" -m venv "$VENV" || die "could not create a venv with $BASE_PY (set MULES_PYTHON)"
             "$VENV/bin/python" -m pip install --quiet --upgrade pip || true; fi
    fi
    PY="$VENV/bin/python"; RUN=("$PY")
    req="$(find_requirements)" || { warn "no requirements file in the build; not syncing dependencies"; return 0; }
    want="$(sha256_of "$req")"; have="$(cat "$stamp" 2>/dev/null || true)"
    [ "$want" = "$have" ] && return 0
    say "installing dependencies for build $REL_NAME..."
    local okay=1
    if [ -n "$UV" ]; then "$UV" pip install --quiet --python "$PY" -r "$req" || okay=0
    else "$PY" -m pip install --quiet -r "$req" || okay=0; fi
    if [ "$okay" = 1 ]; then echo "$want" > "$stamp"; ok "dependencies up to date"
    else warn "dependency install failed -- starting anyway (cards may be unavailable)"; fi
}

have_tkinter() {
    [ ${#RUN[@]} -gt 0 ] || return 1
    "${RUN[@]}" -c "import tkinter" >/dev/null 2>&1
}

# ── Display ─────────────────────────────────────────────────────────────────
XVFB_PID=""; VNC_PID=""; WS_PID=""; XDISPLAY=""
LOGDIR="$ROOT/logs"

novnc_dir() {
    local d
    for d in /usr/share/novnc /usr/share/webapps/novnc /opt/novnc "$ROOT/novnc"; do
        [ -f "$d/vnc.html" ] && { echo "$d"; return 0; }
    done
    return 1
}

websockify_cmd() {
    if command -v websockify >/dev/null 2>&1; then echo "websockify"; return 0; fi
    if "$BASE_PY" -c "import websockify" >/dev/null 2>&1; then echo "$BASE_PY -m websockify"; return 0; fi
    return 1
}

port_in_use() {
    "$BASE_PY" - "$1" <<'PY' 2>/dev/null
import socket, sys
s = socket.socket(); s.settimeout(0.5)
sys.exit(0 if s.connect_ex(("127.0.0.1", int(sys.argv[1]))) == 0 else 1)
PY
}

free_display() {
    local n=20
    while [ -e "/tmp/.X11-unix/X$n" ] && [ "$n" -lt 80 ]; do n=$((n + 1)); done
    echo "$n"
}

vnc_password() {                    # one stable password per install
    local f="$ROOT/.vncpass"
    if [ ! -s "$f" ]; then
        ( umask 077; head -c 9 /dev/urandom | od -An -tx1 | tr -d ' \n' | cut -c1-12 > "$f" )
    fi
    cat "$f"
}

stop_display() {
    for pid in "$WS_PID" "$VNC_PID" "$XVFB_PID"; do
        [ -n "$pid" ] && kill "$pid" 2>/dev/null || true
    done
}

start_web_display() {
    local novnc ws pw pwfile n
    command -v Xvfb >/dev/null 2>&1 || die "Xvfb is not installed (run: multimules deps)"
    command -v x11vnc >/dev/null 2>&1 || die "x11vnc is not installed (run: multimules deps)"
    novnc="$(novnc_dir)" || die "noVNC is not installed (run: multimules deps)"
    ws="$(websockify_cmd)" || die "websockify is not installed (run: multimules deps)"
    port_in_use "$WEB_PORT" && die "port $WEB_PORT is already in use -- MultiMULES may already be running, or use --port"

    mkdir -p "$LOGDIR"
    n="$(free_display)"
    XDISPLAY=":$n"
    say "virtual display $XDISPLAY ($GEOMETRY)"
    Xvfb "$XDISPLAY" -screen 0 "${GEOMETRY}x24" -nolisten tcp \
         > "$LOGDIR/xvfb.log" 2>&1 &
    XVFB_PID=$!
    local t=0
    while [ ! -e "/tmp/.X11-unix/X$n" ]; do
        sleep 0.2; t=$((t + 1))
        [ "$t" -gt 50 ] && { cat "$LOGDIR/xvfb.log" >&2; die "Xvfb did not start"; }
    done

    pw="$(vnc_password)"
    pwfile="$ROOT/.vncauth"
    x11vnc -storepasswd "$pw" "$pwfile" >/dev/null 2>&1 || die "could not store the VNC password"
    chmod 600 "$pwfile"
    # -localhost: the VNC port never leaves this machine; the only way in is
    # the SSH tunnel, exactly as with ModalFit's port 5000.
    x11vnc -display "$XDISPLAY" -rfbport "$VNC_PORT" -rfbauth "$pwfile" \
           -localhost -forever -shared -noxdamage -quiet \
           > "$LOGDIR/x11vnc.log" 2>&1 &
    VNC_PID=$!
    sleep 0.6
    # shellcheck disable=SC2086
    $ws --web="$novnc" "127.0.0.1:$WEB_PORT" "127.0.0.1:$VNC_PORT" \
        > "$LOGDIR/websockify.log" 2>&1 &
    WS_PID=$!
    sleep 0.6
    port_in_use "$WEB_PORT" || { cat "$LOGDIR/websockify.log" >&2; die "the web desktop did not start"; }

    trap stop_display EXIT INT TERM
    export DISPLAY="$XDISPLAY"
    ok "web desktop ready"
    echo
    say "On your laptop:"
    say "    ssh -J YOUR_ORNL_ID@login1.ornl.gov -i modalfit_key.pem \\"
    say "        -L ${WEB_PORT}:localhost:${WEB_PORT} $(whoami_safe)@$(server_ip)"
    say "    then open  http://localhost:${WEB_PORT}/vnc.html"
    say "    VNC password: $pw   (stored in $ROOT/.vncpass)"
    echo
}

# ── Commands ────────────────────────────────────────────────────────────────
MARK_BEGIN="# >>> multimules >>>"; MARK_END="# <<< multimules <<<"
strip_block() {
    local f="$1"; [ -f "$f" ] || return 0
    awk -v b="$MARK_BEGIN" -v e="$MARK_END" '$0==b{s=1;next} $0==e{s=0;next} !s' "$f" > "$f.mm.tmp"
    cat "$f.mm.tmp" > "$f"; rm -f "$f.mm.tmp"
}

cmd_install() {
    local dest="$ROOT/multimules.sh" rc line="alias multimules='bash $ROOT/multimules.sh'"
    mkdir -p "$ROOT" "$APP_RELEASES" "$DATA_ROOT"
    [ "$SELF" != "$dest" ] && cp "$SELF" "$dest"
    chmod 755 "$dest"
    local targets=()
    if [ -f "$HOME/.bash_aliases" ]; then targets+=("$HOME/.bash_aliases")
    else targets+=("$HOME/.bashrc"); fi
    # macOS Terminal runs zsh by default, so the alias has to land there too
    if [ -f "$HOME/.zshrc" ] || [ "${SHELL##*/}" = zsh ]; then
        targets+=("$HOME/.zshrc")
    fi
    for rc in "${targets[@]}"; do
        touch "$rc"; strip_block "$rc"
        if grep -qE "^[[:space:]]*alias[[:space:]]+multimules=" "$rc"; then
            cp "$rc" "$rc.multimules-backup"
            # not `sed -i`: GNU and BSD (macOS) sed disagree about whether
            # -i takes a suffix, so one command corrupts one of them.
            awk '/^[[:space:]]*alias[[:space:]]+multimules=/ {
                     print "# replaced by multimules.sh install: " $0; next } { print }' \
                "$rc" > "$rc.mm.tmp" && cat "$rc.mm.tmp" > "$rc" && rm -f "$rc.mm.tmp"
            say "commented out the old multimules alias in $rc (backup kept)"
        fi
        printf '%s\n%s\n%s\n' "$MARK_BEGIN" "$line" "$MARK_END" >> "$rc"
        ok "alias added to $rc"
    done
    ok "launcher installed at $dest"
    say "next:  multimules deps   then   multimules add-build ~/multimules/app/MultiMULES"
}

cmd_uninstall() {
    strip_block "$HOME/.bash_aliases"; strip_block "$HOME/.bashrc"
    strip_block "$HOME/.zshrc"
    ok "alias removed. $ROOT and its data were left untouched."
}

cmd_deps() {
    if [ "$(uname)" = Darwin ]; then
        echo "On macOS nothing system-level is needed: tkinter comes with"
        echo "uv's Python and the GUI opens as an ordinary window."
        echo
        echo "uv (if not installed):"
        echo "    curl -LsSf https://astral.sh/uv/install.sh | sh"
        echo
        echo "Python environment for MultiMULES (run once, in $ROOT):"
        echo "    cd $ROOT && uv init --bare"
        echo "    uv add numpy 'pandas<3' matplotlib pillow pyserial scipy"
        echo
        echo "The NanoVNA needs no driver on macOS (it enumerates as a USB"
        echo "CDC device, /dev/tty.usbmodem*). A CH340-based clone does:"
        echo "    brew install --cask wch-ch34x-usb-serial-driver"
        return 0
    fi
    echo "System packages (needs sudo, once per server):"
    echo "    sudo apt-get update"
    echo "    sudo apt-get install -y xvfb x11vnc novnc websockify python3-tk"
    echo
    echo "uv (if not installed):"
    echo "    curl -LsSf https://astral.sh/uv/install.sh | sh"
    echo
    echo "Python environment for MultiMULES (run once, in $ROOT):"
    echo "    cd $ROOT && uv init --bare"
    echo "    uv add numpy 'pandas<3' matplotlib pillow pyserial scipy"
    echo
    echo "scipy is not in requirements-multimules.txt but the QCM card needs"
    echo "it (imes_libs/nanovna.py fits resonances with it), so add it here."
    echo "The USB/serial driver packages (nidaqmx, pyvisa, pymeasure,"
    echo "seabreeze, hidapi) belong on the lab PC, not on this server --"
    echo "there is no hardware here for them to talk to."
    echo
    echo "python3-tk is only needed when the environment uses the system"
    echo "Python; uv's own Python builds normally ship tkinter. 'multimules"
    echo "check' tells you which applies here."
}

cmd_check() {
    local bad=0
    if [ "$(uname)" = Darwin ]; then
        printf 'display\n  native macOS window -- Xvfb/x11vnc/noVNC not needed\n'
    else
    printf 'display stack\n'
    for tool in Xvfb x11vnc; do
        if command -v "$tool" >/dev/null 2>&1; then printf '  %-12s %s\n' "$tool" "$(command -v $tool)"
        else printf '  %-12s %sMISSING%s\n' "$tool" "$c_err" "$c_off"; bad=1; fi
    done
    if novnc_dir >/dev/null; then printf '  %-12s %s\n' novnc "$(novnc_dir)"
    else printf '  %-12s %sMISSING%s\n' novnc "$c_err" "$c_off"; bad=1; fi
    if websockify_cmd >/dev/null; then printf '  %-12s %s\n' websockify "$(websockify_cmd)"
    else printf '  %-12s %sMISSING%s\n' websockify "$c_err" "$c_off"; bad=1; fi
    fi

    printf 'python\n'
    printf '  %-12s %s\n' uv "${UV:-not installed}"
    if [ -d "$APP_RELEASES" ] && [ -n "$(list_releases "$APP_RELEASES")" ]; then
        select_build current 2>/dev/null || select_build latest
        ensure_env
        printf '  %-12s %s\n' interpreter "${RUN[*]}"
        if have_tkinter; then printf '  %-12s present\n' tkinter
        else printf '  %-12s %sMISSING%s (apt install python3-tk, or use a uv-managed Python)\n' tkinter "$c_err" "$c_off"; bad=1; fi
        "${RUN[@]}" - <<'PY' || true
import importlib
for m in ('numpy', 'pandas', 'matplotlib', 'PIL', 'serial'):
    try:
        importlib.import_module(m)
        print('  %-12s present' % m)
    except Exception as e:
        print('  %-12s missing (%s)' % (m, type(e).__name__))
PY
    else
        printf '  %-12s no build installed yet\n' build
        bad=1
    fi

    printf 'serial ports (QCM / NanoVNA)\n'
    if [ -n "${RUN[*]:-}" ]; then
        "${RUN[@]}" - <<'PY' || true
import serial.tools.list_ports as lp
NANOVNA = {(0x0483, 0x5740)}
found = list(lp.comports())
if not found:
    print('  none -- no USB serial device is attached to this machine')
for p in found:
    tag = '  <- NanoVNA' if (p.vid, p.pid) in NANOVNA else ''
    print('  %-24s %04x:%04x %s%s' % (p.device, p.vid or 0, p.pid or 0,
                                      p.description, tag))
if found and not any((p.vid, p.pid) in NANOVNA for p in found):
    print('  no 0483:5740 device -- the QCM card will not find a VNA')
PY
    fi

    printf 'instrument link\n'
    local ih="${MULES_INSTRUMENT_HOST:-}"
    if [ -z "$ih" ]; then
        printf '  CompleteEASE PC not configured (set MULES_INSTRUMENT_HOST in %s/multimules.conf)\n' "$ROOT"
    else
        for p in 4444 "$XFER_PORT"; do
            if "$BASE_PY" - "$ih" "$p" <<'PY' 2>/dev/null
import socket, sys
s = socket.socket(); s.settimeout(2)
sys.exit(0 if s.connect_ex((sys.argv[1], int(sys.argv[2]))) == 0 else 1)
PY
            then printf '  %s:%s reachable\n' "$ih" "$p"
            else printf '  %s:%s %sunreachable%s -- see: multimules tunnel\n' "$ih" "$p" "$c_warn" "$c_off"; fi
        done
    fi
    [ "$bad" = 0 ] && ok "everything needed is present" || warn "something above is missing (multimules deps)"
}

cmd_tunnel() {
    local ih="${MULES_INSTRUMENT_HOST:-192.168.0.1}" ip me
    ip="$(server_ip)"; me="$(whoami_safe)"
    cat <<EOF
Two tunnels, in opposite directions.

1) See the GUI (run on your laptop, like ModalFit's -L 5000):

    ssh -J YOUR_ORNL_ID@login1.ornl.gov -i ~/modalfit_key.pem \\
        -L ${WEB_PORT}:localhost:${WEB_PORT} ${me}@${ip}

    then open  http://localhost:${WEB_PORT}/vnc.html

2) Let this server reach the ellipsometer PC. The server cannot route to
   the lab network, and -L from your laptop does not help it: forwarding
   has to start from a machine that can already see ${ih}. Run this ON
   THAT MACHINE (the lab PC or your laptop while on the lab network):

    ssh -J YOUR_ORNL_ID@login1.ornl.gov -i ~/modalfit_key.pem \\
        -R 4444:${ih}:4444 \\
        -R 4445:${ih}:4445 \\
        -R ${XFER_PORT}:${ih}:${XFER_PORT} \\
        ${me}@${ip}

   While that session is open, set the ellipsometer card's host field to
   127.0.0.1 -- from MultiMULES's point of view the instrument PC is then
   local. Port 4444 is CompleteEASE's command port, 4445 its auto-report
   port (woollam.py listens on port+1), ${XFER_PORT} the file agent.
   Keep the same port numbers on both sides: the auto-report port is
   derived from the command port, not configured separately.
EOF
}

cmd_releases() {
    local cur name any=0
    cur="$(current_of "$APP_RELEASES")"
    printf 'app  (%s)\n' "$APP_RELEASES"
    while IFS= read -r name; do
        [ -n "$name" ] || continue; any=1
        if [ "$name" = "$cur" ]; then printf '  %s* %s%s\n' "$c_ok" "$name" "$c_off"
        else printf '    %s\n' "$name"; fi
    done <<EOF
$(list_releases "$APP_RELEASES")
EOF
    [ "$any" = 1 ] || printf '    (none)\n'
    [ -n "$cur" ] || printf '    %s(current is not set)%s\n' "$c_warn" "$c_off"
}

cmd_use() {
    local name="${1:-}"
    [ -n "$name" ] || die "which release? (see: multimules releases)"
    [ "$name" != current ] || die "'current' is the link itself, not a release"
    [ -d "$APP_RELEASES/$name" ] && [ ! -L "$APP_RELEASES/$name" ] || die "no build '$name'"
    app_dir_of "$APP_RELEASES/$name" >/dev/null || die "build '$name' has no MultiMULES.py"
    [[ "$name" =~ $DATE_RE ]] || warn "'$name' is not a date (YYYY-MM-DD)"
    local was; was="$(current_of "$APP_RELEASES")"
    swap_current "$APP_RELEASES" "$name"
    ok "current: ${was:-unset} -> $name"
    say "restart MultiMULES to run it"
}

cmd_add_build() {
    local src="${1:-}" name="" tmp=""
    [ -n "$src" ] || die "usage: multimules add-build <folder|build.zip> [--name YYYY-MM-DD]"
    shift
    while [ $# -gt 0 ]; do
        case "$1" in --name) name="${2:?--name needs a date}"; shift ;; *) die "unknown option: $1" ;; esac
        shift
    done
    [ -e "$src" ] || die "not found: $src"
    mkdir -p "$APP_RELEASES"
    [ -n "$name" ] || name="$(next_date_name "$APP_RELEASES")"
    [[ "$name" =~ $DATE_RE ]] || die "release name must be a date, YYYY-MM-DD (got '$name')"
    [ -e "$APP_RELEASES/$name" ] && die "release $name already exists (use --name $name.2)"

    if [ -f "$src" ]; then
        tmp="$(mktemp -d "${TMPDIR:-/tmp}/multimules-build.XXXXXX")"
        unzip -q "$src" -d "$tmp" || die "could not unzip $src"
        src="$tmp"
        local entries; entries="$(ls -A "$src")"
        if [ "$(printf '%s\n' "$entries" | wc -l | tr -d ' ')" = 1 ] && [ -d "$src/$entries" ]; then
            src="$src/$entries"
        fi
    fi
    local inner; inner="$(app_dir_of "$src")" || { [ -n "$tmp" ] && rm -rf "$tmp"; die "no MultiMULES.py in $1"; }

    local stage="$APP_RELEASES/.$name.staging"
    rm -rf "$stage"; mkdir -p "$stage"
    # copy, dropping the bytecode and macOS cruft an scp -r brings along:
    # stale .pyc files for other Python versions are the classic cause of
    # "it imported something that is not there any more".
    ( cd "$inner" && tar --exclude='__pycache__' --exclude='*.pyc' \
                        --exclude='.DS_Store' --exclude='.git' -cf - . ) \
        | ( cd "$stage" && tar -xf - )
    [ -n "$tmp" ] && rm -rf "$tmp"
    app_dir_of "$stage" >/dev/null || { rm -rf "$stage"; die "staged build has no MultiMULES.py"; }
    mv "$stage" "$APP_RELEASES/$name"
    ok "added build $name"
    say "try it:   multimules --release $name"
    say "promote:  multimules use $name"
}

cmd_status() {
    local cur; cur="$(current_of "$APP_RELEASES")"
    say "root:      $ROOT"
    say "app:       ${cur:-current not set}  ($APP_RELEASES)"
    say "data:      $DATA_ROOT/$(date +%Y%m%d)  (today)"
    if [ -n "$UV" ] && [ -f "$ROOT/pyproject.toml" ]; then say "python:    uv project $ROOT"
    elif [ -n "$UV" ]; then say "python:    $VENV (managed with uv)"
    else say "python:    $VENV (pip)"; fi
    if [ "$(uname)" = Darwin ]; then say "display:   native macOS window"
    elif [ -n "${DISPLAY:-}" ]; then say "display:   \$DISPLAY=$DISPLAY (X11 forwarding available)"
    else say "display:   none -- the web desktop will be used"; fi
    if port_in_use "$WEB_PORT"; then say "web port:  $WEB_PORT in use (MultiMULES may be running)"
    else say "web port:  $WEB_PORT free"; fi
    say "instrument PC: ${MULES_INSTRUMENT_HOST:-not configured}"
}

cmd_run() {
    local want="" mode="${MULES_MODE:-}"
    while [ $# -gt 0 ]; do
        case "$1" in
            --release) want="${2:?--release needs a version, 'latest' or 'current'}"; shift ;;
            --web)     mode=web ;;
            --x11)     mode=x11 ;;
            --native)  mode=native ;;
            --port)    WEB_PORT="${2:?--port needs a value}"; shift ;;
            --geometry) GEOMETRY="${2:?--geometry needs WxH}"; shift ;;
            *)         die "unknown option: $1 (see: multimules help)" ;;
        esac
        shift
    done

    select_build "$want"
    ensure_env
    have_tkinter || die "this Python has no tkinter, so the GUI cannot start (multimules deps)"

    if [ -z "$mode" ]; then
        if [ "$(uname)" = Darwin ]; then mode=native
        elif [ -n "${DISPLAY:-}" ]; then mode=x11
        else mode=web; fi
    fi
    if [ "$mode" = native ]; then
        say "opening a window on this machine"
    elif [ "$mode" = x11 ]; then
        [ -n "${DISPLAY:-}" ] || die "--x11 needs a display: reconnect with 'ssh -X' (and XQuartz on a Mac)"
        say "drawing on \$DISPLAY=$DISPLAY"
    else
        start_web_display
    fi

    mkdir -p "$DATA_ROOT"
    # MultiMULES defaults to ../data/<YYYYMMDD> relative to its own folder;
    # inside a release that would land in app/releases/data, so point it at
    # the per-install data root instead.
    export MULES_DATA_ROOT="$DATA_ROOT"
    export MPLBACKEND=TkAgg

    [ "$REL_NAME" = "$(current_of "$APP_RELEASES")" ] || warn "running build '$REL_NAME', which is NOT the current one"
    ok "starting MultiMULES $REL_NAME"
    say "data goes to $DATA_ROOT/$(date +%Y%m%d)"
    cd "$APP_DIR"
    if [ "$mode" = web ]; then
        "${RUN[@]}" MultiMULES.py                 # keep the trap alive
    else
        exec "${RUN[@]}" MultiMULES.py
    fi
}

case "${1:-}" in
    install)    shift; cmd_install "$@" ;;
    uninstall)  shift; cmd_uninstall ;;
    status)     cmd_status ;;
    releases)   cmd_releases ;;
    add-build)  shift; cmd_add_build "$@" ;;
    use)        shift; cmd_use "${1:-}" ;;
    deps)       cmd_deps ;;
    check)      cmd_check ;;
    tunnel)     cmd_tunnel ;;
    help|-h|--help) sed -n '2,60p' "$SELF" | sed 's/^# \{0,1\}//' ;;
    *)          cmd_run "$@" ;;
esac
