> Original design spec (Spanish, v0.1, frozen). Implementation status in English: docs/PACKAGE_FORMAT.md

# Especificación del formato `.mira` v0.1

> **Brief de trabajo para Claude Code.** Este documento define el formato de paquete de personalidad de Mira y su esquema de firma digital. Está pensado para implementarse incrementalmente — ver la sección **Plan de implementación** al final para el orden de tareas.
>
> Decisiones ya cerradas (no re-discutir en implementación):
> - **Contenedor = zip** con extensión `.mira` (inspeccionable, un archivo para el usuario).
> - **Firma digital, NO encriptación.** Objetivo: integridad + autenticidad, no DRM. El contenido es legible y forkeable a propósito.
> - **El modelo se referencia, no se embebe.** El `.mira` pesa MB, no GB.
> - Algoritmo de firma: **Ed25519**.

---

## 1. Estructura del contenedor

Un `.mira` es un zip con este layout:

```
nova.mira
├── manifest.json         # metadata, requisitos, permisos, referencia al modelo
├── persona/
│   ├── system_prompt.md
│   ├── personality.json  # rasgos + estado homeostático inicial
│   └── memory_seed/       # documentos RAG iniciales (opcional)
├── voice/
│   └── voice.json
├── face/
│   ├── clips/            # clips H.265 pre-renderizados (opcional)
│   ├── face2d/           # capa 2D procedural + visemes (opcional)
│   └── display.json
├── tools/
│   └── tools.json        # herramientas + permisos solicitados
├── MANIFEST.sha256        # hash SHA-256 de cada archivo (generado al empaquetar)
└── signature.sig          # firma Ed25519 de MANIFEST.sha256 (opcional)
```

Reglas:
- Solo `manifest.json` es **obligatorio**. Todo lo demás es opcional según lo que la personalidad use.
- `MANIFEST.sha256` y `signature.sig` **no se listan a sí mismos** en el manifest de hashes.
- El runtime **nunca** ejecuta código embebido del paquete. Un `.mira` es data + config, no scripts. (Las "tools" son referencias a capacidades del runtime, no código traído.)

---

## 2. Esquemas JSON (campo por campo)

### 2.1 `manifest.json` (obligatorio)

```json
{
  "spec_version": "0.1",
  "id": "com.phoebe.nova",
  "name": "Nova",
  "version": "1.0.0",
  "description": "Compañera serena, orientada a foco y productividad.",
  "author": {
    "name": "Phoebe",
    "publisher_key_id": "ed25519:9f3a...c2"
  },
  "created": "2026-07-04T10:00:00Z",
  "license": "CC-BY-4.0",

  "model": {
    "preferred": "qwen3:8b",
    "fallbacks": ["qwen3:3b", "llama3.2:3b"],
    "min_context": 8192
  },

  "requirements": {
    "min_unified_memory_gb": 8,
    "gpu_required": true,
    "tier_min": "entry"
  },

  "components": {
    "persona": true,
    "voice": true,
    "face": true,
    "tools": true
  },

  "permissions": ["audio.record", "camera.read", "spotify.control"]
}
```

| Campo | Tipo | Notas |
|---|---|---|
| `spec_version` | string | Versión del formato. Para compatibilidad futura. |
| `id` | string | Identificador único estilo reverse-DNS. Clave en la tienda. |
| `name`, `version`, `description` | string | Metadata de display. `version` = semver. |
| `author.name` | string | Nombre del creador. |
| `author.publisher_key_id` | string | ID de la llave pública que firma. `null` si no firmado. |
| `created` | ISO 8601 | Timestamp de empaquetado. |
| `license` | string | SPDX id. Importante para el ecosistema abierto. |
| `model.preferred` | string | Modelo ideal (id del registro de modelos). |
| `model.fallbacks` | string[] | Modelos alternativos en orden de preferencia. **Esto es lo que hace el matching por hardware.** |
| `model.min_context` | int | Contexto mínimo requerido. |
| `requirements.*` | — | El runtime chequea esto **antes** de cargar. `tier_min`: `entry` / `pro`. |
| `components` | bool map | Qué subcarpetas trae, para que el loader no busque de más. |
| `permissions` | string[] | Capacidades que la personalidad solicita. Ver §4. |

### 2.2 `persona/personality.json`

```json
{
  "traits": { "warmth": 0.7, "energy": 0.4, "playfulness": 0.5 },
  "drives": { "social": 0.6, "curiosity": 0.8, "rest": 0.3 },
  "homeostatic_initial": { "mood": 0.6, "energy": 0.7, "attention": 0.5 },
  "decay_rates": { "mood": 0.02, "energy": 0.05 }
}
```
Valores normalizados 0.0–1.0. `homeostatic_initial` alimenta tu mecánica de estado dinámico ya diseñada; `decay_rates` define cómo derivan con el tiempo/interacción.

### 2.3 `model.json` (opcional, override avanzado)
Solo si la personalidad necesita parámetros de inferencia propios:
```json
{ "temperature": 0.8, "top_p": 0.9, "repeat_penalty": 1.1, "num_predict": 512 }
```

### 2.4 `voice/voice.json`
```json
{
  "engine": "piper",
  "voice_id": "es_ES-nova-medium",
  "pitch": 1.0,
  "speed": 1.0
}
```

### 2.5 `face/display.json`
```json
{
  "resolution": [1080, 1920],
  "background": "#000000",
  "mode": "peppers_ghost",
  "clips_enabled": true,
  "face2d_enabled": true,
  "viseme_map": "face2d/visemes.json"
}
```

### 2.6 `tools/tools.json`
```json
{
  "tools": [
    { "id": "spotify.control", "permission": "spotify.control", "enabled": true },
    { "id": "calendar.read", "permission": "calendar.read", "enabled": false }
  ]
}
```
Cada tool referencia una capacidad del runtime y el permiso que exige. El runtime solo habilita las que (a) existen y (b) el usuario consintió.

---

## 3. Esquema de firma (Ed25519)

### Qué se firma
1. Al empaquetar, se calcula SHA-256 de **cada archivo** del zip (excepto `MANIFEST.sha256` y `signature.sig`) y se escribe `MANIFEST.sha256`:

```json
{
  "algorithm": "sha256",
  "files": {
    "manifest.json": "e3b0c442...",
    "persona/system_prompt.md": "a1d0c6e8...",
    "persona/personality.json": "9f86d081..."
  },
  "publisher_key_id": "ed25519:9f3a...c2",
  "signed_at": "2026-07-04T10:00:00Z"
}
```

2. Se serializa `MANIFEST.sha256` de forma **canónica** (claves ordenadas, UTF-8, sin espacios variables — usar `json.dumps(obj, sort_keys=True, separators=(",", ":"))`).
3. Se firma esa cadena canónica con la **llave privada Ed25519** del creador → `signature.sig` (firma cruda de 64 bytes, guardada en base64).

> Firmar el manifest de hashes (y no cada archivo) es eficiente: la firma cubre indirectamente todo el contenido, porque cambiar cualquier archivo cambia su hash y rompe la verificación.

### Flujo de verificación (al instalar/cargar)
```
1. ¿Existe signature.sig y MANIFEST.sha256?  No → nivel "community" (§3.1)
2. Leer publisher_key_id → buscar llave pública en el keyring local
   - Llave desconocida → nivel "community"
3. Verificar firma Ed25519 sobre la serialización canónica de MANIFEST.sha256
   - Inválida → nivel "rejected" (BLOQUEAR: el paquete fue manipulado o falsificado)
4. Recalcular SHA-256 de cada archivo y comparar contra MANIFEST.sha256
   - Cualquier mismatch / archivo faltante / archivo extra no listado → "rejected"
5. Todo OK → nivel "official" o "verified" según el keyring (§3.1)
```

### 3.1 Niveles de confianza
| Nivel | Condición | Comportamiento del runtime |
|---|---|---|
| `official` | Firmado por la llave del proyecto Mira | Carga sin fricción. |
| `verified` | Firmado por una llave del keyring de creadores confiables | Carga; muestra "creador verificado". |
| `community` | Sin firma, o firma con llave desconocida | Carga **con aviso**; permisos requieren consentimiento explícito (§4). |
| `rejected` | Firma presente pero inválida, o hashes no coinciden | **Bloquear.** Paquete manipulado. |

Filosofía: firmar da *confianza*, no *candado*. Un `.mira` sin firmar **sigue siendo utilizable** — solo que el usuario decide conscientemente. Esto preserva el carácter abierto y hackeable de la plataforma.

### 3.2 Gestión de llaves
- `mira keygen` genera un par Ed25519. La privada nunca sale del equipo del creador; la pública se publica (y en el futuro se registra en la tienda).
- El runtime mantiene un **keyring local**: `~/.mira/keyring/` con las llaves públicas confiables. La del proyecto Mira viene preinstalada.
- `key_id` = `"ed25519:" + hex(sha256(public_key_bytes)[:8])` u similar. Corto pero único.

---

## 4. Modelo de permisos (seguridad de tools)

El riesgo real de un formato abierto no es que copien una personalidad — es que alguien distribuya un `.mira` con tools maliciosas haciéndolo pasar por oficial. La firma cubre la autenticidad; los permisos cubren el consentimiento:

- Cada tool declara el `permission` que necesita (`audio.record`, `camera.read`, `network`, `filesystem.read`, `spotify.control`, `calendar.read`, etc.).
- Al instalar, el runtime muestra **qué permisos pide** la personalidad.
- Personalidad `community` (sin firmar) → todos los permisos requieren opt-in explícito, uno por uno.
- Personalidad `official`/`verified` → puede pre-aprobar un set base, pero permisos sensibles (cámara, micrófono, red) siempre se muestran.

---

## 5. Herramientas / stack sugerido (Python)

- **Firma:** librería `cryptography` (`ed25519.Ed25519PrivateKey` / `PublicKey`).
- **Contenedor:** `zipfile` de la stdlib.
- **Validación de esquemas:** `jsonschema`.
- **CLI:** `click` o `typer`.

CLI objetivo:
```
mira keygen                      # genera par de llaves
mira pack ./nova/ -o nova.mira   # empaqueta + genera MANIFEST.sha256
mira sign nova.mira --key priv   # firma → añade signature.sig
mira verify nova.mira            # verifica firma + hashes, imprime nivel de confianza
mira info nova.mira              # muestra manifest, permisos, requisitos
```

---

## 6. Plan de implementación (orden para Claude Code)

Construir por capas, cada una testeable antes de la siguiente. **No implementar todo de una.**

**Tarea 1 — Esqueleto del contenedor**
- [ ] Definir los JSON Schema de `manifest.json` y `personality.json`.
- [ ] `mira pack`: empaquetar una carpeta en `.mira`, validando el manifest contra el schema.
- [ ] `mira info`: leer y mostrar el manifest. **Milestone: crear y leer un `.mira` mínimo (solo manifest + system_prompt).**

**Tarea 2 — Hashing e integridad (sin firma todavía)**
- [ ] Generar `MANIFEST.sha256` al empaquetar.
- [ ] `mira verify`: recalcular hashes y detectar manipulación. **Milestone: `verify` detecta un archivo alterado.**

**Tarea 3 — Firma Ed25519**
- [ ] `mira keygen`.
- [ ] `mira sign`: firmar la serialización canónica de `MANIFEST.sha256`.
- [ ] Extender `verify` con verificación de firma + keyring + niveles de confianza. **Milestone: un `.mira` firmado da `official`; uno alterado da `rejected`.**

**Tarea 4 — Loader en el runtime**
- [ ] Función que, dado un `.mira`, cheque `requirements` contra el hardware actual, resuelva el modelo (`preferred` → `fallbacks`), verifique confianza y cargue la persona.
- [ ] Integrar el chequeo de permisos con consentimiento. **Milestone: el runtime rechaza una personalidad que pide un modelo/tier que el equipo no soporta, y carga una que sí.**

**Tarea 5 — Componentes ricos (después)**
- [ ] Cargar voz, face (clips + face2d), tools. Conectar con los subsistemas de Mira ya existentes.

### Criterios de validación
- Un `.mira` mínimo (solo manifest) empaqueta, verifica y carga.
- Alterar cualquier byte de un paquete firmado → `verify` devuelve `rejected`.
- Un paquete sin firma → carga como `community` con aviso, no se bloquea.
- El loader elige `qwen3:3b` en un Jetson y `qwen3:8b` en un DGX Spark a partir del mismo `.mira`.

---

## 7. Cómo usar este doc mañana con Claude Code

Sugerencia de primer prompt a Claude Code (en el directorio del proyecto):

> "Lee `mira-formato-spec.md`. Vamos a implementar la **Tarea 1** solamente: define los JSON Schema de `manifest.json` y `personality.json`, y crea una CLI en Python (typer) con los comandos `pack` e `info`. Incluye un `.mira` de ejemplo mínimo y un test que lo empaquete y lo lea de vuelta. No implementes firma ni hashing todavía."

Luego avanzás tarea por tarea, verificando cada milestone antes de seguir. Mismo principio que el roadmap: no pasás de capa sin que la anterior funcione.
