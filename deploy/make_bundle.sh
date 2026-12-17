#!/usr/bin/env bash
# Build build/cnms_bundle for the CNMS VM: database dump, code from git, pseudopotentials, expert indexes, installer.
#   ./deploy/make_bundle.sh            (needs the local cnms Postgres; NEMOTRON_URL for vm.env)
set -euo pipefail
cd "$(dirname "$0")/.."
B=build/cnms_bundle; mkdir -p "$B"
[ -s "$B/cnms.dump" ] || pg_dump -d cnms -Fc -Z 6 -f "$B/cnms.dump"
git -C "${CNMS_GIT:-.}" archive --format=tar.gz -o "$PWD/$B/cnms-agent-code.tar.gz" HEAD
tar -czf "$B/pseudo_dojo_pbe_sr_std.tar.gz" -C data pseudo_dojo_pbe_sr_std
tar -czf "$B/expert_data.tar.gz" expert_data/index.sqlite expert_data/dft_index.sqlite expert_data/sources expert_data/sources_dft
cp deploy/install_vm.sh deploy/README.md "$B/"
[ -n "${NEMOTRON_URL:-}" ] && echo "NEMOTRON_URL=$NEMOTRON_URL" > "$B/vm.env"
(cd "$B" && shasum -a 256 cnms.dump *.tar.gz install_vm.sh > SHA256SUMS)
du -sh "$B"/* | sort -h
