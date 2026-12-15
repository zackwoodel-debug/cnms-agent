#!/usr/bin/env bash
# Copy only the files the Expert mode trial needs into a new folder, for someone else to run.
#
#   bash package_handoff.sh /path/to/new-folder
#
# Nothing is sent anywhere. Left out: documents, indexes, backups, data, logs, the materials database,
# the MultiMULES GUI and the deploy script. Site addresses and user names become placeholders,
# and the script stops if an address, user name, key or private file is still there.
set -Eeuo pipefail
cd "$(dirname "$0")"
OUT="${1:?usage: bash package_handoff.sh /path/to/new-folder}"
[ ! -e "$OUT" ] || { echo "$OUT already exists; choose a new folder"; exit 1; }

ALLOW=(.gitignore README.md HANDOFF.md config.yaml setup.sh requirements-agent.txt cli.py web_ui.py
       agent_core/*.py agent_core/expert/*.py agent_core/expert/view.js
       examples/expert_manifest.template.yaml examples/expert_demo examples/oxide_on_silicon.json
       modalfit_chat/*.py modalfit_chat/sample_notes.json modalfit_chat/README.md modalfit_chat/requirements.txt modalfit_chat/static modalfit_chat/substrates
       modalfit_chat/templates/index.default.html modalfit_chat/expert_manifest.yaml
       multimules/requirements-multimules.txt multimules/imes_libs/__init__.py multimules/imes_libs/nanovna.py
       multimules/imes_libs/filexfer.py
       tests/test_agent.py tests/test_expert.py tests/accept_xrr.py web
       docs/expert_mode.md docs/source_checklist.md docs/source_inventory.md)
mkdir -p "$OUT"
rsync -aR --exclude __pycache__ --exclude .DS_Store "${ALLOW[@]}" "$OUT/"

cd "$OUT"
# loopback, 0.0.0.0 and the made-up addresses in tests and examples stay
KEEP='127\.|0\.0\.0\.0|10\.0\.0\.5|192\.168\.1\.'
TEXT=$(grep -rlI '' .)
echo "$TEXT" | tr '\n' '\0' | KEEP="$KEEP" xargs -0 perl -pi -e '
    s/, "(?!$ENV{KEEP})\d+(?:\.\d+){3}:\d+"//g if /completeease_hosts/;
    s/(?<![\d.])(?!$ENV{KEEP})\d{1,3}(?:\.\d{1,3}){3}(?![\d.])/SITE_ADDRESS/g;
    s/(?<![\d.])\d{1,3}(?:\.\d{1,3}){2}\.x\b/SITE_SUBNET/g;
    s/\b[a-z0-9]+\@login1\.ornl\.gov/YOUR_ORNL_ID\@login1.ornl.gov/g;
    s/\bcloud\@/USER\@/g;'

bad=$(grep -rnIE '(^|[^0-9.])[0-9]{1,3}(\.[0-9]{1,3}){3}([^0-9.]|$)' . | grep -vE "$KEEP" || true)
bad+=$(grep -rnIE '/Users/[a-z]|/home/[a-z]+/|BEGIN [A-Z ]*PRIVATE KEY|@gmail\.com|[a-z0-9]+@login1\.ornl\.gov' . \
        | grep -v 'Original IMES SARK-110 module by' || true)      # the upstream author's credit line stays
bad+=$(find . -iname '*.pdf' -o -name '*.sqlite*' -o -name '*.db' -o -name '*.log' -o -name '*.npz' -o -name '*.pem' \
            -o -name '*.ras*' -o -name ops.py -o -path '*expert_data*')
[ -z "$bad" ] || { echo "STOP, still in the package:"; echo "$bad" | cut -c1-160; exit 1; }
echo "$(find . -type f | wc -l | tr -d ' ') files in $OUT"
