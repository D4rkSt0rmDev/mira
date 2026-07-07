#!/usr/bin/env python3
"""Interactive menu to listen to and choose Mira's voice (Piper).

Lists the voices in voices/ (and voices/es/, voices/en/), synthesizes a sample sentence
with each one and plays it through the USB speaker. On choosing, saves the
voice to config.json (voice.voice_model).

Usage:  python scripts/choose_voice.py     (or  ./voice.sh)
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config.json"
SAMPLE = "¡Hola! Soy Mira. ¿Quieres jugar conmigo? ¡Puedo cantar y contarte cosas!"
SAMPLE_EN = "Hi! I'm Mira. Do you want to play with me? I can sing and tell you things!"


def voice_lang(voice: Path) -> str:
    try:
        meta = json.loads(voice.with_suffix(".onnx.json").read_text())
        return meta.get("language", {}).get("code", "es")[:2]
    except Exception:
        return "es"


def load_cfg() -> dict:
    return json.loads(CONFIG.read_text(encoding="utf-8"))


def find_voices() -> list[Path]:
    voices: list[Path] = []
    for d in (ROOT / "voices", ROOT / "voices" / "es", ROOT / "voices" / "en"):
        if d.exists():
            voices += sorted(d.glob("*.onnx"))
    # unique by name, with .onnx.json present
    seen, out = set(), []
    for v in voices:
        if v.name in seen:
            continue
        if not (v.with_suffix(".onnx.json").exists()):
            continue
        seen.add(v.name)
        out.append(v)
    return out


def piper_bin(cfg) -> Path:
    return ROOT / cfg["voice"].get("piper_bin", "piper/piper")


def play(voice: Path, cfg) -> None:
    pbin = piper_bin(cfg)
    sink = cfg["voice"].get("output_sink") or None
    rate = cfg["voice"].get("piper_rate", 22050)
    sample = SAMPLE_EN if voice_lang(voice) == "en" else SAMPLE
    os.environ.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    paplay = shutil.which("paplay")
    try:
        piper = subprocess.Popen(
            [str(pbin), "--model", str(voice), "--output-raw"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        if paplay:
            cmd = [paplay, "--raw", f"--rate={rate}", "--format=s16le", "--channels=1"]
            if sink:
                cmd.append(f"--device={sink}")
            play = subprocess.Popen(cmd, stdin=piper.stdout, stderr=subprocess.DEVNULL)
            piper.stdout.close()
            piper.stdin.write(sample.encode() + b"\n")
            piper.stdin.close()
            play.wait()
        else:
            aplay = subprocess.Popen(["aplay", "-r", str(rate), "-f", "S16_LE",
                                      "-c", "1", "-q", "-"],
                                     stdin=piper.stdout, stderr=subprocess.DEVNULL)
            piper.stdout.close()
            piper.stdin.write(sample.encode() + b"\n")
            piper.stdin.close()
            aplay.wait()
    except Exception as e:
        print(f"  (couldn't play: {e})")


def save_choice(voice: Path, cfg) -> None:
    rel = os.path.relpath(voice, ROOT)
    key = "voice_model_en" if voice_lang(voice) == "en" else "voice_model"
    cfg["voice"][key] = rel
    CONFIG.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\n✅ Voice chosen: {voice.stem}  ->  saved to config.json (voice.{key})")
    if key == "voice_model_en":
        print("   Used when \"language\": \"en\" in config.json.")
    print("   Restart Mira to apply it:  systemctl --user restart mira.service")


def main() -> int:
    cfg = load_cfg()
    voices = find_voices()
    if not voices:
        print("No voices in voices/. Run the extraction first.")
        return 1
    current = cfg["voice"].get("voice_model", "")
    print("\n" + "=" * 56)
    print("   🎙  MIRA VOICE MENU")
    print("=" * 56)
    for i, v in enumerate(voices, 1):
        mark = "  <- current" if v.name in current else ""
        print(f"  {i:2}. {v.stem}{mark}")
    print("\nCommands:  <number> listen · e<number> choose · a listen to all · q quit")
    print("E.g.:  7  (listen to 7)   ·   e7  (choose 7)\n")

    while True:
        try:
            cmd = input("voice> ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if cmd in ("q", "quit", ""):
            return 0
        if cmd == "a":
            for v in voices:
                print(f"  ▶ {v.stem}")
                play(v, cfg)
            continue
        choose = cmd.startswith("e")
        num = cmd[1:] if choose else cmd
        if not num.isdigit():
            print("  (use a number, or e<number> to choose)")
            continue
        idx = int(num) - 1
        if not (0 <= idx < len(voices)):
            print("  (number out of range)")
            continue
        v = voices[idx]
        if choose:
            save_choice(v, cfg)
            return 0
        print(f"  ▶ listening to: {v.stem}")
        play(v, cfg)


if __name__ == "__main__":
    sys.exit(main())
