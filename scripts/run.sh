#!/usr/bin/env bash
# Start SearXNG (if not running) and the Streamlit app on http://localhost:8501.
set -euo pipefail
cd "$(dirname "$0")/.."

for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do
  [[ -x "$b" ]] && eval "$("$b" shellenv)" && break
done
export PATH="$PATH:/usr/local/bin:/Applications/Docker.app/Contents/Resources/bin:$HOME/.orbstack/bin"

if [[ ! -d .venv ]]; then
  echo "Dependencies are not installed yet. Run scripts/setup.sh first."; exit 1
fi

if command -v docker >/dev/null 2>&1; then
  if ! docker info >/dev/null 2>&1; then
    echo "Starting Docker..."
    if [[ -d /Applications/OrbStack.app ]]; then open -a OrbStack; else open -a Docker || true; fi
    for _ in $(seq 1 60); do docker info >/dev/null 2>&1 && break; sleep 2; done
  fi
  if docker info >/dev/null 2>&1; then
    if [[ -z "$(docker compose ps -q --status running searxng 2>/dev/null)" ]]; then
      echo "Starting SearXNG..."
      docker compose up -d
    fi
  else
    echo "Warning: Docker is not running; SearXNG search will be unavailable."
  fi
else
  echo "Warning: Docker not found; SearXNG search will be unavailable."
fi

# Background jobs (searches, saving) run in their own process, so they don't wait for
# someone to open the app in a browser.
uv run python -m contentfetch.cli worker &
WORKER_PID=$!
trap 'kill "$WORKER_PID" 2>/dev/null || true' EXIT

echo "ContentFetch: http://localhost:8501  (Ctrl+C to stop)"
uv run streamlit run contentfetch/app/main.py \
  --server.port 8501 --server.address localhost \
  --browser.gatherUsageStats false --server.headless true
