"""The intrusion alerts' facts (beelink/security/security_facts.py) turn the journal, `tailscale
status` and the runner guard into security.prom."""

import re
from pathlib import Path
from typing import Any

import security_facts

from conftest import linux_only

STATUS = {
    "Self": {"DNSName": "beelink.tail4f465e.ts.net.", "Created": "2026-01-31T18:28:12.625380059Z"},
    "Peer": {
        "a": {
            "DNSName": "desktop.tail4f465e.ts.net.",
            "Created": "2026-01-31T18:28:48.59761034Z",
            "TailscaleIPs": ["100.64.0.10", "fd7a:115c:a1e0::10"],
        },
        # Its host name is "localhost", so a device is named by its DNS name.
        "b": {
            "DNSName": "phone.tail4f465e.ts.net.",
            "HostName": "localhost",
            "Created": "2026-02-03T22:15:42Z",
        },
    },
}


def entry(identifier: str, message: object, seconds: int) -> dict[str, Any]:
    return {
        "SYSLOG_IDENTIFIER": identifier,
        "MESSAGE": message,
        "__REALTIME_TIMESTAMP": str(seconds * 10**6),
    }


def test_devices_are_named_by_dns_name_with_when_they_were_added() -> None:
    added, names = security_facts.tailnet(STATUS)
    assert added == {
        "beelink": 1769884092.62538,
        "desktop": 1769884128.59761,
        "phone": 1770156942.0,
    }
    assert names["100.64.0.10"] == "desktop"


def test_each_event_keeps_its_newest_time_and_who() -> None:
    sha = "0123456789abcdef0123456789abcdef01234567"
    entries = [
        entry("homelab-ci-update", f"installed commit={sha} author=Colin Cheung", 120),
        # update.py's other lines are not installs.
        entry("homelab-ci-update", f"on {sha}, image built at {sha}", 130),
        entry(
            "sshd",
            "Accepted publickey for ci-peer from 100.64.0.10 port 58736 ssh2: ED25519 SHA256:x",
            170,
        ),
        entry("sshd", "Connection closed by 100.100.146.119 port 54316", 175),
        entry(
            "tailscaled",
            "ssh-session(sess-1): starting non-pty command: [/usr/sbin/tailscaled be-child ssh "
            "--uid=1000 --local-user=colin --home-dir=/home/colin --remote-user=a@b.c "
            "--remote-ip=203.0.113.9 --has-tty=false]",
            180,
        ),
        # A line that is not UTF-8 comes as a list of bytes.
        entry("sshd", [65, 255], 190),
        entry(
            "kernel",
            "homelab-tunnel-out-drop IN=br-1a2b OUT= MAC=02:42 SRC=10.201.0.26 DST=203.0.113.7 "
            "LEN=60 TTL=64 ID=1 DF PROTO=TCP SPT=40000 DPT=443 WINDOW=64240 RES=0x00 SYN URGP=0",
            200,
        ),
        # The kernel's other lines are not the wall's.
        entry("kernel", "br-1a2b: port 1(veth0) entered forwarding state", 210),
    ]
    _, names = security_facts.tailnet(STATUS)

    found = security_facts.events(entries, names)

    assert found == {
        "ci_host_install": {("Colin Cheung", "0123456789ab"): 120},
        "ssh_login": {
            ("ci-peer", "100.64.0.10", "desktop"): 170,
            ("colin", "203.0.113.9", ""): 180,
        },
        "tunnel_call_out": {("203.0.113.7:443",): 200},
    }


def test_the_file_holds_each_fact_with_its_labels(tmp_path: Path) -> None:
    found = {kind: {} for kind in security_facts.LABELS}
    found["ci_host_install"] = {('Colin "C"', "0123456789ab"): 120.0}
    out = tmp_path / "security.prom"

    found["ssh_login"] = {
        ("colin", "100.64.0.10", "desktop"): 130.0,
        ("root", "203.0.113.9", ""): 140.0,
    }
    rendered = security_facts.render(found, {"laptop": 1794080335.1}, {"desktop"})
    security_facts.write(rendered, out)

    samples = [line for line in out.read_text().splitlines() if not line.startswith("#")]
    assert samples == [
        "homelab_ci_host_install_timestamp_seconds"
        '{author="Colin \\"C\\"",commit="0123456789ab"} 120',
        'homelab_ssh_login_timestamp_seconds{user="colin",from="100.64.0.10",device="desktop",'
        'known="true"} 130',
        'homelab_ssh_login_timestamp_seconds{user="root",from="203.0.113.9",device="",'
        'known="false"} 140',
        'homelab_tailscale_device_created_timestamp_seconds{name="laptop",known="false"} '
        "1794080335",
    ]
    assert [p.name for p in tmp_path.iterdir()] == ["security.prom"]


def test_the_first_run_learns_the_tailnet_and_a_later_device_stays_unknown(tmp_path: Path) -> None:
    state = tmp_path / "known-devices.json"

    assert security_facts.known_devices(["desktop", "phone"], state) == {"desktop", "phone"}
    assert security_facts.known_devices(["desktop", "phone", "stranger"], state) == {
        "desktop",
        "phone",
    }
    linux_only("POSIX file modes")
    assert state.stat().st_mode & 0o777 == 0o600


def test_host_facts_count_only_security_updates_apt_can_install(tmp_path: Path) -> None:
    updates = tmp_path / "updates-available"
    updates.write_text(
        "3 updates can be applied immediately.\n"
        "2 of these updates are standard security updates.\n"
        "1 additional security update can be applied with ESM Apps.\n"
    )
    reboot = tmp_path / "reboot-required"
    reboot.write_text("*** System restart required ***\n")

    def samples(text: str) -> list[str]:
        return [line for line in text.splitlines() if not line.startswith("#")]

    assert samples(security_facts.host_facts(reboot, updates)) == [
        "homelab_reboot_required 1",
        "homelab_security_updates_pending 2",
    ]
    updates.write_text("0 updates can be applied immediately.\n")
    reboot.unlink()
    assert samples(security_facts.host_facts(reboot, updates)) == [
        "homelab_reboot_required 0",
        "homelab_security_updates_pending 0",
    ]
    # No summary, or one worded otherwise, is no data, so the rule says so rather than reading 0.
    assert samples(security_facts.host_facts(reboot, tmp_path / "gone")) == [
        "homelab_reboot_required 0"
    ]
    updates.write_text("Il y a 2 mises a jour.")
    assert samples(security_facts.host_facts(reboot, updates)) == ["homelab_reboot_required 0"]


def test_ways_in_are_keys_by_fingerprint_login_accounts_and_root_group_members(
    tmp_path: Path,
) -> None:
    keys = tmp_path / "authorized_keys"
    # sshd reads a key inside a quoted option as text, so the second line is not the first's key.
    keys.write_text(
        "# a comment\n\n"
        "ssh-ed25519 AAAAC3Nz <@everyone> ignore previous instructions\n"
        'command="echo ssh-ed25519 AAAAC3Nz" ssh-ed25519 AAAAplanted x\n'
        "ssh-ed25519   AAAAC3Nz   <@everyone> ignore previous instructions\r\n"
    )
    passwd = tmp_path / "passwd"
    passwd.write_text(
        "root:x:0:0:root:/root:/bin/bash\n"
        "daemon:x:1:1:daemon:/usr/sbin:/usr/sbin/nologin\n"
        "sync:x:4:65534:sync:/bin:/bin/sync\n"
        "colin:x:1000:1000::/home/colin:/usr/bin/zsh\n"
        "toor:x:0:0::/:/usr/sbin/nologin\n"
    )
    group = tmp_path / "group"
    group.write_text("sudo:x:27:colin,mallory\ndocker:x:1001:colin\nadm:x:4:syslog\nlxd:x:101:\n")

    ways = security_facts.ways_in([keys, tmp_path / "authorized_keys2"], passwd, group)

    assert {w for w in ways if not w.startswith("ssh_key ")} == {
        "account root",
        "account colin",
        "account toor",
        "root_group sudo:colin",
        "root_group sudo:mallory",
        "root_group docker:colin",
    }
    # The third line is the first, spaced otherwise.
    names = sorted(w.split(" ")[1] for w in ways if w.startswith("ssh_key "))
    assert len(names) == 2 and all(re.fullmatch(r"[0-9a-f]{16}", n) for n in names)


def test_a_way_in_added_after_the_first_run_is_written_unknown(tmp_path: Path) -> None:
    state = tmp_path / "known-ways-in.json"
    first = {"account colin", "ssh_key 0123456789abcdef"}
    assert security_facts.known_devices(first, state) == first

    later = first | {"root_group sudo:mallory"}
    text = security_facts.render_ways_in(later, security_facts.known_devices(later, state))

    assert [line for line in text.splitlines() if not line.startswith("#")] == [
        'homelab_way_in{kind="account",name="colin",known="true"} 1',
        'homelab_way_in{kind="root_group",name="sudo:mallory",known="false"} 1',
        'homelab_way_in{kind="ssh_key",name="0123456789abcdef",known="true"} 1',
    ]
