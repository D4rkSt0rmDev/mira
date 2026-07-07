"""Audio: escuchar (ASR) y hablar (TTS) — blueprint §4.2.

  - TTS : Piper (binario local, baja latencia) -> le da voz a Mira.
  - ASR : faster-whisper (CTranslate2/GPU) si está; si no, whisper.cpp; si no, off.
  - Wake word: openwakeword (onnx) opcional.

Todo degrada con elegancia: sin micrófono/altavoz, `Voice.say()` imprime y `Ear`
queda inactivo, pero el agente sigue su bucle autónomo.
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
    """Síntesis de voz con Piper. Reproduce por PulseAudio hacia un sink concreto
    (por defecto el USB PnP Audio Device); con fallback a sounddevice y a texto.

    En Jetson desktop, PulseAudio/PipeWire poseen las tarjetas ALSA, así que el
    acceso hw directo da "resource busy". Por eso enrutamos por `paplay`.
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
        model_cfg = (cfg.get(f"voice_model_{self.lang}") if self.lang != "es"
                     else None) or cfg.get("voice_model", "")
        model = resolve(model_cfg)
        fallback = resolve(cfg.get("voice_fallback", ""))
        self.model = model if Path(model).exists() else (
            fallback if Path(fallback).exists() else None)
        self.rate = cfg.get("piper_rate", 22050)
        # >1.0 = más lento, <1.0 = más rápido (lo fija voice.json de un paquete
        # .mira vía la política; 0/None = velocidad por defecto del modelo).
        self.length_scale = float(cfg.get("length_scale", 0) or 0)
        self.tts_volume = int(cfg.get("tts_volume", 100))  # 0-100, vol de su voz
        # Sink de PulseAudio para la salida (None -> sink por defecto).
        self.sink = cfg.get("output_sink", None) or None
        # Sincronía del lip-sync: paplay reproduce con este buffer (ms) y la
        # emisión del RMS al avatar se retrasa lo mismo — la boca se mueve
        # cuando el sonido SALE del altavoz, no cuando se escribe al buffer.
        self.mouth_delay_ms = int(cfg.get("avatar_mouth_delay_ms", 120))
        # Se activa mientras Mira habla, para que el oído no capte su propia voz.
        self.speaking = threading.Event()
        self._lock = threading.Lock()
        self._paplay = shutil.which("paplay")
        os.environ.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
        have_piper = Path(self.piper_bin).exists() and self.model is not None
        self.ok = self.enabled and have_piper and (
            self._paplay is not None or sd is not None)
        if self.enabled and not self.ok:
            print("[VOICE] Piper/salida no disponibles; voz en modo texto",
                  flush=True)
        elif self.ok:
            via = f"paplay->{self.sink or 'sink por defecto'}" if self._paplay \
                else "sounddevice"
            print(f"[VOICE] TTS activo ({via})", flush=True)

    def say(self, text: str) -> None:
        text = _clean(text)
        if not text or not self.ok:
            return
        with self._lock:
            self.speaking.set()
            try:
                if self._paplay is not None:
                    self._say_paplay(text)
                else:
                    self._say_sounddevice(text)
            finally:
                # Pequeño colchón para que no se autoescuche la cola del audio.
                import time as _t
                _t.sleep(0.3)
                self.speaking.clear()

    def _piper_cmd(self) -> list[str]:
        cmd = [str(self.piper_bin), "--model", str(self.model), "--output-raw"]
        if self.length_scale:
            cmd += ["--length_scale", str(self.length_scale)]
        return cmd

    def _say_paplay(self, text: str) -> None:
        """Piper (raw) -> [bomba de chunks + RMS para el avatar] -> paplay.

        En vez de conectar piper y paplay directamente, Python bombea el PCM
        en trozos de 40 ms y calcula la energía (RMS) de cada uno: eso alimenta
        el lip-sync del avatar VRM en tiempo real. Si el avatar no corre, los
        datagramas UDP se pierden gratis.
        """
        from .avatar_client import avatar
        piper = None
        play = None
        try:
            piper = subprocess.Popen(
                self._piper_cmd(),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL)
            # Buffer PEQUEÑO y conocido: sin --latency-msec PulseAudio puede
            # bufferear ~2 s → la boca iba muy adelantada a la voz.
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
            chunk_bytes = int(self.rate * 2 * 0.04)      # 40 ms de s16le mono
            # el RMS del chunk que se ESCRIBE ahora sonará dentro de ~latency:
            # se encola y se emite con ese retraso (boca sincronizada al oído)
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
                    # Piper saca la voz casi a plena escala: normalizar contra
                    # ~0.28 de RMS deja las vocales en 0.7-1.0 y matiza el resto.
                    fifo.append(min(1.0, (rms / 0.28) ** 0.75))
                if len(fifo) > delay_chunks:
                    avatar.mouth(fifo.popleft())
            play.stdin.close()
            # lo que queda en el buffer aún está sonando: vaciar la cola al
            # ritmo real para que la boca acompañe hasta la última sílaba
            while fifo:
                avatar.mouth(fifo.popleft())
                time.sleep(0.04)
            play.wait()
        except Exception as e:
            print(f"[VOICE] error TTS (paplay): {e}", flush=True)
        finally:
            avatar.speak("end")
            for p in (play, piper):
                try:
                    if p and p.poll() is None:
                        p.terminate()
                except Exception:
                    pass

    def play_pcm(self, pcm: bytes, rate: int) -> None:
        """Reproduce PCM int16 mono crudo por el mismo sink que la voz."""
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
            print(f"[VOICE] error sonido: {e}", flush=True)

    def chime(self, ready: bool = True) -> None:
        """Campanilleo agradable: arpegio ascendente = 'lista'."""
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
        """Ack instantáneo de '¿te escucho?': dos notas rápidas (~0.25s).
        Mucho más rápido que sintetizar '¿Sí? Dime.' con Piper."""
        import numpy as np
        sr = 22050
        audio = np.zeros(0, dtype=np.float32)
        for f in (659, 988):                       # E5 -> B5, subida amable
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
            print(f"[VOICE] error TTS (sd): {e}", flush=True)
        finally:
            try:
                if proc and proc.poll() is None:
                    proc.terminate()
            except Exception:
                pass


class Ear:
    """Escucha: wake word (openwakeword) + grabación + ASR (whisper)."""

    def __init__(self, cfg):
        from .config import resolve
        self.cfg = cfg
        self.enabled = cfg.get("audio_enabled", True)
        self.lang = cfg.get("language", "es")     # ASR transcription language
        self.device = cfg.get("input_device", None)
        # Fuerza la captura al mic USB concreto (el source por defecto de Pulse
        # suele ser la entrada analógica interna, vacía -> "no me escucha").
        src = cfg.get("input_source", None)
        if src:
            os.environ["PULSE_SOURCE"] = src
        self.samplerate = cfg.get("input_sample_rate", None) or 16000
        self.voice_onset = cfg.get("voice_onset_level", 500)
        self.asr_model_name = cfg.get("asr_model", "base")
        self.wakeword_path = resolve(cfg.get("wakeword_model", "assets/wakeword.onnx"))
        self.wake_threshold = cfg.get("wakeword_threshold", 0.5)
        # Modo de activación: "asr" (hotword por transcripción, frase exacta),
        # "openwakeword" (modelo onnx) o "vad" (cualquier voz).
        self.wake_mode = cfg.get("wake_mode", "asr")
        self.wake_phrases = [p.lower() for p in cfg.get("wake_phrases",
                             ["hey mira", "oye mira", "ey mira", "hola mira", "mira"])]
        self.wake_fuzzy = cfg.get("wake_fuzzy_threshold", 0.7)
        # Beam del ASR para comandos: 3 ≈ misma precisión que 5 y algo más rápido.
        self.asr_beam = int(cfg.get("asr_beam", 3))
        # Modelo pequeño SOLO para detectar el wake ("mira" se reconoce hasta
        # con tiny): transcribir cada ruido ambiente con `small` comía CPU y
        # añadía ~1-2s de latencia a la activación.
        self.wake_asr_name = cfg.get("wake_asr_model", "tiny")
        # Depuración del wake: loguea cada clip transcrito (para afinar).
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
            print(f"[EAR] ASR faster-whisper ({self.asr_model_name}) en CUDA",
                  flush=True)
            return
        except Exception as e:
            print(f"[EAR] faster-whisper CUDA no disponible: {e}", flush=True)
        try:
            from faster_whisper import WhisperModel
            # CPU optimizado: todos los hilos del A78AE, int8.
            self._asr = WhisperModel(self.asr_model_name, device="cpu",
                                     compute_type="int8", cpu_threads=threads,
                                     num_workers=1)
            self._asr_kind = "faster-whisper-cpu"
            print(f"[EAR] ASR faster-whisper ({self.asr_model_name}) en CPU "
                  f"({threads} hilos)", flush=True)
        except Exception:
            print("[EAR] ASR no disponible (instala faster-whisper)", flush=True)

    def _init_wake_asr(self) -> None:
        """Whisper `tiny` (int8, 3 hilos) dedicado al wake. Si falla o coincide
        con el modelo principal, reutiliza el principal."""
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
            print(f"[EAR] wake ASR rápido: {self.wake_asr_name} (CPU, 3 hilos)",
                  flush=True)
        except Exception as e:
            print(f"[EAR] wake ASR {self.wake_asr_name} no disponible ({e}); "
                  "uso el principal", flush=True)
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
            print("[EAR] wake word cargada", flush=True)
        except Exception as e:
            print(f"[EAR] wake word no disponible: {e}", flush=True)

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
        return "VAD (cualquier voz)"

    @property
    def can_listen(self) -> bool:
        """Modo conversacional posible: hay micrófono y ASR."""
        return self.ok and self._asr is not None

    def wait_for_wake(self, speaking=None, stop=None) -> str | None:
        """Bloquea hasta detectar la activación por el mic USB, según wake_mode.

        Devuelve la transcripción del clip de activación (modo "asr"), "" en los
        modos sin texto (openwakeword/VAD), o None si se detuvo sin activación.
        Con la transcripción completa, el agente puede ejecutar comandos
        "one-shot" ("Hey Mira, pausa la música") sin otro turno de escucha.
        """
        if self.wake_mode == "asr" and self._asr is not None:
            return self._wait_wake_asr(speaking, stop)
        woke = self._wait_wake_oww_or_vad(speaking, stop)
        return "" if woke else None

    def _matches_wake(self, text: str) -> bool:
        """¿La transcripción contiene la activación? (sensible y tolerante)."""
        import difflib
        t = re.sub(r"[^\wáéíóúñ ]", "", text.lower()).strip()
        if not t:
            return False
        words = t.split()
        # 1) Su nombre como palabra suelta (o casi): "mira", "mera", "mila"...
        for w in words:
            if w == "mira" or difflib.SequenceMatcher(None, w, "mira").ratio() >= 0.8:
                return True
        # 2) Frases completas como subcadena.
        for phrase in self.wake_phrases:
            if phrase in t:
                return True
        # 3) Coincidencia difusa por ventanas de palabras.
        target = self.wake_phrases[0]
        n = len(target.split())
        for i in range(max(1, len(words) - n + 1)):
            window = " ".join(words[i:i + n])
            if difflib.SequenceMatcher(None, window, target).ratio() >= self.wake_fuzzy:
                return True
        return False

    def _wait_wake_asr(self, speaking=None, stop=None) -> str | None:
        """Hotword por ASR: al oír voz, transcribe un fragmento y busca la frase.
        Devuelve la transcripción completa (para comandos one-shot) o None.

        Dos etapas: `tiny` (rápido) filtra el ruido ambiente y detecta el wake;
        solo si viene un comando en la misma frase se re-transcribe ese clip con
        el modelo bueno (precisión donde importa, velocidad donde no)."""
        while True:
            if stop is not None and stop.is_set():
                return None
            clip = self._record_on_voice(speaking, stop, window=3.5)
            if clip is None:
                continue
            text = self.transcribe(clip, beam_size=1, fast=True)
            if self.wake_debug:
                print(f"[EAR/dbg] oí: {text!r} -> "
                      f"{'WAKE' if text and self._matches_wake(text) else 'no'}",
                      flush=True)
            if not (text and self._matches_wake(text)):
                continue
            tail = self.strip_wake(text)
            if len(tail.split()) >= 2 and self._asr is not self._asr_wake:
                full = self.transcribe(clip, beam_size=self.asr_beam)
                if full:
                    # Si el modelo bueno no captó el "mira", lo anteponemos para
                    # que strip_wake siga extrayendo el comando.
                    text = full if self._matches_wake(full) else f"mira {full}"
            return text

    def strip_wake(self, text: str) -> str:
        """Lo que va DESPUÉS de la palabra de activación ("hey mira pausa" ->
        "pausa"). "" si no hay nada tras la activación."""
        import difflib
        t = re.sub(r"[^\wáéíóúñ ]", " ", (text or "").lower()).strip()
        words = t.split()
        for i, w in enumerate(words):
            if w == "mira" or difflib.SequenceMatcher(None, w, "mira").ratio() >= 0.8:
                return " ".join(words[i + 1:]).strip()
        return ""

    def _record_on_voice(self, speaking=None, stop=None, window: float = 1.6):
        """Espera a que empiece la voz (VAD por energía) y graba hasta que el
        hablante calla (~0.45s de silencio) o hasta `window` seg como máximo.

        Fin adaptativo: una activación seca ("Hey Mira") corta enseguida, pero
        un comando completo ("Hey Mira, pon los Beatles") cabe entero en el
        mismo clip -> permite responder sin un segundo turno de escucha.
        """
        if sd is None:
            return None
        sr, block = 16000, 1280            # bloques de 80 ms
        path = "wake_clip.wav"
        quiet_level = max(200, int(self.voice_onset * 0.55))
        need_quiet = 5                     # ~0.4s de silencio para cortar
        min_blocks = 10                    # graba al menos ~0.8s
        try:
            with sd.InputStream(samplerate=sr, channels=1, dtype="int16",
                                blocksize=block, device=self.device) as stream:
                # 1) esperar onset de voz (con pre-roll: el onset por energía
                # llega tarde y cortaba el arranque de "Hey Mira")
                from collections import deque
                preroll: deque = deque(maxlen=3)     # ~240 ms previos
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
                # 2) grabar hasta silencio o ventana máxima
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
            print(f"[EAR] captura hotword falló: {e}", flush=True)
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
        block = 1280  # 80 ms @ 16k, tamaño que espera openwakeword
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
                        continue  # ignorar mientras habla
                    audio = np.frombuffer(data, dtype=np.int16).flatten()
                    if self._oww is not None:
                        scores = self._oww.predict(audio)
                        if any(v > self.wake_threshold for v in scores.values()):
                            return True
                    elif np.max(np.abs(audio)) > self.voice_onset:
                        return True
        except Exception as e:
            print(f"[EAR] escucha falló: {e}", flush=True)
            return False

    def transcribe(self, wav_path: str, beam_size: int | None = None,
                   fast: bool = False) -> str:
        asr = self._asr_wake if (fast and self._asr_wake is not None) else self._asr
        if asr is None:
            return ""
        if beam_size is None:
            beam_size = self.asr_beam
        try:
            # Precisión: beam search + prompt en español (mejora ortografía y
            # vocabulario). condition_on_previous_text=False evita arrastrar errores.
            segments, _ = asr.transcribe(
                wav_path, language=self.lang, beam_size=beam_size,
                temperature=0.0, condition_on_previous_text=False,
                # El sesgo bilingüe ayuda a que títulos/artistas en inglés
                # ("Fleetwood Mac") no salgan hispanizados ("buen Mac").
                initial_prompt=("Conversación en español con Mira. A veces "
                                "piden canciones con títulos y artistas en "
                                "inglés, por ejemplo: pon Dreams de "
                                "Fleetwood Mac, pon Hotel California."),
                vad_filter=True,
                vad_parameters={"min_silence_duration_ms": 300})
            return " ".join(s.text for s in segments).strip()
        except Exception as e:
            print(f"[EAR] transcripción falló: {e}", flush=True)
            return ""

    def record_until_silence(self, path: str = "data/input.wav",
                             max_seconds: float = 9.0) -> str | None:
        # Scratch recording lives under data/ so the repo root stays clean.
        if sd is None:
            return None
        sr = 16000
        buf, silent, started = [], 0, False
        chunk = int(sr * 0.05)
        need_silent = int(0.6 / 0.05)   # corta ~0.6s tras dejar de hablar

        # Umbral de silencio ADAPTATIVO: se calibra con el ruido ambiente de los
        # primeros 0.3s (antes fijo a 0.010 -> nunca cortaba con ruido de fondo).
        noise = {"floor": 0.010, "calibrated": False}
        ambient = []

        def cb(indata, frames, t, status):
            nonlocal silent, started
            vol = float(np.sqrt(np.mean(indata ** 2)))
            buf.append(indata.copy())
            n = len(buf)
            if n <= 6:                       # calibración de ruido ambiente
                ambient.append(vol)
                return
            if not noise["calibrated"]:
                base = float(np.median(ambient)) if ambient else 0.006
                # Umbral entre 0.012 y 0.05 (ni tan bajo que no corte, ni tan
                # alto que corte la voz).
                noise["floor"] = min(0.05, max(0.012, base * 2.8))
                noise["calibrated"] = True
            if n < 24:                       # graba al menos ~1.2s antes de cortar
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
            print(f"[EAR] grabación falló: {e}", flush=True)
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
