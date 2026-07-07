#!/usr/bin/env bash
# Arranca a Mira. Uso: ./run.sh [--ticks N]
set -uo pipefail
BASE_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$BASE_DIR"

export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"

# Espera a que Ollama (servicio de sistema) esté listo, hasta 60s. Sin sudo:
# el servicio systemd de sistema arranca solo en el boot.
for i in $(seq 1 30); do
  if curl -fsS http://127.0.0.1:11434/api/version >/dev/null 2>&1; then
    break
  fi
  [ "$i" -eq 1 ] && echo "[run] esperando a Ollama..."
  sleep 2
done

if [ -d venv ]; then
  source venv/bin/activate
fi

exec python -m mira "$@"
