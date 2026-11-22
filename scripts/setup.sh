#!/usr/bin/env bash
# One-command macOS setup for ContentFetch.
# Checks prerequisites, installs Python deps, starts SearXNG, initializes the DB.
set -euo pipefail

cd "$(dirname "$0")/.."
ROOT="$(pwd)"

bold() { printf '\033[1m%s\033[0m\n' "$*"; }
ok()   { printf '  \033[32m✓\033[0m %s\n' "$*"; }
warn() { printf '  \033[33m!\033[0m %s\n' "$*"; }
fail() { printf '  \033[31m✗\033[0m %s\n' "$*"; }

missing=0

bold "1/6 Checking prerequisites"
[[ "$(uname -s)" == "Darwin" ]] || warn "This script targets macOS; continuing anyway."

# Homebrew (Apple Silicon and Intel locations)
for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do
  [[ -x "$b" ]] && eval "$("$b" shellenv)" && break
done
if command -v brew >/dev/null 2>&1; then
  ok "Homebrew $(brew --version | head -1 | awk '{print $2}')"
else
  fail "Homebrew not found. Install it with:"
  echo '      /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"'
  missing=1
fi

# uv
if ! command -v uv >/dev/null 2>&1 && command -v brew >/dev/null 2>&1; then
  warn "uv not found, installing with Homebrew..."
  brew install uv
fi
if command -v uv >/dev/null 2>&1; then
  ok "uv $(uv --version | awk '{print $2}')"
else
  fail "uv not found. Install it with: brew install uv"
  missing=1
fi

# Python 3.11+ (uv can provide one if the system lacks it)
py_ok=0
for p in python3.13 python3.12 python3.11; do
  if command -v "$p" >/dev/null 2>&1; then ok "Python $("$p" --version | awk '{print $2}') ($p)"; py_ok=1; break; fi
done
if [[ $py_ok -eq 0 ]]; then
  if command -v uv >/dev/null 2>&1; then
    warn "No Python 3.11+ found, installing Python 3.12 via uv..."
    uv python install 3.12 && ok "Python 3.12 (managed by uv)"
  else
    fail "Python 3.11+ not found. Install it with: brew install python@3.12"
    missing=1
  fi
fi

# Docker (Docker Desktop or OrbStack)
export PATH="$PATH:/usr/local/bin:/Applications/Docker.app/Contents/Resources/bin:$HOME/.orbstack/bin"
if ! command -v docker >/dev/null 2>&1; then
  fail "Docker not found. Install Docker Desktop (brew install --cask docker) or OrbStack (brew install --cask orbstack), open it once, then re-run this script."
  missing=1
elif ! docker info >/dev/null 2>&1; then
  warn "Docker is installed but not running, trying to start it..."
  if [[ -d /Applications/OrbStack.app ]]; then open -a OrbStack; else open -a Docker || true; fi
  for _ in $(seq 1 60); do docker info >/dev/null 2>&1 && break; sleep 2; done
  if docker info >/dev/null 2>&1; then ok "Docker is running"; else
    fail "Docker did not start. Open Docker Desktop (or OrbStack), wait for it to finish starting, then re-run."
    missing=1
  fi
else
  ok "Docker $(docker info --format '{{.ServerVersion}}')"
fi

if [[ $missing -ne 0 ]]; then
  echo; fail "Some prerequisites are missing (see above). Install them and run scripts/setup.sh again."
  exit 1
fi

bold "2/6 Creating config files"
if [[ ! -f .env ]]; then cp .env.example .env; ok "Created .env (add optional API keys there)"; else ok ".env exists"; fi
chmod 600 .env
if [[ ! -f searxng/settings.yml ]]; then
  secret="$(openssl rand -hex 32)"
  sed "s/__SECRET__/${secret}/" searxng/settings.yml.template > searxng/settings.yml
  ok "Created searxng/settings.yml (JSON output enabled)"
else
  ok "searxng/settings.yml exists"
fi

bold "3/6 Installing Python dependencies (first run downloads ~1.5 GB for embeddings)"
extras=(--extra pdf)
# Keep Playwright if it was installed earlier with `make install-browser`.
if [[ -x .venv/bin/python ]] && .venv/bin/python -c "import playwright" 2>/dev/null; then
  extras+=(--extra browser)
fi
if uv sync --extra embeddings "${extras[@]}"; then
  ok "Dependencies installed (with local embeddings)"
else
  warn "Embedding dependencies failed to install (PyTorch may not support this Mac)."
  warn "Falling back to BM25-only ranking."
  uv sync "${extras[@]}"
fi

bold "4/6 Starting SearXNG in Docker"
docker compose up -d
for _ in $(seq 1 45); do
  if curl -fs "http://localhost:8888/search?q=test&format=json" -o /dev/null; then break; fi
  sleep 2
done
if curl -fs "http://localhost:8888/search?q=test&format=json" -o /dev/null; then
  ok "SearXNG answers JSON at http://localhost:8888"
else
  warn "SearXNG is not answering yet. Check: docker compose logs searxng"
fi

bold "5/6 Initializing database"
uv run python -m contentfetch.cli init-db

bold "6/6 Downloading the embedding model (one time, ~470 MB)"
uv run python -m contentfetch.cli download-model || warn "Model download skipped; ranking will use BM25 only until it succeeds."

echo
bold "Setup complete. Start the app with:  make run   (or scripts/run.sh)"
echo "Then open http://localhost:8501"
echo "Project: $ROOT"
