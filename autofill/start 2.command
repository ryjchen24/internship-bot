#!/bin/bash
# Double-click to run the autofill dashboard. Close this window to stop it.
cd "$(dirname "$0")/.." || exit 1
PORT="${AUTOFILL_PORT:-8765}"
if curl -fsS -o /dev/null "http://localhost:$PORT/" 2>/dev/null; then
  echo "Already running."; open "http://localhost:$PORT/"; exit 0
fi
[ -d "/Applications/Google Chrome.app" ] || { echo "Google Chrome isn't in /Applications."; read -r; exit 1; }
[ -x .venv/bin/python ] || python3 -m venv .venv
if ! .venv/bin/python -c "import requests, dotenv, aiohttp, playwright, pypdf, fpdf" 2>/dev/null; then
  echo "Setting up (first time only)..."
  .venv/bin/pip install -q --disable-pip-version-check -r requirements-autofill.txt || { read -r; exit 1; }
fi
if [ -z "${AUTOFILL_NO_OPEN:-}" ]; then
  (for _ in $(seq 1 40); do curl -fsS -o /dev/null "http://localhost:$PORT/" 2>/dev/null && open "http://localhost:$PORT/" && break; sleep 0.5; done) &
fi
exec .venv/bin/python -m autofill.server
