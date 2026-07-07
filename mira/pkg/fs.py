"""Canonical on-disk layout of the Mira runtime home (`~/.mira`).

Everything the `.mira` package system persists OUTSIDE the repo lives under a
single, well-known tree (relocatable with the MIRA_HOME env var, which is how
the tests isolate themselves):

    ~/.mira/
    ├── keys/           # Ed25519 private keys (0700 / files 0600)
    ├── keyring/        # trusted public keys (trust levels official/verified)
    ├── packages/       # extracted rich payloads (voice/, face/) per package id
    ├── cache/          # scratch space (downloads, model probes)
    └── installed.json  # registry of installed personas + granted permissions

Before this module existed the layout was split: keys/keyring already lived in
`~/.mira` but extracted packages and the registry sat inside the repo under
`data/`. `migrate_legacy()` moves those over transparently the first time any
caller touches the new layout, so old installs keep working with zero manual
steps.

Stdlib only — policy.py imports this at agent startup and must never be the
reason Mira fails to boot.
"""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path


def mira_home() -> Path:
    """Runtime home; MIRA_HOME overrides (used by the tests for isolation)."""
    return Path(os.environ.get("MIRA_HOME", Path.home() / ".mira"))


def keys_dir() -> Path:
    return mira_home() / "keys"


def keyring_dir() -> Path:
    return mira_home() / "keyring"


def packages_dir() -> Path:
    return mira_home() / "packages"


def cache_dir() -> Path:
    return mira_home() / "cache"


def registry_path() -> Path:
    return mira_home() / "installed.json"


def ensure_layout() -> Path:
    """Create the full tree (idempotent). Private keys directory is 0700."""
    home = mira_home()
    for d in (home, keyring_dir(), packages_dir(), cache_dir()):
        d.mkdir(parents=True, exist_ok=True)
    kd = keys_dir()
    kd.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(kd, 0o700)
    except OSError:
        pass
    return home


def read_registry() -> dict:
    """Installed-package registry ({} if missing or unreadable)."""
    try:
        return json.loads(registry_path().read_text())
    except Exception:
        return {}


def write_registry(registry: dict) -> None:
    ensure_layout()
    registry_path().write_text(
        json.dumps(registry, indent=2, ensure_ascii=False) + "\n")


def migrate_legacy(root: Path) -> list[str]:
    """Move pre-fs.py artifacts from `<repo>/data/` into the home tree.

    Idempotent and conservative: entries already present in the new location
    win; legacy files are moved (not copied) so there is a single source of
    truth afterwards. Returns human-readable notes for logging.
    """
    notes: list[str] = []
    ensure_layout()

    legacy_reg = Path(root) / "data" / "installed.json"
    if legacy_reg.exists():
        merged = read_registry()
        try:
            legacy = json.loads(legacy_reg.read_text())
        except Exception:
            legacy = {}
        for pkg_id, entry in legacy.items():
            merged.setdefault(pkg_id, entry)
        write_registry(merged)
        legacy_reg.unlink()
        notes.append(f"registry: {legacy_reg} -> {registry_path()}")

    legacy_pkgs = Path(root) / "data" / "packages"
    if legacy_pkgs.is_dir():
        for src in legacy_pkgs.iterdir():
            dest = packages_dir() / src.name
            if dest.exists():
                shutil.rmtree(src) if src.is_dir() else src.unlink()
            else:
                shutil.move(str(src), str(dest))
            notes.append(f"package payload: {src.name} -> {dest}")
        try:
            legacy_pkgs.rmdir()
        except OSError:
            pass

    return notes
