> Historical log (Spanish). Newest entries at the bottom; kept verbatim as an engineering record.

# Log de optimización de Mira — 2026-07-02

Objetivo: reducir latencia percibida de respuesta.

## Estado
- [x] Explorar código actual
- [x] Fast-path de comandos (respuestas pre-hechas)
- [x] Streaming LLM → TTS por frases
- [x] Muletilla "pensando…"
- [x] Wake más rápido (whisper tiny dedicado)
- [x] ASR afinado (beam 2, silencios más cortos)
- [x] Perf Jetson (jetson_clocks persistente)
- [ ] Probado en vivo (arrancando Mira ahora)

## Cambios hechos (todo commiteable/reversible)

### mira/llm.py
- Nuevo `LLM.generate_stream()`: generación en streaming desde Ollama.

### mira/agent.py
- `speak_streaming()`: habla FRASE A FRASE mientras el LLM sigue generando
  (latencia = primera frase, no respuesta completa). Máx 4 frases.
- Muletilla ("Mmm, déjame pensar…") si la 1ª frase tarda >2s.
- `smalltalk_reply()`: respuestas PRE-HECHAS sin LLM para: hola / cómo estás /
  gracias / adiós / quién eres / QUÉ HORA ES / QUÉ DÍA ES (hora y fecha reales).
  También cuenta como one-shot ("hey mira, qué hora es" → directo).
- Música "pon X": ack instantáneo ("¡Voy!") hablado EN PARALELO con la búsqueda
  de Spotify; luego confirma la canción. Pausa/siguiente/volumen ya eran directos;
  respuestas de volumen acortadas.
- Escrituras de memoria (embeddings ≈0.1-0.4s) movidas a hilo de fondo
  (`_remember` + ThreadPoolExecutor); ya no bloquean la respuesta.

### mira/audio.py
- Wake de dos etapas: whisper **tiny** (int8, 3 hilos) transcribe TODO el audio
  ambiente (antes lo hacía `small` → CPU alta y wake lento). Solo si hay comando
  one-shot se re-transcribe el clip con `small` beam 2.
- Si `small` no capta el "mira" en la re-transcripción, se antepone para que
  strip_wake siga funcionando.
- Recortes: fin de grabación wake 0.45→0.4s de silencio, clip mínimo 0.96→0.8s;
  fin de dictado 0.75→0.6s de silencio.

### config.json
- `asr_beam` 3→2 (comandos), `wake_asr_model: "tiny"` (nuevo).

### Sistema
- `/etc/systemd/system/jetson-clocks.service` (enabled): jetson_clocks en cada
  boot (tras el reinicio de hoy los relojes estaban en schedutil ~1.2GHz;
  ahora fijos a 1.73GHz). MAXN_SUPER ya persistía por nvpmodel.service.
- (Sesión anterior de hoy) swap 8G persistente en fstab, swappiness 10,
  journal persistente, mira.service SIN autoarranque.
- whisper `tiny` pre-descargado en la caché de HF del usuario.

## Medido (modelo caliente)
- Streaming: muletilla a 2.0s, 1ª frase hablada ~2.8s, respuesta 3 frases
  completa en ~5.5s (antes: TODO de golpe tras esperar la generación entera).
- 1ª petición tras arrancar Ollama: ~30s (carga del modelo) → el warm-up del
  arranque de Mira lo cubre (models.ensure_core()).

## HALLAZGO GORDO: Ollama corría en CPU (nunca usó la GPU)
- `ollama ps` mostraba "100% CPU" y ~4.4 t/s. Causas encadenadas:
  1. `libggml-cuda.so` en `/usr/local/lib/ollama/cuda_jetpack6/` estaba
     CORRUPTO/de otra versión (md5 distinto al oficial, fecha 1-jul vs resto
     29-jun, permisos 600) → SIGBUS al cargarlo. Además faltaban
     `libcudart.so.12.6.68` y el symlink `libcublasLt.so.12` (instalación a medias).
  2. El usuario `ollama` no estaba en los grupos `video`/`render` (sin acceso
     a la GPU: NvRmMemInitNvmap Permission denied).
  3. Faltaba `OLLAMA_IGPU_ENABLE=1` para la GPU integrada del Jetson.
- **Fix**: descargado el bundle oficial v0.31.1 `ollama-linux-arm64-jetpack6.tar.zst`
  y reemplazado TODO `/usr/local/lib/ollama/cuda_jetpack6/`; `usermod -aG video,render
  ollama`; override `/etc/systemd/system/ollama.service.d/igpu.conf` con
  `OLLAMA_IGPU_ENABLE=1`, `OLLAMA_FLASH_ATTENTION=1`, `OLLAMA_KV_CACHE_TYPE=q8_0`.
- **Resultado**: `CUDA0 (Orin iGPU)` detectada; 3b a **16 t/s generación /
  630 t/s prefill** (antes 4.4 t/s) y la CPU queda libre para el ASR.

## Más optimizaciones tras lo de la GPU
- `background_model`: llama3.2:1b → **3b** (el 1b ya no se carga: −1.8 GB RAM;
  con GPU el 3b sobra para comentarios/consolidación).
- `LLM.warm_up()` ahora genera 1 token real (el prompt vacío solo cargaba pesos
  y la primera inferencia pagaba ~5-8s de warm-up de kernels CUDA).
- Prompt de conversación REESTRUCTURADO: bloque estático `CHAT_STATIC` primero
  (byte-idéntico cada turno → caché de prefijo KV de Ollama) + cola dinámica
  corta (ánimo/recuerdos/cámara). Al arrancar se precalienta ese prefijo.
- Medido: turno 1 (prefijo frío) 1ª frase ~5.8s; turnos siguientes **~1.0s**
  hasta la primera palabra hablada. max_tokens conversación 120→100, k recuerdos 4→3.

## Hardware
- **LCD**: no es software — `i2cdetect -y -r 7` NO ve el 0x27. El cable I2C se
  soltó (probablemente al mover/reiniciar hoy). Reconectar físicamente.

## Bitácora
- 11:45 — Exploración completa; identificados cuellos: wake con `small`,
  respuesta no-streaming, memory.write síncrono, jetson_clocks no persistente.
- 11:50 — Ediciones en llm/audio/agent/config aplicadas; py_compile OK.
- 11:54 — Tests offline: smalltalk OK (hora/fecha reales), streaming OK.
- 11:58 — jetson-clocks.service creado y activo (CPU 1.73GHz fijo).
- 12:00 — Prueba en vivo: RAM ahogada (zram lleno, swapping). Descubierto
  Ollama en CPU con 1b+3b cargados. Mira detenida para arreglar.
- 12:04-12:12 — Saga GPU (ver arriba). Ollama en GPU verificado.
- 12:14 — Test end-to-end real: hora instantánea, música con ack, pero LLM 61s
  → diagnóstico: warm-up de kernels + prefill sin caché. Fixes aplicados.
- 12:20 — Con caché de prefijo: 1ª frase en 0.95s. 
- 12:30 — Verificación final OK: arranque completo, mic escuchando (wake tiny),
  LLM 100% GPU (solo 3b + embeddings, 2.6G), RAM 5.6G usados / 1.6G disponibles,
  sin swapping. Mira queda DETENIDA a petición del usuario.
  Arrancar con: `systemctl --user start mira.service` (autoarranque sigue OFF).

## Sesión de la tarde (15:30-15:50) — feedback del usuario
- **"Solo hace un sonido y no dice nada"**: (a) a las 12:30 detuve el servicio a
  media prueba del usuario (culpa mía); (b) el ding no comunicaba nada. Ahora el
  ack del wake es HABLADO: "¿Sí? Dime." / "Te escucho." (WAKE_ACKS en agent.py).
- **Spotify ponía otra canción**: la búsqueda usaba la frase literal ("caribou de
  luis r conriquez" → canción de Lefty SM). Ahora "X de Y" busca 5 candidatos y
  elige el primero cuyo ARTISTA coincide con Y; si no hay, cae a búsqueda literal.
  (music.py). Verificado: "jgl de luis r conriquez" → JGL de Luis R Conriquez ✓.
- **Pre-roll de 240ms** en la grabación del wake (antes cortaba el arranque de
  "Hey" al detectar el onset por energía tarde) (audio.py).
- **Wake debug**: `perception.wake_debug: true` en config → loguea
  `[EAR/dbg] oí: '...' -> WAKE/no` por cada clip. DEJADO ACTIVADO para afinar
  con la voz real del usuario; poner en false cuando ya funcione bien.
- **Activaciones fantasma**: con umbral difuso 0.55 el wake saltaba con frases
  aleatorias. Subido `wake_fuzzy_threshold` a 0.62 (la vía principal — palabra
  "mira" con ratio ≥0.8 — no cambia).
- Probado end-to-end con audio inyectado por el altavoz: wake → ack → escucha →
  respuesta funcionan. (La transcripción del audio sintetizado sale distorsionada;
  con voz humana el ASR small va bien, como ayer.)
- Estado final: **Mira CORRIENDO** (autoarranque sigue off). LCD sigue
  desconectada físicamente (reconectar cable I2C).

## 15:50-16:05 — "no hay ningún dispositivo Spotify activo"
- Causa raíz: el **DNS de la red fallaba a ratos todo el día** (resolver IPv6 del
  router); librespot perdía la sesión con Spotify y el dispositivo "Mira"
  desaparecía de Connect (su log llevaba 3h mudo).
- Fixes:
  1. DNS persistente en la conexión WiFi CLARO_DIAZ: `192.168.100.1 8.8.8.8
     1.1.1.1` + ignore-auto-dns (v4 y v6) vía nmcli.
  2. **Auto-reparación en music.py**: si `devices()` viene vacío, Mira reinicia
     `librespot-mira.service` sola y reintenta (~5-10s). Probado matando
     librespot: play() lo revivió y reprodujo la canción correcta.

## 16:10-16:20 — canciones en INGLÉS no las entendía
- Log real: pidió Fleetwood Mac y el ASR oyó "buen Mac" / "Go to the wrong way,
  the Fleetwood Mac" → sin verbo "pon" ni intent de música → iba al LLM y Mira
  se confundía.
- Fixes:
  1. `initial_prompt` del ASR ahora BILINGÜE (audio.py): avisa que puede haber
     títulos/artistas en inglés. Verificado: clip "Pon Dreams de Fleetwood Mac"
     ahora se transcribe exacto (antes se hispanizaba).
  2. Más verbos de música (agent.music_intent): toca/tócame/ponte/play, y frases
     sin verbo: "música de X" / "canciones de X" / "algo de X".
  3. Fallback de ARTISTA (music.py): si no encuentra la canción, busca el
     artista y pone sus top tracks ("lo mejor de X").
- Verificado en Spotify real: "dreams de fleetwood mac" → Dreams ✓;
  "fleetwood mac" → top del artista ✓.

## 16:30-16:45 — "sigue trabando la Jetson" → decisión de memoria
- Con TODO cargado (3b 3G + Mira 2.5G + escritorio 0.5G + sistema) se rozaban
  los 8G → swapping en picos → tirones. El usuario decidió (preguntado):
  escritorio SE QUEDA, **cerebro pasa a llama3.2:1b** (libera ~1.7G) y
  `num_ctx` 4096→2048. Medido con 1b: 1ª frase 1.0s, turno 2.5s, ~2G de RAM
  libres con todo cargado. Costo asumido: conversación más simple/inventiva
  (p.ej. alucina "Rosie" y "el periódico Jetson").
- Para volver al 3b si un día hay más RAM (o NVMe+zram mayor):
  `config.json -> llm.core_model/background_model = "llama3.2:3b"`.

## 16:50 — "a veces no pone la canción" + comentario lento al terminar
- Log: los aciertos ya funcionan (Soda Stereo ✓, Dreams ✓, Arctic Monkeys ✓).
  Los fallos: el ASR oye "Pong" en vez de "pon" (y destroza títulos en inglés
  complejos: "el one de Fleetwood Mac ¡LIVE!") → sin verbo no había intent.
- Fix: verbos "pong/ponle/ponga/coloca" añadidos al intent. Con título
  destrozado, el fallback de artista pone al menos "lo mejor de X".
- Comentario fin de canción: era web_search (2-6s) + LLM (3-10s). Ahora
  PLANTILLAS instantáneas (SONG_COMMENTS) + sondeo del monitor 5s→3s +
  memoria en bg. Llega en ~3-5s en vez de 15-25s.

## 17:00-17:15 — favoritos y playlists de Spotify por voz (NUEVO)
- `music.play_liked()` (me gusta en aleatorio) y `music.play_playlist(nombre)`
  (match difuso del nombre). Intents: "pon mis favoritos / mis me gusta /
  la música que me gusta" y "pon mi playlist (de) X".
- Requirió reautorizar OAuth con scopes `user-library-read playlist-read-private
  playlist-read-collaborative` (hecho con el usuario; token en data/.spotify_cache;
  scripts/spotify_login.py actualizado con los scopes nuevos).
- `SpotifyPlayer._init` ahora usa el scope DEL TOKEN CACHEADO: si un día el token
  pierde los permisos de biblioteca, la música normal sigue y solo favoritos/
  playlists piden reautorizar.
- Verificado con la cuenta real: 3 favoritos leídos y 6 playlists listadas.

## Resumen de latencias (antes → después)
| Acción | Antes | Después |
|---|---|---|
| Detectar "hey mira" | small en CPU cada ruido (~2-4s, CPU alta) | tiny 3 hilos (~0.5-1s) |
| Hola/gracias/adiós/quién eres | LLM (~10-60s) | pre-hecha, instantánea |
| Hora / fecha | LLM (inventaba) | real (datetime), instantánea |
| "Pon X" (música) | búsqueda + respuesta (~4-8s callada) | ack "¡Voy!" inmediato |
| Charla (LLM) | toda la respuesta de golpe (10-60s) | 1ª frase ~1s (cacheado) / ~6s (frío), resto encadenado; muletilla si tarda |
| LLM t/s | 4.4 (CPU) | 16 (GPU) + prefill 630 t/s |

# Ronda 5-jul (tarde): consumo en reposo + conexiones
- **Tick cognitivo adaptativo**: sola y sin novedad, el intervalo crece 10s→60s
  (×1.5 por tick tranquilo); vuelve a 10s al detectar persona/eventos. La
  homeostasis integra dt con TIEMPO REAL (dt=transcurrido/tick_seconds,
  tope 6 ticks), así que las pulsiones evolucionan igual de rápido aunque el
  bucle duerma — solo se ahorra el planner/LLM/embeddings de cada ciclo.
- **state.save con throttle** (≥60s entre escrituras; siempre al apagar):
  menos desgaste de la SD.
- **Spotify adaptativo**: current_playback() (HTTPS) cada 3s SOLO mientras
  suena algo; 12s en silencio (antes: 3s constantes, 24/7).
- **Visión adaptativa**: YOLO estira su periodo 4s→12s con escena estática;
  vuelve a 4s si cambian las etiquetas o hay persona.
- **Cache de embeddings de creencias** (memory._nearest_belief): antes cada
  upsert_belief re-embebía TODAS las creencias vía Ollama (O(n) HTTP);
  ahora vector por id en caché de proceso.
- **LCD retirada** (pedido de Phoebe): display.py queda como hub de eventos
  → avatar (UDP); fuera hilo de marquesina, I2C y transliteración; fuera
  ui.lcd_enabled del config, del panel y del doctor.
- 28 tests pasan. Validar consumo en vivo al próximo arranque de Mira.
