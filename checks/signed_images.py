"""Say whether each newly pinned image that others can publish was signed by its own build on its
main branch, where Colin reviews what goes in, so Renovate may merge the pin alone (renovate.json).

Usage: signed_images.py BASE HEAD. Exits 0 when every pin a diff adds of an image in SIGNERS has a
build record (GitHub artifact attestation) from that workflow on refs/heads/main; exits 1 and names
the rest, and any line naming such an image it cannot read. CI runs the base commit's copy, so a
pull request cannot change the rule that judges it.
"""

from __future__ import annotations

import re
import subprocess
import sys

# Collaborators can push these images to the registry, but only Colin's review merges to the
# signing workflow's main (the flight tracker's CODEOWNERS).
SIGNERS = {
    "ghcr.io/colincee/flight-tracker-at-home/backend": (
        "ColinCee/flight-tracker-at-home/.github/workflows/deploy.yml"
    ),
}
IMAGE = re.compile(r"\+\s*image:.*")
PIN = re.compile(r"\+\s*image:\s*(?P<name>[\w./-]+):[\w.-]+@(?P<digest>sha256:[0-9a-f]{64})\s*")


def added_pins(diff: str) -> tuple[list[tuple[str, str]], list[str]]:
    """The (image, digest) pins a diff adds of images in SIGNERS, and its added `image:` lines
    naming one that do not read as a pin."""
    pins: list[tuple[str, str]] = []
    unreadable: list[str] = []
    for line in diff.splitlines():
        # Registry names ignore case, so ghcr.io/ColinCee/... is the same image.
        line = line.lower()
        if not IMAGE.fullmatch(line) or not any(name in line for name in SIGNERS):
            continue
        match = PIN.fullmatch(line)
        if match and match["name"] in SIGNERS:
            pins.append((match["name"], match["digest"]))
        else:
            unreadable.append(line[1:].strip())
    return pins, unreadable


def signed(name: str, digest: str) -> bool:
    workflow = SIGNERS[name]
    command = [
        "gh", "attestation", "verify", f"oci://{name}@{digest}",
        "--repo", "/".join(workflow.split("/")[:2]),
        "--signer-workflow", workflow,
        "--source-ref", "refs/heads/main",
        "--deny-self-hosted-runners",
    ]  # fmt: skip
    return subprocess.run(command, capture_output=True).returncode == 0


def failures(base: str, head: str) -> list[str]:
    diff = subprocess.run(
        ["git", "diff", "--no-renames", "-U0", base, head, "--", "stacks/*/compose.yaml"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    pins, unreadable = added_pins(diff)
    return [f"Pin this image as name:tag@sha256:digest: {line}" for line in unreadable] + [
        f"{name}@{digest} has no build record from its own main build, so Colin checks it and "
        "merges past this."
        for name, digest in pins
        if not signed(name, digest)
    ]


if __name__ == "__main__":
    found = failures(sys.argv[1], sys.argv[2])
    for failure in found:
        print(f"::error::{failure}")
    sys.exit(1 if found else 0)
