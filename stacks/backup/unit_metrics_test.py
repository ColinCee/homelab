"""The backup units' metrics (stacks/backup/unit_metrics.py), which rules.yml's alerts read."""

from pathlib import Path

from stacks.backup.unit_metrics import upkeep


def test_upkeep_records_its_result_by_name(tmp_path: Path) -> None:
    upkeep("success", 1_700.5, tmp_path)
    upkeep("exit-code", 1_800.0, tmp_path)
    success = (tmp_path / "upkeep-success.prom").read_text()
    failure = (tmp_path / "upkeep-failure.prom").read_text()
    assert success == "homelab_upkeep_last_success_timestamp_seconds 1700\n"
    assert failure == "homelab_upkeep_last_failure_timestamp_seconds 1800\n"
