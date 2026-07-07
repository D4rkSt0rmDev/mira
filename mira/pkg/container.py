"""Packing and reading .mira packages (spec §1–§2).

A `.mira` is a zip with a mandatory `manifest.json` and the rest of the
components optional. Data + config, never executable code.
"""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

from .integrity import RESERVED, build_hash_manifest

SCHEMAS_DIR = Path(__file__).parent / "schemas"


class PackageError(Exception):
    """Invalid package or source folder."""


def _load_schema(name: str) -> dict:
    return json.loads((SCHEMAS_DIR / f"{name}.schema.json").read_text())


def validate_json(instance, schema_name: str, where: str) -> None:
    import jsonschema
    validator = jsonschema.Draft202012Validator(_load_schema(schema_name))
    errors = sorted(validator.iter_errors(instance), key=lambda e: list(e.path))
    if errors:
        msgs = "; ".join(
            f"{'/'.join(str(p) for p in e.path) or '(root)'}: {e.message}"
            for e in errors[:6])
        raise PackageError(f"{where} does not satisfy the schema: {msgs}")


def _parse_json(data: bytes, where: str) -> dict:
    try:
        return json.loads(data)
    except json.JSONDecodeError as e:
        raise PackageError(f"{where}: invalid JSON ({e})") from e


def collect_files(src: Path) -> dict[str, bytes]:
    """Files from the source folder, as {relative_posix_path: bytes}.

    Excludes hidden files (.*) and reserved ones (regenerated on packing).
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
    """Validates the manifest (and personality if present); returns the parsed manifest."""
    if "manifest.json" not in files:
        raise PackageError("missing manifest.json (the only mandatory file)")
    manifest = _parse_json(files["manifest.json"], "manifest.json")
    validate_json(manifest, "manifest", "manifest.json")
    if "persona/personality.json" in files:
        personality = _parse_json(files["persona/personality.json"],
                                  "persona/personality.json")
        validate_json(personality, "personality", "persona/personality.json")
    return manifest


def write_package(path: Path, files: dict[str, bytes],
                  hash_manifest: dict, signature_b64: str | None = None) -> None:
    """Writes the final zip (content + MANIFEST.sha256 [+ signature.sig])."""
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
    """Packs a folder into a `.mira`, validating schemas and generating hashes."""
    src = Path(src)
    if not src.is_dir():
        raise PackageError(f"{src} is not a folder")
    files = collect_files(src)
    manifest = validate_package_files(files)
    out = Path(out) if out else Path(f"{manifest['id'].split('.')[-1]}.mira")
    write_package(out, files, build_hash_manifest(files))
    return out


def load_files(path: Path) -> dict[str, bytes]:
    """All zip entries (including MANIFEST.sha256 and signature.sig)."""
    try:
        with zipfile.ZipFile(path) as z:
            return {i.filename: z.read(i) for i in z.infolist() if not i.is_dir()}
    except (zipfile.BadZipFile, FileNotFoundError) as e:
        raise PackageError(f"{path}: not a readable .mira ({e})") from e


def read_manifest(path: Path) -> dict:
    files = load_files(path)
    if "manifest.json" not in files:
        raise PackageError(f"{path}: does not contain manifest.json")
    return _parse_json(files["manifest.json"], "manifest.json")


def info(path: Path) -> dict:
    """Summary for `mira info`: manifest + contents + whether it's signed."""
    files = load_files(path)
    manifest = _parse_json(files["manifest.json"], "manifest.json") \
        if "manifest.json" in files else {}
    return {
        "manifest": manifest,
        "files": sorted(n for n in files if n not in RESERVED),
        "has_hash_manifest": "MANIFEST.sha256" in files,
        "has_signature": "signature.sig" in files,
    }
