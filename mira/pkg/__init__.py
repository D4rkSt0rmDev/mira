"""Formato de paquete de personalidad `.mira` v0.1 (ver docs/mira-format-spec.md).

Zip inspeccionable + firma Ed25519 (integridad/autenticidad, no DRM).
El modelo se referencia, no se embebe. Data + config, nunca código.
"""
from .container import PackageError, info, pack, read_manifest  # noqa: F401
from .signing import keygen, sign_package, verify_package  # noqa: F401
