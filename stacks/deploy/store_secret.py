"""Copy secrets Beelink made (secrets/<name>) into secrets.sops.yaml, from the desktop.

Usage: uv run stacks/deploy/store_secret.py NAME..., then merge: until then, each deploy writes the
old values back.
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from render_secrets import ENCRYPTED, NAME

Runner = Callable[..., subprocess.CompletedProcess[bytes]]
ROOT = Path(__file__).resolve().parents[2]


def store(name: str, runner: Runner = subprocess.run) -> None:
    if not NAME.fullmatch(name):
        raise ValueError(f"{name!r} is not a secret file name")
    value = runner(
        ["ssh", "beelink", f"cat ~/code/homelab/secrets/{name}"],
        capture_output=True,
        check=True,
        timeout=60,
    ).stdout
    runner(
        ["sops", "set", "--value-stdin", ENCRYPTED, json.dumps([name])],
        input=json.dumps(value.decode()).encode(),
        cwd=ROOT,
        check=True,
        timeout=60,
    )


if __name__ == "__main__":
    for name in sys.argv[1:]:
        store(name)
