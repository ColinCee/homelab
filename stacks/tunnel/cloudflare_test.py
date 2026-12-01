import ast
import asyncio
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import cloudflare
import cloudflare_preview
import pulumi
import pytest

SOURCE = Path(cloudflare.__file__)


class Cloudflare(pulumi.runtime.Mocks):
    def __init__(self) -> None:
        self.created: dict[str, dict[str, Any]] = {}

    def new_resource(self, args: pulumi.runtime.MockResourceArgs) -> tuple[str, dict[str, Any]]:
        self.created[args.name] = args.inputs
        return f"{args.name}-id", args.inputs

    def call(
        self, args: pulumi.runtime.MockCallArgs
    ) -> tuple[dict[str, Any], list[tuple[str, str]] | None]:
        if args.token == "cloudflare:index/getZone:getZone":
            assert args.args["filter"]["name"] == "colincheung.dev"
            return {"id": "zone-id", "account": {"id": "account-id", "name": "a"}}, []
        assert (
            args.token
            == "cloudflare:index/getZeroTrustTunnelCloudflared:getZeroTrustTunnelCloudflared"
        )
        assert args.args["filter"]["name"] == "beelink"
        return {"id": "tunnel-id"}, []


@pytest.fixture
def cf() -> Iterator[Cloudflare]:
    # Pulumi's mocks run on the current event loop, which Python no longer makes on demand.
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    mocks = Cloudflare()
    pulumi.runtime.set_mocks(mocks, preview=False)
    yield mocks
    asyncio.set_event_loop(None)
    loop.close()


@pulumi.runtime.test
def run_program() -> None:
    cloudflare.program()


def test_the_api_is_rate_limited_per_address(cf: Cloudflare) -> None:
    run_program()
    ruleset = cf.created["api-rate-limit"]
    assert (ruleset["zoneId"], ruleset["phase"]) == ("zone-id", "http_ratelimit")
    [rule] = ruleset["rules"]
    assert rule["expression"] == '(http.host eq "api.colincheung.dev")'
    assert rule["ratelimit"] == {
        "characteristics": ["ip.src", "cf.colo.id"],
        "period": 10,
        "requestsPerPeriod": 20,
        "mitigationTimeout": 10,
    }


def test_the_heatmap_is_cached_whatever_its_query_string(cf: Cloudflare) -> None:
    run_program()
    [rule] = cf.created["heatmap-cache"]["rules"]
    assert rule["actionParameters"] == {
        "cache": True,
        "cacheKey": {"customKey": {"queryString": {"exclude": {"all": True}}}},
    }


def test_each_public_host_reaches_its_service_through_the_tunnel(cf: Cloudflare) -> None:
    run_program()
    assert cf.created["deploy"]["content"] == "tunnel-id.cfargotunnel.com"
    ingresses = cf.created["routes"]["config"]["ingresses"]
    assert [(i.get("hostname"), i.get("path"), i["service"]) for i in ingresses] == [
        ("api.colincheung.dev", None, "http://backend:8000"),
        ("deploy.colincheung.dev", "^/ring$", "http://doorbell:8080"),
        ("observe.colincheung.dev", None, "http://gateway:5080"),
        (None, None, "http_status:404"),
    ]


def test_mail_only_claiming_to_be_from_the_zone_is_held_back(cf: Cloudflare) -> None:
    run_program()
    dmarc = cf.created["dmarc"]
    assert (dmarc["name"], dmarc["type"]) == ("_dmarc.colincheung.dev", "TXT")
    assert dmarc["content"] == '"v=DMARC1; p=quarantine"'


def untyped_arguments(source: str) -> list[int]:
    """Lines passing a dict to a Cloudflare call: ty names a misspelled key exactly only in Pulumi's
    Args classes, so settings are written in those."""
    return [
        node.lineno
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "cf"
        for value in [*node.args, *(k.value for k in node.keywords)]
        for inner in ast.walk(value)
        if isinstance(inner, ast.Dict)
    ]


def test_settings_are_written_in_pulumis_typed_classes() -> None:
    assert untyped_arguments("cf.RulesetRuleArgs(ratelimit={'period': 10})") == [1]
    typed = "cf.RulesetRuleArgs(ratelimit=cf.RulesetRuleRatelimitArgs(period=10))"
    assert untyped_arguments(typed) == []
    assert untyped_arguments(SOURCE.read_text(encoding="utf-8")) == []


def test_the_pulumi_cli_is_the_sdks_version() -> None:
    root = SOURCE.parents[2]
    cli = re.search(r"pulumi-base:([\d.]+)@", (SOURCE.parent / "cloudflare.Dockerfile").read_text())
    sdk = re.search(r'"pulumi==([\d.]+)"', (root / "pyproject.toml").read_text())
    assert cli and sdk and cli[1] == sdk[1]


def test_the_preview_runs_cloudflare_py_in_preview_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[str] = []
    monkeypatch.setattr(cloudflare, "preview", lambda: ran.append("preview"))
    monkeypatch.setattr(cloudflare, "main", lambda: ran.append("apply"))
    remote = cloudflare_preview.command()[-1].split()
    cloudflare.run(remote[remote.index("-") + 1 :])
    assert ran == ["preview"]
