"""Write what the intrusion alerts read (prometheus/intrusion.yml) to security.prom:
the last hour's CI-host installs, SSH logins and cloudflared's blocked calls out from the
journal, every tailnet device and when it was added, and every way into the Beelink: Colin's
SSH keys, the accounts that can log in and the members of the groups that are root in all but
name.
Also two host facts for group homelab: whether a reboot waits, and how many security updates
wait; unattended-upgrades should clear both within a day.
A device, an SSH login's device or a way in is known="true" only if it was there at the first
run (STATE, WAYS_STATE), so the repository names none.

A host job, not a container, so no container needs a path to the host or its Tailscale. (Alloy
reads the journal too, for the log store, without sudo's or tailscaled's lines.) Installed by
ci-runner/install_host.py, run each minute by
homelab-security-facts.timer. On any error the old file stays and the unit fails, so "Security
checks stopped" fires.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from collections.abc import Iterable, Set
from datetime import datetime
from pathlib import Path
from typing import Any

import telemetry

OUT = Path("/var/lib/homelab-metrics/security.prom")
# In the unit's StateDirectory. Delete this file to learn the tailnet as it is now.
STATE = Path("/var/lib/homelab-security-facts/known-devices.json")
# Its own file, so learning a new device again (deleting STATE) does not also bless a planted key.
WAYS_STATE = STATE.with_name("known-ways-in.json")
# Colin's key files, which the unit binds here: it may not read his home. Root's are not read: sshd
# refuses root, and the tailnet policy lets Tailscale SSH in as colin alone.
KEY_FILES = tuple(
    Path("/run/homelab-facts/colin") / name for name in ("authorized_keys", "authorized_keys2")
)
# Whoever is in one can become root with no password.
ROOT_GROUPS = ("sudo", "docker", "lxd", "admin", "root")
NO_LOGIN = ("/nologin", "/false", "/sync")
# Written by packages that need a reboot; gone after one, as /run is in memory.
REBOOT = Path("/run/reboot-required")
# apt-check's summary, rewritten after each `apt update` and dpkg run (update-notifier's hook).
UPDATES = Path("/var/lib/update-notifier/updates-available")
# ESM's updates are counted on lines of their own, and those not enabled cannot be installed.
SECURITY = re.compile(r"(\d+) of these updates (?:is a|are) standard security update")
# update.py after an install, sshd, Tailscale SSH, and the wall's log of cloudflared's drops.
IDENTIFIERS = (
    "homelab-ci-update",
    "sshd",
    "sshd-session",
    "tailscaled",
    "kernel",
)
# ci-runner/net/homelab-ci.nft, from_tunnel.
TUNNEL_DROP = "homelab-tunnel-out-drop "

FIELDS = re.compile(r"(\w+)=(\S+)")
SSH_LOGIN = re.compile(r"^Accepted \S+ for (\S+) from (\S+) port ")
TAILSCALE_SSH = re.compile(
    r"^ssh-session\(\S+\): starting .* --local-user=(\S+) .* --remote-ip=(\S+) "
)
LABELS = {
    "ci_host_install": ("author", "commit"),
    "ssh_login": ("user", "from", "device"),
    "tunnel_call_out": ("to",),
}
HELP = {
    "ci_host_install": "When update.py last installed this commit as root, in the last hour.",
    "ssh_login": "When this user last logged in over SSH from this address, in the last hour.",
    "tunnel_call_out": "When cloudflared last tried this address:port past the wall, last hour.",
}

Events = dict[str, dict[tuple[str, ...], float]]


def journal(since: str = "-1h") -> list[dict[str, Any]]:
    command = ["journalctl", "--output=json", "--no-pager", "--quiet", f"--since={since}"]
    command += [f"--identifier={name}" for name in IDENTIFIERS]
    lines = subprocess.run(command, capture_output=True, text=True, check=True, timeout=60).stdout
    return [json.loads(line) for line in lines.splitlines() if line]


def events(entries: Iterable[dict[str, Any]], devices: dict[str, str]) -> Events:
    """The newest time of each event, by kind and labels; `devices` names tailnet addresses."""
    found: Events = {kind: {} for kind in LABELS}
    for entry in entries:
        message = entry.get("MESSAGE")
        # The journal gives a line that is not UTF-8 as a list of bytes.
        if not isinstance(message, str):
            continue
        name = entry.get("SYSLOG_IDENTIFIER")
        fields = dict(FIELDS.findall(message))
        if name == "homelab-ci-update" and message.startswith("installed "):
            # The author's name may hold spaces, so it is the rest of the line.
            kind, values = (
                "ci_host_install",
                (message.partition(" author=")[2], fields.get("commit", "")[:12]),
            )
        elif (name in ("sshd", "sshd-session") and (login := SSH_LOGIN.match(message))) or (
            name == "tailscaled" and (login := TAILSCALE_SSH.match(message))
        ):
            user, address = login.groups()
            kind, values = "ssh_login", (user, address, devices.get(address, ""))
        elif name == "kernel" and message.startswith(TUNNEL_DROP):
            kind, values = "tunnel_call_out", (f"{fields.get('DST', '')}:{fields.get('DPT', '')}",)
        else:
            continue
        when = int(entry["__REALTIME_TIMESTAMP"]) / 1e6
        found[kind][values] = max(when, found[kind].get(values, 0.0))
    return found


def tailnet(status: dict[str, Any]) -> tuple[dict[str, float], dict[str, str]]:
    """When each device was added, by its DNS name's first label (its host name can be
    "localhost"), and the device of each address."""
    added: dict[str, float] = {}
    names: dict[str, str] = {}
    for device in [status["Self"], *(status.get("Peer") or {}).values()]:
        name = device["DNSName"].split(".")[0] or device.get("HostName", "")
        # Go writes nanoseconds, which fromisoformat takes only to the microsecond.
        stamp = re.sub(r"(\.\d{6})\d*", r"\1", device["Created"]).replace("Z", "+00:00")
        added[name] = datetime.fromisoformat(stamp).timestamp()
        names.update(dict.fromkeys(device.get("TailscaleIPs") or [], name))
    return added, names


def ways_in(
    key_files: Iterable[Path] = KEY_FILES,
    passwd: Path = Path("/etc/passwd"),
    group: Path = Path("/etc/group"),
) -> set[str]:
    """Each way in as `kind name`. A key is named by a hash of its whole line: its options decide
    what it may do, and sshd reads a key type inside a quoted option as text, so the key alone would
    let a planted line pass as a known one. A hash, as the line is its writer's text and the name
    reaches the alert's post."""
    found: set[str] = set()
    for path in key_files:
        try:
            lines = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
        except PermissionError:
            # Keys this user may not read are unseen, which the alert must say.
            found.add(f"ssh_key unreadable:{path.name}")
            continue
        for line in lines.splitlines():
            if line.strip() and not line.lstrip().startswith("#"):
                digest = hashlib.sha256(" ".join(line.split()).encode()).hexdigest()
                found.add(f"ssh_key {digest[:16]}")
    for line in passwd.read_text(encoding="utf-8", errors="replace").splitlines():
        fields = line.split(":")
        if len(fields) >= 7 and (fields[2] == "0" or not fields[6].endswith(NO_LOGIN)):
            found.add(f"account {fields[0]}")
    for line in group.read_text(encoding="utf-8", errors="replace").splitlines():
        fields = line.split(":")
        if len(fields) >= 4 and fields[0] in ROOT_GROUPS:
            found |= {
                f"root_group {fields[0]}:{member}" for member in fields[3].split(",") if member
            }
    return found


def known_devices(current: Iterable[str], state: Path = STATE) -> set[str]:
    """What was there when the state was first written; anything later stays unknown."""
    if not state.exists():
        telemetry.replace_file(state, json.dumps(sorted(current)) + chr(10), 0o600)
    return set(json.loads(state.read_text(encoding="utf-8")))


def tailscale_status() -> dict[str, Any]:
    run = subprocess.run(
        ["tailscale", "status", "--json"], capture_output=True, text=True, check=True, timeout=30
    )
    return json.loads(run.stdout)


def render(found: Events, added: dict[str, float], known: Set[str] = frozenset()) -> str:
    lines: list[str] = []
    for kind, names in LABELS.items():
        metric = f"homelab_{kind}_timestamp_seconds"
        lines += [f"# HELP {metric} {HELP[kind]}", f"# TYPE {metric} gauge"]
        for values, when in sorted(found[kind].items()):
            pairs = ",".join(
                f'{n}="{telemetry.label(v)}"' for n, v in zip(names, values, strict=True)
            )
            if kind == "ssh_login":
                pairs += f',known="{str(values[2] in known).lower()}"'
            lines.append(f"{metric}{{{pairs}}} {when:.0f}")
    metric = "homelab_tailscale_device_created_timestamp_seconds"
    lines += [f"# HELP {metric} When each tailnet device was added.", f"# TYPE {metric} gauge"]
    lines += [
        f'{metric}{{name="{telemetry.label(name)}",known="{str(name in known).lower()}"}}'
        f" {when:.0f}"
        for name, when in sorted(added.items())
    ]
    return "\n".join(lines) + "\n"


def render_ways_in(ways: Iterable[str], known: Set[str]) -> str:
    metric = "homelab_way_in"
    lines = [f"# HELP {metric} A way into the Beelink that exists now.", f"# TYPE {metric} gauge"]
    for way in sorted(ways):
        kind, _, name = way.partition(" ")
        lines.append(
            f'{metric}{{kind="{kind}",name="{telemetry.label(name)}",'
            f'known="{str(way in known).lower()}"}} 1'
        )
    return "\n".join(lines) + "\n"


def host_facts(reboot: Path = REBOOT, updates: Path = UPDATES) -> str:
    """No security metric when apt's summary is missing, unreadable or worded otherwise, so its
    rule fires as no data rather than reading 0; the intrusion facts are written either way."""
    lines = [
        "# HELP homelab_reboot_required Whether an update waits on a reboot (1 yes, 0 no).",
        "# TYPE homelab_reboot_required gauge",
        f"homelab_reboot_required {int(reboot.exists())}",
    ]
    try:
        summary = updates.read_text(encoding="utf-8", errors="replace")
    except OSError:
        summary = ""
    if "can be applied immediately" in summary:
        found = SECURITY.search(summary)
        lines += [
            "# HELP homelab_security_updates_pending Security updates apt can install now.",
            "# TYPE homelab_security_updates_pending gauge",
            f"homelab_security_updates_pending {int(found[1]) if found else 0}",
        ]
    return "\n".join(lines) + "\n"


def write(text: str, out: Path = OUT) -> None:
    telemetry.replace_file(out, text)


def main() -> None:
    added, names = tailnet(tailscale_status())
    known = known_devices(added)
    ways = ways_in()
    write(
        render(events(journal(), names), added, known)
        + render_ways_in(ways, known_devices(ways, WAYS_STATE))
        + host_facts()
    )


if __name__ == "__main__":
    telemetry.start()
    main()
