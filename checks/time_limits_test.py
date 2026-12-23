"""CI's time limits (conftest.py): a slow test or run is named, and only past its limit."""

from pathlib import Path
from time import monotonic
from types import SimpleNamespace
from typing import Any

import pytest
import telemetry

import conftest
from conftest import Mark


def test_only_a_test_or_run_past_its_limit_is_named() -> None:
    calls = {"fast": conftest.TEST_LIMIT - 0.1, "slow": conftest.TEST_LIMIT + 0.1}
    over = conftest.over_limits(conftest.RUN_LIMIT - 1, calls)
    assert len(over) == 1 and over[0].startswith("slow ")
    assert len(conftest.over_limits(conftest.RUN_LIMIT + 1, {})) == 1


# One shard on 2-CPU VMs, 23 Dec (/proc/stat and os.times; its queue was not read): alone, then
# beside other VMs, where RUN_LIMIT failed it at 33.6 s and 32.7 s.
ALONE = Mark(24.14, 16.06, 0, 0.34, 39.03)
BUSY = (Mark(43.82, 28.86, 0, 27.22, 49.42), Mark(43.20, 30.59, 0, 25.88, 49.53))
ZERO = Mark(0, 0, 0, 0, 0)


@pytest.mark.parametrize("busy", BUSY)
def test_other_vms_do_not_fail_a_run_but_slower_tests_do(busy: Mark) -> None:
    alone = conftest.run_seconds(ZERO, ALONE)
    assert conftest.run_seconds(ZERO, busy) == pytest.approx(alone, rel=0.2)
    assert conftest.run_seconds(ZERO, busy) < conftest.RUN_LIMIT
    slower = Mark(*(1.5 * seconds for seconds in busy))
    assert conftest.run_seconds(ZERO, slower) > conftest.RUN_LIMIT


@pytest.mark.parametrize(
    ("slower", "code"), [(1, pytest.ExitCode.OK), (1.5, pytest.ExitCode.TESTS_FAILED)]
)
def test_a_finished_run_is_judged_by_its_run_seconds(
    monkeypatch: pytest.MonkeyPatch, slower: float, code: pytest.ExitCode
) -> None:
    monkeypatch.setenv("CI", "true")
    monkeypatch.delenv("TEST_TIMES", raising=False)
    monkeypatch.setattr(conftest, "STARTED", [ZERO])
    monkeypatch.setattr(conftest, "CALLS", {})
    monkeypatch.setattr(conftest, "mark", lambda: Mark(*(slower * s for s in BUSY[0])))
    session: Any = SimpleNamespace(exitstatus=pytest.ExitCode.OK)
    conftest.pytest_sessionfinish(session)
    assert session.exitstatus == code


def test_a_test_loses_only_the_cpu_time_the_host_took() -> None:
    # The host took half: a test computing or queued for a CPU counts half, one waiting counts all.
    assert conftest.own_seconds(ZERO, Mark(8.0, 8.0, 0.0, 16.0, 16.0)) == 4.0
    assert conftest.own_seconds(ZERO, Mark(8.0, 2.0, 6.0, 16.0, 16.0)) == 4.0
    assert conftest.own_seconds(ZERO, Mark(8.0, 0.0, 0.0, 16.0, 16.0)) == 8.0
    # Children side by side use more CPU time than passes.
    assert conftest.own_seconds(ZERO, Mark(8.0, 20.0, 0.0, 16.0, 16.0)) == 4.0
    # Nothing comes off when the host took nothing.
    assert conftest.own_seconds(ZERO, Mark(8.0, 6.0, 1.0, 0.0, 17.0)) == 8.0


def test_a_test_s_http_server_stops_at_once() -> None:
    # serve_forever() alone makes each shutdown() wait up to 0.5 s.
    stops = []
    for _ in range(3):
        server = conftest.serve(telemetry.RequestHandler)
        start = monotonic()
        server.shutdown()
        stops.append(monotonic() - start)
    assert min(stops) < 0.3
    tests = [p for p in conftest.tracked("_test.py") if p != Path(__file__)]
    assert [p.name for p in tests if "serve_forever" in p.read_text(encoding="utf-8")] == []


def test_a_mark_reads_the_queue_steal_and_busy_seconds(tmp_path: Path) -> None:
    stat = tmp_path / "stat"
    stat.write_text("cpu  1355 2 543 4652 205 3 37 2247 0 0\ncpu0 1 2 3 4 5 6 7 8 0 0\n")
    schedstat = tmp_path / "schedstat"
    schedstat.write_text("15770000000 5200000000 1234\n")
    taken = conftest.mark(stat, schedstat)
    assert (taken.queued, taken.stolen, taken.busy) == pytest.approx((5.2, 22.47, 19.4))
    assert conftest.mark(tmp_path / "missing", tmp_path / "missing")[2:] == (0.0, 0.0, 0.0)
