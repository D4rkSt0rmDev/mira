"""Audio: listening (ASR) and speaking (TTS) — blueprint §4.2.

  - TTS : Piper (local binary, low latency) -> gives Mira her voice.
  - ASR : faster-whisper (CTranslate2/GPU) if available; else whisper.cpp; else off.
  - Wake word: openwakeword (onnx), optional.

Everything degrades gracefully: without a mic/speaker, `Voice.say()` just prints
and `Ear` stays inactive, but the agent keeps running its autonomous loop.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
import time
import wave
from collections import deque
from pathlib import Path

import numpy as np

try:
    import sounddevice as sd
except Exception:
    sd = None

try:
    import scipy.signal as _sps
except Exception:
    _sps = None


class Voice:
    """Speech synthesis with Piper. Plays through PulseAudio to a specific sink
    (the USB PnP Audio Device by default); falls back to sounddevice and to text.

    On Jetson desktop, PulseAudio/PipeWire own the ALSA cards, so direct hw
    access gives "resource busy". That's why we route through `paplay`.
    """

    def __init__(self, cfg):
        from .config import resolve
        self.cfg = cfg
        self.enabled = cfg.get("tts_enabled", True)
        self.piper_bin = resolve(cfg.get("piper_bin", "piper/piper"))
        # Per-language voice: with language != "es", voice_model_<lang>
        # (e.g. voice_model_en) wins if configured; otherwise the usual voice
        # speaks whatever language the text comes in.
        self.lang = cfg.get("language", "es")
        # Per-language engine: "piper" (default, used for es) or "kokoro"
        # (higher quality/variety, English-only for now — see kokoro_voice).
        self.engine = ((cfg.get(f"tts_engine_{self.lang}") if self.lang != "es"
                        else None) or cfg.get("tts_engine", "piper"))
        model_cfg = (cfg.get(f"voice_model_{self.lang}") if self.lang != "es"
                     else None) or cfg.get("voice_model", "")
        model = resolve(model_cfg)
        fallback = resolve(cfg.get("voice_fallback", ""))
        self.model = model if Path(model).exists() else (
            fallback if Path(fallback).exists() else None)
        self.rate = cfg.get("piper_rate", 22050)
        # >1.0 = slower, <1.0 = faster (set by a .mira package's voice.json via
        # the policy; 0/None = the model's default speed).
        self.length_scale = float(cfg.get("length_scale", 0) or 0)
        self.tts_volume = int(cfg.get("tts_volume", 100))  # 0-100, her voice volume
        # PulseAudio sink for output (None -> default sink).
        self.sink = cfg.get("output_sink", None) or None
        # Lip-sync timing: paplay plays with this buffer (ms) and the RMS
        # emission to the avatar is delayed by the same amount — the mouth
        # moves when the sound COMES OUT of the speaker, not when it's written
        # to the buffer.
        self.mouth_delay_ms = int(cfg.get("avatar_mouth_delay_ms", 120))
        # Set while Mira is speaking, so the ear doesn't pick up her own voice.
        self.speaking = threading.Event()
        self._lock = threading.Lock()
        self._paplay = shutil.which("paplay")
        os.environ.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
        self._kokoro = None
        self._synth_cache: dict[str, tuple[bytes, int]] = {}
        if self.engine == "kokoro":
            # model_cfg here is a Kokoro voice NAME (e.g. "af_bella"), not a
            # file path — Kokoro's voices are embeddings inside one shared
            # model, unlike Piper's one-file-per-voice models. Blends are
            # allowed: "af_heart:0.5+jf_alpha:0.5" (weights optional).
            self.kokoro_voice = model_cfg or "af_bella"
            self.kokoro_speed = float(cfg.get("kokoro_speed", 1.0) or 1.0)
            # Pitch shift in cents (100 = one semitone up); needs sox.
            self.kokoro_pitch = int(cfg.get("kokoro_pitch", 0) or 0)
            have_tts = self._init_kokoro(cfg, resolve)
        else:
            have_tts = Path(self.piper_bin).exists() and self.model is not None
        self.ok = self.enabled and have_tts and (
            self._paplay is not None or sd is not None)
        if self.enabled and not self.ok:
            print(f"[VOICE] {self.engine}/output not available; voice in text mode",
                  flush=True)
        elif self.ok:
            via = f"paplay->{self.sink or 'default sink'}" if self._paplay \
                else "sounddevice"
            print(f"[VOICE] TTS active, {self.engine} ({via})", flush=True)

    def _init_kokoro(self, cfg, resolve) -> bool:
        """Loads the Kokoro-82M ONNX model on CPU (fp16 file: ~20% faster
        than fp32 there, same audible quality). RTF ≈ 0.7 is below realtime,
        so the speak_streaming pipeline hides everything but the first
        sentence.

        `kokoro_provider: "cuda"` opts into the iGPU (RTF ≈ 0.2) — but on
        this 8GB UNIFIED-memory board the ~1GB it takes comes straight out
        of Ollama's budget and pushed the LLM half onto the CPU (2026-07-10
        saturation incident). The GPU belongs to the LLM; leave this "cpu"
        unless the memory math changes."""
        model_path = resolve(cfg.get("kokoro_model", "models/kokoro/kokoro-v1.0.onnx"))
        voices_path = resolve(cfg.get("kokoro_voices", "models/kokoro/voices-v1.0.bin"))
        if not (Path(model_path).exists() and Path(voices_path).exists()):
            return False
        try:
            self._kokoro = (self._kokoro_cuda(model_path, voices_path)
                            if cfg.get("kokoro_provider", "cpu") == "cuda"
                            else None)
            if self._kokoro is None:
                self._kokoro = self._kokoro_cpu(model_path, voices_path)
            self._kokoro_style = self._parse_voice_spec(self.kokoro_voice)
            # One tiny synth now: pays kernel/thread-pool warmup during
            # startup instead of on the first real greeting.
            self._kokoro.create("Hi.", voice=self._kokoro_style,
                                speed=self.kokoro_speed, lang="en-us")
            return True
        except Exception as e:
            print(f"[VOICE] Kokoro load failed: {e}", flush=True)
            return False

    def _kokoro_cpu(self, model_path: str, voices_path: str):
        """CPU session capped at 4 threads: t4 ≈ t6 for this model, and the
        two spare cores keep the ASR/agent responsive while she speaks."""
        import onnxruntime as ort
        from kokoro_onnx import Kokoro
        ort.set_default_logger_severity(3)   # scatter-nd warning is benign
        so = ort.SessionOptions()
        so.log_severity_level = 3
        so.intra_op_num_threads = 4
        sess = ort.InferenceSession(model_path, so,
                                    providers=["CPUExecutionProvider"])
        print("[VOICE] Kokoro on CPU (4 threads)", flush=True)
        return Kokoro.from_session(sess, voices_path)

    def _kokoro_cuda(self, model_path: str, voices_path: str):
        """Kokoro on the iGPU (opt-in), or None if CUDA isn't working. The
        arena is capped so a synthesis burst can't crowd out Ollama."""
        try:
            import onnxruntime as ort
            from kokoro_onnx import Kokoro
            if "CUDAExecutionProvider" not in ort.get_available_providers():
                return None
            ort.set_default_logger_severity(3)
            so = ort.SessionOptions()
            so.log_severity_level = 3
            cuda_opts = {"gpu_mem_limit": 1024 * 1024 * 1024,
                         "arena_extend_strategy": "kSameAsRequested"}
            sess = ort.InferenceSession(
                model_path, so,
                providers=[("CUDAExecutionProvider", cuda_opts),
                           "CPUExecutionProvider"])
            if sess.get_providers()[0] != "CUDAExecutionProvider":
                return None
            print("[VOICE] Kokoro on the Orin iGPU (CUDA)", flush=True)
            return Kokoro.from_session(sess, voices_path)
        except Exception as e:
            print(f"[VOICE] Kokoro CUDA unavailable ({e}); using CPU", flush=True)
            return None

    def _parse_voice_spec(self, spec: str):
        """A plain voice name passes through; "name:w+name:w" builds a blended
        style vector (weights default to equal and are normalized)."""
        if "+" not in spec:
            return spec
        parts = []
        for item in spec.split("+"):
            name, _, w = item.strip().partition(":")
            parts.append((name.strip(), float(w) if w else 1.0))
        total = sum(w for _, w in parts) or 1.0
        style = sum(self._kokoro.get_voice_style(n) * (w / total)
                    for n, w in parts)
        return style

    def say(self, text: str) -> None:
        text = _clean(text)
        if not text or not self.ok:
            return
        with self._lock:
            self.speaking.set()
            try:
                if self.engine == "kokoro":
                    self._say_kokoro(text)
                elif self._paplay is not None:
                    self._say_paplay(text)
                else:
                    self._say_sounddevice(text)
            finally:
                # Small cushion so it doesn't hear the tail of its own audio.
                import time as _t
                _t.sleep(0.3)
                self.speaking.clear()

    def _piper_cmd(self) -> list[str]:
        cmd = [str(self.piper_bin), "--model", str(self.model), "--output-raw"]
        if self.length_scale:
            cmd += ["--length_scale", str(self.length_scale)]
        return cmd

    def _say_paplay(self, text: str) -> None:
        """Piper (raw) -> [chunk pump + RMS for the avatar] -> paplay.

        Instead of connecting piper and paplay directly, Python pumps the PCM
        in 40 ms chunks and computes the energy (RMS) of each one: that feeds
        the VRM avatar's real-time lip-sync. If the avatar isn't running, the
        UDP datagrams are dropped for free.
        """
        from .avatar_client import avatar
        piper = None
        play = None
        try:
            piper = subprocess.Popen(
                self._piper_cmd(),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL)
            # SMALL, known buffer: without --latency-msec PulseAudio can buffer
            # ~2 s → the mouth would run way ahead of the voice.
            latency = max(60, self.mouth_delay_ms)
            cmd = [self._paplay, "--raw", f"--rate={self.rate}",
                   "--format=s16le", "--channels=1",
                   f"--latency-msec={latency}"]
            if 0 < self.tts_volume < 100:
                cmd.append(f"--volume={int(65536 * self.tts_volume / 100)}")
            if self.sink:
                cmd.append(f"--device={self.sink}")
            play = subprocess.Popen(cmd, stdin=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL)
            piper.stdin.write(text.encode() + b"\n")
            piper.stdin.close()
            avatar.speak("start", text)
            chunk_bytes = int(self.rate * 2 * 0.04)      # 40 ms of s16le mono
            # the RMS of the chunk WRITTEN now will actually sound in ~latency:
            # it's queued and emitted with that delay (mouth synced to the ear)
            delay_chunks = max(0, latency // 40)
            fifo: deque[float] = deque()
            while True:
                chunk = piper.stdout.read(chunk_bytes)
                if not chunk:
                    break
                play.stdin.write(chunk)
                pcm = np.frombuffer(chunk, dtype=np.int16).astype(np.float32)
                if pcm.size:
                    rms = float(np.sqrt(np.mean(pcm * pcm))) / 32768.0
                    # Piper outputs the voice at nearly full scale: normalizing
                    # against ~0.28 RMS puts vowels at 0.7-1.0 and shades the rest.
                    fifo.append(min(1.0, (rms / 0.28) ** 0.75))
                if len(fifo) > delay_chunks:
                    avatar.mouth(fifo.popleft())
            play.stdin.close()
            # what's left in the buffer is still playing: drain the queue at
            # the real rate so the mouth follows through to the last syllable
            while fifo:
                avatar.mouth(fifo.popleft())
                time.sleep(0.04)
            play.wait()
        except Exception as e:
            print(f"[VOICE] TTS error (paplay): {e}", flush=True)
        finally:
            avatar.speak("end")
            for p in (play, piper):
                try:
                    if p and p.poll() is None:
                        p.terminate()
                except Exception:
                    pass

    def synth_pcm(self, text: str) -> tuple[bytes, int] | None:
        """Kokoro synthesis only (no playback): returns (s16le pcm, rate) or
        None. Thread-safe against playback, so a caller can synthesize the
        NEXT sentence while the current one is still sounding (speak_streaming
        does exactly that — it's what hides the ~0.8 RTF of this CPU).

        Short texts are cached: canned persona phrases (fillers, wake acks,
        greetings) come out instantly after their first use."""
        if self._kokoro is None:
            return None
        cache_key = text if len(text) <= 80 else None
        if cache_key and cache_key in self._synth_cache:
            return self._synth_cache[cache_key]
        try:
            samples, sr = self._kokoro.create(
                text, voice=self._kokoro_style, speed=self.kokoro_speed,
                lang="en-us")
        except Exception as e:
            print(f"[VOICE] Kokoro synth error: {e}", flush=True)
            return None
        pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype(np.int16).tobytes()
        if self.kokoro_pitch:
            pcm = self._pitch_shift(pcm, sr)
        if cache_key and len(self._synth_cache) < 64:
            self._synth_cache[cache_key] = (pcm, sr)
        return pcm, sr

    def _pitch_shift(self, pcm: bytes, sr: int) -> bytes:
        """Raises/lowers pitch by kokoro_pitch cents without changing tempo
        (sox). On any failure the original audio comes back unmodified."""
        sox = shutil.which("sox")
        if not sox:
            return pcm
        try:
            fmt = ["-t", "raw", "-r", str(sr), "-e", "signed",
                   "-b", "16", "-c", "1"]
            p = subprocess.run([sox, *fmt, "-", *fmt, "-",
                                "pitch", str(self.kokoro_pitch)],
                               input=pcm, capture_output=True, timeout=30)
            return p.stdout if p.returncode == 0 and p.stdout else pcm
        except Exception:
            return pcm

    def prewarm(self, texts: list[str]) -> None:
        """Pre-synthesizes short canned phrases into the cache (call from a
        background thread at startup; a no-op for Piper, which is fast)."""
        if self._kokoro is None:
            return
        for t in texts:
            t = _clean(t)
            if t and len(t) <= 80 and t not in self._synth_cache:
                self.synth_pcm(t)

    def say_pcm(self, audio: tuple[bytes, int], text: str) -> None:
        """Plays already-synthesized audio with the same locking, self-hearing
        guard and avatar lip-sync as say()."""
        if not self.ok:
            return
        with self._lock:
            self.speaking.set()
            try:
                self._play_lipsync(audio[0], audio[1], text)
            finally:
                time.sleep(0.3)
                self.speaking.clear()

    def _say_kokoro(self, text: str) -> None:
        """Kokoro (in-process ONNX) -> [chunk pump + RMS for the avatar] -> paplay."""
        audio = self.synth_pcm(text)
        if audio is not None:
            self._play_lipsync(audio[0], audio[1], text)

    def _play_lipsync(self, pcm: bytes, sr: int, text: str) -> None:
        """PCM -> paplay with the 40 ms chunk pump + RMS for the avatar's
        mouth, same scheme as _say_paplay once the audio exists."""
        from .avatar_client import avatar
        if self._paplay is None:
            self.play_pcm(pcm, sr)   # sounddevice fallback: no lip-sync chunking
            return
        play = None
        try:
            latency = max(60, self.mouth_delay_ms)
            cmd = [self._paplay, "--raw", f"--rate={sr}",
                   "--format=s16le", "--channels=1",
                   f"--latency-msec={latency}"]
            if 0 < self.tts_volume < 100:
                cmd.append(f"--volume={int(65536 * self.tts_volume / 100)}")
            if self.sink:
                cmd.append(f"--device={self.sink}")
            play = subprocess.Popen(cmd, stdin=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL)
            avatar.speak("start", text)
            chunk_bytes = int(sr * 2 * 0.04)      # 40 ms of s16le mono
            delay_chunks = max(0, latency // 40)
            fifo: deque[float] = deque()
            for i in range(0, len(pcm), chunk_bytes):
                chunk = pcm[i:i + chunk_bytes]
                play.stdin.write(chunk)
                arr = np.frombuffer(chunk, dtype=np.int16).astype(np.float32)
                if arr.size:
                    rms = float(np.sqrt(np.mean(arr * arr))) / 32768.0
                    fifo.append(min(1.0, (rms / 0.28) ** 0.75))
                if len(fifo) > delay_chunks:
                    avatar.mouth(fifo.popleft())
            play.stdin.close()
            while fifo:
                avatar.mouth(fifo.popleft())
                time.sleep(0.04)
            play.wait()
        except Exception as e:
            print(f"[VOICE] TTS error (kokoro/paplay): {e}", flush=True)
        finally:
            avatar.speak("end")
            try:
                if play and play.poll() is None:
                    play.terminate()
            except Exception:
                pass

    def play_pcm(self, pcm: bytes, rate: int) -> None:
        """Plays raw int16 mono PCM through the same sink as the voice."""
        if not self.ok and self._paplay is None and sd is None:
            return
        try:
            if self._paplay is not None:
                cmd = [self._paplay, "--raw", f"--rate={rate}",
                       "--format=s16le", "--channels=1"]
                if self.sink:
                    cmd.append(f"--device={self.sink}")
                p = subprocess.Popen(cmd, stdin=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL)
                p.communicate(pcm)
            elif sd is not None:
                import numpy as _np
                with sd.RawOutputStream(samplerate=rate, channels=1,
                                        dtype="int16") as s:
                    s.write(pcm)
        except Exception as e:
            print(f"[VOICE] sound error: {e}", flush=True)

    def chime(self, ready: bool = True) -> None:
        """Pleasant chime: ascending arpeggio = 'ready'."""
        import numpy as np
        sr = 22050
        notes = [523, 659, 784, 1047] if ready else [784, 523]  # C-E-G-C
        audio = np.zeros(0, dtype=np.float32)
        for f in notes:
            t = np.linspace(0, 0.14, int(sr * 0.14), False)
            tone = 0.6 * np.sin(2 * np.pi * f * t)
            env = np.minimum(1.0, np.minimum(t * 40, (0.14 - t) * 40))
            audio = np.concatenate([audio, (tone * env).astype(np.float32)])
        vol = self.tts_volume if 0 < self.tts_volume <= 100 else 100
        pcm = (audio * 32767 * vol / 100).astype("int16").tobytes()
        self.play_pcm(pcm, sr)

    def ding(self) -> None:
        """Instant '¿te escucho?' ack: two quick notes (~0.25s).
        Much faster than synthesizing '¿Sí? Dime.' with Piper."""
        import numpy as np
        sr = 22050
        audio = np.zeros(0, dtype=np.float32)
        for f in (659, 988):                       # E5 -> B5, gentle rise
            t = np.linspace(0, 0.11, int(sr * 0.11), False)
            tone = 0.55 * np.sin(2 * np.pi * f * t)
            env = np.minimum(1.0, np.minimum(t * 60, (0.11 - t) * 60))
            audio = np.concatenate([audio, (tone * env).astype(np.float32)])
        vol = self.tts_volume if 0 < self.tts_volume <= 100 else 100
        pcm = (audio * 32767 * vol / 100).astype("int16").tobytes()
        self.play_pcm(pcm, sr)

    def _say_sounddevice(self, text: str) -> None:
        proc = None
        try:
            proc = subprocess.Popen(
                self._piper_cmd(),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL)
            proc.stdin.write(text.encode() + b"\n")
            proc.stdin.close()
            with sd.RawOutputStream(samplerate=self.rate, channels=1,
                                    dtype="int16", blocksize=2048) as stream:
                while True:
                    data = proc.stdout.read(4096)
                    if not data:
                        break
                    stream.write(data)
        except Exception as e:
            print(f"[VOICE] TTS error (sd): {e}", flush=True)
        finally:
            try:
                if proc and proc.poll() is None:
                    proc.terminate()
            except Exception:
                pass


class Ear:
    """Listening: wake word (openwakeword) + recording + ASR (whisper)."""

    def __init__(self, cfg):
        from .config import resolve
        self.cfg = cfg
        self.enabled = cfg.get("audio_enabled", True)
        self.lang = cfg.get("language", "es")     # ASR transcription language
        self.device = cfg.get("input_device", None)
        # Forces capture to the specific USB mic (Pulse's default source is
        # usually the internal analog input, empty -> "she doesn't hear me").
        src = cfg.get("input_source", None)
        if src:
            os.environ["PULSE_SOURCE"] = src
        self.samplerate = cfg.get("input_sample_rate", None) or 16000
        self.voice_onset = cfg.get("voice_onset_level", 500)
        self.asr_model_name = cfg.get("asr_model", "base")
        self.wakeword_path = resolve(cfg.get("wakeword_model", "assets/wakeword.onnx"))
        self.wake_threshold = cfg.get("wakeword_threshold", 0.5)
        # Activation mode: "asr" (transcription-based hotword, exact phrase),
        # "openwakeword" (onnx model), or "vad" (any voice).
        self.wake_mode = cfg.get("wake_mode", "asr")
        self.wake_phrases = [p.lower() for p in cfg.get("wake_phrases",
                             ["hey mira", "oye mira", "ey mira", "hola mira", "mira"])]
        self.wake_fuzzy = cfg.get("wake_fuzzy_threshold", 0.7)
        # ASR beam for commands: 3 ≈ same accuracy as 5 and somewhat faster.
        self.asr_beam = int(cfg.get("asr_beam", 3))
        # Small model ONLY for detecting the wake word ("mira" is recognized
        # even with tiny): transcribing every bit of ambient noise with `small`
        # ate CPU and added ~1-2s of latency to activation.
        self.wake_asr_name = cfg.get("wake_asr_model", "tiny")
        # Wake debugging: logs every transcribed clip (for tuning).
        self.wake_debug = bool(cfg.get("wake_debug", False))

        self._asr = None
        self._asr_wake = None
        self._asr_kind = "none"
        self._oww = None
        self.ok = self.enabled and sd is not None
        if self.ok:
            self._init_asr()
            self._init_wake_asr()
            if self.wake_mode == "openwakeword":
                self._init_wakeword()

    def _init_asr(self) -> None:
        import os as _os
        threads = _os.cpu_count() or 6
        try:
            from faster_whisper import WhisperModel
            self._asr = WhisperModel(self.asr_model_name, device="cuda",
                                     compute_type="int8_float16")
            self._asr_kind = "faster-whisper-cuda"
            print(f"[EAR] ASR faster-whisper ({self.asr_model_name}) on CUDA",
                  flush=True)
            return
        except Exception as e:
            print(f"[EAR] faster-whisper CUDA not available: {e}", flush=True)
        try:
            from faster_whisper import WhisperModel
            # Optimized CPU: all A78AE threads, int8.
            self._asr = WhisperModel(self.asr_model_name, device="cpu",
                                     compute_type="int8", cpu_threads=threads,
                                     num_workers=1)
            self._asr_kind = "faster-whisper-cpu"
            print(f"[EAR] ASR faster-whisper ({self.asr_model_name}) on CPU "
                  f"({threads} threads)", flush=True)
        except Exception:
            print("[EAR] ASR not available (install faster-whisper)", flush=True)

    def _init_wake_asr(self) -> None:
        """Whisper `tiny` (int8, 3 threads) dedicated to the wake word. If it
        fails or matches the main model, it reuses the main one."""
        if self._asr is None or self.wake_mode != "asr":
            return
        if not self.wake_asr_name or self.wake_asr_name == self.asr_model_name:
            self._asr_wake = self._asr
            return
        try:
            from faster_whisper import WhisperModel
            self._asr_wake = WhisperModel(self.wake_asr_name, device="cpu",
                                          compute_type="int8", cpu_threads=3,
                                          num_workers=1)
            print(f"[EAR] fast wake ASR: {self.wake_asr_name} (CPU, 3 threads)",
                  flush=True)
        except Exception as e:
            print(f"[EAR] wake ASR {self.wake_asr_name} not available ({e}); "
                  "using the main one", flush=True)
            self._asr_wake = self._asr

    def _init_wakeword(self) -> None:
        if not Path(self.wakeword_path).exists():
            return
        try:
            from openwakeword.model import Model
            try:
                self._oww = Model(wakeword_models=[str(self.wakeword_path)],
                                  inference_framework="onnx")
            except TypeError:
                self._oww = Model(wakeword_model_paths=[str(self.wakeword_path)],
                                  inference_framework="onnx")
            print("[EAR] wake word loaded", flush=True)
        except Exception as e:
            print(f"[EAR] wake word not available: {e}", flush=True)

    @property
    def asr_available(self) -> bool:
        return self._asr is not None

    @property
    def wake_available(self) -> bool:
        return self._oww is not None

    @property
    def wake_label(self) -> str:
        if self.wake_mode == "asr":
            return f"hotword ASR: «{self.wake_phrases[0]}»"
        if self.wake_mode == "openwakeword" and self._oww is not None:
            return "openwakeword"
        return "VAD (any voice)"

    @property
    def can_listen(self) -> bool:
        """Whether conversational mode is possible: mic and ASR present."""
        return self.ok and self._asr is not None

    def wait_for_wake(self, speaking=None, stop=None) -> str | None:
        """Blocks until it detects activation on the USB mic, per wake_mode.

        Returns the transcription of the wake clip ("asr" mode), "" in the
        textless modes (openwakeword/VAD), or None if it stopped with no
        activation. With the full transcription, the agent can run "one-shot"
        commands ("Hey Mira, pausa la música") without another listening turn.
        """
        if self.wake_mode == "asr" and self._asr is not None:
            return self._wait_wake_asr(speaking, stop)
        woke = self._wait_wake_oww_or_vad(speaking, stop)
        return "" if woke else None

    def _matches_wake(self, text: str) -> bool:
        """Does the transcription contain the activation phrase? (sensitive and tolerant)."""
        import difflib
        t = re.sub(r"[^\wáéíóúñ ]", "", text.lower()).strip()
        if not t:
            return False
        words = t.split()
        # 1) Her name as a standalone word (or close): "mira", "mera", "mila"...
        for w in words:
            if w == "mira" or difflib.SequenceMatcher(None, w, "mira").ratio() >= 0.8:
                return True
        # 2) Full phrases as a substring.
        for phrase in self.wake_phrases:
            if phrase in t:
                return True
        # 3) Fuzzy match over word windows.
        target = self.wake_phrases[0]
        n = len(target.split())
        for i in range(max(1, len(words) - n + 1)):
            window = " ".join(words[i:i + n])
            if difflib.SequenceMatcher(None, window, target).ratio() >= self.wake_fuzzy:
                return True
        return False

    def _wait_wake_asr(self, speaking=None, stop=None) -> str | None:
        """ASR-based hotword: on hearing voice, transcribes a fragment and looks
        for the phrase. Returns the full transcription (for one-shot commands) or None.

        Two stages: `tiny` (fast) filters ambient noise and detects the wake;
        only if a command comes in the same sentence is that clip re-transcribed
        with the good model (precision where it matters, speed where it doesn't)."""
        while True:
            if stop is not None and stop.is_set():
                return None
            clip = self._record_on_voice(speaking, stop, window=3.5)
            if clip is None:
                continue
            text = self.transcribe(clip, beam_size=1, fast=True)
            if self.wake_debug:
                print(f"[EAR/dbg] heard: {text!r} -> "
                      f"{'WAKE' if text and self._matches_wake(text) else 'no'}",
                      flush=True)
            if not (text and self._matches_wake(text)):
                continue
            tail = self.strip_wake(text)
            if len(tail.split()) >= 2 and self._asr is not self._asr_wake:
                full = self.transcribe(clip, beam_size=self.asr_beam)
                if full:
                    # If the good model missed the "mira", prepend it so
                    # strip_wake can still extract the command.
                    text = full if self._matches_wake(full) else f"mira {full}"
            return text

    def strip_wake(self, text: str) -> str:
        """What comes AFTER the wake word ("hey mira pausa" -> "pausa").
        "" if there's nothing after the activation."""
        import difflib
        t = re.sub(r"[^\wáéíóúñ ]", " ", (text or "").lower()).strip()
        words = t.split()
        for i, w in enumerate(words):
            if w == "mira" or difflib.SequenceMatcher(None, w, "mira").ratio() >= 0.8:
                return " ".join(words[i + 1:]).strip()
        return ""

    def _record_on_voice(self, speaking=None, stop=None, window: float = 1.6):
        """Waits for voice to start (energy-based VAD) and records until the
        speaker stops (~0.45s of silence) or up to `window` sec at most.

        Adaptive ending: a bare activation ("Hey Mira") cuts off right away, but
        a full command ("Hey Mira, pon los Beatles") fits entirely in the same
        clip -> allows responding without a second listening turn.
        """
        if sd is None:
            return None
        sr, block = 16000, 1280            # 80 ms blocks
        path = "wake_clip.wav"
        quiet_level = max(200, int(self.voice_onset * 0.55))
        need_quiet = 5                     # ~0.4s of silence to cut off
        min_blocks = 10                    # records at least ~0.8s
        try:
            with sd.InputStream(samplerate=sr, channels=1, dtype="int16",
                                blocksize=block, device=self.device) as stream:
                # 1) wait for voice onset (with pre-roll: energy-based onset
                # arrives late and clipped the start of "Hey Mira")
                from collections import deque
                preroll: deque = deque(maxlen=3)     # ~240 ms of lookback
                while True:
                    if stop is not None and stop.is_set():
                        return None
                    data, _ = stream.read(block)
                    if speaking is not None and speaking.is_set():
                        preroll.clear()
                        continue
                    audio = np.frombuffer(data, dtype=np.int16)
                    if np.max(np.abs(audio)) > self.voice_onset:
                        buf = list(preroll) + [audio]
                        break
                    preroll.append(audio)
                # 2) record until silence or the max window
                quiet = 0
                for _ in range(int(window * sr / block)):
                    d, _ = stream.read(block)
                    chunk = np.frombuffer(d, dtype=np.int16)
                    buf.append(chunk)
                    if np.max(np.abs(chunk)) < quiet_level:
                        quiet += 1
                        if quiet >= need_quiet and len(buf) >= min_blocks:
                            break
                    else:
                        quiet = 0
        except Exception as e:
            print(f"[EAR] hotword capture failed: {e}", flush=True)
            return None
        pcm = np.concatenate(buf).astype(np.int16)
        with wave.open(path, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(pcm.tobytes())
        return path

    def _wait_wake_oww_or_vad(self, speaking=None, stop=None) -> bool:
        if sd is None:
            return False
        sr = 16000
        block = 1280  # 80 ms @ 16k, the size openwakeword expects
        try:
            with sd.InputStream(samplerate=sr, channels=1, dtype="int16",
                                blocksize=block, device=self.device) as stream:
                if self._oww is not None:
                    self._oww.reset()
                while True:
                    if stop is not None and stop.is_set():
                        return False
                    data, _ = stream.read(block)
                    if speaking is not None and speaking.is_set():
                        continue  # ignore while speaking
                    audio = np.frombuffer(data, dtype=np.int16).flatten()
                    if self._oww is not None:
                        scores = self._oww.predict(audio)
                        if any(v > self.wake_threshold for v in scores.values()):
                            return True
                    elif np.max(np.abs(audio)) > self.voice_onset:
                        return True
        except Exception as e:
            print(f"[EAR] listening failed: {e}", flush=True)
            return False

    def transcribe(self, wav_path: str, beam_size: int | None = None,
                   fast: bool = False) -> str:
        asr = self._asr_wake if (fast and self._asr_wake is not None) else self._asr
        if asr is None:
            return ""
        if beam_size is None:
            beam_size = self.asr_beam
        try:
            # Accuracy: beam search + Spanish-language prompt (improves spelling
            # and vocabulary). condition_on_previous_text=False avoids error carry-over.
            segments, _ = asr.transcribe(
                wav_path, language=self.lang, beam_size=beam_size,
                temperature=0.0, condition_on_previous_text=False,
                # The bilingual bias helps English titles/artists ("Fleetwood
                # Mac") not come out Hispanicized ("buen Mac").
                initial_prompt=("Conversación en español con Mira. A veces "
                                "piden canciones con títulos y artistas en "
                                "inglés, por ejemplo: pon Dreams de "
                                "Fleetwood Mac, pon Hotel California."),
                vad_filter=True,
                vad_parameters={"min_silence_duration_ms": 300})
            return " ".join(s.text for s in segments).strip()
        except Exception as e:
            print(f"[EAR] transcription failed: {e}", flush=True)
            return ""

    def record_until_silence(self, path: str = "data/input.wav",
                             max_seconds: float = 9.0) -> str | None:
        # Scratch recording lives under data/ so the repo root stays clean.
        if sd is None:
            return None
        sr = 16000
        buf, silent, started = [], 0, False
        chunk = int(sr * 0.05)
        need_silent = int(0.6 / 0.05)   # cuts off ~0.6s after speech stops

        # ADAPTIVE silence threshold: calibrated against the ambient noise of
        # the first 0.3s (previously fixed at 0.010 -> never cut off with
        # background noise).
        noise = {"floor": 0.010, "calibrated": False}
        ambient = []

        def cb(indata, frames, t, status):
            nonlocal silent, started
            vol = float(np.sqrt(np.mean(indata ** 2)))
            buf.append(indata.copy())
            n = len(buf)
            if n <= 6:                       # ambient noise calibration
                ambient.append(vol)
                return
            if not noise["calibrated"]:
                base = float(np.median(ambient)) if ambient else 0.006
                # Threshold between 0.012 and 0.05 (not so low it never cuts
                # off, not so high it clips the voice).
                noise["floor"] = min(0.05, max(0.012, base * 2.8))
                noise["calibrated"] = True
            if n < 24:                       # records at least ~1.2s before cutting off
                return
            thresh = noise["floor"]
            if vol < thresh:
                silent += 1
                if silent >= need_silent:
                    started = True
            else:
                silent = 0

        try:
            with sd.InputStream(samplerate=sr, channels=1, dtype="float32",
                                blocksize=chunk, device=self.device, callback=cb):
                import time as _t
                t0 = _t.time()
                while not started and (_t.time() - t0) < max_seconds:
                    sd.sleep(50)
        except Exception as e:
            print(f"[EAR] recording failed: {e}", flush=True)
            return None
        if not buf:
            return None
        audio = np.concatenate(buf).flatten()
        audio = np.nan_to_num(audio)
        pcm = (np.clip(audio, -1, 1) * 32767).astype(np.int16)
        with wave.open(path, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(pcm.tobytes())
        return path


def _clean(text: str) -> str:
    return re.sub(r"[^\w\sáéíóúñüÁÉÍÓÚÑÜ,.!?:¿¡-]", "", text or "").strip()
