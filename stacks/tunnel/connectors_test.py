import logging
import urllib.error
from email.message import Message
from pathlib import Path
from typing import Any

import connectors
import pytest
import telemetry

LIVE = {"id": "a", "conns": [{"is_pending_reconnect": False}, {"is_pending_reconnect": False}]}
LEFT = {"id": "b", "conns": [{"is_pending_reconnect": True}]}


class Cloudflare:
    def __init__(self, clients: list[dict[str, Any]], zones: int = 1) -> None:
        self.clients = clients
        self.zones = zones
        self.asked: list[str] = []
        self.down = False

    def http_json(self, url: str, **kwargs: Any) -> Any:  # noqa: ANN401
        assert kwargs["headers"] == {"Authorization": "Bearer t"}
        path = url.removeprefix(connectors.API)
        self.asked.append(path)
        if self.down:
            raise urllib.error.HTTPError(url, 503, "down", Message(), None)
        if path == "/zones?name=colincheung.dev":
            return {
                "result": [{"id": f"z{n}", "account": {"id": "acct0"}} for n in range(self.zones)]
            }
        if path == "/accounts/acct0/cfd_tunnel?name=beelink&is_deleted=false":
            return {"result": [{"id": "tun"}]}
        assert path == "/accounts/acct0/cfd_tunnel/tun/connections"
        return {"result": self.clients}


@pytest.fixture
def out(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "tunnel-connectors.prom"
    monkeypatch.setattr(connectors, "OUT", path)
    return path


def run(api: Cloudflare, monkeypatch: pytest.MonkeyPatch, path: str | None = None) -> str | None:
    monkeypatch.setattr(telemetry, "http_json", api.http_json)
    return connectors.count_once("t", path, telemetry.Failures(600))


def test_a_connector_left_waiting_to_reconnect_is_not_counted(
    out: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run(Cloudflare([LIVE, LEFT]), monkeypatch)
    assert "homelab_tunnel_connectors 1\n" in out.read_text()


def test_a_second_live_connector_is_counted_and_each_logged(
    out: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    other = {"id": "c", "conns": [{"origin_ip": "203.0.113.4", "colo_name": "ams01"}]}
    run(Cloudflare([LIVE, other]), monkeypatch)
    assert "homelab_tunnel_connectors 2\n" in out.read_text()
    assert [getattr(r, "origin_ip", None) for r in caplog.records] == [None, "203.0.113.4"]


def test_one_connector_logs_nothing(
    out: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    run(Cloudflare([LIVE]), monkeypatch)
    assert not caplog.records


def test_the_tunnel_is_found_once_then_only_its_connections_are_asked(
    out: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = Cloudflare([LIVE])
    path = run(api, monkeypatch)
    run(api, monkeypatch, path)
    assert api.asked[2:] == ["/accounts/acct0/cfd_tunnel/tun/connections"] * 2


def test_a_failure_keeps_the_last_count_and_finds_the_tunnel_again(
    out: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    api = Cloudflare([LIVE])
    path = run(api, monkeypatch)
    written = out.read_text()
    api.down = True
    assert run(api, monkeypatch, path) is None
    assert out.read_text() == written
    assert [r.levelno for r in caplog.records] == [logging.WARNING]


def test_a_zone_not_found_once_is_an_error(
    out: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    assert run(Cloudflare([LIVE], zones=0), monkeypatch) is None
    assert not out.exists()
    assert [r.levelno for r in caplog.records] == [logging.ERROR]
