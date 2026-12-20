"""The dependency PR writer (stacks/observability/dependency_prs.py) turns GitHub's open pull
requests into dependency-prs.prom, which "A dependency update is stuck" reads."""

import re
from pathlib import Path

import pytest

from stacks.observability import dependency_prs


def pr(login: str, created: str) -> dict[str, object]:
    return {"user": {"login": login}, "created_at": created}


def test_the_oldest_open_renovate_pr_is_the_series() -> None:
    text = dependency_prs.render(
        [
            pr("renovate[bot]", "2026-11-22T09:48:30Z"),
            pr("ColinCee", "2026-11-01T00:00:00Z"),
            pr("renovate[bot]", "2026-11-06T00:38:21Z"),
        ]
    )
    assert text.splitlines()[2:] == [f"{dependency_prs.METRIC} 1793925501"]


def test_no_open_renovate_pr_writes_no_series() -> None:
    assert dependency_prs.render([pr("ColinCee", "2026-11-01T00:00:00Z")]).splitlines()[2:] == []


def test_github_is_asked_for_the_repositorys_open_pull_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []

    def http_json(url: str, **_: object) -> list[object]:
        asked.append(url)
        return []

    monkeypatch.setattr(dependency_prs.telemetry, "http_json", http_json)
    assert dependency_prs.open_prs() == []
    assert asked == ["https://api.github.com/repos/ColinCee/homelab/pulls?state=open&per_page=100"]


def test_a_failed_run_is_retried_before_its_alerts_fire() -> None:
    """One GitHub outage must not fire "A systemd unit failed" (15 min) or the stopped rule."""
    unit = (Path(__file__).parent / "systemd/observability-dependency-prs.service").read_text()
    assert re.search(r"^Restart=on-failure$", unit, re.M)
    retry = re.search(r"^RestartSec=(\d+)min$", unit, re.M)
    assert retry and int(retry[1]) < 15
