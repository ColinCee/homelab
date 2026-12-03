"""The probes (stacks/observability/probes.py): the .internal names check passes only on an answer
that gives the Beelink's address, and an unreadable blog file leaves out only its own time."""

import socket
import struct
import threading
import urllib.error
from collections.abc import Iterator
from email.message import Message
from pathlib import Path

import pytest

from stacks.observability import probes


def answer(question: bytes, rcode: int, address: str | None) -> bytes:
    count = 1 if address else 0
    header = question[:2] + struct.pack(">HHHHH", 0x8180 | rcode, 1, count, 0, 0)
    reply = header + question[12:]
    if address:
        reply += b"\xc0\x0c" + struct.pack(">HHIH", 1, 1, 60, 4) + socket.inet_aton(address)
    return reply


@pytest.fixture
def server(request: pytest.FixtureRequest) -> Iterator[int]:
    rcode, address = request.param
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", 0))

    def serve() -> None:
        question, client = sock.recvfrom(512)
        sock.sendto(answer(question, rcode, address), client)

    threading.Thread(target=serve, daemon=True).start()
    yield int(sock.getsockname()[1])
    sock.close()


@pytest.mark.parametrize(
    ("server", "passes"),
    [
        ((0, "100.100.146.119"), True),
        ((0, "10.0.0.1"), False),
        ((3, None), False),
        ((0, None), False),
    ],
    indirect=["server"],
)
def test_the_name_check_needs_the_beelinks_address(server: int, passes: bool) -> None:
    assert probes.resolves("home.internal", "127.0.0.1", "100.100.146.119", port=server) is passes


@pytest.mark.parametrize(
    ("server", "passes"),
    [((0, "192.0.2.1"), True), ((3, None), True), ((2, None), False), ((5, None), False)],
    indirect=["server"],
)
def test_a_dns_server_passes_on_any_answer_but_a_failure(server: int, passes: bool) -> None:
    assert probes.answers("127.0.0.1", port=server) is passes


def test_the_upstreams_are_the_resolv_conf_nameservers(tmp_path: Path) -> None:
    resolv = tmp_path / "resolv.conf"
    resolv.write_text(
        "# nameserver 192.0.2.9\nnameserver 192.0.2.1\nnameserver 192.0.2.2\nsearch home\n"
    )
    assert probes.upstreams(resolv) == ["192.0.2.1", "192.0.2.2"]
    assert probes.upstreams(tmp_path / "missing") == []


def test_no_answer_fails() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as quiet:
        quiet.bind(("127.0.0.1", 0))
        port = quiet.getsockname()[1]
        passed = probes.resolves(
            "home.internal", "127.0.0.1", "100.100.146.119", port=port, timeout=0.2
        )
    assert passed is False


@pytest.mark.parametrize(
    ("answer", "published"),
    [
        ({"at": 1794599055, "allUp": True}, 1794599055),
        ({"at": "1794599055"}, None),
        ({"at": True}, None),
        ([], None),
        (None, None),
        (OSError("refused"), None),
        (ValueError("not JSON"), None),
    ],
)
def test_the_blog_numbers_time_is_written_only_when_readable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, answer: object, published: int | None
) -> None:
    def blog(url: str, *, timeout: float) -> object:
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(probes.telemetry, "http_json", blog)
    monkeypatch.setattr(probes, "OUT", tmp_path / "probes.prom")
    assert probes.published_at() == published
    probes.write({"home-assistant": True}, 1794599100.0, probes.published_at())
    lines = (tmp_path / "probes.prom").read_text().splitlines()
    assert 'homelab_probe_success{target="home-assistant"} 1' in lines  # the checks still land
    expected = f"homelab_public_stats_published_timestamp_seconds {published}"
    assert (expected in lines) is (published is not None)


def test_a_missing_shipped_chart_leaves_out_only_its_time(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def blog(url: str, *, timeout: float) -> object:
        if url == probes.BLOG_SHIPPED:
            raise urllib.error.HTTPError(url, 404, "Not Found", Message(), None)
        return {"at": 1794599055}

    monkeypatch.setattr(probes.telemetry, "http_json", blog)
    monkeypatch.setattr(probes, "OUT", tmp_path / "probes.prom")
    probes.write({}, 1794599100.0, probes.published_at(), probes.published_at(probes.BLOG_SHIPPED))
    text = (tmp_path / "probes.prom").read_text()
    assert "homelab_public_stats_published_timestamp_seconds 1794599055" in text
    assert "homelab_blog_shipped_counted_timestamp_seconds" not in text
