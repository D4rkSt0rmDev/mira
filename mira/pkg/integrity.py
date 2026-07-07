"""Integrity of the .mira container — SHA-256 and canonical serialization (spec §3).

`MANIFEST.sha256` lists the hash of every file in the package; the signature is
made over its canonical serialization, so it indirectly covers all the content.
"""
from __future__ import annotations

import hashlib
import json

# Never listed in the hash manifest themselves (spec §1).
RESERVED = ("MANIFEST.sha256", "signature.sig")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_bytes(obj) -> bytes:
    """Canonical serialization for signing: sorted keys, no spaces."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def build_hash_manifest(files: dict[str, bytes],
                        publisher_key_id: str | None = None,
                        signed_at: str | None = None) -> dict:
    """Contents of MANIFEST.sha256 for a set of package files."""
    return {
        "algorithm": "sha256",
        "files": {name: sha256_hex(data) for name, data in sorted(files.items())},
        "publisher_key_id": publisher_key_id,
        "signed_at": signed_at,
    }


def check_hashes(files: dict[str, bytes], hash_manifest: dict) -> list[str]:
    """Compares the actual content against MANIFEST.sha256.

    Returns the list of problems (empty = intact). An altered, missing, or
    unlisted extra file invalidates the package (spec §3, step 4).
    """
    problems = []
    listed = hash_manifest.get("files", {})
    if hash_manifest.get("algorithm") != "sha256":
        problems.append(f"unsupported algorithm: {hash_manifest.get('algorithm')}")
    for name, want in listed.items():
        if name not in files:
            problems.append(f"listed but missing file: {name}")
        elif sha256_hex(files[name]) != want:
            problems.append(f"hash mismatch (tampered): {name}")
    for name in files:
        if name not in listed and name not in RESERVED:
            problems.append(f"extra unlisted file: {name}")
    return problems
