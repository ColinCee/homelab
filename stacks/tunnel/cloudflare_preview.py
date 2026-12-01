"""Shows what this checkout's cloudflare.py would change: `mise run cloudflare:preview`.

Only the Beelink holds the token and Pulumi's state, so the file runs there, in a one-off copy of
the cloudflare service, against what is live. Nothing is changed.
"""

import subprocess
import sys
from pathlib import Path

BEELINK = "colin@beelink.tail4f465e.ts.net"
PROGRAM = Path(__file__).with_name("cloudflare.py")


def command() -> list[str]:
    # The program arrives on stdin, so the Beelink's checkout can stay on main.
    remote = (
        "cd ~/code/homelab/stacks/tunnel && docker compose run --rm -T --no-deps --pull never"
        " cloudflare python3 - preview"
    )
    return ["ssh", BEELINK, remote]


def main() -> int:
    with PROGRAM.open("rb") as program:
        return subprocess.run(command(), stdin=program, check=False).returncode


if __name__ == "__main__":
    sys.exit(main())
