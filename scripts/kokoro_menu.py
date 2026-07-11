#!/usr/bin/env python3
"""Interactive menu to listen to and choose Mira's ENGLISH voice (Kokoro).

Lists every voice inside the Kokoro model (54: American/British/Japanese/...
female and male), synthesizes a sample sentence on demand and plays it
through the USB speaker. Extras over choose_voice.py (the Piper menu):

  - pitch: raise/lower the voice in cents (100 = 1 semitone) — cuteness knob
  - blend: mix two or more voices with weights ("af_heart:0.5+jf_alpha:0.5")
  - speed: Kokoro's own speaking-rate knob

On save it writes voice.voice_model_en (name or blend spec), voice
.kokoro_pitch and voice.kokoro_speed to config.json. Restart Mira to apply.

Usage:  venv/bin/python scripts/kokoro_menu.py
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config.json"
SAMPLE = ("Hey Phoebe! I missed you so much today. "
          "Wanna listen to some music together?")

GROUPS = [
    ("af_", "American female"), ("am_", "American male"),
    ("bf_", "British female"), ("bm_", "British male"),
    ("jf_", "Japanese female (anime accent in English)"), ("jm_", "Japanese male"),
    ("zf_", "Chinese female"), ("zm_", "Chinese male"),
    ("ef_", "Spanish female"), ("em_", "Spanish male"),
    ("ff_", "French female"), ("hf_", "Hindi female"), ("hm_", "Hindi male"),
    ("if_", "Italian female"), ("im_", "Italian male"),
    ("pf_", "Portuguese female"), ("pm_", "Portuguese male"),
]


def load_cfg() -> dict:
    return json.loads(CONFIG.read_text(encoding="utf-8"))


def save_choice(spec: str, pitch: int, speed: float) -> None:
    cfg = load_cfg()
    v = cfg.setdefault("voice", {})
    v["voice_model_en"] = spec
    v["kokoro_pitch"] = pitch
    v["kokoro_speed"] = speed
    tmp = CONFIG.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n")
    tmp.rename(CONFIG)
    print(f"\n✔ saved: voice_model_en={spec!r}, pitch={pitch}, speed={speed}")
    print("  Restart Mira to hear it: systemctl --user restart mira.service")


class Player:
    def __init__(self):
        cfg = load_cfg()["voice"]
        from kokoro_onnx import Kokoro   # slow import: only once
        print("loading Kokoro model...")
        model = str(ROOT / cfg.get("kokoro_model",
                                   "models/kokoro/kokoro-v1.0.onnx"))
        voices = str(ROOT / cfg.get("kokoro_voices",
                                    "models/kokoro/voices-v1.0.bin"))
        # Follows config's kokoro_provider (default cpu): on this unified-
        # memory board the iGPU belongs to Ollama — browsing voices on the
        # GPU while Mira runs would crowd the LLM out (10-jul incident).
        self.k = None
        if cfg.get("kokoro_provider", "cpu") == "cuda":
            try:
                import onnxruntime as ort
                if "CUDAExecutionProvider" in ort.get_available_providers():
                    ort.set_default_logger_severity(3)
                    so = ort.SessionOptions()
                    so.log_severity_level = 3
                    sess = ort.InferenceSession(
                        model, so,
                        providers=["CUDAExecutionProvider", "CPUExecutionProvider"])
                    if sess.get_providers()[0] == "CUDAExecutionProvider":
                        self.k = Kokoro.from_session(sess, voices)
                        print("(running on the Orin iGPU)")
            except Exception:
                pass
        if self.k is None:
            import onnxruntime as ort
            ort.set_default_logger_severity(3)
            so = ort.SessionOptions()
            so.log_severity_level = 3
            so.intra_op_num_threads = 4
            sess = ort.InferenceSession(model, so,
                                        providers=["CPUExecutionProvider"])
            self.k = Kokoro.from_session(sess, voices)
        self.sink = cfg.get("output_sink") or None
        self.vol = int(cfg.get("tts_volume", 78))
        self.sox = shutil.which("sox")

    def voices(self) -> list[str]:
        return sorted(self.k.get_voices())

    def style(self, spec: str):
        if "+" not in spec:
            return spec
        parts = []
        for item in spec.split("+"):
            name, _, w = item.strip().partition(":")
            parts.append((name.strip(), float(w) if w else 1.0))
        total = sum(w for _, w in parts) or 1.0
        return sum(self.k.get_voice_style(n) * (w / total) for n, w in parts)

    def play(self, spec: str, pitch: int, speed: float,
             text: str = SAMPLE) -> None:
        import numpy as np
        try:
            samples, sr = self.k.create(text, voice=self.style(spec),
                                        speed=speed, lang="en-us")
        except Exception as e:
            print(f"  synth error: {e}")
            return
        pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype("int16").tobytes()
        if pitch and self.sox:
            fmt = ["-t", "raw", "-r", str(sr), "-e", "signed", "-b", "16",
                   "-c", "1"]
            p = subprocess.run([self.sox, *fmt, "-", *fmt, "-",
                                "pitch", str(pitch)],
                               input=pcm, capture_output=True)
            if p.returncode == 0 and p.stdout:
                pcm = p.stdout
        cmd = ["paplay", "--raw", f"--rate={sr}", "--format=s16le",
               "--channels=1", f"--volume={int(65536 * self.vol / 100)}"]
        if self.sink:
            cmd.append(f"--device={self.sink}")
        subprocess.run(cmd, input=pcm)


def group_of(name: str) -> str:
    for prefix, label in GROUPS:
        if name.startswith(prefix):
            return label
    return "other"


def main() -> None:
    player = Player()
    names = player.voices()
    cfg_v = load_cfg()["voice"]
    spec = cfg_v.get("voice_model_en", "af_bella")
    pitch = int(cfg_v.get("kokoro_pitch", 0) or 0)
    speed = float(cfg_v.get("kokoro_speed", 1.0) or 1.0)

    print(f"\n{len(names)} voices in the Kokoro model. Commands:")
    print("  <number>      listen to that voice")
    print("  p <cents>     set pitch (e.g. p 200 = +2 semitones; p 0 = off)")
    print("  s <speed>     set speed (0.8 slower … 1.3 faster)")
    print("  b <spec>      blend, e.g. b af_heart:0.5+jf_alpha:0.5")
    print("  t <text>      change the sample sentence")
    print("  r             replay current selection")
    print("  save          write the current selection to config.json")
    print("  q             quit without saving\n")

    last_group = ""
    for i, n in enumerate(names, 1):
        g = group_of(n)
        if g != last_group:
            print(f"\n── {g} ──")
            last_group = g
        mark = " ←" if n == spec else ""
        print(f"  {i:2d}. {n}{mark}")

    text = SAMPLE
    while True:
        try:
            raw = input(f"\n[{spec} · pitch {pitch} · speed {speed}] > ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if not raw:
            continue
        if raw == "q":
            return
        if raw == "save":
            save_choice(spec, pitch, speed)
            return
        if raw == "r":
            player.play(spec, pitch, speed, text)
            continue
        cmd, _, arg = raw.partition(" ")
        if cmd == "p" and arg.lstrip("-").isdigit():
            pitch = int(arg)
        elif cmd == "s":
            try:
                speed = float(arg)
            except ValueError:
                print("  speed must be a number");  continue
        elif cmd == "b" and arg:
            bad = [it.partition(":")[0].strip() for it in arg.split("+")
                   if it.partition(":")[0].strip() not in names]
            if bad:
                print(f"  unknown voice(s): {', '.join(bad)}");  continue
            spec = arg.replace(" ", "")
        elif cmd == "t" and arg:
            text = arg
            print("  new sample text set")
            continue
        elif raw.isdigit() and 1 <= int(raw) <= len(names):
            spec = names[int(raw) - 1]
        else:
            print("  ?");  continue
        player.play(spec, pitch, speed, text)


if __name__ == "__main__":
    main()
