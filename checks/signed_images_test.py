"""Which pins of images others can publish need a signature, and how it is checked
(checks/signed_images.py)."""

import subprocess
from pathlib import Path

import pytest

from checks import signed_images
from checks.signed_images import added_pins
from conftest import commit, git

IMAGE = "ghcr.io/colincee/flight-tracker-at-home/backend"
DIGEST = "sha256:" + "1a" * 32


def test_an_added_pin_of_a_signed_image_is_checked_and_others_are_not() -> None:
    diff = "\n".join([
        "--- a/stacks/flight-tracker/compose.yaml",
        f"-    image: {IMAGE}:latest@sha256:{'e7' * 32}",
        f"+    image: {IMAGE.replace('colincee', 'ColinCee')}:latest@{DIGEST}",
        f"+    image: grafana/alloy:v1.2.3@{DIGEST}",
        f"+      - NOTE={IMAGE}",
    ])  # fmt: skip
    assert added_pins(diff) == ([(IMAGE, DIGEST)], [])


def test_an_image_line_naming_it_that_is_not_a_plain_pin_fails_closed() -> None:
    for line in [f'+    image: "{IMAGE}:latest@{DIGEST}"', f"+    image: {IMAGE}:latest",
                 f"+    image: {IMAGE}-evil:latest@{DIGEST}"]:  # fmt: skip
        assert added_pins(line) == ([], [line[1:].strip()])


def test_only_its_own_main_build_on_githubs_runners_may_have_signed_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ran: list[list[str]] = []

    def run(command: list[str], **_: object) -> subprocess.CompletedProcess[bytes]:
        ran.append(command)
        return subprocess.CompletedProcess(command, 1)

    monkeypatch.setattr(subprocess, "run", run)
    assert not signed_images.signed(IMAGE, DIGEST)
    assert ran == [[
        "gh", "attestation", "verify", f"oci://{IMAGE}@{DIGEST}",
        "--repo", "ColinCee/flight-tracker-at-home",
        "--signer-workflow", "ColinCee/flight-tracker-at-home/.github/workflows/deploy.yml",
        "--source-ref", "refs/heads/main",
        "--deny-self-hosted-runners",
    ]]  # fmt: skip


def test_an_unsigned_pin_in_a_compose_file_fails_the_pull_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    git(tmp_path, "init", "-q")
    for digest in ["e7" * 32, "1a" * 32]:
        pin = f"services:\n  b:\n    image: {IMAGE}:latest@sha256:{digest}\n"
        commit(tmp_path, {"stacks/flight-tracker/compose.yaml": pin})
    monkeypatch.chdir(tmp_path)
    for verdict in (False, True):
        monkeypatch.setattr(signed_images, "signed", lambda name, digest, v=verdict: v)
        assert bool(signed_images.failures("HEAD^1", "HEAD")) is not verdict
