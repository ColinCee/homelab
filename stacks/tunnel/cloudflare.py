"""Keeps colincheung.dev's Cloudflare settings as `program` declares them (docs/architecture.md,
"Network and access"). Each apply first reads what is live, so a dashboard edit is undone within
the hour, not only when this file changes.
"""

from __future__ import annotations

import logging
import os
import sys
import threading
import time
from pathlib import Path
from typing import Literal, NamedTuple

import connectors
import pulumi
import pulumi_cloudflare as cf
import telemetry
from pulumi import automation as auto

ZONE = "colincheung.dev"
STATE = "file:///pulumi/state"
# The deploy only waits for the loop to run: Cloudflare being down must not fail the tunnel stack.
ALIVE = Path("/tmp/alive")
REAPPLY_S = 3600
RETRY_S = 300
# A blip at Cloudflare is a warning; still failing an hour on, it is an error.
ERROR_AFTER_S = 3600
log = logging.getLogger("cloudflare")

Phase = Literal["http_ratelimit", "http_request_cache_settings"]
TUNNEL = "beelink"
ONCALL_SERVICE_TOKEN = "93adfdc7-3d04-4aef-a7ec-bcee1bcdf434"
DKIM = (
    '"v=DKIM1; h=sha256; k=rsa; p=MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAiweykoi'
    "+o48IOGuP7GR3X0MOExCUDY/BCRHoWBnh3rChl7WhdyCxW3jgq1daEjPPqoi7sJvdg5hEQVsgVRQP4Dc"
    "nQDVjGMbASQtrY4WmB1VebF+RPJB2ECPsEDTpeiI5ZyUAwJaVX7r6bznU67g7LvFq35yIo4sdlmtZGV+"
    'i0H4cpYH9+3JJ78k" "m4KXwaf9xUJCWF6nxeD+qG6Fyruw1Qlbds2r85U9dkNDVAS3gioCvELryh1Tx'
    "KGiVTkg4wqHTyHfWsp7KD3WQHYJn0RyfJJu6YEmL77zonn7p2SRMvTMP3ZEXibnC9gz3nnhR6wcYL8Q7"
    'zXypKTMD58bTixDSJwIDAQAB"'
)


class Record(NamedTuple):
    name: str
    # None for a record this file made: giving it an id later makes Pulumi replace it. Only if the
    # state is lost does its id go here, so the empty state adopts it instead of failing on a copy.
    cloudflare_id: str | None
    host: str
    type: Literal["A", "CNAME", "MX", "NS", "TXT"]
    content: str
    proxied: bool = False
    priority: int | None = None


# Mail is Cloudflare Email Routing's, whose forwarding rules name a private inbox and stay in the
# dashboard.
RECORDS = [
    # The blog is a Worker routed on the whole zone (the astro-blog repository); the proxied record
    # only gives the name an address, Cloudflare's documented one that never answers.
    Record("blog", "9f3752796e83a2576ff7d93016c49bdb", ZONE, "A", "192.0.2.1", proxied=True),
    Record(
        "mx1",
        "a8c001eef41a126a42b698dbfc51c9ba",
        ZONE,
        "MX",
        "route1.mx.cloudflare.net",
        priority=55,
    ),
    Record(
        "mx2",
        "6c2ef9f3c5ff019040e8cff07d7253c9",
        ZONE,
        "MX",
        "route2.mx.cloudflare.net",
        priority=93,
    ),
    Record(
        "mx3",
        "3f781e1007d953212b7de5e1b7a736d0",
        ZONE,
        "MX",
        "route3.mx.cloudflare.net",
        priority=79,
    ),
    Record(
        "spf",
        "83abc0d99ce8cc612ed115c9accbd047",
        ZONE,
        "TXT",
        '"v=spf1 include:_spf.mx.cloudflare.net ~all"',
    ),
    Record("dkim", "acc034c02c19997a9bfcffeb1fe344c8", f"cf2024-1._domainkey.{ZONE}", "TXT", DKIM),
    # Nothing sends mail as the zone, so a receiver holds back mail that only claims to be from it.
    # For its cloudflare_id if the state is lost: 4f5a06f123af8ea7522ca54ca05c4b71.
    Record("dmarc", None, f"_dmarc.{ZONE}", "TXT", '"v=DMARC1; p=quarantine"'),
    Record("ns1", "f3e98a936e557207432319095eaa2ae8", ZONE, "NS", "dns1.registrar-servers.com"),
    Record("ns2", "0bc98fa409f74f82f3984c0cd3de8762", ZONE, "NS", "dns2.registrar-servers.com"),
]

# Every setting the Free plan lets the zone change. Pulumi types a setting's value as Any, so a
# misspelled name or value fails at Cloudflare, not in ty.
SETTINGS: dict[str, object] = {
    "0rtt": "on",
    "always_online": "off",
    "always_use_https": "on",
    "automatic_https_rewrites": "on",
    "brotli": "on",
    "browser_cache_ttl": 14400,
    "browser_check": "on",
    "cache_level": "aggressive",
    "challenge_ttl": 1800,
    "ciphers": [],
    "cname_flattening": "flatten_at_root",
    "development_mode": "off",
    "early_hints": "on",
    "ech": "on",
    "edge_cache_ttl": 7200,
    "email_obfuscation": "on",
    "filter_logs_to_cloudflare": "off",
    "hotlink_protection": "off",
    "http3": "on",
    "ip_geolocation": "on",
    "ipv6": "on",
    "log_to_cloudflare": "on",
    "max_upload": 100,
    "min_tls_version": "1.2",
    "minify": {"css": "off", "html": "off", "js": "off"},
    "mobile_redirect": {"status": "off", "mobile_subdomain": None, "strip_uri": False},
    "opportunistic_encryption": "on",
    "opportunistic_onion": "on",
    "orange_to_orange": "off",
    "pq_keyex": "on",
    "privacy_pass": "on",
    "pseudo_ipv4": "off",
    "replace_insecure_js": "on",
    "rocket_loader": "off",
    "security_header": {
        "strict_transport_security": {
            "enabled": True,
            "max_age": 31536000,
            "include_subdomains": True,
            "preload": False,
            "nosniff": True,
        }
    },
    "security_level": "medium",
    "server_side_exclude": "on",
    "ssl": "strict",
    "tls_1_2_only": "off",
    "tls_1_3": "zrt",
    "tls_client_auth": "off",
    "visitor_ip": "on",
    "waf": "off",
    "websockets": "on",
}


def kept(cloudflare_id: str) -> pulumi.ResourceOptions:
    # Each resource names the Cloudflare object it is, so an empty state adopts what is live
    # instead of failing to create a copy. Protected, a change that would delete or replace one
    # fails instead of taking a site down.
    return pulumi.ResourceOptions(protect=True, import_=cloudflare_id)


def zone_ruleset(
    name: str, zone_id: str, ruleset_id: str, phase: Phase, rule: cf.RulesetRuleArgs
) -> None:
    # A zone has one ruleset per phase, holding all of that phase's rules: one edited in the
    # dashboard is overwritten here.
    cf.Ruleset(
        name,
        cf.RulesetArgs(zone_id=zone_id, kind="zone", name="default", phase=phase, rules=[rule]),
        opts=kept(f"zones/{zone_id}/{ruleset_id}"),
    )


def program() -> None:
    zone = cf.get_zone(filter=cf.GetZoneFilterArgs(name=ZONE, match="all"))
    account_id = zone.account.id
    tunnel = cf.get_zero_trust_tunnel_cloudflared(
        account_id=account_id,
        filter=cf.GetZeroTrustTunnelCloudflaredFilterArgs(name=TUNNEL, is_deleted=False),
    )
    # A spammer is held to 2 requests a second per address, well above what the flight tracker's
    # page asks for.
    zone_ruleset(
        "api-rate-limit",
        zone.id,
        "80a8ad914c404ccc949512c95f1a3a52",
        "http_ratelimit",
        cf.RulesetRuleArgs(
            description="API Rate Limit",
            expression='(http.host eq "api.colincheung.dev")',
            action="block",
            ratelimit=cf.RulesetRuleRatelimitArgs(
                characteristics=["ip.src", "cf.colo.id"],
                period=10,
                requests_per_period=20,
                mitigation_timeout=10,
            ),
        ),
    )
    # The heatmap is megabytes over the home connection: Cloudflare serves it for its max-age, and
    # an added query string cannot ask for a fresh copy.
    zone_ruleset(
        "heatmap-cache",
        zone.id,
        "b9f48b9d7d4f45d488146b8b2bfd8b22",
        "http_request_cache_settings",
        cf.RulesetRuleArgs(
            description="Cache flight heatmap",
            expression=(
                '(http.host eq "api.colincheung.dev"'
                ' and starts_with(http.request.uri.path, "/heatmap"))'
            ),
            action="set_cache_settings",
            action_parameters=cf.RulesetRuleActionParametersArgs(
                cache=True,
                cache_key=cf.RulesetRuleActionParametersCacheKeyArgs(
                    custom_key=cf.RulesetRuleActionParametersCacheKeyCustomKeyArgs(
                        query_string=cf.RulesetRuleActionParametersCacheKeyCustomKeyQueryStringArgs(
                            exclude=cf.RulesetRuleActionParametersCacheKeyCustomKeyQueryStringExcludeArgs(
                                all=True
                            )
                        )
                    )
                ),
            ),
        ),
    )
    for record in RECORDS:
        cf.DnsRecord(
            record.name,
            cf.DnsRecordArgs(
                zone_id=zone.id,
                name=record.host,
                type=record.type,
                content=record.content,
                proxied=record.proxied,
                priority=record.priority,
                ttl=1,
            ),
            opts=kept(f"{zone.id}/{record.cloudflare_id}")
            if record.cloudflare_id
            else pulumi.ResourceOptions(protect=True),
        )
    for setting, value in SETTINGS.items():
        cf.ZoneSetting(
            setting,
            cf.ZoneSettingArgs(zone_id=zone.id, setting_id=setting, value=value),
            opts=kept(f"{zone.id}/{setting}"),
        )
    cf.BotManagement(
        "bots",
        cf.BotManagementArgs(
            zone_id=zone.id,
            fight_mode=True,
            enable_js=True,
            crawler_protection="enabled",
            ai_bots_protection="disabled",
            content_bots_protection="disabled",
            ai_training="disallow",
            aisearch="disabled",
            ai_user="only_on_ad_pages",
            ai_agents=cf.BotManagementAiAgentsArgs(
                anthropic_agent="disabled",
                google_agent="disabled",
                instinct="disabled",
                muse="disabled",
                openai_agent="disabled",
            ),
            is_robots_txt_managed=False,
            ai_bots_migration_opt_out=False,
        ),
        opts=kept(zone.id),
    )
    routes = {
        "api": ("4a85ad195216c2e7c0e133115e3a25c1", "http://backend:8000", None),
        # Only GitHub's push webhook reaches the deploy stack.
        "deploy": ("e6cc539a1c7f868666aabb3eb1bc17fd", "http://doorbell:8080", "^/ring$"),
        "observe": ("3c5c37320d40e1704854e9282b4ef3cb", "http://gateway:5080", None),
    }
    for sub, (record_id, _, _) in routes.items():
        cf.DnsRecord(
            sub,
            cf.DnsRecordArgs(
                zone_id=zone.id,
                name=f"{sub}.{ZONE}",
                type="CNAME",
                content=f"{tunnel.id}.cfargotunnel.com",
                proxied=True,
                ttl=1,
            ),
            opts=kept(f"{zone.id}/{record_id}"),
        )
    cf.ZeroTrustTunnelCloudflaredConfig(
        "routes",
        cf.ZeroTrustTunnelCloudflaredConfigArgs(
            account_id=account_id,
            tunnel_id=tunnel.id,
            config=cf.ZeroTrustTunnelCloudflaredConfigConfigArgs(
                ingresses=[
                    *(
                        cf.ZeroTrustTunnelCloudflaredConfigConfigIngressArgs(
                            hostname=f"{sub}.{ZONE}", service=service, path=path
                        )
                        for sub, (_, service, path) in routes.items()
                    ),
                    cf.ZeroTrustTunnelCloudflaredConfigConfigIngressArgs(service="http_status:404"),
                ],
            ),
        ),
        opts=kept(f"{account_id}/{tunnel.id}"),
    )
    # The on-call agent reads observe with its service token; nothing else gets past Access.
    oncall = cf.ZeroTrustAccessPolicy(
        "oncall",
        cf.ZeroTrustAccessPolicyArgs(
            account_id=account_id,
            name="homelab-oncall token",
            decision="non_identity",
            # Cloudflare sets these empty clipboard rules on every policy.
            connection_rules=cf.ZeroTrustAccessPolicyConnectionRulesArgs(
                rdp=cf.ZeroTrustAccessPolicyConnectionRulesRdpArgs()
            ),
            includes=[
                cf.ZeroTrustAccessPolicyIncludeArgs(
                    service_token=cf.ZeroTrustAccessPolicyIncludeServiceTokenArgs(
                        token_id=ONCALL_SERVICE_TOKEN
                    )
                )
            ],
        ),
        opts=kept(f"{account_id}/ec16e490-f117-4439-8949-f1d22b7256c3"),
    )
    cf.ZeroTrustAccessApplication(
        "observe",
        cf.ZeroTrustAccessApplicationArgs(
            account_id=account_id,
            name="observe",
            type="self_hosted",
            domain=f"observe.{ZONE}",
            session_duration="24h",
            # Cloudflare's defaults, which the provider would otherwise clear.
            auto_redirect_to_identity=False,
            enable_binding_cookie=False,
            http_only_cookie_attribute=False,
            options_preflight_bypass=False,
            policies=[cf.ZeroTrustAccessApplicationPolicyArgs(id=oncall.id, precedence=1)],
        ),
        opts=kept(f"accounts/{account_id}/5f8c515f-6936-428c-b647-0a39fc9728fd"),
    )


def stack() -> auto.Stack:
    # Pulumi reads the token from the environment, so it is never saved in the state; the state
    # holds no secret, so it needs no passphrase.
    os.environ["CLOUDFLARE_API_TOKEN"] = telemetry.secret("cloudflare_api_token")
    os.environ["PULUMI_CONFIG_PASSPHRASE"] = ""
    return auto.create_or_select_stack(
        stack_name="homelab",
        project_name="cloudflare",
        program=program,
        opts=auto.LocalWorkspaceOptions(env_vars={"PULUMI_BACKEND_URL": STATE}),
    )


def main() -> None:
    failures = telemetry.Failures(ERROR_AFTER_S)
    while True:
        ALIVE.touch()
        try:
            result = stack().up(refresh=True)
        except auto.CommandError as e:
            # Pulumi's error is its output's tail; a refused change and an outage look alike here.
            level = failures.level(OSError(str(e)))
            log.log(level, "cannot apply", extra={"error": str(e)[-2000:]})
            time.sleep(RETRY_S)
            continue
        failures.ok()
        log.info("applied", extra={"changes": result.summary.resource_changes})
        time.sleep(REAPPLY_S)


def preview() -> None:
    # Read by a person at a terminal, so plain lines rather than telemetry's JSON.
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
    result = stack().preview(refresh=True, diff=True, on_output=log.info)
    log.info(result.change_summary)


def run(args: list[str]) -> None:
    if args == ["preview"]:
        preview()
    else:
        telemetry.start()
        # Daemon: it ends with the apply loop; a count that stops posts tunnel-connectors-stopped.
        threading.Thread(
            target=connectors.watch,
            args=(telemetry.secret("cloudflare_api_token"),),
            name="connectors",
            daemon=True,
        ).start()
        main()


if __name__ == "__main__":
    run(sys.argv[1:])
