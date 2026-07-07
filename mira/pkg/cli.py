"""CLI del formato .mira (spec §5): keygen, pack, sign, verify, info, keyring."""
from __future__ import annotations

import json
from pathlib import Path

import typer

from . import container, fs, signing
from .container import PackageError

app = typer.Typer(help="Formato de paquete de personalidad .mira (spec v0.1)",
                  no_args_is_help=True, add_completion=False)

LEVEL_STYLE = {"official": ("OFFICIAL", typer.colors.GREEN),
               "verified": ("VERIFIED", typer.colors.CYAN),
               "community": ("COMMUNITY", typer.colors.YELLOW),
               "rejected": ("REJECTED", typer.colors.RED)}


def _fail(msg: str) -> None:
    typer.secho(f"error: {msg}", fg=typer.colors.RED, err=True)
    raise typer.Exit(1)


@app.command()
def home():
    """Show (and initialize) the ~/.mira runtime filesystem layout."""
    from ..config import ROOT
    fs.ensure_layout()
    for note in fs.migrate_legacy(ROOT):
        typer.secho(f"migrated {note}", fg=typer.colors.YELLOW)
    registry = fs.read_registry()
    rows = [
        ("home", fs.mira_home(), ""),
        ("keys", fs.keys_dir(),
         f"{len(list(fs.keys_dir().glob('*')))} private key(s)"),
        ("keyring", fs.keyring_dir(),
         f"{len(list(fs.keyring_dir().glob('*.json')))} trusted key(s)"),
        ("packages", fs.packages_dir(),
         f"{len(list(fs.packages_dir().iterdir()))} payload(s)"),
        ("cache", fs.cache_dir(), ""),
        ("registry", fs.registry_path(),
         f"{len(registry)} installed persona(s)"),
    ]
    for label, path, extra in rows:
        typer.echo(f"{label:9} {path}" + (f"  ({extra})" if extra else ""))
    for pkg_id, entry in registry.items():
        typer.echo(f"  · {pkg_id} v{entry.get('version', '?')} "
                   f"[{entry.get('trust_level', '?')}] "
                   f"persona={entry.get('persona_key', '?')}")


@app.command()
def keygen(name: str = typer.Option(..., "--name", "-n", help="Nombre del creador"),
           official: bool = typer.Option(
               False, help="Marcar como llave del proyecto (nivel official)")):
    """Genera un par de llaves Ed25519 y confía la pública en el keyring."""
    e = signing.keygen(name, official=official)
    typer.echo(f"key_id : {e['key_id']}  ({e['level']})")
    typer.echo(f"privada: {e['private_key_path']}  (¡no la compartas!)")
    typer.echo(f"pública: confiada en {signing.keyring_dir()}")


@app.command()
def pack(src: Path = typer.Argument(..., help="Carpeta de la personalidad"),
         output: Path = typer.Option(None, "--output", "-o", help="Ruta del .mira")):
    """Empaqueta una carpeta en .mira (valida schemas, genera MANIFEST.sha256)."""
    try:
        out = container.pack(src, output)
    except PackageError as e:
        _fail(str(e))
    m = container.read_manifest(out)
    typer.secho(f"✓ {out} — {m['name']} v{m['version']} ({m['id']})",
                fg=typer.colors.GREEN)


@app.command()
def sign(package: Path = typer.Argument(..., help="Paquete .mira a firmar"),
         key: str = typer.Option(None, "--key", "-k",
                                 help="key_id o ruta de la llave privada")):
    """Firma un .mira con Ed25519 (añade signature.sig y regenera hashes)."""
    try:
        r = signing.sign_package(package, key)
    except PackageError as e:
        _fail(str(e))
    typer.secho(f"✓ firmado con {r['key_id']} ({r['signed_at']})",
                fg=typer.colors.GREEN)


@app.command()
def verify(package: Path = typer.Argument(..., help="Paquete .mira a verificar")):
    """Verifica hashes y firma; imprime el nivel de confianza (spec §3.1)."""
    try:
        r = signing.verify_package(package)
    except PackageError as e:
        _fail(str(e))
    label, color = LEVEL_STYLE[r["level"]]
    typer.secho(f"{label}", fg=color, bold=True, nl=False)
    who = f" — {r['publisher']} ({r['key_id']})" if r["publisher"] else ""
    typer.echo(who if who else "")
    for n in r["notes"]:
        typer.echo(f"  · {n}")
    for p in r["problems"]:
        typer.secho(f"  ✗ {p}", fg=typer.colors.RED)
    if r["level"] == "rejected":
        typer.secho("BLOQUEADO: no cargar este paquete.", fg=typer.colors.RED)
        raise typer.Exit(1)


@app.command()
def info(package: Path = typer.Argument(..., help="Paquete .mira")):
    """Muestra manifest, permisos, requisitos y contenido."""
    try:
        i = container.info(package)
    except PackageError as e:
        _fail(str(e))
    m = i["manifest"]
    a = m.get("author", {})
    typer.secho(f"{m.get('name', '?')} v{m.get('version', '?')}", bold=True)
    typer.echo(f"  id        : {m.get('id', '?')}   (spec {m.get('spec_version', '?')})")
    typer.echo(f"  descripción: {m.get('description', '—')}")
    typer.echo(f"  autor     : {a.get('name', '—')}  "
               f"[{a.get('publisher_key_id') or 'sin firmar'}]")
    typer.echo(f"  licencia  : {m.get('license', '—')}   creado: {m.get('created', '—')}")
    mo = m.get("model", {})
    if mo:
        typer.echo(f"  modelo    : {mo.get('preferred')}  "
                   f"(fallbacks: {', '.join(mo.get('fallbacks', [])) or '—'}; "
                   f"ctx ≥ {mo.get('min_context', '—')})")
    rq = m.get("requirements", {})
    if rq:
        typer.echo(f"  requisitos: {json.dumps(rq, ensure_ascii=False)}")
    perms = m.get("permissions", [])
    typer.echo(f"  permisos  : {', '.join(perms) if perms else 'ninguno'}")
    comps = [k for k, v in m.get("components", {}).items() if v]
    if comps:
        typer.echo(f"  componentes: {', '.join(comps)}")
    typer.echo(f"  firmado   : {'sí' if i['has_signature'] else 'no'}")
    typer.echo("  contenido :")
    for f in i["files"]:
        typer.echo(f"    - {f}")


@app.command()
def hw():
    """Muestra el perfil de hardware detectado (memoria, GPU, tier)."""
    from . import loader
    p = loader.hardware_profile()
    typer.secho(p["name"], bold=True)
    typer.echo(f"  memoria unificada: {p['unified_memory_gb']} GB")
    typer.echo(f"  GPU: {'sí' if p['gpu'] else 'no'}   tier: {p['tier']}")
    typer.echo(f"  presupuesto de modelo: "
               f"~{p['unified_memory_gb'] * loader.MODEL_BUDGET_FRACTION:.1f} GB")


@app.command()
def install(package: Path = typer.Argument(..., help="Paquete .mira"),
            dry_run: bool = typer.Option(False, "--dry-run",
                                         help="Solo evaluar, sin instalar"),
            yes: bool = typer.Option(False, "--yes", "-y",
                                     help="Conceder todos los permisos sin preguntar"),
            activate: bool = typer.Option(False, "--activate",
                                          help="Además, activarla en config.json")):
    """Evalúa e instala una personalidad: confianza → hardware → modelo → permisos."""
    from . import loader
    try:
        ev = loader.evaluate_package(package,
                                     installed_models=loader.ollama_models())
    except PackageError as e:
        _fail(str(e))

    m, trust = ev["manifest"], ev["trust"]
    label, color = LEVEL_STYLE[trust["level"]]
    typer.secho(f"{m['name']} v{m['version']} — ", bold=True, nl=False)
    typer.secho(label, fg=color, bold=True)
    for n in trust["notes"]:
        typer.echo(f"  · {n}")
    hw_p = ev["hardware"]
    typer.echo(f"  equipo: {hw_p['name']} ({hw_p['unified_memory_gb']} GB, "
               f"tier {hw_p['tier']})")

    if not ev["loadable"]:
        typer.secho(f"✗ NO se puede cargar: {ev['blocked_reason']}",
                    fg=typer.colors.RED)
        raise typer.Exit(1)

    mo = ev["model"]
    typer.secho(f"  modelo: {mo['model']}"
                + (" (falta: ollama pull …)" if mo["needs_pull"] else " (instalado)"),
                fg=typer.colors.CYAN)
    for s in mo["skipped"]:
        typer.echo(f"    descartado {s}")

    consents = ev["consents"]
    if consents["auto"]:
        typer.echo(f"  permisos pre-aprobados ({trust['level']}): "
                   f"{', '.join(consents['auto'])}")
    if dry_run:
        if consents["ask"]:
            typer.echo(f"  pedirían consentimiento: {', '.join(consents['ask'])}")
        typer.secho("✓ evaluación OK (dry-run: no se instaló nada)",
                    fg=typer.colors.GREEN)
        return

    granted = []
    for p in consents["ask"]:
        if yes or typer.confirm(f"  ¿Conceder permiso '{p}'?", default=False):
            granted.append(p)

    try:
        r = loader.install_package(package, granted, activate=activate,
                                   installed_models=loader.ollama_models())
    except PackageError as e:
        _fail(str(e))
    typer.secho(f"✓ instalada como persona '{r['persona_key']}' "
                f"({r['persona_file']})", fg=typer.colors.GREEN)
    v = r.get("voice")
    if v:
        typer.echo(f"  voz: {v['voice_id']} → "
                   + (v["model"] or "no encontrada en voices/ (se mantiene la actual)"))
    f = r.get("face")
    if f:
        typer.echo("  cara: " + (f"estados PNG en {f['dir']}" if f["compatible"]
                                 else "clips/visemes (renderer pendiente, se ignora)"))
    if r.get("tools"):
        typer.echo("  tools: " + ", ".join(
            f"{t}{'' if on else ' (off)'}" for t, on in r["tools"].items()))
    if r["denied"]:
        typer.secho(f"  permisos denegados: {', '.join(r['denied'])}",
                    fg=typer.colors.YELLOW)
    if r["activated"]:
        typer.echo("  activada en config.json"
                   + ("" if r["model_set"] else
                      f" (core_model NO cambiado: falta ollama pull {mo['model']})"))
        typer.echo("  reinicia Mira para aplicar")
    else:
        typer.echo(f"  para activarla: \"persona\": \"{r['persona_key']}\" "
                   f"en config.json (o --activate)")


@app.command()
def keyring():
    """Lista las llaves públicas confiables del keyring local."""
    entries = signing.keyring_entries()
    if not entries:
        typer.echo(f"keyring vacío ({signing.keyring_dir()})")
        return
    for e in entries.values():
        label, color = LEVEL_STYLE.get(e.get("level", "verified"),
                                       LEVEL_STYLE["verified"])
        typer.secho(f"{label:9}", fg=color, nl=False)
        typer.echo(f" {e['key_id']}  {e.get('name', '?')}  (desde {e.get('added', '?')})")
