"""Loader del runtime (Tarea 4, spec §6): hardware → requisitos → modelo → carga.

Flujo: dado un `.mira`, (1) verifica confianza (rejected bloquea), (2) chequea
`requirements` contra el hardware real, (3) resuelve el modelo preferred→
fallbacks según lo que CABE en la memoria unificada, (4) calcula qué permisos
necesitan consentimiento, y (5) `install_package` materializa la persona del
paquete como un overlay de `personas/` del sistema existente.

Instalar NO activa: la persona queda disponible y se activa con
`"persona": "<clave>"` en config.json (o `--activate` en la CLI).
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

# Presupuesto de modelo: fracción de la memoria unificada que puede ocupar el
# LLM dejando sitio al runtime (ASR, YOLO, TTS, escritorio). Estimación de
# tamaño: ~0.75 GB por B de parámetros (cuantización q4 + overhead de KV).
MODEL_BUDGET_FRACTION = 0.45
GB_PER_B_PARAMS = 0.75

# Permisos que SIEMPRE piden consentimiento explícito, aun en official/verified
# (spec §4: cámara, micrófono, red, filesystem).
SENSITIVE_PREFIXES = ("audio.", "camera.", "network", "filesystem.")

# Los manifests declaran memoria NOMINAL ("equipo de 8 GB") pero /proc/meminfo
# reporta la usable (7.4 en una Jetson de 8: el kernel se reserva parte).
MEMORY_SLACK = 0.92


# ---------------------------------------------------------------- hardware

def hardware_profile() -> dict:
    """Perfil del equipo actual. `tier`: pro = ≥32 GB de memoria unificada."""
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
           or Path("/proc/driver/nvidia").exists()        # GPU discreta
           or "nvidia" in name.lower() or "jetson" in name.lower())

    return {"name": name or "equipo desconocido",
            "unified_memory_gb": mem_gb,
            "gpu": gpu,
            "tier": "pro" if mem_gb >= 32 else "entry"}


def check_requirements(manifest: dict, hw: dict) -> list[str]:
    """Problemas de `requirements` contra el hardware (vacío = soportado)."""
    req = manifest.get("requirements", {})
    problems = []
    need_mem = req.get("min_unified_memory_gb")
    if need_mem and hw["unified_memory_gb"] < need_mem * MEMORY_SLACK:
        problems.append(f"requiere {need_mem} GB de memoria unificada; "
                        f"este equipo tiene {hw['unified_memory_gb']} GB")
    if req.get("gpu_required") and not hw["gpu"]:
        problems.append("requiere GPU y este equipo no tiene")
    if req.get("tier_min") == "pro" and hw["tier"] != "pro":
        problems.append("requiere tier 'pro'; este equipo es 'entry'")
    return problems


# ---------------------------------------------------------------- modelo

def _params_b(model: str) -> float | None:
    """Parámetros (en B) a partir del tag: 'qwen3:8b' → 8.0. None si no se ve."""
    m = re.search(r"(\d+(?:\.\d+)?)b\b", model.lower())
    return float(m.group(1)) if m else None


def model_fits(model: str, hw: dict) -> bool:
    params = _params_b(model)
    if params is None:
        return True  # tamaño desconocido: no lo descartamos por adivinar
    return params * GB_PER_B_PARAMS <= hw["unified_memory_gb"] * MODEL_BUDGET_FRACTION


def ollama_models(host: str = "http://127.0.0.1:11434") -> list[str] | None:
    """Modelos instalados en Ollama, o None si no responde."""
    try:
        with urllib.request.urlopen(f"{host}/api/tags", timeout=4) as r:
            return [m["name"] for m in json.load(r).get("models", [])]
    except Exception:
        return None


def resolve_model(manifest: dict, hw: dict,
                  installed: list[str] | None = None) -> dict:
    """Primer modelo de preferred→fallbacks que cabe en este hardware.

    `installed` (tags de Ollama) solo informa `needs_pull`; un modelo que cabe
    pero no está instalado se elige igual (se puede hacer pull).
    """
    mo = manifest.get("model", {})
    candidates = [mo.get("preferred", "")] + list(mo.get("fallbacks", []))
    candidates = [c for c in candidates if c]
    skipped = []
    for cand in candidates:
        if not model_fits(cand, hw):
            skipped.append(f"{cand}: no cabe (~{_params_b(cand) * GB_PER_B_PARAMS:.1f} GB "
                           f"> presupuesto {hw['unified_memory_gb'] * MODEL_BUDGET_FRACTION:.1f} GB)")
            continue
        is_installed = (installed is None or
                        any(t == cand or t.startswith(cand + ":") for t in installed))
        return {"model": cand, "needs_pull": not is_installed,
                "min_context": mo.get("min_context"), "skipped": skipped}
    return {"model": None, "needs_pull": False,
            "min_context": mo.get("min_context"),
            "skipped": skipped or ["el manifest no declara modelos"]}


# ---------------------------------------------------------------- permisos

def required_consents(manifest: dict, trust_level: str) -> dict:
    """Qué permisos necesitan opt-in explícito según el nivel (spec §4)."""
    perms = list(manifest.get("permissions", []))
    if trust_level in ("official", "verified"):
        ask = [p for p in perms if p.startswith(SENSITIVE_PREFIXES)]
        auto = [p for p in perms if p not in ask]
    else:  # community: todos, uno por uno
        ask, auto = perms, []
    return {"ask": ask, "auto": auto}


# ---------------------------------------------------------------- evaluación

def evaluate_package(path: Path, hw: dict | None = None,
                     installed_models: list[str] | None = None) -> dict:
    """Evaluación completa SIN efectos: confianza, requisitos, modelo, permisos.

    `loadable` es False si la confianza es `rejected` o los requisitos no se
    cumplen o ningún modelo cabe.
    """
    hw = hw or hardware_profile()
    trust = verify_package(path)
    files = load_files(path)
    manifest = validate_package_files(files)

    report = {"manifest": manifest, "trust": trust, "hardware": hw,
              "requirement_problems": [], "model": None, "consents": None,
              "loadable": False, "blocked_reason": None}

    if trust["level"] == "rejected":
        report["blocked_reason"] = "paquete rechazado: " + "; ".join(trust["problems"])
        return report

    report["requirement_problems"] = check_requirements(manifest, hw)
    if report["requirement_problems"]:
        report["blocked_reason"] = ("hardware no soportado: "
                                    + "; ".join(report["requirement_problems"]))
        return report

    report["model"] = resolve_model(manifest, hw, installed_models)
    if report["model"]["model"] is None:
        report["blocked_reason"] = ("ningún modelo del manifest cabe en este "
                                    "equipo: " + "; ".join(report["model"]["skipped"]))
        return report

    report["consents"] = required_consents(manifest, trust["level"])
    report["loadable"] = True
    return report


# ---------------------------------------------------------------- instalación

def _persona_overlay(files: dict[str, bytes], manifest: dict,
                     user_name: str) -> dict:
    """Traduce persona/ del paquete al formato de personas/<clave>.json."""
    overlay: dict = {}
    prompt = files.get("persona/system_prompt.md")
    if prompt:
        text = prompt.decode("utf-8", errors="replace").strip()
        text = text.replace("{user}", user_name or "quien te habla")
        # El prompt del paquete es el carácter completo: sirve tanto de bloque
        # de personaje (prompt dinámico) como de prefijo estático de chat.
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
    """Busca la voz del paquete en voices/ del proyecto (match por nombre).

    Devuelve la ruta relativa del .onnx, o None si no hay voz que corresponda
    (el runtime conserva entonces la voz configurada).
    """
    want = voice_id.lower().replace("_", "-")
    candidates = sorted((root / "voices").rglob("*.onnx")) \
        if (root / "voices").exists() else []
    for p in candidates:
        stem = p.stem.lower().replace("_", "-")
        if stem == want or want in stem or stem in want:
            return p.relative_to(root).as_posix()
    return None


# Estados que entiende el renderer de caras actual (mira/ui.py).
_FACE_STATES = ("idle", "listening", "thinking", "speaking", "error",
                "capturing", "warmup")


def _extract_rich_components(files: dict[str, bytes], manifest: dict,
                             root: Path) -> dict:
    """Extrae voice/ y face/ a data/packages/<id>/ y describe qué se pudo mapear.

    Devuelve los campos `voice`, `face` y `tools` del registro de instalación,
    que la política (`policy.py`) aplica al arrancar el runtime.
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
        # compatible = trae carpetas de estado con PNG (face/<estado>/*.png o
        # face/face2d/<estado>/*.png), que es lo que el renderer actual carga.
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
    """Instala un `.mira` evaluado: escribe la persona, registra y (opc.) activa.

    - `root` = raíz del proyecto (default: la de config.py). Inyectable en tests.
    - `granted` = permisos que el usuario consintió (los `auto` se añaden solos).
    - Actualiza `llm.core_model` SOLO si activa y el modelo ya está en Ollama
      (un core_model sin descargar rompería a Mira al arrancar).
    """
    from .container import _parse_json  # reutiliza el parser con errores claros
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

    # Registro de instalación (permisos otorgados/denegados incluidos).
    # Vive en ~/.mira/installed.json; migra lo que hubiera en data/ del repo.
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
