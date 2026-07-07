"""Firma Ed25519, keyring local y niveles de confianza (spec §3).

Filosofía: la firma da *confianza*, no candado. Un `.mira` sin firmar carga
como `community`; solo se bloquea (`rejected`) lo manipulado o falsificado.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import time
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey, Ed25519PublicKey)

from .container import PackageError, load_files, write_package
from .integrity import RESERVED, build_hash_manifest, canonical_bytes, check_hashes

LEVELS = ("official", "verified", "community", "rejected")
_RAW = serialization.Encoding.Raw


# Canonical layout lives in fs.py; these wrappers keep the old call sites
# (and their mkdir-on-use behaviour) working.
from . import fs


def mira_home() -> Path:
    return fs.mira_home()


def keys_dir() -> Path:
    d = fs.keys_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d


def keyring_dir() -> Path:
    d = fs.keyring_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d


def key_id_for(pub_raw: bytes) -> str:
    return "ed25519:" + hashlib.sha256(pub_raw).hexdigest()[:16]


def _fname(key_id: str) -> str:
    return key_id.replace(":", "_")


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def keygen(name: str, official: bool = False) -> dict:
    """Genera un par Ed25519; guarda la privada (0600) y confía la pública."""
    priv = Ed25519PrivateKey.generate()
    priv_raw = priv.private_bytes(_RAW, serialization.PrivateFormat.Raw,
                                  serialization.NoEncryption())
    pub_raw = priv.public_key().public_bytes(_RAW, serialization.PublicFormat.Raw)
    key_id = key_id_for(pub_raw)

    priv_path = keys_dir() / f"{_fname(key_id)}.key"
    priv_path.write_text(base64.b64encode(priv_raw).decode())
    priv_path.chmod(0o600)

    entry = {"key_id": key_id, "public_key": base64.b64encode(pub_raw).decode(),
             "name": name, "level": "official" if official else "verified",
             "added": _now()}
    (keyring_dir() / f"{_fname(key_id)}.json").write_text(
        json.dumps(entry, indent=2, ensure_ascii=False))
    return {**entry, "private_key_path": str(priv_path)}


def keyring_entries() -> dict[str, dict]:
    entries = {}
    for p in sorted(keyring_dir().glob("*.json")):
        try:
            e = json.loads(p.read_text())
            entries[e["key_id"]] = e
        except Exception:
            pass
    return entries


def load_private(key: str | None = None) -> tuple[Ed25519PrivateKey, str]:
    """Carga una privada por key_id, por ruta, o la única que exista."""
    if key and Path(key).is_file():
        path = Path(key)
    elif key:
        path = keys_dir() / f"{_fname(key)}.key"
        if not path.exists():
            raise PackageError(f"no encuentro la llave privada {key} en {keys_dir()}")
    else:
        candidates = sorted(keys_dir().glob("*.key"))
        if len(candidates) != 1:
            raise PackageError(
                f"hay {len(candidates)} llaves en {keys_dir()}; "
                "indica cuál con --key")
        path = candidates[0]
    priv = Ed25519PrivateKey.from_private_bytes(
        base64.b64decode(path.read_text().strip()))
    pub_raw = priv.public_key().public_bytes(_RAW, serialization.PublicFormat.Raw)
    return priv, key_id_for(pub_raw)


def sign_package(path: Path, key: str | None = None) -> dict:
    """Firma un `.mira`: fija publisher_key_id, regenera hashes y añade la firma."""
    priv, key_id = load_private(key)
    files = {n: b for n, b in load_files(path).items() if n not in RESERVED}
    if "manifest.json" not in files:
        raise PackageError(f"{path}: no contiene manifest.json")

    manifest = json.loads(files["manifest.json"])
    manifest.setdefault("author", {})["publisher_key_id"] = key_id
    files["manifest.json"] = json.dumps(
        manifest, indent=2, ensure_ascii=False).encode()

    hash_manifest = build_hash_manifest(files, publisher_key_id=key_id,
                                        signed_at=_now())
    sig = priv.sign(canonical_bytes(hash_manifest))
    write_package(Path(path), files, hash_manifest,
                  base64.b64encode(sig).decode())
    return {"key_id": key_id, "signed_at": hash_manifest["signed_at"]}


def verify_package(path: Path) -> dict:
    """Flujo de verificación de la spec §3: hashes + firma → nivel de confianza."""
    all_files = load_files(path)
    content = {n: b for n, b in all_files.items() if n not in RESERVED}
    notes: list[str] = []
    problems: list[str] = []
    level = "community"
    key_id = None
    publisher = None

    hm_raw = all_files.get("MANIFEST.sha256")
    sig_raw = all_files.get("signature.sig")

    if hm_raw is None:
        notes.append("sin MANIFEST.sha256: integridad no verificable")
        hash_manifest = None
    else:
        try:
            hash_manifest = json.loads(hm_raw)
        except json.JSONDecodeError as e:
            return {"level": "rejected", "key_id": None, "publisher": None,
                    "problems": [f"MANIFEST.sha256 ilegible: {e}"], "notes": notes}
        problems += check_hashes(content, hash_manifest)

    if problems:
        return {"level": "rejected", "key_id": hash_manifest.get("publisher_key_id"),
                "publisher": None, "problems": problems, "notes": notes}

    if sig_raw is None or hash_manifest is None:
        notes.append("sin firma: nivel community (el usuario decide)")
    else:
        key_id = hash_manifest.get("publisher_key_id")
        entry = keyring_entries().get(key_id or "")
        if entry is None:
            notes.append(f"firmado con llave desconocida ({key_id}): "
                         "nivel community")
        else:
            pub = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(entry["public_key"]))
            try:
                pub.verify(base64.b64decode(sig_raw),
                           canonical_bytes(hash_manifest))
                level = entry.get("level", "verified")
                publisher = entry.get("name")
            except InvalidSignature:
                return {"level": "rejected", "key_id": key_id,
                        "publisher": entry.get("name"),
                        "problems": ["firma Ed25519 inválida: paquete "
                                     "manipulado o falsificado"],
                        "notes": notes}

    return {"level": level, "key_id": key_id, "publisher": publisher,
            "problems": problems, "notes": notes}
