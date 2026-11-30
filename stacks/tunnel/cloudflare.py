"""Applies colincheung.dev's Cloudflare settings (docs/architecture.md, "Network and access").

On start it brings Cloudflare to what `program` declares, retrying until it can, then waits
healthy: the deploy recreates the container whenever this file changes. Every resource is
protected, so a change that would delete or replace one fails instead of taking a site down.
"""

from __future__ import annotations

import logging
import os
import time
from pathlib import Path
from typing import Literal

import pulumi
import pulumi_cloudflare as cf
import telemetry
from pulumi import automation as auto

ZONE = "colincheung.dev"
STATE = "file:///pulumi/state"
APPLIED = Path("/tmp/applied")
RETRY_S = 300
# A blip at Cloudflare is a warning; still failing an hour on, it is an error.
ERROR_AFTER_S = 3600
log = logging.getLogger("cloudflare")

Phase = Literal["http_ratelimit", "http_request_cache_settings"]
KEEP = pulumi.ResourceOptions(protect=True)


def zone_ruleset(
    name: str, zone_id: pulumi.Input[str], phase: Phase, rule: cf.RulesetRuleArgs
) -> None:
    # A zone has one ruleset per phase, holding all of that phase's rules: one edited in the
    # dashboard is overwritten here.
    cf.Ruleset(
        name,
        cf.RulesetArgs(zone_id=zone_id, kind="zone", name="default", phase=phase, rules=[rule]),
        opts=KEEP,
    )


def program() -> None:
    zone_id = cf.get_zone_output(filter=cf.GetZoneFilterArgs(name=ZONE, match="all")).zone_id
    # A spammer is held to 2 requests a second per address, well above what the flight tracker's
    # page asks for.
    zone_ruleset(
        "api-rate-limit",
        zone_id,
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
        zone_id,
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
        try:
            result = stack().up(on_output=log.info)
        except auto.CommandError as e:
            # Pulumi's error is its output's tail; a refused change and an outage look alike here.
            level = failures.level(OSError(str(e)))
            log.log(level, "cannot apply", extra={"error": str(e)[-2000:]})
            time.sleep(RETRY_S)
            continue
        failures.ok()
        log.info("applied", extra={"changes": result.summary.resource_changes})
        APPLIED.touch()
        while True:
            time.sleep(86400)


if __name__ == "__main__":
    telemetry.start()
    main()
