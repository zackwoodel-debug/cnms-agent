#!/usr/bin/env bash
# ============================================================================
# modalfit.sh -- the `modalfit` command
# ============================================================================
#
# Everything lives under ~/modalfit (override with MODALFIT_ROOT). Releases
# are named by date (YYYY-MM-DD, with .2/.3 for a second release that day):
#
#   ~/modalfit/app/releases/2026-09-22/        application builds (server.py at the top)
#   ~/modalfit/app/releases/current -> <date>  the STABLE build (what `modalfit` runs)
#   ~/modalfit/database/releases/2026-09-22/   materials-db snapshots
#   ~/modalfit/database/releases/current       the STABLE database (found automatically)
#   ~/modalfit/data/                           uploads, DataFed pulls, session secret
#   ~/modalfit/pyproject.toml + uv.lock        dependencies, if you manage them with uv
#   ~/modalfit/.venv/                          Python environment
#   ~/modalfit/modalfit.conf                   settings (KEY=value)
#   ~/modalfit/modalfit.sh                     this launcher, installed copy
#
# SET UP (once):
#   bash modalfit.sh install   copy launcher to ~/modalfit; `alias modalfit` in
#                              ~/.bash_aliases (or ~/.bashrc / ~/.zshrc)
#   bash modalfit.sh uninstall
#
# RUN:
#   modalfit                      start the stable build (releases/current)
#   modalfit --release 2026-09-25 start another build without promoting it
#   modalfit --release latest     start the newest build
#   modalfit --lan                accept connections from other machines
#   modalfit --port 5050 | --host H | --browser | --no-browser
#
# MANAGE:
#   modalfit status               build, database, data dir, Python env, port
#   modalfit releases             list builds and database releases (* = current)
#   modalfit add-build SRC [--name DATE] [--from DIR]
#                                 install a build (folder or .zip) as releases/<today>;
#                                 files it lacks (your templates, n,k data...) are
#                                 copied from DIR, then current, then older builds.
#                                 Does not promote.
#   modalfit use 2026-09-22       promote a build (restart to take effect)
#   modalfit use-db 2026-09-22    promote a database release (live, no restart)
#   modalfit publish-db SOURCE.db [--name DATE] [--with-csvs] [--strict] [--keep K] [--no-promote]
#                                 snapshot + verify a live database into database/releases
#
# PYTHON: uv is used when installed. With ~/modalfit/pyproject.toml the
# environment is `uv run --project ~/modalfit` (synced from uv.lock);
# otherwise ~/modalfit/.venv is kept in step with the build's
# requirements.txt. Without uv: python3 -m venv + pip, same .venv.
#
# SETTINGS -- environment, or KEY=value lines in ~/modalfit/modalfit.conf
# (overrides /etc/modalfit.conf; real environment variables override both):
#   MODALFIT_ROOT  MODALFIT_DB_ROOT  MODALFIT_DATA_DIR  MODALFIT_VENV
#   MODALFIT_PYTHON  MODALFIT_USE_UV (0 = never use uv)
#   MODALFIT_HOST  MODALFIT_PORT  MODALFIT_NO_BROWSER  MODALFIT_SECRET  MODALFIT_DEBUG
#   MODALFIT_MATERIALS_DB (one explicit .db instead of database/releases/current)
# ============================================================================

set -Eeuo pipefail

SELF="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/$(basename "${BASH_SOURCE[0]}")"

if [ -t 1 ]; then c_dim=$'\e[2m'; c_ok=$'\e[32m'; c_warn=$'\e[33m'; c_err=$'\e[31m'; c_off=$'\e[0m'
else c_dim=; c_ok=; c_warn=; c_err=; c_off=; fi
say()  { printf '%s[modalfit]%s %s\n' "$c_dim" "$c_off" "$*"; }
ok()   { printf '%s[modalfit]%s %s%s%s\n' "$c_dim" "$c_off" "$c_ok" "$*" "$c_off"; }
warn() { printf '%s[modalfit] %s%s\n' "$c_warn" "$*" "$c_off" >&2; }
die()  { printf '%s[modalfit] ERROR: %s%s\n' "$c_err" "$*" "$c_off" >&2; exit 1; }

# ── Settings ────────────────────────────────────────────────────────────────
load_conf() {                       # KEY=value only; the file is never executed
    local f="$1" line key val
    [ -r "$f" ] || return 0
    while IFS= read -r line || [ -n "$line" ]; do
        [[ "$line" =~ ^[[:space:]]*(#|$) ]] && continue
        if [[ "$line" =~ ^[[:space:]]*(MODALFIT_[A-Z_]+)[[:space:]]*=[[:space:]]*(.*)$ ]]; then
            key="${BASH_REMATCH[1]}"; val="${BASH_REMATCH[2]}"
            val="${val%\"}"; val="${val#\"}"; val="${val%\'}"; val="${val#\'}"
            case "$val" in "~"*) val="$HOME${val#\~}" ;; esac
            if [ -z "${!key+x}" ]; then export "$key=$val"; fi   # first definition wins
        fi
    done < "$f"
}
load_conf "${MODALFIT_ROOT:-$HOME/modalfit}/modalfit.conf"
load_conf /etc/modalfit.conf

export MODALFIT_ROOT="${MODALFIT_ROOT:-$HOME/modalfit}"
ROOT="$MODALFIT_ROOT"
APP_RELEASES="$ROOT/app/releases"
DB_RELEASES="${MODALFIT_DB_ROOT:-$ROOT/database}/releases"
DATA_DIR="${MODALFIT_DATA_DIR:-$ROOT/data}"
VENV="${MODALFIT_VENV:-$ROOT/.venv}"
BASE_PY="${MODALFIT_PYTHON:-python3}"
UV=""
if [ "${MODALFIT_USE_UV:-1}" != 0 ]; then
    UV="$(command -v uv 2>/dev/null || true)"
    [ -z "$UV" ] && [ -x "$HOME/.local/bin/uv" ] && UV="$HOME/.local/bin/uv"
    [ -z "$UV" ] && [ -x "$HOME/.cargo/bin/uv" ] && UV="$HOME/.cargo/bin/uv"
fi
DATE_RE='^[0-9]{4}-[0-9]{2}-[0-9]{2}([._-][0-9A-Za-z]+)?$'

next_date_name() {                  # today, or today.2, today.3 ... if taken
    local dir="$1" base n=2 name
    base="$(date +%Y-%m-%d)"; name="$base"
    while [ -e "$dir/$name" ]; do name="$base.$n"; n=$((n + 1)); done
    echo "$name"
}

# ── Release helpers ─────────────────────────────────────────────────────────
list_releases() {                   # names, oldest -> newest, excluding `current`
    local dir="$1" d
    [ -d "$dir" ] || return 0
    for d in "$dir"/*/; do
        [ -d "$d" ] || continue
        d="${d%/}"; d="${d##*/}"
        [ "$d" = current ] && continue
        [ -L "$dir/$d" ] && continue
        printf '%s\n' "$d"
    done > "${TMPDIR:-/tmp}/modalfit.rel.$$"
    sort -V "${TMPDIR:-/tmp}/modalfit.rel.$$" 2>/dev/null || sort "${TMPDIR:-/tmp}/modalfit.rel.$$"
    rm -f "${TMPDIR:-/tmp}/modalfit.rel.$$"
}

current_of() {                      # what releases/current points to (name), or ""
    local link="$1/current" t
    [ -L "$link" ] || { [ -d "$link" ] && echo "(directory, not a link)"; return 0; }
    t="$(readlink "$link")"; echo "${t%/}" | sed 's#.*/##'
}

has_page() {                       # a build needs index.html or the shipped default
    [ -f "$1/templates/index.html" ] || [ -f "$1/templates/index.default.html" ]
}

app_dir_of() {                      # where server.py sits inside a build
    local rel="$1"
    if   [ -f "$rel/app/server.py" ]; then echo "$rel/app"
    elif [ -f "$rel/server.py" ];     then echo "$rel"
    else return 1; fi
}

swap_current() {                    # atomic: new relative symlink, then rename over
    local dir="$1" target="$2"
    "$BASE_PY" - "$dir" "$target" <<'PY'
import os, sys
d, target = sys.argv[1], sys.argv[2]
tmp = os.path.join(d, ".current.%d" % os.getpid())
os.symlink(target, tmp)
os.replace(tmp, os.path.join(d, "current"))
PY
}

sha256_of() {
    if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" | cut -d' ' -f1
    else shasum -a 256 "$1" | cut -d' ' -f1; fi
}

# ── Choosing the build ──────────────────────────────────────────────────────
REL_DIR=""; REL_NAME=""; APP_DIR=""
select_build() {
    local want="$1"
    [ -d "$APP_RELEASES" ] || die "no app builds: $APP_RELEASES does not exist"
    case "$want" in
        ""|current)
            [ -e "$APP_RELEASES/current" ] || {
                local newest; newest="$(list_releases "$APP_RELEASES" | tail -n 1)"
                [ -n "$newest" ] || die "no builds in $APP_RELEASES"
                die "$APP_RELEASES/current is not set -- promote a build: modalfit use $newest"
            }
            REL_DIR="$APP_RELEASES/current"; REL_NAME="$(current_of "$APP_RELEASES")" ;;
        latest)
            REL_NAME="$(list_releases "$APP_RELEASES" | tail -n 1)"
            [ -n "$REL_NAME" ] || die "no builds in $APP_RELEASES"
            REL_DIR="$APP_RELEASES/$REL_NAME" ;;
        *)
            [ -d "$APP_RELEASES/$want" ] || die "no build '$want' in $APP_RELEASES (see: modalfit releases)"
            REL_DIR="$APP_RELEASES/$want"; REL_NAME="$want" ;;
    esac
    APP_DIR="$(app_dir_of "$REL_DIR")" || die "build '$REL_NAME' has no server.py ($REL_DIR)"
    has_page "$APP_DIR" || die "build '$REL_NAME' is incomplete: no templates/index.html in $APP_DIR (fix: modalfit add-build <folder with the page>, or copy templates/ in)"
}

# ── Python environment ──────────────────────────────────────────────────────
PY=""; RUN=()      # RUN = command prefix that runs python in the right env
find_requirements() {
    local r
    for r in "$REL_DIR/requirements.txt" "$APP_DIR/requirements.txt"; do
        [ -f "$r" ] && { echo "$r"; return 0; }
    done
    return 1
}

ensure_env() {
    if [ -n "$UV" ] && [ -f "$ROOT/pyproject.toml" ]; then
        # uv project at ~/modalfit: uv run syncs it from uv.lock itself.
        RUN=("$UV" run --project "$ROOT" python)
        PY="$ROOT/.venv/bin/python"
        local req; req="$(find_requirements || true)"
        if [ -n "$req" ]; then warn_missing_in_project "$req"; fi
        return 0
    fi

    local req stamp="$VENV/.modalfit-requirements.sha256" want have
    if [ ! -x "$VENV/bin/python" ]; then
        say "creating Python environment $VENV"
        if [ -n "$UV" ]; then "$UV" venv --quiet --python "$BASE_PY" "$VENV" || die "uv venv failed"
        else "$BASE_PY" -m venv "$VENV" || die "could not create a venv with $BASE_PY (set MODALFIT_PYTHON)"
             "$VENV/bin/python" -m pip install --quiet --upgrade pip || true; fi
    fi
    PY="$VENV/bin/python"; RUN=("$PY")
    req="$(find_requirements)" || { warn "build has no requirements.txt; not syncing dependencies"; return 0; }
    want="$(sha256_of "$req")"; have="$(cat "$stamp" 2>/dev/null || true)"
    [ "$want" = "$have" ] && return 0
    say "installing dependencies for build $REL_NAME..."
    local okay=1
    if [ -n "$UV" ]; then "$UV" pip install --quiet --python "$PY" -r "$req" || okay=0
    else "$PY" -m pip install --quiet -r "$req" || okay=0; fi
    if [ "$okay" = 1 ]; then echo "$want" > "$stamp"; ok "dependencies up to date"
    else warn "dependency install failed -- starting anyway (optional packages may be missing)"; fi
}

warn_missing_in_project() {         # build needs a package the uv project lacks?
    local req="$1" missing
    missing="$("$UV" run --project "$ROOT" --quiet python - "$req" <<'PY' 2>/dev/null || true
import re, sys
from importlib.metadata import distribution, PackageNotFoundError
missing, optional = [], False
for line in open(sys.argv[1]):
    s = line.strip()
    if not s:
        optional = False          # a blank line ends an "# Optional:" section
        continue
    if s.startswith("#"):
        optional = optional or "optional" in s.lower()
        continue
    name = re.split(r"[<>=!~;\[ ]", s.split("#")[0].strip())[0]
    if not name or optional:
        continue
    try:
        distribution(name)
    except PackageNotFoundError:
        missing.append(name)
print(" ".join(missing))
PY
)"
    [ -n "$missing" ] && warn "build $REL_NAME needs packages missing from $ROOT/pyproject.toml: $missing  (fix: uv add --project $ROOT $missing)"
    return 0
}

port_in_use() {
    local py="$BASE_PY"; [ -x "${PY:-}" ] && py="$PY"
    "$py" - "$1" "$2" <<'PY' 2>/dev/null
import socket, sys
h = "127.0.0.1" if sys.argv[1] in ("0.0.0.0", "", "::") else sys.argv[1]
s = socket.socket(); s.settimeout(0.5)
sys.exit(0 if s.connect_ex((h, int(sys.argv[2]))) == 0 else 1)
PY
}

ensure_secret() {                   # a LAN-visible server must not use the dev secret
    [ -n "${MODALFIT_SECRET:-}" ] && return 0
    local f="$DATA_DIR/.secret"
    mkdir -p "$DATA_DIR"
    if [ ! -s "$f" ]; then ( umask 077; head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n' > "$f" ); fi
    export MODALFIT_SECRET="$(cat "$f")"
}

db_summary() {
    if [ -n "${MODALFIT_MATERIALS_DB:-}" ]; then
        [ -r "$MODALFIT_MATERIALS_DB" ] && echo "$MODALFIT_MATERIALS_DB (MODALFIT_MATERIALS_DB)" \
                                        || echo "NOT READABLE: $MODALFIT_MATERIALS_DB"
        return
    fi
    local cur; cur="$(current_of "$DB_RELEASES")"
    if [ -z "$cur" ]; then echo "none (no $DB_RELEASES/current) -- Materials DB panel disabled"
    else
        local n; n="$(ls "$DB_RELEASES/current/"*.db 2>/dev/null | wc -l | tr -d ' ')"
        case "$n" in
            1) echo "$cur  ($(ls "$DB_RELEASES/current/"*.db))" ;;
            0) echo "$cur -- but it holds no .db file" ;;
            *) echo "$cur -- but it holds $n .db files (keep one)" ;;
        esac
    fi
}

# ── Commands ────────────────────────────────────────────────────────────────
MARK_BEGIN="# >>> modalfit >>>"; MARK_END="# <<< modalfit <<<"
strip_block() {
    local f="$1"; [ -f "$f" ] || return 0
    awk -v b="$MARK_BEGIN" -v e="$MARK_END" '$0==b{s=1;next} $0==e{s=0;next} !s' "$f" > "$f.modalfit.tmp"
    cat "$f.modalfit.tmp" > "$f"; rm -f "$f.modalfit.tmp"
}

cmd_install() {
    local dest="$ROOT/modalfit.sh" rc line="alias modalfit='bash $ROOT/modalfit.sh'"
    mkdir -p "$ROOT" "$APP_RELEASES" "$DB_RELEASES" "$DATA_DIR"
    [ "$SELF" != "$dest" ] && cp "$SELF" "$dest"
    chmod 755 "$dest"
    # Ubuntu's ~/.bashrc sources ~/.bash_aliases: use it when present.
    local targets=()
    if [ -f "$HOME/.bash_aliases" ]; then targets+=("$HOME/.bash_aliases")
    else targets+=("$HOME/.bashrc"); fi
    if [ -f "$HOME/.zshrc" ] || [ "${SHELL##*/}" = zsh ]; then targets+=("$HOME/.zshrc"); fi
    for rc in "${targets[@]}"; do
        touch "$rc"; strip_block "$rc"
        # an older hand-written `alias modalfit=...` would shadow ours
        if grep -qE "^[[:space:]]*alias[[:space:]]+modalfit=" "$rc"; then
            cp "$rc" "$rc.modalfit-backup"
            sed -i.tmp -E "s|^([[:space:]]*alias[[:space:]]+modalfit=.*)$|# replaced by modalfit.sh install: \1|" "$rc"
            rm -f "$rc.tmp"
            say "commented out the old modalfit alias in $rc (backup: $rc.modalfit-backup)"
        fi
        printf '%s\n%s\n%s\n' "$MARK_BEGIN" "$line" "$MARK_END" >> "$rc"
        ok "alias added to $rc"
    done
    if [ "$(uname)" = Darwin ] && [ "${SHELL##*/}" = bash ] && ! grep -qs '\.bashrc' "$HOME/.bash_profile"; then
        printf '\n[ -r ~/.bashrc ] && . ~/.bashrc\n' >> "$HOME/.bash_profile"
        ok "~/.bash_profile now loads ~/.bashrc"
    fi
    ok "launcher installed at $dest"
    say "open a new terminal (or: source ${targets[0]}), then:  modalfit status"
}

cmd_uninstall() {
    strip_block "$HOME/.bash_aliases"; strip_block "$HOME/.bashrc"; strip_block "$HOME/.zshrc"
    ok "alias removed (open a new terminal). $ROOT and its data were left untouched."
}

cmd_releases() {
    local cur name
    for kind in app database; do
        local dir="$APP_RELEASES"; [ "$kind" = database ] && dir="$DB_RELEASES"
        cur="$(current_of "$dir")"
        printf '%s  (%s)\n' "$kind" "$dir"
        local any=0
        while IFS= read -r name; do
            [ -n "$name" ] || continue; any=1
            if [ "$name" = "$cur" ]; then printf '  %s* %s%s\n' "$c_ok" "$name" "$c_off"
            else printf '    %s\n' "$name"; fi
        done <<EOF
$(list_releases "$dir")
EOF
        [ "$any" = 1 ] || printf '    (none)\n'
        [ -n "$cur" ] || printf '    %s(current is not set)%s\n' "$c_warn" "$c_off"
    done
}

cmd_use() {                         # $1 = app|database, $2 = release name
    local kind="$1" name="${2:-}" dir
    dir="$APP_RELEASES"; [ "$kind" = database ] && dir="$DB_RELEASES"
    [ -n "$name" ] || die "which release? (see: modalfit releases)"
    [ "$name" != current ] || die "'current' is the link itself, not a release"
    [ -d "$dir/$name" ] && [ ! -L "$dir/$name" ] || die "no $kind release '$name' in $dir"
    if [ "$kind" = app ]; then
        local ad; ad="$(app_dir_of "$dir/$name")" || die "build '$name' has no server.py"
        has_page "$ad" || die "build '$name' is incomplete: no templates/index.html"
    else
        local n; n="$(ls "$dir/$name/"*.db 2>/dev/null | wc -l | tr -d ' ')"
        [ "$n" = 1 ] || die "database release '$name' must hold exactly one .db file (has $n)"
    fi
    [[ "$name" =~ $DATE_RE ]] || warn "'$name' is not a date (YYYY-MM-DD) -- releases are expected to be dated"
    local was; was="$(current_of "$dir")"
    swap_current "$dir" "$name"
    ok "$kind current: ${was:-unset} -> $name"
    [ "$kind" = app ] && say "restart ModalFit to run it" || say "running servers pick it up on the next request"
}

cmd_publish_db() {
    select_build current
    local tool=""
    for tool in "$REL_DIR/tools/publish_materials_db.py" "$APP_DIR/tools/publish_materials_db.py" ""; do
        [ -z "$tool" ] || [ -f "$tool" ] && break
    done
    [ -n "$tool" ] || die "build '$REL_NAME' has no tools/publish_materials_db.py"
    ensure_env
    exec "${RUN[@]}" "$tool" "$@"
}

cmd_add_build() {
    local src="${1:-}" name="" tmp="" base extra_src=""
    [ -n "$src" ] || die "usage: modalfit add-build <folder|build.zip> [--name YYYY-MM-DD]"
    shift
    while [ $# -gt 0 ]; do
        case "$1" in
            --name) name="${2:?--name needs a date}"; shift ;;
            --from) extra_src="${2:?--from needs a folder}"; shift ;;
            *) die "unknown option: $1" ;;
        esac
        shift
    done
    [ -e "$src" ] || die "not found: $src"
    mkdir -p "$APP_RELEASES"
    [ -n "$name" ] || name="$(next_date_name "$APP_RELEASES")"
    [[ "$name" =~ $DATE_RE ]] || die "release name must be a date, YYYY-MM-DD (got '$name')"
    [ -e "$APP_RELEASES/$name" ] && die "release $name already exists (use --name $name.2)"

    if [ -f "$src" ]; then
        tmp="$(mktemp -d "${TMPDIR:-/tmp}/modalfit-build.XXXXXX")"
        unzip -q "$src" -d "$tmp" || die "could not unzip $src"
        src="$tmp"
        # a zip holding one top-level folder: use that folder
        local entries; entries="$(ls -A "$src")"
        if [ "$(printf '%s\n' "$entries" | wc -l | tr -d ' ')" = 1 ] && [ -d "$src/$entries" ] \
           && [ ! -f "$src/server.py" ] && [ "$entries" != app ]; then src="$src/$entries"; fi
    fi
    local stage="$APP_RELEASES/.$name.staging"
    rm -rf "$stage"; mkdir -p "$stage"
    # Flatten to the release convention: server.py at the top of the build.
    if [ -f "$src/app/server.py" ]; then
        cp -R "$src/app/." "$stage/"
        for base in requirements.txt pyproject.toml README.md modalfit.sh modalfit.conf.example tools; do
            [ -e "$src/$base" ] && cp -R "$src/$base" "$stage/"
        done
    elif [ -f "$src/server.py" ]; then
        cp -R "$src/." "$stage/"
    else
        rm -rf "$stage" ${tmp:+"$tmp"}; die "no server.py in $1 (looked in ./ and ./app/)"
    fi
    rm -rf "$stage/uploads" "$stage/.git" "$stage/.venv" "$stage/__pycache__"
    # Fill in what the new build doesn't ship (your templates, n,k tables,
    # logo...) -- never overwriting the new build's own files. Sources, in
    # order: --from, the current build, then every other build newest first.
    local sources=() r d filled=0 n
    if [ -n "$extra_src" ]; then
        [ -d "$extra_src" ] || die "--from: not a folder: $extra_src"
        sources+=("$extra_src")
    fi
    if [ -e "$APP_RELEASES/current" ] && d="$(app_dir_of "$APP_RELEASES/current")"; then sources+=("$d"); fi
    for r in $(list_releases "$APP_RELEASES" | sort -r); do
        d="$(app_dir_of "$APP_RELEASES/$r")" && sources+=("$d")
    done
    for d in ${sources[@]+"${sources[@]}"}; do
        [ -f "$d/app/server.py" ] && d="$d/app"     # a <repo>/app/... layout
        n="$("$BASE_PY" - "$d" "$stage" <<'PY'
import os, shutil, sys
src, dst = sys.argv[1], sys.argv[2]
skip = {"uploads", ".git", ".venv", "venv", "__pycache__", "data"}
n = 0
for root, dirs, files in os.walk(src):
    dirs[:] = [x for x in dirs if x not in skip]
    rel = os.path.relpath(root, src)
    for f in files:
        target = os.path.join(dst, rel, f)
        if not os.path.exists(target):
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.copy2(os.path.join(root, f), target)
            n += 1
print(n)
PY
)"
        if [ "${n:-0}" -gt 0 ]; then say "carried over $n file(s) from $d"; fi
        filled=$((filled + ${n:-0}))
    done
    [ -n "$tmp" ] && rm -rf "$tmp"
    if ! has_page "$stage"; then
        rm -rf "$stage"
        die "no page template in the new build or any existing build; point at a folder that has templates/index.html: modalfit add-build $1 --from /path/to/old/modalfit/app"
    fi
    if [ ! -f "$stage/templates/index.html" ]; then
        say "no site-specific templates/index.html found -- using the build's default page"
    fi
    mv "$stage" "$APP_RELEASES/$name"
    ok "added build $name ($filled file(s) carried over from existing builds)"
    say "try it:   modalfit --release $name"
    say "promote:  modalfit use $name"
}

cmd_status() {
    say "root:      $ROOT"
    local cur; cur="$(current_of "$APP_RELEASES")"
    say "app:       ${cur:-current not set}  ($APP_RELEASES)"
    say "database:  $(db_summary)"
    say "data:      $DATA_DIR"
    if [ -n "$UV" ] && [ -f "$ROOT/pyproject.toml" ]; then say "python:    uv project $ROOT (uv run)"
    elif [ -n "$UV" ]; then say "python:    $VENV (managed with uv)"
    else say "python:    $VENV (pip)"; fi
    local host="${MODALFIT_HOST:-127.0.0.1}" port="${MODALFIT_PORT:-5000}"
    if port_in_use "$host" "$port"; then say "port:      $port in use (ModalFit may be running: http://127.0.0.1:$port/)"
    else say "port:      $port free"; fi
}

cmd_run() {
    local want="" browser=""
    while [ $# -gt 0 ]; do
        case "$1" in
            --release)    want="${2:?--release needs a version, 'latest' or 'current'}"; shift ;;
            --lan)        export MODALFIT_HOST=0.0.0.0 ;;
            --host)       export MODALFIT_HOST="${2:?--host needs a value}"; shift ;;
            --port)       export MODALFIT_PORT="${2:?--port needs a value}"; shift ;;
            --browser)    browser=1 ;;
            --no-browser) browser=0 ;;
            *)            die "unknown option: $1 (see: modalfit help)" ;;
        esac
        shift
    done

    select_build "$want"
    ensure_env
    local host="${MODALFIT_HOST:-127.0.0.1}" port="${MODALFIT_PORT:-5000}"
    case "$port" in ''|*[!0-9]*) die "invalid port: $port" ;; esac
    if port_in_use "$host" "$port"; then
        die "port $port is in use -- ModalFit may already be running (http://127.0.0.1:$port/), or use --port"
    fi

    if [ "$browser" = 1 ]; then export MODALFIT_NO_BROWSER=0
    elif [ "$browser" = 0 ]; then export MODALFIT_NO_BROWSER=1
    elif [ "$(uname)" != Darwin ] && [ -z "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then
        export MODALFIT_NO_BROWSER="${MODALFIT_NO_BROWSER:-1}"    # headless Linux server
    fi
    case "$host" in 0.0.0.0|::) ensure_secret ;; esac
    mkdir -p "$DATA_DIR"
    export MODALFIT_DATA_DIR="$DATA_DIR"
    [ -n "${MODALFIT_DB_ROOT:-}" ] && export MODALFIT_DB_ROOT

    say "database: $(db_summary)"
    [ "$REL_NAME" = "$(current_of "$APP_RELEASES")" ] || warn "running build '$REL_NAME', which is NOT the current (stable) build"
    ok "starting ModalFit $REL_NAME at http://$host:$port/"
    cd "$APP_DIR"
    exec "${RUN[@]}" server.py
}

case "${1:-}" in
    install)    shift; cmd_install "$@" ;;
    uninstall)  shift; cmd_uninstall ;;
    status)     cmd_status ;;
    releases)   cmd_releases ;;
    add-build)  shift; cmd_add_build "$@" ;;
    use)        shift; cmd_use app "${1:-}" ;;
    use-db)     shift; cmd_use database "${1:-}" ;;
    publish-db) shift; cmd_publish_db "$@" ;;
    help|-h|--help) sed -n '2,55p' "$SELF" | sed 's/^# \{0,1\}//' ;;
    *)          cmd_run "$@" ;;
esac
