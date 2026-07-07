# `.mira` package format — implementation status

Spec: `docs/mira-format-spec.md` (v0.1). **Tasks 1–5** of the plan (§6) are
implemented: container + schemas, SHA-256 integrity, Ed25519 signing with
keyring and trust levels, **runtime loader** (`mira/pkg/loader.py`: hardware,
requirements, model resolution, consent, install) and **rich components with
runtime policy** (`mira/pkg/policy.py`: permission enforcement, voice, face,
tools). Remaining future work: an H.265 clip/viseme renderer for face, and
seeding `persona/memory_seed/` into RAG memory on install.

## Quick usage

```bash
cd ~/mira
./mira-cli pack examples/nova -o examples/nova.mira   # pack + validate + hashes
./mira-cli info examples/nova.mira                    # manifest, permissions, requirements
./mira-cli verify examples/nova.mira                  # trust level
./mira-cli keygen --name "Your Name" [--official]     # Ed25519 key pair
./mira-cli sign examples/nova.mira [--key ed25519:…]  # sign (with 1 key, uses it)
./mira-cli keyring                                    # trusted keys
./mira-cli hw                                         # hardware profile + tier
./mira-cli install pkg.mira [--dry-run|-y|--activate] # evaluate and install
./mira-cli home                                       # ~/.mira layout + installed
```

## Runtime filesystem (`~/.mira`)

Canonical layout in `mira/pkg/fs.py` (July 2026); `MIRA_HOME` env var
relocates it (that's how tests isolate themselves):

```
~/.mira/
├── keys/           # Ed25519 private keys (0700; files 0600) — never leave the machine
├── keyring/        # trusted public keys {key_id, public_key, name, level}
├── packages/       # extracted rich payloads (voice/, face/) per package id
├── cache/          # scratch space
└── installed.json  # registry of installed personas + granted permissions
```

Earlier installs kept `packages/` and `installed.json` inside the repo under
`data/`; `fs.migrate_legacy()` moves them over automatically the first time
the loader, the policy or `mira-cli home` touches the new layout.

Project (official) key generated Jul 4: `ed25519:37fa03bdc14e79b7`.

## Loader (Task 4)

- `evaluate_package()` — no side effects: trust (rejected blocks) →
  requirements vs hardware → model → permissions. `install_package()`
  materializes: writes `personas/<id_with_underscores>.json` (system_prompt →
  character_block/chat_static with `{user}` substituted; traits from
  personality.json) and registers in `~/.mira/installed.json` (granted/denied
  permissions included).
- **Install does NOT activate**: the persona becomes available; `--activate`
  changes `"persona"` in config.json and only touches `llm.core_model` if the
  model is already in Ollama (never points at an undownloaded model; raises
  `num_ctx` to the manifest's `min_context`).
- Model resolution: first candidate that fits the `unified_memory × 0.45`
  budget, estimating `~0.75 GB per B` of parameters (q4). On this Jetson
  (7.4 GB usable → 3.3 GB): 1b–3b yes, 8b no. `needs_pull` warns when an
  `ollama pull` is missing.
- `requirements.min_unified_memory_gb` is compared with an 8% tolerance:
  manifests declare NOMINAL memory ("an 8 GB machine") while /proc/meminfo
  reports usable memory (7.4 on the 8 GB Jetson).
- Tier: `pro` = ≥32 GB unified memory; otherwise `entry`.
- Sensitive permissions (`audio.*`, `camera.*`, `network`, `filesystem.*`)
  always require opt-in; at `community` level ALL of them do.
- Nova is installed (not activated) as persona `com_phoebe_nova`.

## Rich components and policy (Task 5)

- On install, `voice/` and `face/` are extracted to `~/.mira/packages/<id>/`;
  `voice.voice_id` is resolved against `voices/**/*.onnx` (name match) and
  `tools/tools.json` is registered; everything lands in the registry.
- **`mira/pkg/policy.py`** is applied in `agent.__init__` (after
  `load_config`, before building subsystems), ONLY if the active persona
  comes from a package, and mutates config **in memory** (config.json is
  untouched; if the module fails, Mira boots anyway):
  - Denied permission → capability off + tools out of the allowlist:
    `audio.record`→mic, `camera.read`→camera+`capture_frame/detect_objects/
    describe_scene`, `spotify.control`→music+`play/pause/next/volume`,
    `network`→`web_search`. Permissions only RESTRICT (whatever the user has
    off in config stays off). Tools with `enabled: false` in the package also
    leave the allowlist.
  - Package voice → `voice.voice_model` (if resolved) and
    `voice.length_scale` = 1/speed (audio.py passes `--length_scale` to piper).
  - Face: if it ships state folders with PNGs (`face/<state>/*.png` or
    `face/face2d/<state>/*.png`) → `ui.faces_dir` points there
    (`ui.faces_enabled` still rules); H.265 clips/visemes are ignored with a
    note (renderer pending).

## Code

- `mira/pkg/` — runtime-independent subpackage (importing it does not load
  YOLO/audio/etc.): `container.py` (pack/info/read), `integrity.py` (SHA-256 +
  canonical serialization), `signing.py` (keys, signing, verification,
  levels), `loader.py`, `policy.py`, `fs.py` (home layout), `cli.py` (typer),
  `schemas/*.schema.json`.
- `mira-cli` — bash wrapper (activates the venv, `python -m mira.pkg`). It
  does not `cd`: relative paths resolve from wherever you invoke it.
- `examples/nova/` — the spec's example personality; `examples/nova.mira`
  packed and **signed with the project key**.
- `tests/` — 32 tests (`test_pkg.py`, `test_loader.py`, `test_policy.py`,
  `test_fs.py`): `PYTHONPATH=. venv/bin/python -m pytest tests/ -v`

## Implementation decisions (within what the spec left open)

- `pack` always generates `MANIFEST.sha256` (signed or not); `sign` rewrites
  the zip: sets `author.publisher_key_id` in the manifest, regenerates hashes
  with `publisher_key_id`/`signed_at` and adds `signature.sig` (base64 of 64
  bytes).
- The signature covers the canonical serialization (`sort_keys`, no spaces) of
  the parsed MANIFEST, so the file itself may be pretty-printed.
- Verification: bad/extra/missing hashes → `rejected` even without signature;
  no signature or unknown key → `community`; invalid signature → `rejected`;
  valid → the key's level in the keyring.
- CLI built on `typer` (already on the system); `jsonschema` and `pytest`
  installed in the venv (numpy stayed at 1.26.4).
- `verify` exits with code 1 on `rejected` (scriptable).
