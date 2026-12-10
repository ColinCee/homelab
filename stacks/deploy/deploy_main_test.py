import hashlib
import hmac
import http.client
import subprocess
import threading
from collections.abc import Iterator
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from conftest import git
from stacks.deploy import deploy_main, doorbell


class Lab:
    """GitHub's main (a bare repo), a clone pushing to it, and the Beelink's checkout."""

    def __init__(self, root: Path) -> None:
        self.origin = root / "origin.git"
        self.dev = root / "dev"
        self.checkout = root / "checkout"
        git(root, "init", "-q", "--bare", "-b", "main", str(self.origin))
        git(root, "clone", "-q", str(self.origin), str(self.dev))
        self.merge("first")
        git(root, "clone", "-q", str(self.origin), str(self.checkout))
        self.marker = root / "last-deployed"
        self.metrics = root / "main-deploy.prom"
        self.deploys: list[tuple[str, str | None]] = []
        self.code = 0
        self.on_deploy = lambda: None

    def merge(self, name: str) -> str:
        (self.dev / name).write_text(name)
        git(self.dev, "add", name)
        git(self.dev, "commit", "-q", "-m", name)
        git(self.dev, "push", "-q", "origin", "HEAD:main")
        return git(self.dev, "rev-parse", "HEAD")

    def deploy(self, since: str | None) -> int:
        head = git(self.checkout, "rev-parse", "HEAD")
        self.deploys.append((head, since))
        self.on_deploy()
        if self.code == 0:
            self.marker.write_text(head + "\n")
        return self.code

    def host(self) -> deploy_main.Host:
        return deploy_main.Host(
            run=deploy_main.run_in(self.checkout),
            deploy=self.deploy,
            marker=self.marker,
            metrics=self.metrics,
            sleep=lambda s: None,
        )


@pytest.fixture
def lab(tmp_path: Path) -> Lab:
    return Lab(tmp_path)


def test_a_ring_deploys_main_from_the_last_deployed_commit(lab: Lab) -> None:
    first = git(lab.dev, "rev-parse", "HEAD")
    lab.marker.write_text(first + "\n")
    second = lab.merge("second")

    assert deploy_main.deploy_main(lab.host()) == 0
    assert lab.deploys == [(second, first)]
    assert git(lab.checkout, "rev-parse", "HEAD") == second
    assert "homelab_main_deploy_behind 0" in lab.metrics.read_text()


def test_a_merge_landing_mid_deploy_is_deployed_in_the_same_run(lab: Lab) -> None:
    second = lab.merge("second")
    third = ""

    def merge_once() -> None:
        nonlocal third
        if not third:
            third = lab.merge("third")

    lab.on_deploy = merge_once
    assert deploy_main.deploy_main(lab.host()) == 0
    assert lab.deploys == [(second, None), (third, second)]


def test_a_ring_with_nothing_new_still_runs_the_deploy_for_changed_secrets(lab: Lab) -> None:
    head = git(lab.dev, "rev-parse", "HEAD")
    lab.marker.write_text(head + "\n")

    assert deploy_main.deploy_main(lab.host()) == 0
    assert lab.deploys == [(head, head)]


def test_a_failed_deploy_says_behind_and_the_next_run_retries_from_the_same_commit(
    lab: Lab,
) -> None:
    first = git(lab.dev, "rev-parse", "HEAD")
    lab.marker.write_text(first + "\n")
    second = lab.merge("second")
    lab.code = 1

    assert deploy_main.deploy_main(lab.host()) == 1
    assert "homelab_main_deploy_behind 1" in lab.metrics.read_text()
    lab.code = 0
    assert deploy_main.deploy_main(lab.host()) == 0
    assert lab.deploys == [(second, first), (second, first)]


def test_a_fetch_failing_for_a_moment_still_deploys(lab: Lab) -> None:
    second = lab.merge("second")
    host = lab.host()
    real_run = host.run
    failures = deploy_main.FETCH_TRIES - 1

    def run(command: list[str]) -> subprocess.CompletedProcess[str]:
        nonlocal failures
        if command[1] == "fetch" and failures:
            failures -= 1
            return subprocess.CompletedProcess(command, 128, "", "Could not resolve host")
        return real_run(command)

    host.run = run
    assert deploy_main.deploy_main(host) == 0
    assert lab.deploys == [(second, None)]


def test_a_fetch_failing_every_try_stops_the_run(lab: Lab) -> None:
    host = lab.host()
    host.run = lambda command: subprocess.CompletedProcess(command, 128, "", "down")

    with pytest.raises(RuntimeError):
        deploy_main.deploy_main(host)
    assert lab.deploys == []


def test_a_force_pushed_main_is_refused(lab: Lab) -> None:
    lab.merge("second")
    lab.marker.write_text(git(lab.dev, "rev-parse", "HEAD") + "\n")
    git(lab.dev, "reset", "-q", "--hard", "HEAD~1")
    git(lab.dev, "commit", "-q", "--allow-empty", "-m", "rewritten")
    git(lab.dev, "push", "-q", "--force", "origin", "HEAD:main")

    assert deploy_main.deploy_main(lab.host()) == 1
    assert lab.deploys == []
    assert "homelab_main_deploy_behind 1" in lab.metrics.read_text()


KEY = b"webhook-key"
# As big as a real push payload: an unread body would reset the reply.
PUSH = b"x" * 25_000


@pytest.fixture
def bell(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[int, Path]]:
    ring = tmp_path / "rung"
    (tmp_path / "github_webhook_secret").write_bytes(KEY + b"\n")
    monkeypatch.setattr(doorbell, "RING", ring)
    monkeypatch.setattr(doorbell.telemetry, "SECRETS", tmp_path)
    server = ThreadingHTTPServer(("127.0.0.1", 0), doorbell.Doorbell)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_port, ring
    server.shutdown()


def sign(key: bytes, body: bytes) -> str:
    return "sha256=" + hmac.new(key, body, hashlib.sha256).hexdigest()


def ask(port: int, method: str, path: str, signature: str | None = None) -> int:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    headers = {} if signature is None else {"X-Hub-Signature-256": signature}
    connection.request(method, path, body=PUSH, headers=headers)
    return connection.getresponse().status


def test_only_a_signed_post_to_ring_rings(bell: tuple[int, Path]) -> None:
    port, ring = bell
    assert ask(port, "GET", "/ring") == 404
    assert ask(port, "POST", "/other", sign(KEY, PUSH)) == 404
    assert ask(port, "POST", "/ring") == 401
    assert ask(port, "POST", "/ring", sign(b"wrong", PUSH)) == 401
    assert ask(port, "POST", "/ring", sign(KEY, PUSH[1:])) == 401
    assert ask(port, "POST", "/ring", "sha256=00e9") == 401
    assert not ring.exists()
    assert ask(port, "POST", "/ring", sign(KEY, PUSH)) == 202
    first = ring.read_text()
    assert ask(port, "POST", "/ring", sign(KEY, PUSH)) == 202
    assert ring.read_text() != first


def test_a_deploy_leaves_the_checkout_on_main_whatever_was_checked_out(lab: Lab) -> None:
    lab.marker.write_text(git(lab.dev, "rev-parse", "HEAD") + "\n")
    git(lab.checkout, "checkout", "-q", "-b", "old-feature")
    second = lab.merge("second")

    assert deploy_main.deploy_main(lab.host()) == 0
    assert git(lab.checkout, "rev-parse", "--abbrev-ref", "HEAD") == "main"
    assert git(lab.checkout, "rev-parse", "HEAD") == second
