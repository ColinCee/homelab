#!/usr/bin/python3 -I
"""Prepare the Beelink to run CI jobs in Firecracker microVMs. Run from a checkout of main;
deploys never touch these files:

    sudo ci-runner/install_host.py
    sudo SLOTS=4 ci-runner/install_host.py   (a new slot count, written to /etc/homelab-ci)

update.py reruns it when main changes anything under update.py's INSTALL_PATHS. Runs as root with
the host's system Python: standard library only. It stays on /usr/bin/python3, not the
homelab-python3 it installs: the repair path must not depend on what it repairs (as update.py).
"""

from __future__ import annotations

import hashlib
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

HERE = Path(__file__).resolve().parent

SERVICE = "homelab-ci-supervisor.service"
DEST = "/usr/local/lib/homelab-ci"
# What ci_supervisor.py imports from beside it: a change to one restarts the supervisor too.
SUPERVISOR_MODULES = (
    "github_api.py",
    "vms.py",
    "cache_disks.py",
    "job_waits.py",
    "load_testing.py",
)
SLOTS_FILE = "/etc/homelab-ci/slots"
DEFAULT_SLOTS = 5
RUN_DIR = "/run/homelab-ci"
REASON_FILE = f"{RUN_DIR}/restart-reason"
GH = "https://github.com/firecracker-microvm/firecracker/releases/download"
# The Python every repo unit runs, a link to the pinned build in PYTHON_DIR. update.py's
# SUPERVISOR and the units' ExecStart name it too (install_host_test.py checks they agree).
PYTHON_LINK = "/usr/local/bin/homelab-python3"
PYTHON_DIR = "/usr/local/lib/homelab-python"
# The URL checks/versions_hash.py builds for CI's hash check: change them together.
PBS = "https://github.com/astral-sh/python-build-standalone/releases/download"
PYTHON_SMOKE = "import ssl, json, sqlite3, tomllib"


class Run(Protocol):
    def __call__(
        self,
        command: list[str],
        *,
        check: bool = True,
        capture: bool = False,
        quiet: bool = False,
        input: str | None = None,
    ) -> subprocess.CompletedProcess[str]: ...


def run_command(
    command: list[str],
    *,
    check: bool = True,
    capture: bool = False,
    quiet: bool = False,
    input: str | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a command: `capture` keeps its stdout, `quiet` drops its stderr. A missing program
    fails as the shell's 127."""
    try:
        return subprocess.run(
            command,
            check=check,
            text=True,
            input=input,
            stdout=subprocess.PIPE if capture else None,
            stderr=subprocess.DEVNULL if quiet else None,
        )
    except FileNotFoundError:
        if check:
            raise
        return subprocess.CompletedProcess(command, 127, "", "")


@dataclass(frozen=True)
class Host:
    """Where the install writes (`root`, `/` but in tests) and how it runs commands."""

    root: Path = Path("/")
    run: Run = run_command

    def path(self, absolute: str) -> Path:
        return self.root / absolute.lstrip("/")


def versions(text: str) -> dict[str, str]:
    """versions.env's NAME=value lines, as the shell reads them (as checks/ci.py's `versions`,
    kept here so the installer imports nothing from the checkout)."""
    found: dict[str, str] = {}
    for token in shlex.split(text, comments=True):
        name, _, value = token.partition("=")
        if re.fullmatch(r"[A-Z0-9_]+", name):
            found[name] = value
    return found


def slot_count(env: Mapping[str, str], host: Host) -> int:
    """SLOTS if given, else the host's file from the last run: 5 when not a number, at least 1,
    as in load_testing.py."""
    text = env.get("SLOTS") or ""
    if not text:
        try:
            text = host.path(SLOTS_FILE).read_text()
        except OSError:
            text = ""
    text = re.sub(r"\s", "", text)
    return max(1, int(text)) if re.fullmatch(r"[0-9]+", text) else DEFAULT_SLOTS


def differs(a: Path, b: Path) -> bool:
    try:
        return a.read_bytes() != b.read_bytes()
    except OSError:
        return True


def install(host: Host, mode: str, src: Path, dst: str, *, parents: bool = False) -> None:
    flags = ["-D"] if parents else []
    host.run(
        ["install", *flags, "-o", "root", "-g", "root", "-m", mode, str(src), str(host.path(dst))]
    )


def install_dirs(host: Host, mode: str, *dirs: str) -> None:
    host.run(
        ["install", "-d", "-o", "root", "-g", "root", "-m", mode, *map(str, map(host.path, dirs))]
    )


def systemctl(host: Host, *args: str) -> None:
    host.run(["systemctl", *args])


def active(host: Host) -> bool:
    return host.run(["systemctl", "is-active", "--quiet", SERVICE], check=False).returncode == 0


def has_version(host: Host, tool: str, name: str, version: str) -> bool:
    result = host.run(
        [str(host.path(f"/usr/local/bin/{tool}")), "--version"],
        check=False,
        capture=True,
        quiet=True,
    )
    return result.returncode == 0 and any(
        line.endswith(f"{name} {version}") for line in result.stdout.splitlines()
    )


def add_user(host: Host, name: str) -> None:
    if host.run(["id", name], check=False, capture=True, quiet=True).returncode:
        host.run(
            [
                "useradd",
                "--system",
                "--no-create-home",
                "--home-dir",
                "/nonexistent",
                "--shell",
                "/usr/sbin/nologin",
                name,
            ]
        )


def download(host: Host, dest: str, url: str) -> None:
    """HTTPS only, and bounded, so a stalled server fails the install (update.py retries it)."""
    limits = ["--proto", "=https", "--fail", "--max-time", "300", "--retry", "2"]
    host.run(["curl", "-sSL", *limits, "-o", dest, url])


def install_firecracker(host: Host, version: str, sha256: str) -> None:
    """Firecracker and jailer, pinned and checked against the hash in versions.env."""
    with tempfile.TemporaryDirectory() as tmp:
        tgz = f"{tmp}/firecracker-{version}-x86_64.tgz"
        download(host, tgz, f"{GH}/{version}/firecracker-{version}-x86_64.tgz")
        host.run(["sha256sum", "-c", "--quiet"], input=f"{sha256}  {tgz}\n")
        host.run(["tar", "-xzf", tgz, "-C", tmp])
        rel = Path(tmp) / f"release-{version}-x86_64"
        install(host, "0755", rel / f"firecracker-{version}-x86_64", "/usr/local/bin/firecracker")
        install(host, "0755", rel / f"jailer-{version}-x86_64", "/usr/local/bin/jailer")


def smoke_passes(host: Host, python: Path, *, check: bool = True) -> bool:
    """Whether `python` imports what the units need, as homelab-facts (the least-privileged user
    that runs it) once that user exists, else as root: a first install makes the user later."""
    as_user: list[str] = []
    if host.run(["id", "homelab-facts"], check=False, capture=True, quiet=True).returncode == 0:
        as_user = [
            "setpriv",
            "--reuid",
            "homelab-facts",
            "--regid",
            "homelab-facts",
            "--clear-groups",
        ]
    return host.run([*as_user, str(python), "-c", PYTHON_SMOKE], check=check).returncode == 0


def install_python(host: Host, pinned: Mapping[str, str]) -> None:
    """Make PYTHON_LINK point at the pinned python-build-standalone build. The link moves only after
    the download matches its hash and the build imports what the units need, so any failure leaves
    the old link, and the units that use it, as they were. Keeps this build and the one before."""
    tag, python = pinned["PBS_VERSION"], pinned["PBS_PYTHON"]
    name = f"{python}+{tag}"
    target = f"{PYTHON_DIR}/{name}/bin/python3"
    link = host.path(PYTHON_LINK)
    try:
        current = os.readlink(link)
        previous = Path(current).parts[-3]
    except OSError:
        current, previous = "", ""
    if current == target and smoke_passes(host, host.path(target), check=False):
        return
    home = host.path(PYTHON_DIR)
    home.mkdir(parents=True, exist_ok=True)
    # Explicit, not the umask's: units run as other users (homelab-facts) and must read it all.
    home.chmod(0o755)
    with tempfile.TemporaryDirectory(dir=home, prefix=".new-") as tmp:
        tgz = f"{tmp}/python.tar.gz"
        asset = f"cpython-{python}%2B{tag}-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz"
        download(host, tgz, f"{PBS}/{tag}/{asset}")
        host.run(["sha256sum", "-c", "--quiet"], input=f"{pinned['PBS_SHA256']}  {tgz}\n")
        host.run(["tar", "-xzf", tgz, "-C", tmp, "--no-same-owner", "--no-same-permissions"])
        host.run(["chmod", "-R", "u+rwX,go+rX", f"{tmp}/python"])
        shutil.rmtree(home / name, ignore_errors=True)
        (Path(tmp) / "python").rename(home / name)
    smoke_passes(host, home / name / "bin" / "python3")
    staged = link.with_name(f".{link.name}.new")
    staged.unlink(missing_ok=True)
    staged.symlink_to(target)
    staged.replace(link)
    for old in home.iterdir():
        if old.name not in (name, previous):
            shutil.rmtree(old, ignore_errors=True)


def install_vm_files(host: Host, here: Path) -> None:
    """Files a VM reads when it starts. Without a restart they are swapped while jobs run: new VMs
    get them, running ones keep the copies they opened (install writes a new file, never the old
    one in place)."""
    install_dirs(host, "0755", DEST, f"{DEST}/net")
    # Each shared module before the scripts that import it from beside them.
    install(host, "0644", here / "supervisor" / "vm_disks.py", f"{DEST}/vm_disks.py")
    for name in ("run_vm.py", "stop_vms.py"):
        install(host, "0755", here / "supervisor" / name, f"{DEST}/{name}")
    # Before its unit, installed last.
    install(host, "0755", here / "update.py", f"{DEST}/update.py")
    install(host, "0644", here / "host-tests" / "host_commands.py", f"{DEST}/host_commands.py")
    install(host, "0755", here / "host-tests" / "test_load.py", f"{DEST}/test_load.py")


def install_timed_script(host: Host, script: Path, unit: str) -> None:
    """The script and its timer's units, which sit beside it."""
    install(host, "0644", script, f"{DEST}/{script.name}")
    for name in (f"{unit}.service", f"{unit}.timer"):
        install(host, "0644", script.parent / name, f"/etc/systemd/system/{name}")
    systemctl(host, "daemon-reload")
    systemctl(host, "enable", "--now", f"{unit}.timer")


# Ubuntu 24.04's login (1:4.13+dfsg1-4ubuntu3.2) names pam_lastlog.so, which its libpam no longer
# ships, so each `login` (a Tailscale SSH terminal's too) logs two errors (Launchpad bug 2060676).
# Its fix, 4ubuntu3.3, has waited in noble-proposed since 2024. This writes that version's file, so
# when it lands dpkg finds the file it ships and upgrades without asking; any other file is kept.
LOGIN_PAM = "/etc/pam.d/login"
LASTLOG_LINES = (
    "# Prints the last login info upon successful login\n"
    "# (Replaces the `LASTLOG_ENAB' option from login.defs)\n"
    "session    optional   pam_lastlog.so\n"
    "\n"
)
LOGIN_PAM_STOCK_MD5 = "d10e26d07799aaa674a125e89d525c39"
LOGIN_PAM_FIXED_MD5 = "b6129a3c1af42a9977b29f490ecd057e"


def drop_lastlog(host: Host) -> None:
    path = host.path(LOGIN_PAM)
    try:
        stock = path.read_bytes()
    except OSError:
        return
    if hashlib.md5(stock).hexdigest() != LOGIN_PAM_STOCK_MD5:
        return
    fixed = stock.replace(LASTLOG_LINES.encode(), b"", 1)
    if hashlib.md5(fixed).hexdigest() != LOGIN_PAM_FIXED_MD5:
        return
    temporary = path.with_name(f".{path.name}.homelab")
    # Whole or not at all: a cut-short file would stop every login.
    with temporary.open("wb") as file:
        file.write(fixed)
        file.flush()
        os.fsync(file.fileno())
    os.chmod(temporary, 0o644)
    os.replace(temporary, path)


def install_host(host: Host, here: Path, env: Mapping[str, str]) -> None:
    pinned = versions((here / "versions.env").read_text(encoding="utf-8"))
    version = pinned["FIRECRACKER_VERSION"]
    slots = slot_count(env, host)

    # KSM merges identical memory pages across processes, which leaks data between
    # VMs through timing. Firecracker's production guide says off.
    host.path("/etc/tmpfiles.d/homelab-ci-ksm.conf").write_text(
        "w /sys/kernel/mm/ksm/run - - - - 0\n"
    )
    host.path("/sys/kernel/mm/ksm/run").write_text("0\n")

    if not has_version(host, "firecracker", "Firecracker", version) or not has_version(
        host, "jailer", "Jailer", version
    ):
        install_firecracker(host, version, pinned["FIRECRACKER_SHA256"])

    # One unprivileged user per slot; the jailer drops to it.
    for n in range(slots):
        add_user(host, f"fc-slot{n}")

    # One install at a time: a second waits its turn and is told whose is running.
    import fcntl  # Linux only, and only here, so the tests import this module on any system.

    install_dirs(host, "0700", RUN_DIR)
    with host.path(f"{RUN_DIR}/install.lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            try:
                whose = host.path(REASON_FILE).read_text().rstrip("\n")
            except OSError:
                whose = "reason unknown"
            say(f"Another install is running ({whose}); waiting for it.")
            fcntl.flock(lock, fcntl.LOCK_EX)
        reason = env.get("REASON") or f"{env.get('SUDO_USER') or 'root'}: install_host.py"
        host.path(REASON_FILE).write_text(f"{reason}\n")
        supervisor = Supervisor()
        # However this ends, the reason goes and a supervisor that was running runs again.
        try:
            install_locked(host, here, slots, supervisor, pinned)
        finally:
            host.path(REASON_FILE).unlink(missing_ok=True)
            if supervisor.was_running and not active(host):
                host.run(["systemctl", "start", SERVICE], check=False)


@dataclass
class Supervisor:
    was_running: bool = False


def install_locked(
    host: Host, here: Path, slots: int, supervisor: Supervisor, pinned: Mapping[str, str]
) -> None:
    dest = host.path(DEST)
    # Before any unit that names PYTHON_LINK is written or restarted; a failure stops the install
    # with the old units in place, and update.py tries again.
    install_python(host, pinned)
    # Cache disks the supervisor builds from main-only outboxes; VMs read them, never write.
    # Outboxes are hard-linked into the jails (run_vm.py), so they share their filesystem.
    install_dirs(host, "0755", "/var/lib/homelab-ci/caches")
    install_dirs(host, "0700", "/var/lib/homelab-ci/outbox")
    # The SSD is trimmed hourly (the reason is in the file). Restarted only when it changes,
    # as a restart can run a trim missed under the weekly schedule at once.
    trim = "/etc/systemd/system/fstrim.timer.d/hourly.conf"
    if differs(here / "fstrim-hourly.conf", host.path(trim)):
        install(host, "0644", here / "fstrim-hourly.conf", trim, parents=True)
        systemctl(host, "daemon-reload")
        systemctl(host, "restart", "fstrim.timer")
    # The host's DNS servers (the reason is in the file). resolved has no reload; Tailscale sets
    # its link's servers again after a restart. The network rules allow DNS only to resolved's
    # servers (setup_net.py, resolvers), so they are set again below.
    dns = "/etc/systemd/resolved.conf.d/homelab-dns.conf"
    dns_changed = differs(here.parent / "beelink/dns/homelab-dns.conf", host.path(dns))
    if dns_changed:
        install(host, "0644", here.parent / "beelink/dns/homelab-dns.conf", dns, parents=True)
        systemctl(host, "restart", "systemd-resolved")
    # Alloy's textfile metrics. Root owns it, as the backup container's root has no right to
    # write into another user's folder (cap_drop ALL); sticky and open to all, as Colin's user
    # timers (backup upkeep) write here too.
    install_dirs(host, "1777", "/var/lib/homelab-metrics")
    drop_lastlog(host)
    install_dirs(host, "0755", DEST)
    # The scripts' shared module, beside them, where Python finds it (their units run `-Es`,
    # which keeps the script's folder on the path). Before the scripts that import it; the
    # supervisor imports it too, so a change restarts it below.
    telemetry = (here.parent / "stacks/telemetry/telemetry.py", f"{DEST}/telemetry.py")
    telemetry_changed = differs(telemetry[0], host.path(telemetry[1]))
    install(host, "0644", *telemetry)
    # The SSD's lifetime writes and wear, for Prometheus.
    install_timed_script(host, here.parent / "beelink/ssd-wear/ssd_wear.py", "homelab-ssd-wear")
    # What the intrusion alerts read, as a user of its own in the journal's group.
    add_user(host, "homelab-facts")
    install_timed_script(
        host, here.parent / "beelink/security/security_facts.py", "homelab-security-facts"
    )
    # Restarts what mounts Docker's socket once Docker starts. Docker reads the drop-in at its next
    # start, so it is not restarted here.
    install(host, "0644", here.parent / "beelink/docker/socket_users.py", f"{DEST}/socket_users.py")
    socket_users = "/etc/systemd/system/docker.service.d/socket-users.conf"
    if differs(here.parent / "beelink/docker/socket-users.conf", host.path(socket_users)):
        install(
            host,
            "0644",
            here.parent / "beelink/docker/socket-users.conf",
            socket_users,
            parents=True,
        )
        systemctl(host, "daemon-reload")
    # CI and deploy run times, for the trace store and Prometheus.
    install_timed_script(host, here / "run-times/ci_times.py", "homelab-ci-times")

    # The supervisor, the network rules and the slot count take a restart. Running VMs carry
    # on through it (each is a unit of its own, taken back by the new supervisor), and the
    # rules reload in one transaction, so a restart takes seconds and cuts off nothing.
    restart_files = {
        **{
            here / "supervisor" / m: f"{DEST}/{m}"
            for m in ("ci_supervisor.py", *SUPERVISOR_MODULES)
        },
        here / "net" / "homelab-ci.nft": f"{DEST}/net/homelab-ci.nft",
        here / "net" / "setup_net.py": f"{DEST}/net/setup_net.py",
        here / "net" / "homelab-ci-net.service": "/etc/systemd/system/homelab-ci-net.service",
        here / "supervisor" / SERVICE: f"/etc/systemd/system/{SERVICE}",
    }
    restart = (
        dns_changed
        or telemetry_changed
        or any(differs(src, host.path(dst)) for src, dst in restart_files.items())
    )
    try:
        restart |= host.path(SLOTS_FILE).read_text().rstrip("\n") != str(slots)
    except OSError:
        restart = True
    restart |= not active(host)

    if not restart:
        install_vm_files(host, here)
        how = "installed while jobs ran, no restart needed"
    else:
        if active(host):
            supervisor.was_running = True
            systemctl(host, "stop", SERVICE)

        # Host-side settings, never in the repo: the slot count, and the GitHub token
        # (written by hand, see docs/architecture.md, "CI runner"). Which repos are served is
        # the token's repository access. Written before the network, which reads the slot count.
        install_dirs(host, "0700", "/etc/homelab-ci")
        host.path(SLOTS_FILE).write_text(f"{slots}\n")

        install_vm_files(host, here)
        install(host, "0644", here / "net" / "homelab-ci.nft", f"{DEST}/net/homelab-ci.nft")
        install(host, "0755", here / "net" / "setup_net.py", f"{DEST}/net/setup_net.py")
        # Its modules before it: update.py and the load test run it too.
        for module in SUPERVISOR_MODULES:
            install(host, "0644", here / "supervisor" / module, f"{DEST}/{module}")
        install(host, "0755", here / "supervisor" / "ci_supervisor.py", f"{DEST}/ci_supervisor.py")
        for unit in (here / "net" / "homelab-ci-net.service", here / "supervisor" / SERVICE):
            install(host, "0644", unit, f"/etc/systemd/system/{unit.name}")
        systemctl(host, "daemon-reload")
        systemctl(host, "enable", "--now", "homelab-ci-net.service")
        # Apply rule changes in place; restarting the unit would remove the taps.
        host.run([str(dest / "net" / "setup_net.py"), "up"])
        if supervisor.was_running:
            systemctl(host, "enable", "--now", SERVICE)
            how = "network up, supervisor restarted"
        else:
            how = "network up, supervisor not running"

    # The Beelink takes main on its own (update.py --follow, every minute).
    for unit in ("homelab-ci-update.service", "homelab-ci-update.timer"):
        install(host, "0644", here / unit, f"/etc/systemd/system/{unit}")
    # The Beelink's load test, which update.py starts when its slot count has no result
    # (docs/architecture.md, "CI runner").
    unit = "homelab-ci-load-test.service"
    install(host, "0644", here / "supervisor" / unit, f"/etc/systemd/system/{unit}")
    systemctl(host, "daemon-reload")
    systemctl(host, "enable", "--now", "homelab-ci-update.timer")

    firecracker = (
        host.run(
            [str(host.path("/usr/local/bin/firecracker")), "--version"], check=False, capture=True
        )
        .stdout.split("\n", 1)[0]
        .split()
    )
    say(f"Firecracker {firecracker[1] if len(firecracker) > 1 else ''}, {slots} slots, {how}.")


def say(text: str) -> None:
    # Flushed at once, so the journal keeps it in order with the commands' own output.
    print(text, flush=True)


def main() -> int:
    if os.geteuid() != 0:
        print("run with sudo", file=sys.stderr)
        return 1
    # As bash's EXIT trap: a stopped install still restarts the supervisor it stopped.
    signal.signal(signal.SIGTERM, lambda signum, frame: sys.exit(128 + signum))
    try:
        install_host(Host(), HERE, os.environ)
    except subprocess.CalledProcessError as e:
        return e.returncode if e.returncode > 0 else 128 - e.returncode
    return 0


if __name__ == "__main__":
    sys.exit(main())
