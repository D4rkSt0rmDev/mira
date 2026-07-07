"""Integridad del contenedor .mira — SHA-256 y serialización canónica (spec §3).

`MANIFEST.sha256` lista el hash de cada archivo del paquete; la firma se hace
sobre su serialización canónica, así que cubre indirectamente todo el contenido.
"""
from __future__ import annotations

import hashlib
import json

# Nunca se listan a sí mismos en el manifest de hashes (spec §1).
RESERVED = ("MANIFEST.sha256", "signature.sig")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_bytes(obj) -> bytes:
    """Serialización canónica para firmar: claves ordenadas, sin espacios."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def build_hash_manifest(files: dict[str, bytes],
                        publisher_key_id: str | None = None,
                        signed_at: str | None = None) -> dict:
    """Contenido de MANIFEST.sha256 para un conjunto de archivos del paquete."""
    return {
        "algorithm": "sha256",
        "files": {name: sha256_hex(data) for name, data in sorted(files.items())},
        "publisher_key_id": publisher_key_id,
        "signed_at": signed_at,
    }


def check_hashes(files: dict[str, bytes], hash_manifest: dict) -> list[str]:
    """Compara el contenido real contra MANIFEST.sha256.

    Devuelve la lista de problemas (vacía = íntegro). Un archivo alterado,
    faltante o extra no listado invalida el paquete (spec §3, paso 4).
    """
    problems = []
    listed = hash_manifest.get("files", {})
    if hash_manifest.get("algorithm") != "sha256":
        problems.append(f"algoritmo no soportado: {hash_manifest.get('algorithm')}")
    for name, want in listed.items():
        if name not in files:
            problems.append(f"archivo listado pero ausente: {name}")
        elif sha256_hex(files[name]) != want:
            problems.append(f"hash no coincide (alterado): {name}")
    for name in files:
        if name not in listed and name not in RESERVED:
            problems.append(f"archivo extra no listado: {name}")
    return problems
