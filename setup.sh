#!/usr/bin/env bash
# One-shot setup: conda env `cnms-agent` (python 3.11) + merged requirements
# + the default CPU-friendly Ollama model.   Usage:  bash setup.sh
set -Eeuo pipefail
cd "$(dirname "$0")"

ENV=cnms-agent
MODEL="${CNMS_MODEL:-qwen2.5:3b}"
EMBED="nomic-embed-text"      # Expert mode search; keep in step with expert.embed_model in config.yaml

command -v conda >/dev/null || { echo "conda not found - install Miniconda first: https://docs.conda.io/en/latest/miniconda.html"; exit 1; }
eval "$(conda shell.bash hook)"

if conda env list | awk '{print $1}' | grep -qx "$ENV"; then
    echo "== conda env '$ENV' exists, updating packages"
else
    echo "== creating conda env '$ENV' (python 3.11)"
    conda create -y -n "$ENV" python=3.11
fi
conda activate "$ENV"
python -m pip install --upgrade pip
python -m pip install -r requirements-agent.txt

if command -v ollama >/dev/null; then
    # the pull needs a running server; start one in the background if not up
    if ! curl -s -m 2 http://localhost:11434/api/tags >/dev/null; then
        echo "== starting 'ollama serve' in the background (log: ~/.ollama-serve.log)"
        nohup ollama serve >"$HOME/.ollama-serve.log" 2>&1 &
        for _ in $(seq 1 20); do curl -s -m 1 http://localhost:11434/api/tags >/dev/null && break; sleep 1; done
    fi
    echo "== pulling $MODEL"
    ollama pull "$MODEL"
    echo "== pulling $EMBED"
    ollama pull "$EMBED"
else
    echo "!! ollama not installed - get it from https://ollama.com/download, then: ollama pull $MODEL && ollama pull $EMBED"
fi
command -v pdftotext >/dev/null || echo "!! pdftotext not found - Expert mode needs it to read PDFs (macOS: brew install poppler, Debian/Ubuntu: sudo apt install poppler-utils)"

echo
echo "Done. Next:"
echo "  conda activate $ENV"
echo "  python cli.py               # terminal chat"
echo "  python web_ui.py            # dashboard on http://localhost:8501"
