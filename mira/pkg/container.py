"""Empaquetado y lectura de paquetes .mira (spec §1–§2).

Un `.mira` es un zip con `manifest.json` obligatorio y el resto de componentes
opcionales. Data + config, nunca código ejecutable.
"""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

from .integrity import RESERVED, build_hash_manifest

SCHEMAS_DIR = Path(__file__).parent / "schemas"


class PackageError(Exception):
    """Paquete o carpeta fuente inválidos."""


def _load_schema(name: str) -> dict:
    return json.loads((SCHEMAS_DIR / f"{name}.schema.json").read_text())


def validate_json(instance, schema_name: str, where: str) -> None:
    import jsonschema
    validator = jsonschema.Draft202012Validator(_load_schema(schema_name))
    errors = sorted(validator.iter_errors(instance), key=lambda e: list(e.path))
    if errors:
        msgs = "; ".join(
            f"{'/'.join(str(p) for p in e.path) or '(raíz)'}: {e.message}"
            for e in errors[:6])
        raise PackageError(f"{where} no cumple el schema: {msgs}")


def _parse_json(data: bytes, where: str) -> dict:
    try:
        return json.loads(data)
    except json.JSONDecodeError as e:
        raise PackageError(f"{where}: JSON inválido ({e})") from e


def collect_files(src: Path) -> dict[str, bytes]:
    """Archivos de la carpeta fuente, como {ruta_relativa_posix: bytes}.

    Excluye ocultos (.*) y los reservados (se regeneran al empaquetar).
    """
    files: dict[str, bytes] = {}
    for p in sorted(src.rglob("*")):
        rel = p.relative_to(src).as_posix()
        if p.is_dir() or rel in RESERVED:
            continue
        if any(part.startswith(".") for part in Path(rel).parts):
            continue
        files[rel] = p.read_bytes()
    return files


def validate_package_files(files: dict[str, bytes]) -> dict:
    """Valida manifest (y personality si existe); devuelve el manifest parseado."""
    if "manifest.json" not in files:
        raise PackageError("falta manifest.json (único archivo obligatorio)")
    manifest = _parse_json(files["manifest.json"], "manifest.json")
    validate_json(manifest, "manifest", "manifest.json")
    if "persona/personality.json" in files:
        personality = _parse_json(files["persona/personality.json"],
                                  "persona/personality.json")
        validate_json(personality, "personality", "persona/personality.json")
    return manifest


def write_package(path: Path, files: dict[str, bytes],
                  hash_manifest: dict, signature_b64: str | None = None) -> None:
    """Escribe el zip final (contenido + MANIFEST.sha256 [+ signature.sig])."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        for name in sorted(files):
            z.writestr(name, files[name])
        z.writestr("MANIFEST.sha256",
                   json.dumps(hash_manifest, indent=2, ensure_ascii=False))
        if signature_b64 is not None:
            z.writestr("signature.sig", signature_b64)
    tmp.replace(path)


def pack(src: Path, out: Path | None = None) -> Path:
    """Empaqueta una carpeta en `.mira`, validando schemas y generando hashes."""
    src = Path(src)
    if not src.is_dir():
        raise PackageError(f"{src} no es una carpeta")
    files = collect_files(src)
    manifest = validate_package_files(files)
    out = Path(out) if out else Path(f"{manifest['id'].split('.')[-1]}.mira")
    write_package(out, files, build_hash_manifest(files))
    return out


def load_files(path: Path) -> dict[str, bytes]:
    """Todas las entradas del zip (incluidos MANIFEST.sha256 y signature.sig)."""
    try:
        with zipfile.ZipFile(path) as z:
            return {i.filename: z.read(i) for i in z.infolist() if not i.is_dir()}
    except (zipfile.BadZipFile, FileNotFoundError) as e:
        raise PackageError(f"{path}: no es un .mira legible ({e})") from e


def read_manifest(path: Path) -> dict:
    files = load_files(path)
    if "manifest.json" not in files:
        raise PackageError(f"{path}: no contiene manifest.json")
    return _parse_json(files["manifest.json"], "manifest.json")


def info(path: Path) -> dict:
    """Resumen para `mira info`: manifest + contenido + si viene firmado."""
    files = load_files(path)
    manifest = _parse_json(files["manifest.json"], "manifest.json") \
        if "manifest.json" in files else {}
    return {
        "manifest": manifest,
        "files": sorted(n for n in files if n not in RESERVED),
        "has_hash_manifest": "MANIFEST.sha256" in files,
        "has_signature": "signature.sig" in files,
    }
