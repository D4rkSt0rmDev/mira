"""Tests for the ~/.mira runtime filesystem layout (mira/pkg/fs.py)."""
import json

import pytest

from mira.pkg import fs


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("MIRA_HOME", str(tmp_path / "mira_home"))


def test_ensure_layout_creates_tree(tmp_path):
    home = fs.ensure_layout()
    assert home == tmp_path / "mira_home"
    for d in (fs.keys_dir(), fs.keyring_dir(), fs.packages_dir(),
              fs.cache_dir()):
        assert d.is_dir()
    # private keys dir is not world-readable
    assert (fs.keys_dir().stat().st_mode & 0o777) == 0o700


def test_registry_roundtrip():
    assert fs.read_registry() == {}          # missing file -> empty
    fs.write_registry({"com.x.a": {"version": "1.0"}})
    assert fs.read_registry()["com.x.a"]["version"] == "1.0"


def test_migrate_legacy_moves_registry_and_packages(tmp_path):
    root = tmp_path / "repo"
    (root / "data" / "packages" / "com.x.a" / "voice").mkdir(parents=True)
    (root / "data" / "packages" / "com.x.a" / "voice" / "voice.json") \
        .write_text("{}")
    (root / "data" / "installed.json").write_text(
        json.dumps({"com.x.a": {"version": "0.9"}}))

    notes = fs.migrate_legacy(root)

    assert fs.read_registry()["com.x.a"]["version"] == "0.9"
    assert (fs.packages_dir() / "com.x.a" / "voice" / "voice.json").exists()
    assert not (root / "data" / "installed.json").exists()
    assert not (root / "data" / "packages").exists()
    assert len(notes) == 2
    # idempotent: a second run does nothing
    assert fs.migrate_legacy(root) == []


def test_migrate_legacy_new_location_wins(tmp_path):
    root = tmp_path / "repo"
    (root / "data").mkdir(parents=True)
    (root / "data" / "installed.json").write_text(
        json.dumps({"com.x.a": {"version": "OLD"}}))
    fs.write_registry({"com.x.a": {"version": "NEW"}})

    fs.migrate_legacy(root)

    assert fs.read_registry()["com.x.a"]["version"] == "NEW"
