"""Runtime loader (Task 4, spec §6): hardware -> requirements -> model -> load.

Flow: given a `.mira`, (1) verifies trust (rejected blocks it), (2) checks
`requirements` against the real hardware, (3) resolves the preferred->fallback
model based on what FITS in unified memory, (4) computes which permissions
need consent, and (5) `install_package` materializes the package's persona as
an overlay on the existing system's `personas/`.

Installing does NOT activate: the persona stays available and is activated with
`"persona": "<key>"` in config.json (or `--activate` in the CLI).
"""
from __future__ import annotations

import json
import re
import time
import urllib.request
from pathlib import Path

from . import fs
from .container import PackageError, load_files, validate_package_files
from .signing import verify_package

# Model budget: fraction of unified memory the LLM can occupy while leaving
# room for the runtime (ASR, YOLO, TTS, desktop). Size estimate: ~0.75 GB per
# B parameters (q4 quantization + KV overhead).
MODEL_BUDGET_FRACTION = 0.45
GB_PER_B_PARAMS = 0.75

# Permissions that ALWAYS ask for explicit consent, even on official/verified
# (spec §4: camera, microphone, network, filesystem).
SENSITIVE_PREFIXES = ("audio.", "camera.", "network", "filesystem.")

# Manifests declare NOMINAL memory ("8 GB device") but /proc/meminfo reports
# the usable amount (7.4 on an 8 GB Jetson: the kernel reserves part of it).
MEMORY_SLACK = 0.92


# ---------------------------------------------------------------- hardware

def hardware_profile() -> dict:
    """Profile of the current device. `tier`: pro = ≥32 GB unified memory."""
    mem_kb = 0
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemTotal:"):
            mem_kb = int(line.split()[1])
            break
    mem_gb = round(mem_kb / 1048576, 1)

    model_file = Path("/proc/device-tree/model")
    name = ""
    if model_file.exists():
        name = model_file.read_bytes().decode(errors="replace").strip("\x00 ")
    gpu = (Path("/dev/nvhost-ctrl-gpu").exists()          # Jetson (iGPU)
           or Path("/dev/nvgpu").exists()
           or Path("/proc/driver/nvidia").exists()        # discrete GPU
           or "nvidia" in name.lower() or "jetson" in name.lower())

    return {"name": name or "unknown device",
            "unified_memory_gb": mem_gb,
            "gpu": gpu,
            "tier": "pro" if mem_gb >= 32 else "entry"}


def check_requirements(manifest: dict, hw: dict) -> list[str]:
    """Problems with `requirements` against the hardware (empty = supported)."""
    req = manifest.get("requirements", {})
    problems = []
    need_mem = req.get("min_unified_memory_gb")
    if need_mem and hw["unified_memory_gb"] < need_mem * MEMORY_SLACK:
        problems.append(f"requires {need_mem} GB of unified memory; "
                        f"this device has {hw['unified_memory_gb']} GB")
    if req.get("gpu_required") and not hw["gpu"]:
        problems.append("requires a GPU and this device doesn't have one")
    if req.get("tier_min") == "pro" and hw["tier"] != "pro":
        problems.append("requires 'pro' tier; this device is 'entry'")
    return problems


# ---------------------------------------------------------------- model

def _params_b(model: str) -> float | None:
    """Parameters (in B) from the tag: 'qwen3:8b' -> 8.0. None if not visible."""
    m = re.search(r"(\d+(?:\.\d+)?)b\b", model.lower())
    return float(m.group(1)) if m else None


def model_fits(model: str, hw: dict) -> bool:
    params = _params_b(model)
    if params is None:
        return True  # unknown size: don't discard it just by guessing
    return params * GB_PER_B_PARAMS <= hw["unified_memory_gb"] * MODEL_BUDGET_FRACTION


def ollama_models(host: str = "http://127.0.0.1:11434") -> list[str] | None:
    """Models installed in Ollama, or None if it doesn't respond."""
    try:
        with urllib.request.urlopen(f"{host}/api/tags", timeout=4) as r:
            return [m["name"] for m in json.load(r).get("models", [])]
    except Exception:
        return None


def resolve_model(manifest: dict, hw: dict,
                  installed: list[str] | None = None) -> dict:
    """First model from preferred->fallbacks that fits on this hardware.

    `installed` (Ollama tags) only informs `needs_pull`; a model that fits
    but isn't installed is still picked (it can be pulled).
    """
    mo = manifest.get("model", {})
    candidates = [mo.get("preferred", "")] + list(mo.get("fallbacks", []))
    candidates = [c for c in candidates if c]
    skipped = []
    for cand in candidates:
        if not model_fits(cand, hw):
            skipped.append(f"{cand}: doesn't fit (~{_params_b(cand) * GB_PER_B_PARAMS:.1f} GB "
                           f"> budget {hw['unified_memory_gb'] * MODEL_BUDGET_FRACTION:.1f} GB)")
            continue
        is_installed = (installed is None or
                        any(t == cand or t.startswith(cand + ":") for t in installed))
        return {"model": cand, "needs_pull": not is_installed,
                "min_context": mo.get("min_context"), "skipped": skipped}
    return {"model": None, "needs_pull": False,
            "min_context": mo.get("min_context"),
            "skipped": skipped or ["the manifest declares no models"]}


# ---------------------------------------------------------------- permissions

def required_consents(manifest: dict, trust_level: str) -> dict:
    """Which permissions need explicit opt-in based on trust level (spec §4)."""
    perms = list(manifest.get("permissions", []))
    if trust_level in ("official", "verified"):
        ask = [p for p in perms if p.startswith(SENSITIVE_PREFIXES)]
        auto = [p for p in perms if p not in ask]
    else:  # community: all of them, one by one
        ask, auto = perms, []
    return {"ask": ask, "auto": auto}


# ---------------------------------------------------------------- evaluation

def evaluate_package(path: Path, hw: dict | None = None,
                     installed_models: list[str] | None = None) -> dict:
    """Full evaluation with NO side effects: trust, requirements, model, permissions.

    `loadable` is False if trust is `rejected`, or requirements aren't met,
    or no model fits.
    """
    hw = hw or hardware_profile()
    trust = verify_package(path)
    files = load_files(path)
    manifest = validate_package_files(files)

    report = {"manifest": manifest, "trust": trust, "hardware": hw,
              "requirement_problems": [], "model": None, "consents": None,
              "loadable": False, "blocked_reason": None}

    if trust["level"] == "rejected":
        report["blocked_reason"] = "package rejected: " + "; ".join(trust["problems"])
        return report

    report["requirement_problems"] = check_requirements(manifest, hw)
    if report["requirement_problems"]:
        report["blocked_reason"] = ("unsupported hardware: "
                                    + "; ".join(report["requirement_problems"]))
        return report

    report["model"] = resolve_model(manifest, hw, installed_models)
    if report["model"]["model"] is None:
        report["blocked_reason"] = ("no model in the manifest fits on this "
                                    "device: " + "; ".join(report["model"]["skipped"]))
        return report

    report["consents"] = required_consents(manifest, trust["level"])
    report["loadable"] = True
    return report


# ---------------------------------------------------------------- installation

def _persona_overlay(files: dict[str, bytes], manifest: dict,
                     user_name: str) -> dict:
    """Translates the package's persona/ into the personas/<key>.json format."""
    overlay: dict = {}
    prompt = files.get("persona/system_prompt.md")
    if prompt:
        text = prompt.decode("utf-8", errors="replace").strip()
        text = text.replace("{user}", user_name or "quien te habla")
        # The package's prompt is the full character: it serves both as the
        # character block (dynamic prompt) and the static chat prefix.
        overlay["character_block"] = text
        overlay["chat_static"] = text
    pjson = files.get("persona/personality.json")
    if pjson:
        personality = json.loads(pjson)
        if personality.get("traits"):
            overlay["traits"] = personality["traits"]
    return overlay


def persona_key_for(manifest: dict) -> str:
    return manifest["id"].replace(".", "_").replace("-", "_")


def resolve_voice(voice_id: str, root: Path) -> str | None:
    """Looks for the package's voice in the project's voices/ (match by name).

    Returns the relative path to the .onnx, or None if no matching voice
    exists (the runtime then keeps the configured voice).
    """
    want = voice_id.lower().replace("_", "-")
    candidates = sorted((root / "voices").rglob("*.onnx")) \
        if (root / "voices").exists() else []
    for p in candidates:
        stem = p.stem.lower().replace("_", "-")
        if stem == want or want in stem or stem in want:
            return p.relative_to(root).as_posix()
    return None


# Face states defined by the package format (no active renderer currently).
_FACE_STATES = ("idle", "listening", "thinking", "speaking", "error",
                "capturing", "warmup")


def _extract_rich_components(files: dict[str, bytes], manifest: dict,
                             root: Path) -> dict:
    """Extracts voice/ and face/ into data/packages/<id>/ and describes what could be mapped.

    Returns the `voice`, `face`, and `tools` fields of the install registry
    entry, which the policy (`policy.py`) applies at runtime startup.
    """
    out: dict = {"voice": None, "face": None, "tools": None}
    rich = {n: b for n, b in files.items()
            if n.startswith(("voice/", "face/"))}
    pkg_dir = fs.packages_dir() / manifest["id"]
    if rich:
        import shutil
        if pkg_dir.exists():
            shutil.rmtree(pkg_dir)
        for name, data in rich.items():
            dest = pkg_dir / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)

    if "voice/voice.json" in files:
        v = json.loads(files["voice/voice.json"])
        vid = v.get("voice_id", "")
        out["voice"] = {"engine": v.get("engine", "piper"), "voice_id": vid,
                        "speed": v.get("speed", 1.0), "pitch": v.get("pitch", 1.0),
                        "model": resolve_voice(vid, root) if vid else None}

    face_files = [n for n in rich if n.startswith("face/")]
    if face_files:
        face_dir = pkg_dir / "face"
        # compatible = it carries state folders with PNGs (face/<state>/*.png
        # or face/face2d/<state>/*.png), which is what the package format defines.
        compat_dir = None
        for base in (face_dir, face_dir / "face2d"):
            if any((base / st).is_dir() and any((base / st).glob("*.png"))
                   for st in _FACE_STATES):
                compat_dir = base
                break
        # Absolute path: the payload lives under ~/.mira/packages now, so it
        # can't be expressed relative to the repo root anymore.
        out["face"] = {"present": True,
                       "compatible": compat_dir is not None,
                       "dir": compat_dir.as_posix() if compat_dir else None}

    if "tools/tools.json" in files:
        t = json.loads(files["tools/tools.json"])
        out["tools"] = {tool.get("id"): bool(tool.get("enabled"))
                        for tool in t.get("tools", []) if tool.get("id")}
    return out


def install_package(path: Path, granted: list[str],
                    root: Path | None = None,
                    hw: dict | None = None,
                    installed_models: list[str] | None = None,
                    activate: bool = False) -> dict:
    """Installs an evaluated `.mira`: writes the persona, registers it, and (opt.) activates it.

    - `root` = project root (default: config.py's). Injectable in tests.
    - `granted` = permissions the user consented to (the `auto` ones are added on their own).
    - Updates `llm.core_model` ONLY if activating and the model is already in
      Ollama (an un-pulled core_model would break Mira on startup).
    """
    from .container import _parse_json  # reuses the parser for clear errors
    from ..config import ROOT
    root = Path(root) if root else ROOT

    config_path = root / "config.json"
    cfg = _parse_json(config_path.read_bytes(), "config.json") \
        if config_path.exists() else {}

    ev = evaluate_package(path, hw, installed_models)
    if not ev["loadable"]:
        raise PackageError(ev["blocked_reason"])
    manifest, consents = ev["manifest"], ev["consents"]

    missing = [p for p in consents["ask"] if p not in granted]
    effective = sorted(set(consents["auto"]) | (set(granted) & set(consents["ask"])))

    files = load_files(path)
    key = persona_key_for(manifest)
    overlay = _persona_overlay(files, manifest, cfg.get("user_name", ""))
    overlay["key"] = key
    overlay["_package"] = {
        "id": manifest["id"], "version": manifest["version"],
        "name": manifest["name"],
        "trust_level": ev["trust"]["level"],
        "publisher_key_id": ev["trust"]["key_id"],
        "installed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }

    personas_dir = root / "personas"
    personas_dir.mkdir(parents=True, exist_ok=True)
    (personas_dir / f"{key}.json").write_text(
        json.dumps(overlay, indent=2, ensure_ascii=False) + "\n")

    # Install registry entry (granted/denied permissions included).
    # Lives in ~/.mira/installed.json; migrates whatever was in the repo's data/.
    fs.migrate_legacy(root)
    registry = fs.read_registry()
    rich = _extract_rich_components(files, manifest, root)
    registry[manifest["id"]] = {
        "version": manifest["version"], "persona_key": key,
        "trust_level": ev["trust"]["level"],
        "model": ev["model"]["model"], "model_needs_pull": ev["model"]["needs_pull"],
        "permissions_granted": effective, "permissions_denied": missing,
        "voice": rich["voice"], "face": rich["face"], "tools": rich["tools"],
        "installed_at": overlay["_package"]["installed_at"],
    }
    fs.write_registry(registry)

    activated = False
    model_set = False
    if activate:
        cfg["persona"] = key
        if not ev["model"]["needs_pull"]:
            cfg.setdefault("llm", {})["core_model"] = ev["model"]["model"]
            if ev["model"]["min_context"]:
                cfg["llm"]["num_ctx"] = max(cfg["llm"].get("num_ctx", 0),
                                            ev["model"]["min_context"])
            model_set = True
        config_path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n")
        activated = True

    return {"evaluation": ev, "persona_key": key,
            "persona_file": str(personas_dir / f"{key}.json"),
            "granted": effective, "denied": missing,
            "voice": rich["voice"], "face": rich["face"], "tools": rich["tools"],
            "activated": activated, "model_set": model_set}
