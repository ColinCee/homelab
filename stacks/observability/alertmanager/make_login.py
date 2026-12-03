"""Makes Alertmanager's login on the Beelink: `secrets/alertmanager_password`, a random one nobody
sees, and `secrets/alertmanager_web_config`, the web config holding its hash (docs/secrets.md).

    python3 stacks/observability/alertmanager/make_login.py [checkout]

To replace the login, run it from the desktop with `store_secret.py` (docs/secrets.md) and merge,
or the next deploy writes the old login back.
Standard library only: it runs on the host's /usr/bin/python3.
"""

from __future__ import annotations

import re
import secrets
import subprocess
import sys
from pathlib import Path

# The shared module, from this checkout (stacks/telemetry).
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "telemetry"))
import telemetry

USER = "homelab"
BCRYPT = re.compile(r"\$2[aby]\$\d\d\$[./A-Za-z0-9]{53}")


def caddy_image(checkout: Path) -> str:
    """The gateway's pinned Caddy, whose `hash-password` makes the hash: the host has no bcrypt."""
    compose = (checkout / "stacks/observability/compose.yaml").read_text(encoding="utf-8")
    found = re.search(r"^\s+image: (caddy:\S+@sha256:[0-9a-f]{64})$", compose, re.M)
    if not found:
        raise ValueError("no pinned caddy image in the observability compose.yaml")
    return str(found[1])


def web_config(hashed: str) -> str:
    if not BCRYPT.fullmatch(hashed):
        raise ValueError("caddy hash-password did not return a bcrypt hash")
    return f"basic_auth_users:\n  {USER}: {hashed}\n"


def hash_password(image: str, password: str) -> str:
    done = subprocess.run(
        ["docker", "run", "--rm", "--network", "none", "-i", image, "caddy", "hash-password"],
        input=password,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def main(checkout: Path) -> None:
    password = secrets.token_hex(32)
    config = web_config(hash_password(caddy_image(checkout), password))
    files = (("alertmanager_password", password + "\n"), ("alertmanager_web_config", config))
    for name, text in files:
        path = checkout / "secrets" / name
        # Replaced, not rewritten: a running container keeps the file it mounted, so every reader
        # changes login together at the next deploy, not some now and the rest then.
        telemetry.replace_file(path, text, 0o444)
    print(f"wrote alertmanager_password and alertmanager_web_config in {checkout / 'secrets'}")


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else Path.home() / "code/homelab")
