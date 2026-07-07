"""CLI for the .mira format (spec §5): keygen, pack, sign, verify, info, keyring."""
from __future__ import annotations

import json
from pathlib import Path

import typer

from . import container, fs, signing
from .container import PackageError

app = typer.Typer(help=".mira personality package format (spec v0.1)",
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
def keygen(name: str = typer.Option(..., "--name", "-n", help="Creator name"),
           official: bool = typer.Option(
               False, help="Mark as the project's key (official level)")):
    """Generates an Ed25519 keypair and trusts the public one in the keyring."""
    e = signing.keygen(name, official=official)
    typer.echo(f"key_id : {e['key_id']}  ({e['level']})")
    typer.echo(f"private: {e['private_key_path']}  (don't share it!)")
    typer.echo(f"public : trusted in {signing.keyring_dir()}")


@app.command()
def pack(src: Path = typer.Argument(..., help="Personality folder"),
         output: Path = typer.Option(None, "--output", "-o", help="Path of the .mira")):
    """Packs a folder into a .mira (validates schemas, generates MANIFEST.sha256)."""
    try:
        out = container.pack(src, output)
    except PackageError as e:
        _fail(str(e))
    m = container.read_manifest(out)
    typer.secho(f"✓ {out} — {m['name']} v{m['version']} ({m['id']})",
                fg=typer.colors.GREEN)


@app.command()
def sign(package: Path = typer.Argument(..., help=".mira package to sign"),
         key: str = typer.Option(None, "--key", "-k",
                                 help="key_id or path of the private key")):
    """Signs a .mira with Ed25519 (adds signature.sig and regenerates hashes)."""
    try:
        r = signing.sign_package(package, key)
    except PackageError as e:
        _fail(str(e))
    typer.secho(f"✓ signed with {r['key_id']} ({r['signed_at']})",
                fg=typer.colors.GREEN)


@app.command()
def verify(package: Path = typer.Argument(..., help=".mira package to verify")):
    """Verifies hashes and signature; prints the trust level (spec §3.1)."""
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
        typer.secho("BLOCKED: do not load this package.", fg=typer.colors.RED)
        raise typer.Exit(1)


@app.command()
def info(package: Path = typer.Argument(..., help=".mira package")):
    """Shows the manifest, permissions, requirements, and contents."""
    try:
        i = container.info(package)
    except PackageError as e:
        _fail(str(e))
    m = i["manifest"]
    a = m.get("author", {})
    typer.secho(f"{m.get('name', '?')} v{m.get('version', '?')}", bold=True)
    typer.echo(f"  id        : {m.get('id', '?')}   (spec {m.get('spec_version', '?')})")
    typer.echo(f"  description: {m.get('description', '—')}")
    typer.echo(f"  author    : {a.get('name', '—')}  "
               f"[{a.get('publisher_key_id') or 'unsigned'}]")
    typer.echo(f"  license   : {m.get('license', '—')}   created: {m.get('created', '—')}")
    mo = m.get("model", {})
    if mo:
        typer.echo(f"  model     : {mo.get('preferred')}  "
                   f"(fallbacks: {', '.join(mo.get('fallbacks', [])) or '—'}; "
                   f"ctx ≥ {mo.get('min_context', '—')})")
    rq = m.get("requirements", {})
    if rq:
        typer.echo(f"  requirements: {json.dumps(rq, ensure_ascii=False)}")
    perms = m.get("permissions", [])
    typer.echo(f"  permissions: {', '.join(perms) if perms else 'none'}")
    comps = [k for k, v in m.get("components", {}).items() if v]
    if comps:
        typer.echo(f"  components: {', '.join(comps)}")
    typer.echo(f"  signed    : {'yes' if i['has_signature'] else 'no'}")
    typer.echo("  contents  :")
    for f in i["files"]:
        typer.echo(f"    - {f}")


@app.command()
def hw():
    """Shows the detected hardware profile (memory, GPU, tier)."""
    from . import loader
    p = loader.hardware_profile()
    typer.secho(p["name"], bold=True)
    typer.echo(f"  unified memory: {p['unified_memory_gb']} GB")
    typer.echo(f"  GPU: {'yes' if p['gpu'] else 'no'}   tier: {p['tier']}")
    typer.echo(f"  model budget: "
               f"~{p['unified_memory_gb'] * loader.MODEL_BUDGET_FRACTION:.1f} GB")


@app.command()
def install(package: Path = typer.Argument(..., help=".mira package"),
            dry_run: bool = typer.Option(False, "--dry-run",
                                         help="Only evaluate, don't install"),
            yes: bool = typer.Option(False, "--yes", "-y",
                                     help="Grant all permissions without asking"),
            activate: bool = typer.Option(False, "--activate",
                                          help="Also activate it in config.json")):
    """Evaluates and installs a personality: trust -> hardware -> model -> permissions."""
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
    typer.echo(f"  device: {hw_p['name']} ({hw_p['unified_memory_gb']} GB, "
               f"tier {hw_p['tier']})")

    if not ev["loadable"]:
        typer.secho(f"✗ CANNOT load: {ev['blocked_reason']}",
                    fg=typer.colors.RED)
        raise typer.Exit(1)

    mo = ev["model"]
    typer.secho(f"  model: {mo['model']}"
                + (" (missing: ollama pull …)" if mo["needs_pull"] else " (installed)"),
                fg=typer.colors.CYAN)
    for s in mo["skipped"]:
        typer.echo(f"    skipped {s}")

    consents = ev["consents"]
    if consents["auto"]:
        typer.echo(f"  pre-approved permissions ({trust['level']}): "
                   f"{', '.join(consents['auto'])}")
    if dry_run:
        if consents["ask"]:
            typer.echo(f"  would ask for consent: {', '.join(consents['ask'])}")
        typer.secho("✓ evaluation OK (dry-run: nothing was installed)",
                    fg=typer.colors.GREEN)
        return

    granted = []
    for p in consents["ask"]:
        if yes or typer.confirm(f"  Grant permission '{p}'?", default=False):
            granted.append(p)

    try:
        r = loader.install_package(package, granted, activate=activate,
                                   installed_models=loader.ollama_models())
    except PackageError as e:
        _fail(str(e))
    typer.secho(f"✓ installed as persona '{r['persona_key']}' "
                f"({r['persona_file']})", fg=typer.colors.GREEN)
    v = r.get("voice")
    if v:
        typer.echo(f"  voice: {v['voice_id']} → "
                   + (v["model"] or "not found in voices/ (keeping the current one)"))
    f = r.get("face")
    if f:
        typer.echo("  face: " + (f"PNG states in {f['dir']}" if f["compatible"]
                                 else "clips/visemes (no renderer yet, ignoring)"))
    if r.get("tools"):
        typer.echo("  tools: " + ", ".join(
            f"{t}{'' if on else ' (off)'}" for t, on in r["tools"].items()))
    if r["denied"]:
        typer.secho(f"  denied permissions: {', '.join(r['denied'])}",
                    fg=typer.colors.YELLOW)
    if r["activated"]:
        typer.echo("  activated in config.json"
                   + ("" if r["model_set"] else
                      f" (core_model NOT changed: needs ollama pull {mo['model']})"))
        typer.echo("  restart Mira to apply")
    else:
        typer.echo(f"  to activate it: \"persona\": \"{r['persona_key']}\" "
                   f"in config.json (or --activate)")


@app.command()
def keyring():
    """Lists the trusted public keys in the local keyring."""
    entries = signing.keyring_entries()
    if not entries:
        typer.echo(f"empty keyring ({signing.keyring_dir()})")
        return
    for e in entries.values():
        label, color = LEVEL_STYLE.get(e.get("level", "verified"),
                                       LEVEL_STYLE["verified"])
        typer.secho(f"{label:9}", fg=color, nl=False)
        typer.echo(f" {e['key_id']}  {e.get('name', '?')}  (since {e.get('added', '?')})")
