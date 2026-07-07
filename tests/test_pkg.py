"""Tests for the .mira format (spec v0.1) — Tasks 1-3 of the implementation plan.

Run: cd ~/mira && PYTHONPATH=. venv/bin/python -m pytest tests/ -v
"""
import json
import zipfile
from pathlib import Path

import pytest

from mira.pkg import container, signing
from mira.pkg.container import PackageError

MINIMAL_MANIFEST = {
    "spec_version": "0.1",
    "id": "com.test.mini",
    "name": "Mini",
    "version": "0.1.0",
}


@pytest.fixture()
def src(tmp_path):
    d = tmp_path / "mini"
    (d / "persona").mkdir(parents=True)
    (d / "manifest.json").write_text(json.dumps(MINIMAL_MANIFEST))
    (d / "persona" / "system_prompt.md").write_text("Eres Mini.")
    return d


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("MIRA_HOME", str(tmp_path / "mira_home"))


def tamper(pkg: Path, name: str, data: bytes | None) -> None:
    """Rewrites the zip, altering (data) or adding/removing an entry."""
    files = container.load_files(pkg)
    if data is None:
        files.pop(name)
    else:
        files[name] = data
    with zipfile.ZipFile(pkg, "w") as z:
        for n, b in files.items():
            z.writestr(n, b)


# ---------- Task 1: container ----------

def test_pack_info_roundtrip(src, tmp_path):
    out = container.pack(src, tmp_path / "mini.mira")
    assert out.exists()
    m = container.read_manifest(out)
    assert m["id"] == "com.test.mini" and m["name"] == "Mini"
    i = container.info(out)
    assert i["files"] == ["manifest.json", "persona/system_prompt.md"]
    assert i["has_hash_manifest"] and not i["has_signature"]


def test_pack_rejects_invalid_manifest(src, tmp_path):
    bad = {**MINIMAL_MANIFEST}
    del bad["name"]
    (src / "manifest.json").write_text(json.dumps(bad))
    with pytest.raises(PackageError, match="schema"):
        container.pack(src, tmp_path / "x.mira")


def test_pack_rejects_bad_personality(src, tmp_path):
    (src / "persona" / "personality.json").write_text(
        json.dumps({"traits": {"warmth": 1.7}}))
    with pytest.raises(PackageError, match="schema"):
        container.pack(src, tmp_path / "x.mira")


# ---------- Task 2: integrity ----------

def test_verify_unsigned_is_community(src, tmp_path):
    out = container.pack(src, tmp_path / "m.mira")
    r = signing.verify_package(out)
    assert r["level"] == "community" and not r["problems"]


def test_verify_detects_altered_file(src, tmp_path):
    out = container.pack(src, tmp_path / "m.mira")
    tamper(out, "persona/system_prompt.md", b"Eres Malvada.")
    r = signing.verify_package(out)
    assert r["level"] == "rejected"
    assert any("tampered" in p for p in r["problems"])


def test_verify_detects_extra_and_missing(src, tmp_path):
    out = container.pack(src, tmp_path / "m.mira")
    tamper(out, "colado.txt", b"x")
    assert signing.verify_package(out)["level"] == "rejected"
    out2 = container.pack(src, tmp_path / "m2.mira")
    tamper(out2, "persona/system_prompt.md", None)
    assert signing.verify_package(out2)["level"] == "rejected"


# ---------- Task 3: signing ----------

def test_signed_official_and_verified(src, tmp_path):
    out = container.pack(src, tmp_path / "m.mira")
    e = signing.keygen("Proyecto Mira", official=True)
    signing.sign_package(out, e["key_id"])
    r = signing.verify_package(out)
    assert r["level"] == "official" and r["key_id"] == e["key_id"]
    # the internal manifest.json ended up with the publisher_key_id
    assert container.read_manifest(out)["author"]["publisher_key_id"] == e["key_id"]

    e2 = signing.keygen("Creadora", official=False)
    out2 = container.pack(src, tmp_path / "m2.mira")
    signing.sign_package(out2, e2["key_id"])
    assert signing.verify_package(out2)["level"] == "verified"


def test_signed_then_tampered_is_rejected(src, tmp_path):
    out = container.pack(src, tmp_path / "m.mira")
    e = signing.keygen("Proyecto Mira", official=True)
    signing.sign_package(out, e["key_id"])
    tamper(out, "persona/system_prompt.md", b"Eres Malvada.")
    assert signing.verify_package(out)["level"] == "rejected"


def test_forged_signature_is_rejected(src, tmp_path):
    """Signature present but not matching -> rejected (forgery)."""
    out = container.pack(src, tmp_path / "m.mira")
    e = signing.keygen("Proyecto Mira", official=True)
    signing.sign_package(out, e["key_id"])
    files = container.load_files(out)
    hm = json.loads(files["MANIFEST.sha256"])
    # el atacante altera un hash del MANIFEST para "legitimar" su cambio,
    # pero no puede re-firmar sin la privada
    hm["files"]["persona/system_prompt.md"] = "0" * 64
    tamper(out, "MANIFEST.sha256", json.dumps(hm).encode())
    r = signing.verify_package(out)
    assert r["level"] == "rejected"


def test_unknown_key_is_community(src, tmp_path, monkeypatch):
    out = container.pack(src, tmp_path / "m.mira")
    e = signing.keygen("Desconocida")
    signing.sign_package(out, e["key_id"])
    # another machine: empty keyring → unknown key
    monkeypatch.setenv("MIRA_HOME", str(tmp_path / "other_machine"))
    r = signing.verify_package(out)
    assert r["level"] == "community"
    assert any("unknown" in n for n in r["notes"])
