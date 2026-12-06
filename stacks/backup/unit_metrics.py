"""The backup units' metrics for Prometheus (prometheus/rules.yml), run by their units from the
checkout on the host's /usr/bin/python3:

    unit_metrics.py upkeep   when upkeep last succeeded or failed (backup-upkeep.service)
"""

from __future__ import annotations

import logging
import os
import sys
import time
from pathlib import Path

# The shared module, from this checkout (stacks/telemetry).
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "telemetry"))
import telemetry

METRICS = Path("/var/lib/homelab-metrics")
log = logging.getLogger("backup-unit-metrics")


def upkeep(service_result: str, now: float, out: Path) -> None:
    # SERVICE_RESULT, which systemd gives ExecStopPost.
    result = "success" if service_result == "success" else "failure"
    line = f"homelab_upkeep_last_{result}_timestamp_seconds {int(now)}\n"
    telemetry.replace_file(out / f"upkeep-{result}.prom", line)


def main(argv: list[str]) -> int:
    match argv:
        case ["upkeep"]:
            upkeep(os.environ.get("SERVICE_RESULT", ""), time.time(), METRICS)
        case _:
            log.error("usage: unit_metrics.py upkeep")
            return 2
    return 0


if __name__ == "__main__":
    telemetry.start()
    raise SystemExit(main(sys.argv[1:]))
