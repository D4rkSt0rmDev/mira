"""Runtime package policy (Task 5, spec §4): enforcement at startup.

If the active persona comes from an installed `.mira` package, this policy is
applied to the IN-MEMORY config (config.json is never touched) before
building the subsystems:

- Permissions DENIED at install time -> the corresponding capabilities are
  turned off (mic, camera, music, web) and their tools leave the allowlist.
  Permissions only restrict: whatever the user already has off in config.json
  stays off.
- The package's `voice/voice.json` -> `voice.voice_model` (if the voice was
  resolved against voices/ at install time) and `voice.length_scale` (speed).
- The package's `face/` -> `ui.faces_dir` if it carries state folders with PNGs
  (what the package format defines); H.265/viseme clips are pending.

stdlib only (doesn't import signing or schemas): if this module fails, the
agent still starts up fine with its normal config.
"""
from __future__ import annotations

import json
from pathlib import Path

from ..config import ROOT

# Capability that each permission toggles on/off (config section, key).
PERMISSION_TOGGLES = {
    "audio.record": ("perception", "audio_enabled"),
    "camera.read": ("perception", "camera_enabled"),
    "spotify.control": ("music", "enabled"),
    "network": ("tools", "web_search_enabled"),
}

# Allowlist tools that depend on each permission (or tool-id from tools.json).
PERMISSION_TOOLS = {
    "audio.record": set(),  # the mic isn't a tool; speak doesn't require permission
    "camera.read": {"capture_frame", "detect_objects", "describe_scene"},
    "spotify.control": {"play_music", "pause_music", "next_music", "volume"},
    "network": {"web_search"},
}

# Face states defined by the package format (no active renderer currently).
FACE_STATES = ("idle", "listening", "thinking", "speaking", "error",
               "capturing", "warmup")


def active_package_entry(cfg: dict, root: Path) -> dict | None:
    """Install registry entry for the active persona's package, or None."""
    key = cfg.get("persona", "")
    pfile = root / "personas" / f"{key}.json"
    if not pfile.exists():
        return None
    try:
        pkg = json.loads(pfile.read_text()).get("_package")
    except Exception:
        return None
    if not pkg:
        return None  # local persona (bmo, companera...), no policy
    from . import fs
    entry = fs.read_registry().get(pkg["id"])
    if entry is None:
        # Installation predates the ~/.mira layout: migrate and retry once.
        try:
            fs.migrate_legacy(root)
            entry = fs.read_registry().get(pkg["id"])
        except Exception:
            entry = None
    return entry


def apply_policy(cfg: dict, root: Path | str | None = None) -> list[str]:
    """Mutates the in-memory config based on the active package; returns notes."""
    root = Path(root) if root else ROOT
    entry = active_package_entry(cfg, root)
    if not entry:
        return []
    notes = [f"active package persona (permissions: "
             f"{', '.join(entry.get('permissions_granted', [])) or 'none'})"]

    granted = set(entry.get("permissions_granted", []))
    declared = granted | set(entry.get("permissions_denied", []))
    removed_tools: set[str] = set()

    # 1) denied permissions -> capability off + tools removed
    for perm in sorted(declared - granted):
        toggle = PERMISSION_TOGGLES.get(perm)
        if toggle:
            sec, key = toggle
            cfg.setdefault(sec, {})[key] = False
            notes.append(f"permission '{perm}' denied -> {sec}.{key} = off")
        removed_tools |= PERMISSION_TOOLS.get(perm, set())

    # 2) package tools.json: explicitly disabled ones also get removed
    for tool_id, enabled in (entry.get("tools") or {}).items():
        if not enabled and tool_id in PERMISSION_TOOLS:
            removed_tools |= PERMISSION_TOOLS[tool_id]

    allow = cfg.get("safety", {}).get("allowlist_tools")
    if allow and removed_tools & set(allow):
        cfg["safety"]["allowlist_tools"] = \
            [t for t in allow if t not in removed_tools]
        notes.append("tools removed from allowlist: "
                     + ", ".join(sorted(removed_tools & set(allow))))

    # 3) package voice
    voice = entry.get("voice") or {}
    if voice.get("model"):
        cfg.setdefault("voice", {})["voice_model"] = voice["model"]
        speed = float(voice.get("speed", 1.0) or 1.0)
        if speed != 1.0:
            cfg["voice"]["length_scale"] = round(1.0 / speed, 3)
        notes.append(f"package voice: {voice.get('voice_id')} -> {voice['model']}")
    elif voice:
        notes.append(f"voice '{voice.get('voice_id')}' is not in voices/; "
                     "keeping the current voice")

    # 4) package face (only the format the package spec defines)
    face = entry.get("face") or {}
    if face.get("compatible") and face.get("dir"):
        cfg.setdefault("ui", {})["faces_dir"] = face["dir"]
        notes.append(f"package face -> ui.faces_dir = {face['dir']}")
    elif face.get("present"):
        notes.append("the package's face uses clips/visemes: no renderer "
                     "yet, ignoring it")

    return notes
