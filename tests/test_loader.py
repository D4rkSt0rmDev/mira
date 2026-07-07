"""Tests for the loader (Task 4): hardware, model resolution, permissions, installation."""
import json
import zipfile
from pathlib import Path

import pytest

from mira.pkg import container, fs, loader, signing
from mira.pkg.container import PackageError
from mira.persona import Persona

JETSON = {"name": "Jetson Orin Nano", "unified_memory_gb": 8.0,
          "gpu": True, "tier": "entry"}
DGX = {"name": "DGX Spark", "unified_memory_gb": 128.0,
       "gpu": True, "tier": "pro"}
NOGPU = {"name": "mini-pc", "unified_memory_gb": 16.0,
         "gpu": False, "tier": "entry"}

MANIFEST = {
    "spec_version": "0.1",
    "id": "com.test.nova",
    "name": "Nova",
    "version": "1.0.0",
    "model": {"preferred": "qwen3:8b",
              "fallbacks": ["qwen3:3b", "llama3.2:1b"],
              "min_context": 4096},
    "requirements": {"min_unified_memory_gb": 8, "gpu_required": True,
                     "tier_min": "entry"},
    "permissions": ["audio.record", "spotify.control"],
}


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("MIRA_HOME", str(tmp_path / "mira_home"))


@pytest.fixture()
def pkg(tmp_path):
    src = tmp_path / "nova"
    (src / "persona").mkdir(parents=True)
    (src / "manifest.json").write_text(json.dumps(MANIFEST))
    (src / "persona" / "system_prompt.md").write_text(
        "Eres Nova, serena y enfocada. Ayudas a {user} a concentrarse.")
    (src / "persona" / "personality.json").write_text(json.dumps(
        {"traits": {"warmth": 0.7, "playfulness": 0.5}}))
    return container.pack(src, tmp_path / "nova.mira")


def make_pkg(tmp_path, name, **manifest_overrides):
    m = {**MANIFEST, "id": f"com.test.{name}", **manifest_overrides}
    src = tmp_path / name
    src.mkdir()
    (src / "manifest.json").write_text(json.dumps(m))
    return container.pack(src, tmp_path / f"{name}.mira")


# ---------- model resolution (validation criteria from spec §6) ----------

def test_same_package_resolves_by_hardware(pkg):
    assert loader.resolve_model(MANIFEST, JETSON)["model"] == "qwen3:3b"
    assert loader.resolve_model(MANIFEST, DGX)["model"] == "qwen3:8b"


def test_needs_pull_flag(pkg):
    r = loader.resolve_model(MANIFEST, JETSON, installed=["llama3.2:1b"])
    assert r["model"] == "qwen3:3b" and r["needs_pull"]
    r = loader.resolve_model(MANIFEST, JETSON, installed=["qwen3:3b"])
    assert not r["needs_pull"]


def test_no_model_fits(tmp_path):
    m = {**MANIFEST, "model": {"preferred": "qwen3:32b", "fallbacks": ["qwen3:14b"]}}
    assert loader.resolve_model(m, JETSON)["model"] is None


# ---------- requirements (milestone: rejects what's unsupported, loads what's not) ----------

def test_requirements_checks():
    assert loader.check_requirements(MANIFEST, JETSON) == []
    # memoria nominal vs usable: una Jetson "de 8" reporta ~7.4 y debe pasar
    usable = {**JETSON, "unified_memory_gb": 7.4}
    assert loader.check_requirements(MANIFEST, usable) == []
    pro = {**MANIFEST, "requirements": {**MANIFEST["requirements"], "tier_min": "pro"}}
    assert any("pro" in p for p in loader.check_requirements(pro, JETSON))
    big = {**MANIFEST, "requirements": {"min_unified_memory_gb": 32}}
    assert any("32" in p for p in loader.check_requirements(big, JETSON))
    assert any("GPU" in p for p in loader.check_requirements(MANIFEST, NOGPU))


def test_evaluate_loads_supported_and_blocks_unsupported(pkg, tmp_path):
    ev = loader.evaluate_package(pkg, hw=JETSON)
    assert ev["loadable"] and ev["model"]["model"] == "qwen3:3b"

    pro_pkg = make_pkg(tmp_path, "propack",
                       requirements={"tier_min": "pro",
                                     "min_unified_memory_gb": 64})
    ev = loader.evaluate_package(pro_pkg, hw=JETSON)
    assert not ev["loadable"] and "unsupported hardware" in ev["blocked_reason"]
    assert loader.evaluate_package(pro_pkg, hw=DGX)["loadable"]


def test_evaluate_blocks_tampered(pkg):
    files = container.load_files(pkg)
    files["manifest.json"] = files["manifest.json"].replace(b"Nova", b"Mala")
    with zipfile.ZipFile(pkg, "w") as z:
        for n, b in files.items():
            z.writestr(n, b)
    ev = loader.evaluate_package(pkg, hw=JETSON)
    assert not ev["loadable"] and "rejected" in ev["blocked_reason"]


# ---------- permissions ----------

def test_consents_by_trust_level(pkg):
    e = signing.keygen("Proyecto", official=True)
    signing.sign_package(pkg, e["key_id"])
    ev = loader.evaluate_package(pkg, hw=JETSON)
    assert ev["trust"]["level"] == "official"
    # official: solo lo sensible pide opt-in; el resto queda pre-aprobado
    assert ev["consents"] == {"ask": ["audio.record"], "auto": ["spotify.control"]}

    c = loader.required_consents(MANIFEST, "community")
    assert c["ask"] == ["audio.record", "spotify.control"] and c["auto"] == []


# ---------- installation ----------

@pytest.fixture()
def root(tmp_path):
    r = tmp_path / "proyecto"
    r.mkdir()
    (r / "config.json").write_text(json.dumps(
        {"persona": "companera", "user_name": "Ana",
         "llm": {"core_model": "llama3.2:1b", "num_ctx": 2048}}))
    return r


def test_install_without_activate(pkg, root):
    r = loader.install_package(pkg, granted=["audio.record"], root=root,
                               hw=JETSON, installed_models=["qwen3:3b"])
    overlay = json.loads((root / "personas" / "com_test_nova.json").read_text())
    assert "Ana" in overlay["character_block"]          # {user} sustituido
    assert overlay["traits"] == {"warmth": 0.7, "playfulness": 0.5}
    assert overlay["_package"]["id"] == "com.test.nova"

    # paquete sin firmar = community: nada se pre-aprueba, solo lo consentido
    reg = json.loads(fs.registry_path().read_text())
    assert reg["com.test.nova"]["permissions_granted"] == ["audio.record"]
    assert reg["com.test.nova"]["permissions_denied"] == ["spotify.control"]

    # sin --activate, config.json queda intacto
    cfg = json.loads((root / "config.json").read_text())
    assert cfg["persona"] == "companera" and not r["activated"]

    # la persona instalada carga con el sistema de personas real del runtime
    p = Persona.load(root / "personas", "com_test_nova",
                     agent_name="Mira", user_name="Ana")
    assert "Nova" in p.character_block and p.traits["warmth"] == 0.7


def test_install_with_activate_sets_model(pkg, root):
    r = loader.install_package(pkg, granted=["audio.record"], root=root,
                               hw=JETSON, installed_models=["qwen3:3b"],
                               activate=True)
    cfg = json.loads((root / "config.json").read_text())
    assert cfg["persona"] == "com_test_nova"
    assert cfg["llm"]["core_model"] == "qwen3:3b" and r["model_set"]
    assert cfg["llm"]["num_ctx"] == 4096                # subido a min_context


def test_install_activate_keeps_model_if_needs_pull(pkg, root):
    r = loader.install_package(pkg, granted=[], root=root,
                               hw=JETSON, installed_models=["llama3.2:1b"],
                               activate=True)
    cfg = json.loads((root / "config.json").read_text())
    # activa la persona pero NO apunta a un modelo sin descargar
    assert cfg["persona"] == "com_test_nova"
    assert cfg["llm"]["core_model"] == "llama3.2:1b" and not r["model_set"]
    assert r["denied"] == ["audio.record", "spotify.control"]


def test_install_blocked_raises(root, tmp_path):
    pro_pkg = make_pkg(tmp_path, "propack", requirements={"tier_min": "pro"})
    with pytest.raises(PackageError, match="unsupported"):
        loader.install_package(pro_pkg, granted=[], root=root, hw=JETSON)
