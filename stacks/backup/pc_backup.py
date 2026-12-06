"""Send each project's data that is not in Git from this PC to Beelink, which backs it up.

A project opts in with a `backup.toml` in its folder (under the projects root):

    # Data of this project that is not in Git (homelab: docs/architecture.md, "Backups").
    paths = ["~/.servo/servo.db", "~/.servo/bench"]  # files or folders; ~ is home
    exclude = ["shots", "*.tmp"]                      # names left out below a folder

Each project becomes one uncompressed tar, `<pc>-<project>.tar`, sent with Taildrop
(`tailscale file cp`): no SSH key and no extra sign-in, only the tailnet both machines are on.
Uncompressed so that restic on Beelink stores only what changed from one night to the next. A
SQLite database is copied with SQLite's own backup first, so one in use is copied whole; its
-wal and -shm files are left out.

usage: python stacks/backup/pc_backup.py [--root DIR] [--to DEVICE] [--dry-run]
       python stacks/backup/pc_backup.py --install

`--install` registers the nightly Windows task that runs this from origin/main. Standard library
only, so any Python 3.11+ on the PC runs it. The last run is written to ~/.pc-backup.json.
"""

import argparse
import fnmatch
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

DEFAULT_ROOT = Path(r"D:\Claude Projects")
DEFAULT_TO = "beelink"
MANIFEST = "backup.toml"
SQLITE_SUFFIXES = {".db", ".sqlite", ".sqlite3"}
SQLITE_SIDE_FILES = ("-wal", "-shm", "-journal")
STATUS = Path.home() / ".pc-backup.json"
TASK = "Homelab PC backup"
TASK_START = "2026-10-14T01:30:00"
PWSH = r"C:\Program Files\PowerShell\7\pwsh.exe"


@dataclass
class Project:
    name: str
    paths: list[Path]
    exclude: list[str] = field(default_factory=list)


def manifests(root: Path) -> list[Project]:
    """Every project under `root` with a backup.toml, in name order.

    A broken file stops the run: a backup that skips a project unseen is worse than one that fails.
    """
    out = []
    for file in sorted(root.glob(f"*/{MANIFEST}")):
        raw = tomllib.loads(file.read_text(encoding="utf-8"))
        paths = raw.get("paths")
        if not isinstance(paths, list) or not paths or not all(isinstance(p, str) for p in paths):
            raise ValueError(f"{file}: `paths` must be a list of paths")
        exclude = raw.get("exclude", [])
        if not isinstance(exclude, list) or not all(isinstance(p, str) for p in exclude):
            raise ValueError(f"{file}: `exclude` must be a list of names")
        out.append(Project(file.parent.name, [Path(p).expanduser() for p in paths], exclude))
    return out


def _left_out(path: Path, exclude: list[str]) -> bool:
    if path.name.endswith(SQLITE_SIDE_FILES):
        return True
    return any(fnmatch.fnmatch(part, pattern) for part in path.parts for pattern in exclude)


def files_of(project: Project) -> list[Path]:
    """The files to send, folders walked, exclusions applied. A listed path missing is an error."""
    out: list[Path] = []
    for path in project.paths:
        if not path.exists():
            raise FileNotFoundError(f"{project.name}: {path} is listed but missing")
        found = [path] if path.is_file() else sorted(p for p in path.rglob("*") if p.is_file())
        out += [p for p in found if not _left_out(p.relative_to(path.parent), project.exclude)]
    return out


def _name_in_tar(path: Path) -> str:
    """Where a file sits in the tar: from the home folder when under it, else from its drive."""
    try:
        return "home/" + path.relative_to(Path.home()).as_posix()
    except ValueError:
        return path.as_posix().replace(":", "")


def pack(project: Project, into: Path) -> tuple[Path, int]:
    """One tar of the project's files in `into`, and the number of files in it."""
    tar_path = into / f"{socket.gethostname().lower()}-{project.name}.tar"
    files = files_of(project)
    with tarfile.open(tar_path, "w") as tar:
        for path in files:
            if path.suffix.lower() in SQLITE_SUFFIXES:
                copy = into / f"copy-{path.name}"
                with (
                    sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True) as source,
                    sqlite3.connect(copy) as target,
                ):
                    source.backup(target)
                source.close()
                target.close()
                tar.add(copy, arcname=_name_in_tar(path))
                copy.unlink()
            else:
                tar.add(path, arcname=_name_in_tar(path))
    return tar_path, len(files)


def send(tar_path: Path, to: str) -> None:
    done = subprocess.run(
        ["tailscale", "file", "cp", str(tar_path), f"{to}:"],
        capture_output=True,
        text=True,
        timeout=1800,
    )
    if done.returncode:
        raise OSError(f"tailscale file cp: {(done.stderr or done.stdout).strip()}")


def task_xml(user: str, repo: Path, uv: Path) -> str:
    """The nightly task. A night the PC sleeps through runs on the next wake instead of never."""
    script = (
        f"git -C '{repo}' show origin/main:stacks/backup/pc_backup.py"
        f" | & '{uv}' run --no-project python -; exit $LASTEXITCODE"
    )
    arguments = escape(f'-NoProfile -NonInteractive -WindowStyle Hidden -Command "{script}"')
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <Principals>
    <Principal id="Author">
      <UserId>{escape(user)}</UserId>
      <LogonType>InteractiveToken</LogonType>
    </Principal>
  </Principals>
  <Settings>
    <StartWhenAvailable>true</StartWhenAvailable>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <ExecutionTimeLimit>PT2H</ExecutionTimeLimit>
  </Settings>
  <Triggers>
    <CalendarTrigger>
      <StartBoundary>{TASK_START}</StartBoundary>
      <ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay>
    </CalendarTrigger>
  </Triggers>
  <Actions Context="Author">
    <Exec>
      <Command>"{PWSH}"</Command>
      <Arguments>{arguments}</Arguments>
    </Exec>
  </Actions>
</Task>
"""


def install() -> int:
    uv = shutil.which("uv")
    if uv is None:
        raise SystemExit("uv is not on PATH")
    user = f"{os.environ['USERDOMAIN']}\\{os.environ['USERNAME']}"
    with tempfile.TemporaryDirectory(prefix="pc-backup-") as scratch:
        xml = Path(scratch) / "task.xml"
        xml.write_text(task_xml(user, DEFAULT_ROOT / "homelab", Path(uv)), encoding="utf-16")
        subprocess.run(["schtasks", "/Create", "/TN", TASK, "/XML", str(xml), "/F"], check=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    parser.add_argument(
        "--to", default=DEFAULT_TO, help="the Tailscale device that receives the files"
    )
    parser.add_argument("--dry-run", action="store_true", help="pack, but send nothing")
    parser.add_argument("--install", action="store_true", help="register the nightly task")
    args = parser.parse_args(argv)
    if args.install:
        return install()
    report: dict[str, Any] = {"started": time.time(), "to": args.to, "projects": {}}
    failed = False
    with tempfile.TemporaryDirectory(prefix="pc-backup-") as scratch:
        for project in manifests(args.root):
            try:
                tar_path, count = pack(project, Path(scratch))
                size = tar_path.stat().st_size
                if not args.dry_run:
                    send(tar_path, args.to)
                report["projects"][project.name] = {
                    "files": count,
                    "bytes": size,
                    "sent": not args.dry_run,
                }
                print(
                    f"{project.name}: {count} files, {size / 1e6:.1f} MB"
                    + ("" if args.dry_run else f" sent to {args.to}")
                )
            except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError) as exc:
                failed = True
                report["projects"][project.name] = {"error": str(exc)[:300]}
                print(f"{project.name}: FAILED {exc}", file=sys.stderr)
    report["finished"], report["ok"] = time.time(), not failed
    STATUS.write_text(json.dumps(report, indent=1), encoding="utf-8")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
