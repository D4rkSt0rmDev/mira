#!/usr/bin/env python3
"""One-time Google authorization from the terminal (CLI fallback).

The recommended path is the panel wizard (http://<jetson>:8888 → Apps), which
needs no terminal at all. This script does the same from a shell on the
Jetson desktop (or over `ssh -L 8123:127.0.0.1:8123 <jetson>`):

    venv/bin/python scripts/google_auth.py [--no-gmail]

Requires integrations.google.client_id/client_secret in config.json
(a "Desktop app" OAuth client from console.cloud.google.com).
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mira.integrations.google_auth import (          # noqa: E402
    GoogleAuth, SCOPE_CALENDAR, SCOPE_GMAIL)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-gmail", action="store_true",
                    help="calendar only, skip the gmail.readonly scope")
    ap.add_argument("--port", type=int, default=8123)
    args = ap.parse_args()

    cfg = json.loads((ROOT / "config.json").read_text())
    g = cfg.get("integrations", {}).get("google", {})
    if not (g.get("client_id") and g.get("client_secret")):
        print("Set integrations.google.client_id/client_secret in config.json "
              "first (panel → Apps has the step-by-step).")
        return 1
    auth = GoogleAuth(g["client_id"], g["client_secret"],
                      ROOT / "data/.google_token.json")
    scopes = [SCOPE_CALENDAR] + ([] if args.no_gmail else [SCOPE_GMAIL])
    if not auth.interactive_auth(scopes, port=args.port):
        return 1
    print("Linked! Token saved to data/.google_token.json.")
    if not g.get("enabled"):
        g["enabled"] = True
        cfg.setdefault("integrations", {})["google"] = g
        (ROOT / "config.json").write_text(
            json.dumps(cfg, indent=2, ensure_ascii=False) + "\n")
        print("integrations.google.enabled -> true")
    print("Restart Mira to apply: systemctl --user restart mira.service")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
