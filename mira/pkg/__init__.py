"""`.mira` v0.1 personality package format (see docs/mira-format-spec.md).

Inspectable zip + Ed25519 signature (integrity/authenticity, not DRM).
The model is referenced, never embedded. Data + config, never code.
"""
from .container import PackageError, info, pack, read_manifest  # noqa: F401
from .signing import keygen, sign_package, verify_package  # noqa: F401
