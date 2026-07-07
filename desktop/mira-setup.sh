#!/usr/bin/env bash
# Launcher for the Mira Setup desktop app: activates the project venv
# (PyGObject/GTK3 comes from the system, shared via --system-site-packages)
# and runs the GTK client. Safe to double-click from the GNOME app grid.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
exec venv/bin/python3 desktop/mira_setup.py
