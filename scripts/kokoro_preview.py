#!/usr/bin/env python3
"""Generates one sample WAV per Kokoro voice so you can audition them.

Usage:  python scripts/kokoro_preview.py [voice1 voice2 ...]
        (with no arguments, previews all English female voices)
"""
import sys
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "voices" / "en" / "kokoro_samples"
SAMPLE = "Hi! I'm Mira. Do you want to play with me? I can sing and tell you things!"

FEMALE_VOICES = [
    "af_alloy", "af_aoede", "af_bella", "af_heart", "af_jessica",
    "af_kore", "af_nicole", "af_nova", "af_river", "af_sarah", "af_sky",
]


def main() -> int:
    from kokoro_onnx import Kokoro

    voices = sys.argv[1:] or FEMALE_VOICES
    OUT.mkdir(parents=True, exist_ok=True)
    print("Loading Kokoro model...")
    k = Kokoro(str(ROOT / "models" / "kokoro" / "kokoro-v1.0.onnx"),
               str(ROOT / "models" / "kokoro" / "voices-v1.0.bin"))
    for v in voices:
        try:
            samples, sr = k.create(SAMPLE, voice=v, speed=1.0, lang="en-us")
        except Exception as e:
            print(f"  {v}: FAILED ({e})")
            continue
        pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype(np.int16)
        out_path = OUT / f"{v}.wav"
        with wave.open(str(out_path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(sr)
            w.writeframes(pcm.tobytes())
        print(f"  {v} -> {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
