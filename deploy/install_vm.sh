#!/usr/bin/env bash
# Install the CNMS expert stack on an Ubuntu VM in user space (no sudo): Miniforge, PostgreSQL with its data on
# the share, Quantum ESPRESSO, the database restore, Open WebUI. Rerunnable: finished steps are skipped.
#   cd /mnt/synth-char-sim/modalfit_database/cnms_bundle && bash install_vm.sh
# vm.env next to this script sets NEMOTRON_URL (kept out of git); any variable below can be overridden.
set -euo pipefail
BUNDLE=$(cd "$(dirname "$0")" && pwd)
[ -f "$BUNDLE/vm.env" ] && . "$BUNDLE/vm.env"
: "${NEMOTRON_URL:?set NEMOTRON_URL (e.g. in vm.env) to the Nemotron /v1 address}"
APP=${APP:-$HOME/cnms-agent}
CONDA=${CONDA:-$HOME/miniforge3}
PGDATA=${PGDATA:-$BUNDLE/pgdata}          # on the share: the VM disk is too small for the ~34 GB database
PGSOCK=${PGSOCK:-$HOME/.cnms_pg}           # unix socket only, folder mode 700: no TCP, no other users
PGPORT=${PGPORT:-5433}
say() { printf '\n== %s\n' "$*"; }

say "1/7 code and data into $APP"
[ -f "$APP/manage_experts.sh" ] || { mkdir -p "$APP"; tar -xzf "$BUNDLE/cnms-agent-code.tar.gz" -C "$APP"; }
[ -d "$APP/data/pseudo_dojo_pbe_sr_std" ] || { mkdir -p "$APP/data"; tar -xzf "$BUNDLE/pseudo_dojo_pbe_sr_std.tar.gz" -C "$APP/data"; }
[ -d "$APP/expert_data" ] || tar -xzf "$BUNDLE/expert_data.tar.gz" -C "$APP"

say "2/7 Miniforge in $CONDA"
if [ ! -x "$CONDA/bin/conda" ]; then
  curl -fsSL -o /tmp/miniforge.sh https://github.com/conda-forge/miniforge/releases/latest/download/Miniforge3-Linux-x86_64.sh
  bash /tmp/miniforge.sh -b -p "$CONDA"
fi

say "3/7 environments: cnms (Python, PostgreSQL 17, QE, Open MPI) and openwebui"
[ -d "$CONDA/envs/cnms" ] || "$CONDA/bin/conda" create -y -q -n cnms -c conda-forge python=3.11 postgresql=17 qe openmpi
"$CONDA/envs/cnms/bin/pip" install -q -r "$APP/requirements-agent.txt"
[ -d "$CONDA/envs/openwebui" ] || { "$CONDA/bin/conda" create -y -q -n openwebui python=3.11
                                    "$CONDA/envs/openwebui/bin/pip" install -q open-webui; }
E=$CONDA/envs/cnms/bin

say "4/7 PostgreSQL: data $PGDATA, socket $PGSOCK, port $PGPORT"
mkdir -p "$PGSOCK" && chmod 700 "$PGSOCK"
if [ ! -f "$PGDATA/PG_VERSION" ]; then
  "$E/initdb" -D "$PGDATA" --locale=C -E UTF8 --auth=trust -U "$USER" >/dev/null
  printf "listen_addresses = ''\nunix_socket_directories = '%s'\nport = %s\nmax_wal_size = 4GB\n" "$PGSOCK" "$PGPORT" >> "$PGDATA/postgresql.conf"
fi
"$E/pg_ctl" -D "$PGDATA" status >/dev/null || "$E/pg_ctl" -D "$PGDATA" -l "$PGDATA/server.log" -w start
PSQL=("$E/psql" -h "$PGSOCK" -p "$PGPORT" -v ON_ERROR_STOP=1 -qAt)

say "5/7 database restore (hours on the share; safe to rerun only before it finishes)"
if [ "$("${PSQL[@]}" -d postgres -c "SELECT 1 FROM pg_database WHERE datname='cnms'")" != 1 ]; then
  for r in cnms_reader cnms_writer; do "${PSQL[@]}" -d postgres -c "CREATE ROLE $r LOGIN" 2>/dev/null || true; done
  "$E/createdb" -h "$PGSOCK" -p "$PGPORT" -T template0 -E UTF8 --locale=C cnms
  "$E/pg_restore" -h "$PGSOCK" -p "$PGPORT" -d cnms -j 8 --no-owner "$BUNDLE/cnms.dump"
fi
echo "catalog rows: $("${PSQL[@]}" -d cnms -c 'SELECT count(*) FROM catalog.materials')"

say "6/7 settings: $APP/.env and $APP/config.vm.yaml"
host=$(echo "$NEMOTRON_URL" | sed -E 's#^[a-z]+://([^:/]+).*#\1#')
sed "s#http://localhost:8051/v1#$NEMOTRON_URL#g" "$APP/deploy/config.vm.template.yaml" > "$APP/config.vm.yaml"
MPIRUN=$([ -x "$E/mpirun" ] && echo "$E/mpirun" || echo none)
cat > "$APP/.env" <<ENV
CNMS_PG_DSN="dbname=cnms user=cnms_reader host=$PGSOCK port=$PGPORT"
CNMS_PG_WRITE_DSN="dbname=cnms user=cnms_writer host=$PGSOCK port=$PGPORT"
PGDATA=$PGDATA
PG_BIN=$E
QE_PW=$E/pw.x
QE_MPIRUN=$MPIRUN
QE_NPROCS=8
QE_TIMEOUT=900
QE_MAX_ATOMS=16
QE_PSEUDO_DIR=$APP/data/pseudo_dojo_pbe_sr_std
QE_PSEUDO_SET=PseudoDojo-PBE-std
QE_RUN_DIR=$APP/data/qe_runs
CNMS_DFT_INDEX=$APP/expert_data/dft_index.sqlite
CNMS_EXPERT_INDEX=$APP/expert_data/index.sqlite
CNMS_AGENT_CONFIG=$APP/config.vm.yaml
CNMS_TRUSTED_HTTP_HOSTS=$host
MCP_HOST=127.0.0.1
DFT_MCP_PORT=8765
INSTRUMENT_MCP_PORT=8766
CNMS_PYTHON=$E/python
OPENWEBUI_BIN=$CONDA/envs/openwebui/bin/open-webui
OPENWEBUI_PORT=3000
DATA_DIR=$APP/data/openwebui
OPENAI_API_BASE_URL=$NEMOTRON_URL
OPENAI_API_KEY=none
HF_HUB_OFFLINE=1
ENV

say "7/7 start and check"
cd "$APP" && ./manage_experts.sh start
echo "QE smoke test:"
set -a; . ./.env; set +a
"$E/python" -c "from agent_core import mcp_server as M; r=M.run_scf(formula='BeO'); print(r['ok'], r['energy_ry'], r['kpoints'], r.get('stored'))"
