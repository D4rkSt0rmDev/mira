#!/usr/bin/env bash
# Menú para escuchar y elegir la voz de Mira.
BASE_DIR="$(cd "$(dirname "$0")" && pwd)"; cd "$BASE_DIR"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
[ -d venv ] && source venv/bin/activate
exec python scripts/choose_voice.py "$@"
