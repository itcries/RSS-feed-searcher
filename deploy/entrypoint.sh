#!/usr/bin/env bash
# Container start: keep settings and data on the /data volume, then run the app or the worker.
set -euo pipefail
mkdir -p /data/ContentFetch
# First start: begin with the settings from the repository; later edits (Settings page) stay.
[[ -f /data/config.yaml ]] || cp /app/config.yaml /data/config.yaml
[[ -f /data/.env ]] || { cp /app/.env.example /data/.env; chmod 600 /data/.env; }
python -m contentfetch.cli init-db >/dev/null

case "${1:-app}" in
  worker)
    exec python -m contentfetch.cli worker ;;
  app)
    exec streamlit run contentfetch/app/main.py --server.port 8501 --server.address 0.0.0.0 \
      --browser.gatherUsageStats false --server.headless true ;;
  *)
    exec "$@" ;;
esac
