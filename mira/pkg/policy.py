"""Política de paquete en el runtime (Tarea 5, spec §4): enforcement al arrancar.

Si la persona activa viene de un paquete `.mira` instalado, esta política se
aplica sobre la config EN MEMORIA (config.json no se toca) antes de construir
los subsistemas:

- Permisos DENEGADOS al instalar → se apagan las capacidades correspondientes
  (mic, cámara, música, web) y sus tools salen del allowlist. Los permisos solo
  restringen: lo que el usuario ya tiene apagado en config.json sigue apagado.
- `voice/voice.json` del paquete → `voice.voice_model` (si la voz se resolvió
  contra voices/ al instalar) y `voice.length_scale` (speed).
- `face/` del paquete → `ui.faces_dir` si trae carpetas de estados con PNG
  (lo que soporta el renderer actual); clips H.265/visemes quedan pendientes.

Solo stdlib (no importa firma ni schemas): si este módulo falla, el agente
arranca igual con su config normal.
"""
from __future__ import annotations

import json
from pathlib import Path

from ..config import ROOT

# Capacidad que enciende/apaga cada permiso (sección, clave de config).
PERMISSION_TOGGLES = {
    "audio.record": ("perception", "audio_enabled"),
    "camera.read": ("perception", "camera_enabled"),
    "spotify.control": ("music", "enabled"),
    "network": ("tools", "web_search_enabled"),
}

# Tools del allowlist que dependen de cada permiso (o tool-id de tools.json).
PERMISSION_TOOLS = {
    "audio.record": set(),  # el mic no es una tool; speak no requiere permiso
    "camera.read": {"capture_frame", "detect_objects", "describe_scene"},
    "spotify.control": {"play_music", "pause_music", "next_music", "volume"},
    "network": {"web_search"},
}

# Estados de cara que entiende el renderer actual (mira/ui.py).
FACE_STATES = ("idle", "listening", "thinking", "speaking", "error",
               "capturing", "warmup")


def active_package_entry(cfg: dict, root: Path) -> dict | None:
    """Registro de instalación del paquete de la persona activa, o None."""
    key = cfg.get("persona", "")
    pfile = root / "personas" / f"{key}.json"
    if not pfile.exists():
        return None
    try:
        pkg = json.loads(pfile.read_text()).get("_package")
    except Exception:
        return None
    if not pkg:
        return None  # persona local (bmo, companera...), sin política
    from . import fs
    entry = fs.read_registry().get(pkg["id"])
    if entry is None:
        # Instalación previa al layout ~/.mira: migra y reintenta una vez.
        try:
            fs.migrate_legacy(root)
            entry = fs.read_registry().get(pkg["id"])
        except Exception:
            entry = None
    return entry


def apply_policy(cfg: dict, root: Path | str | None = None) -> list[str]:
    """Muta la config en memoria según el paquete activo; devuelve notas."""
    root = Path(root) if root else ROOT
    entry = active_package_entry(cfg, root)
    if not entry:
        return []
    notes = [f"persona de paquete activa (permisos: "
             f"{', '.join(entry.get('permissions_granted', [])) or 'ninguno'})"]

    granted = set(entry.get("permissions_granted", []))
    declared = granted | set(entry.get("permissions_denied", []))
    removed_tools: set[str] = set()

    # 1) permisos denegados → capacidad apagada + tools fuera
    for perm in sorted(declared - granted):
        toggle = PERMISSION_TOGGLES.get(perm)
        if toggle:
            sec, key = toggle
            cfg.setdefault(sec, {})[key] = False
            notes.append(f"permiso '{perm}' denegado → {sec}.{key} = off")
        removed_tools |= PERMISSION_TOOLS.get(perm, set())

    # 2) tools.json del paquete: lo deshabilitado explícitamente también sale
    for tool_id, enabled in (entry.get("tools") or {}).items():
        if not enabled and tool_id in PERMISSION_TOOLS:
            removed_tools |= PERMISSION_TOOLS[tool_id]

    allow = cfg.get("safety", {}).get("allowlist_tools")
    if allow and removed_tools & set(allow):
        cfg["safety"]["allowlist_tools"] = \
            [t for t in allow if t not in removed_tools]
        notes.append("tools fuera del allowlist: "
                     + ", ".join(sorted(removed_tools & set(allow))))

    # 3) voz del paquete
    voice = entry.get("voice") or {}
    if voice.get("model"):
        cfg.setdefault("voice", {})["voice_model"] = voice["model"]
        speed = float(voice.get("speed", 1.0) or 1.0)
        if speed != 1.0:
            cfg["voice"]["length_scale"] = round(1.0 / speed, 3)
        notes.append(f"voz del paquete: {voice.get('voice_id')} → {voice['model']}")
    elif voice:
        notes.append(f"voz '{voice.get('voice_id')}' no está en voices/; "
                     "se mantiene la voz actual")

    # 4) cara del paquete (solo el formato que el renderer actual entiende)
    face = entry.get("face") or {}
    if face.get("compatible") and face.get("dir"):
        cfg.setdefault("ui", {})["faces_dir"] = face["dir"]
        notes.append(f"cara del paquete → ui.faces_dir = {face['dir']}")
    elif face.get("present"):
        notes.append("la cara del paquete usa clips/visemes: renderer "
                     "pendiente, se ignora")

    return notes
