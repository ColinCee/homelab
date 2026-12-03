"""Write each value of secrets.sops.yaml to secrets/<name> before a deploy reads them.

Usage: render_secrets.py [--dry-run]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from collections.abc import Callable, Mapping
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "telemetry"))
import telemetry

ENCRYPTED = "secrets.sops.yaml"
VERSIONS = "ci-runner/versions.env"
SOPS_URL = "https://github.com/getsops/sops/releases/download/{v}/sops-{v}.linux.amd64"
NAME = re.compile(r"[a-z0-9_]+")

Fetch = Callable[[str], bytes]
Decrypt = Callable[[Path, Path], bytes]


class RenderError(RuntimeError):
    """Secrets could not be rendered; the message names no value."""


def sops_binary(repo_root: Path, cache: Path, fetch: Fetch = telemetry.http) -> Path:
    """The SOPS release pinned in versions.env, downloaded once and checked against its hash."""
    pins = dict(
        line.split("=", 1)
        for line in (repo_root / VERSIONS).read_text(encoding="utf-8").splitlines()
        if line.startswith("SOPS_")
    )
    version, sha256 = pins["SOPS_VERSION"], pins["SOPS_SHA256"]
    binary = cache / f"sops-{version}"
    # Checked on every run too: anything running as colin could swap the cached file.
    if binary.is_file() and hashlib.sha256(binary.read_bytes()).hexdigest() == sha256:
        return binary
    data = fetch(SOPS_URL.format(v=version))
    if hashlib.sha256(data).hexdigest() != sha256:
        raise RenderError(f"sops {version}: download does not match SOPS_SHA256 in {VERSIONS}")
    cache.mkdir(parents=True, exist_ok=True)
    telemetry.replace_file(binary, data, mode=0o755)
    return binary


def _decrypt(sops: Path, encrypted: Path) -> bytes:
    done = subprocess.run(
        [str(sops), "decrypt", "--output-type", "json", str(encrypted)],
        capture_output=True,
        timeout=60,
        check=False,
    )
    if done.returncode != 0:
        # SOPS's errors name keys and files, never values.
        raise RenderError(
            f"sops could not decrypt {encrypted.name}: {done.stderr.decode().strip()}"
        )
    return done.stdout


def values(decrypted: bytes) -> Mapping[str, bytes]:
    """Each secret's file name and bytes."""
    found: dict[str, bytes] = {}
    for name, value in json.loads(decrypted).items():
        if name == "sops":
            continue
        if not NAME.fullmatch(name) or not isinstance(value, str):
            raise RenderError(f"{ENCRYPTED}: {name!r} is not a lower-case name with a text value")
        found[name] = value.encode()
    return found


def render(
    repo_root: Path,
    *,
    dry_run: bool = False,
    cache: Path | None = None,
    decrypt: Decrypt = _decrypt,
    fetch: Fetch = telemetry.http,
) -> tuple[str, ...]:
    """Name the secret files whose bytes differ and, unless a dry run, replace them."""
    encrypted = repo_root / ENCRYPTED
    if not encrypted.is_file():
        return ()
    sops = sops_binary(repo_root, cache or Path.home() / ".cache" / "homelab", fetch)
    secrets_dir = repo_root / "secrets"
    changed = []
    for name, data in sorted(values(decrypt(sops, encrypted)).items()):
        target = secrets_dir / name
        # Rewriting an unchanged file would redeploy its stacks (deploy.stacks_with_secrets_since).
        if target.is_file() and target.read_bytes() == data:
            continue
        changed.append(name)
        if not dry_run:
            secrets_dir.mkdir(mode=0o700, exist_ok=True)
            telemetry.replace_file(target, data, mode=0o444)
    return tuple(changed)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="change no file")
    args = parser.parse_args()
    try:
        changed = render(Path(__file__).resolve().parents[2], dry_run=args.dry_run)
    except (RenderError, OSError) as exc:
        print(exc, file=sys.stderr)
        return 1
    print("\n".join(changed) or "no secret file differs")
    return 0


if __name__ == "__main__":
    sys.exit(main())
