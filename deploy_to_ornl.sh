#!/usr/bin/env bash
# Push the ModalFit chat build to the ORNL server.
#
#   bash deploy_to_ornl.sh          DRY RUN (default): shows what would change
#   bash deploy_to_ornl.sh --go     actually copy
#
# Copies ./modalfit_chat/ + ./agent_core/ + config.yaml into
#   $ORNL_HOST:~/modalfit/app/releases/chat_integration/
# Never deletes remote files, never touches templates/index.html (a site page
# wins over index.default.html), never copies the database or data.
# Does not promote the build: on the server, `modalfit --release chat_integration`
# to try it, `modalfit use chat_integration` to make it current.
set -Eeuo pipefail
cd "$(dirname "$0")"

HOST="${ORNL_HOST:?set ORNL_HOST=user@server}"
JUMP="${ORNL_JUMP:?set ORNL_JUMP=your_id@login1.ornl.gov}"
KEY="${ORNL_KEY:-$HOME/.ssh/modalfit_key.pem}"
DEST="${ORNL_DEST:-modalfit/app/releases/chat_integration}"

DRY=(--dry-run)
[ "${1:-}" = "--go" ] && DRY=()

SSH="ssh -o IdentitiesOnly=yes ${ORNL_SSH_OPTS:-} -J $JUMP -i $KEY"
EXCLUDES=(--exclude __pycache__ --exclude '*.pyc' --exclude .DS_Store
          --exclude 'templates/index.html' --exclude '*.sqlite' --exclude '*.db')

if [ ${#DRY[@]} -gt 0 ]; then
    echo "== DRY RUN (nothing is copied). Re-run with --go to deploy."
else
    echo "== deploying to $HOST:~/$DEST"
    $SSH "$HOST" "mkdir -p ~/$DEST"
fi
rsync -avz --itemize-changes ${DRY[@]+"${DRY[@]}"} "${EXCLUDES[@]}" -e "$SSH" \
    modalfit_chat/ agent_core config.yaml "$HOST:$DEST/"

if [ ${#DRY[@]} -eq 0 ]; then
    echo
    echo "Done. On the server the agent also needs:  pip install openai pyyaml pyserial"
    echo "  (in ModalFit's env), MultiMULES at ~/multimules/app/releases/current, and"
    echo "  ollama serve + ollama pull qwen2.5:3b"
    echo "  Expert mode: ollama pull nomic-embed-text, poppler-utils, and CNMS_EXPERT_INDEX set"
    echo "  to a path outside the release folder (see README, Deploy to a server)"
fi
