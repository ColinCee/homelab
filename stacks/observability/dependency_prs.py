"""Write when the oldest open Renovate pull request was opened to dependency-prs.prom, for "A
dependency update is stuck" (prometheus/rules.yml). Run hourly as Colin by
observability-dependency-prs.timer, from the checkout on the host's /usr/bin/python3. The repository
is public, so GitHub answers without a login.
"""

from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path
from typing import Any

# The shared module, from this checkout (stacks/telemetry).
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "telemetry"))
import telemetry

OUT = Path("/var/lib/homelab-metrics/dependency-prs.prom")
METRIC = "homelab_dependency_pr_oldest_opened_timestamp_seconds"
PULLS = "https://api.github.com/repos/ColinCee/homelab/pulls?state=open&per_page=100"
RENOVATE = "renovate[bot]"


def open_prs() -> list[dict[str, Any]]:
    """Fails when GitHub does not answer, so the old file stays and its stopped rule fires."""
    return telemetry.http_json(PULLS, headers={"Accept": "application/vnd.github+json"}, tries=3)


def render(prs: list[dict[str, Any]]) -> str:
    lines = [
        f"# HELP {METRIC} When the oldest open Renovate pull request was opened.",
        f"# TYPE {METRIC} gauge",
    ]
    opened = [
        datetime.fromisoformat(pr["created_at"]).timestamp()
        for pr in prs
        if pr["user"]["login"] == RENOVATE
    ]
    if opened:
        lines.append(f"{METRIC} {min(opened):.0f}")
    return "\n".join(lines) + "\n"


def main() -> None:
    telemetry.replace_file(OUT, render(open_prs()))


if __name__ == "__main__":
    telemetry.start()
    main()
