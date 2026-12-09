"""Counts the connectors running the Beelink's tunnel each minute and writes the count where Alloy's
textfile collector reads it (/var/lib/homelab-metrics), for intrusion.yml's tunnel-connector-added.
The Beelink runs one; another is someone running the tunnel's token elsewhere, who would answer for
its public names. It runs beside cloudflare.py's apply, with the token that already reads the tunnel
there, so no second container holds one."""

from __future__ import annotations

import logging
import time
import urllib.parse
from pathlib import Path
from typing import Any

import telemetry

API = "https://api.cloudflare.com/client/v4"
ZONE = "colincheung.dev"
TUNNEL = "beelink"
OUT = Path("/metrics/tunnel-connectors.prom")
EVERY_S = 60
# A blip at Cloudflare is a warning; still failing 10 minutes on, an error.
ERROR_AFTER_S = 600
log = logging.getLogger("connectors")


def get(path: str, token: str) -> Any:  # noqa: ANN401 - Cloudflare's JSON, read as its API documents it
    answer = telemetry.http_json(
        API + path, headers={"Authorization": f"Bearer {token}"}, timeout=20, tries=2
    )
    return answer["result"]


def connections_path(token: str) -> str:
    """The tunnel's connections, in the zone's account, as cloudflare.py finds them."""
    [zone] = get(f"/zones?{urllib.parse.urlencode({'name': ZONE})}", token)
    account = zone["account"]["id"]
    query = urllib.parse.urlencode({"name": TUNNEL, "is_deleted": "false"})
    [tunnel] = get(f"/accounts/{account}/cfd_tunnel?{query}", token)
    return f"/accounts/{account}/cfd_tunnel/{tunnel['id']}/connections"


def live(clients: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Connectors with a live connection: one left waiting to reconnect after a restart is gone. A
    connection without the field counts as live, so its dropping alerts rather than hides one."""
    return [
        client
        for client in clients
        if any(not conn.get("is_pending_reconnect") for conn in client.get("conns") or [])
    ]


def render(count: int, now: float) -> str:
    return (
        "# HELP homelab_tunnel_connectors Connectors running the Beelink's tunnel, as Cloudflare"
        " counts them.\n"
        "# TYPE homelab_tunnel_connectors gauge\n"
        f"homelab_tunnel_connectors {count}\n"
        "# HELP homelab_tunnel_connectors_timestamp_seconds When they were last counted.\n"
        "# TYPE homelab_tunnel_connectors_timestamp_seconds gauge\n"
        f"homelab_tunnel_connectors_timestamp_seconds {now:.0f}\n"
    )


def count_once(token: str, path: str | None, failures: telemetry.Failures) -> str | None:
    """Writes the count and returns the connections path for the next minute; None to find it
    again after a failure, in case the tunnel was made anew."""
    try:
        path = path or connections_path(token)
        running = live(get(path, token))
    except (OSError, KeyError, TypeError, ValueError) as e:
        log.log(failures.level(e), "cannot count", extra={"error": str(e)})
        return None
    failures.ok()
    if len(running) > 1:
        # For tunnel-connector-added's action: which is not the Beelink.
        for client in running:
            conn = (client.get("conns") or [{}])[0]
            log.warning(
                "connector",
                extra={
                    "id": client.get("id"),
                    "version": client.get("version"),
                    "origin_ip": conn.get("origin_ip"),
                    "colo": conn.get("colo_name"),
                },
            )
    telemetry.replace_file(OUT, render(len(running), time.time()))
    return path


def watch(token: str) -> None:
    """Counts each minute, forever; cloudflare.py runs it in a thread of its own."""
    failures = telemetry.Failures(ERROR_AFTER_S)
    path = None
    while True:
        started = time.time()
        path = count_once(token, path, failures)
        time.sleep(max(1.0, EVERY_S - (time.time() - started)))
