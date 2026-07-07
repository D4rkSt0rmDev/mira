"""Tests de la Tarea 5: componentes ricos (voz/face/tools) y política en runtime."""
import json
from pathlib import Path

import pytest

from mira.pkg import container, fs, loader
from mira.pkg.policy import apply_policy

MANIFEST = {
    "spec_version": "0.1",
    "id": "com.test.rica",
    "name": "Rica",
    "version": "1.0.0",
    "model": {"preferred": "llama3.2:1b"},
    "permissions": ["audio.record", "camera.read", "spotify.control", "network"],
}
JETSON = {"name": "jetson", "unified_memory_gb": 8.0, "gpu": True, "tier": "entry"}

BASE_CFG = {
    "persona": "com_test_rica",
    "perception": {"audio_enabled": True, "camera_enabled": True},
    "music": {"enabled": True},
    "tools": {"web_search_enabled": True},
    "voice": {"voice_model": "voices/original.onnx"},
    "ui": {"faces_enabled": False, "faces_dir": "assets/faces"},
    "safety": {"allowlist_tools": [
        "web_search", "capture_frame", "detect_objects", "describe_scene",
        "speak", "play_music", "pause_music", "next_music", "volume"]},
}


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("MIRA_HOME", str(tmp_path / "mira_home"))


@pytest.fixture()
def root(tmp_path):
    r = tmp_path / "proyecto"
    (r / "voices" / "es").mkdir(parents=True)
    (r / "voices" / "es" / "es-hikari.onnx").write_bytes(b"fake-onnx")
    (r / "config.json").write_text(json.dumps({"user_name": "Ana"}))
    return r


def make_rich_pkg(tmp_path, with_face_states=False):
    src = tmp_path / "rica"
    (src / "persona").mkdir(parents=True)
    (src / "voice").mkdir()
    (src / "tools").mkdir()
    (src / "manifest.json").write_text(json.dumps(MANIFEST))
    (src / "persona" / "system_prompt.md").write_text("Eres Rica.")
    (src / "voice" / "voice.json").write_text(json.dumps(
        {"engine": "piper", "voice_id": "es_ES-hikari", "speed": 0.9}))
    (src / "tools" / "tools.json").write_text(json.dumps({"tools": [
        {"id": "spotify.control", "permission": "spotify.control", "enabled": True},
        {"id": "network", "permission": "network", "enabled": False}]}))
    if with_face_states:
        d = src / "face" / "face2d" / "idle"
        d.mkdir(parents=True)
        (d / "f0.png").write_bytes(b"png")
    else:
        d = src / "face" / "clips"
        d.mkdir(parents=True)
        (d / "idle.mp4").write_bytes(b"h265")
    return container.pack(src, tmp_path / "rica.mira")


def install(pkg, root, granted):
    return loader.install_package(pkg, granted=granted, root=root, hw=JETSON,
                                  installed_models=["llama3.2:1b"])


# ---------- extracción y resolución ----------

def test_resolve_voice_matches_and_misses(root):
    assert loader.resolve_voice("es_ES-hikari", root) == "voices/es/es-hikari.onnx"
    assert loader.resolve_voice("es-hikari", root) == "voices/es/es-hikari.onnx"
    assert loader.resolve_voice("en_US-lessac", root) is None


def test_install_extracts_and_registers_rich(tmp_path, root):
    pkg = make_rich_pkg(tmp_path)
    r = install(pkg, root, granted=["audio.record", "spotify.control"])
    assert (fs.packages_dir() / "com.test.rica" /
            "voice" / "voice.json").exists()
    assert r["voice"]["model"] == "voices/es/es-hikari.onnx"
    assert r["face"]["present"] and not r["face"]["compatible"]
    assert r["tools"] == {"spotify.control": True, "network": False}
    reg = fs.read_registry()
    assert reg["com.test.rica"]["voice"]["speed"] == 0.9


def test_face_with_state_pngs_is_compatible(tmp_path, root):
    pkg = make_rich_pkg(tmp_path, with_face_states=True)
    r = install(pkg, root, granted=[])
    assert r["face"]["compatible"]
    assert r["face"]["dir"] == \
        (fs.packages_dir() / "com.test.rica" / "face" / "face2d").as_posix()


# ---------- política en el runtime ----------

def test_policy_enforces_denied_permissions(tmp_path, root):
    pkg = make_rich_pkg(tmp_path)
    # community sin firma: todo pide opt-in; solo se concede spotify.control
    install(pkg, root, granted=["spotify.control"])
    cfg = json.loads(json.dumps(BASE_CFG))
    notes = apply_policy(cfg, root)

    assert cfg["perception"]["audio_enabled"] is False      # audio.record denegado
    assert cfg["perception"]["camera_enabled"] is False     # camera.read denegado
    assert cfg["tools"]["web_search_enabled"] is False      # network denegado
    assert cfg["music"]["enabled"] is True                  # concedido
    allow = cfg["safety"]["allowlist_tools"]
    assert "web_search" not in allow and "capture_frame" not in allow
    assert "play_music" in allow and "speak" in allow
    assert any("denegado" in n for n in notes)


def test_policy_applies_voice_and_ignores_incompatible_face(tmp_path, root):
    pkg = make_rich_pkg(tmp_path)
    install(pkg, root, granted=["audio.record", "camera.read",
                                "spotify.control", "network"])
    cfg = json.loads(json.dumps(BASE_CFG))
    notes = apply_policy(cfg, root)
    assert cfg["voice"]["voice_model"] == "voices/es/es-hikari.onnx"
    assert cfg["voice"]["length_scale"] == round(1 / 0.9, 3)
    assert cfg["ui"]["faces_dir"] == "assets/faces"          # cara no compatible
    assert any("clips/visemes" in n for n in notes)
    # todo concedido: nada se apaga
    assert cfg["perception"]["audio_enabled"] and cfg["music"]["enabled"]
    # pero tools.json trae network deshabilitada -> web_search fuera igualmente
    assert "web_search" not in cfg["safety"]["allowlist_tools"]


def test_policy_uses_compatible_face(tmp_path, root):
    pkg = make_rich_pkg(tmp_path, with_face_states=True)
    install(pkg, root, granted=["audio.record", "camera.read",
                                "spotify.control", "network"])
    cfg = json.loads(json.dumps(BASE_CFG))
    apply_policy(cfg, root)
    assert cfg["ui"]["faces_dir"] == \
        (fs.packages_dir() / "com.test.rica" / "face" / "face2d").as_posix()


def test_policy_noop_for_local_persona(tmp_path, root):
    pkg = make_rich_pkg(tmp_path)
    install(pkg, root, granted=[])
    cfg = json.loads(json.dumps(BASE_CFG))
    cfg["persona"] = "companera"                             # persona local
    (root / "personas" / "companera.json").write_text("{}")
    assert apply_policy(cfg, root) == []
    assert cfg == {**BASE_CFG, "persona": "companera"}       # intacta
