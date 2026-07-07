#!/usr/bin/env bash
# Starts Mira. Usage: ./run.sh [--ticks N]
set -uo pipefail
BASE_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$BASE_DIR"

export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"

# Wait for Ollama (system service) to be ready, up to 60s. No sudo:
# the system systemd service starts on its own at boot.
for i in $(seq 1 30); do
  if curl -fsS http://127.0.0.1:11434/api/version >/dev/null 2>&1; then
    break
  fi
  [ "$i" -eq 1 ] && echo "[run] waiting for Ollama..."
  sleep 2
done

if [ -d venv ]; then
  source venv/bin/activate
fi

exec python -m mira "$@"
