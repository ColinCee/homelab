"""Alertmanager's login is made from the gateway's pinned Caddy and written as its web config
(stacks/observability/alertmanager/make_login.py)."""

from pathlib import Path

import pytest
import yaml

from conftest import ROOT, linux_only, stacks
from stacks.observability.alertmanager import make_login

HASH = "$2a$14$" + "a" * 53


def test_the_hash_comes_from_the_gateways_pinned_caddy() -> None:
    services = stacks()[ROOT / "stacks/observability"]["services"]
    assert make_login.caddy_image(ROOT) == services["gateway"]["image"]


def test_the_web_config_names_the_login_and_takes_only_a_hash() -> None:
    assert yaml.safe_load(make_login.web_config(HASH)) == {
        "basic_auth_users": {make_login.USER: HASH}
    }
    with pytest.raises(ValueError, match="bcrypt"):
        make_login.web_config("Usage: caddy hash-password")


def test_both_files_are_written_and_the_password_is_never_printed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "stacks/observability").mkdir(parents=True)
    (tmp_path / "secrets").mkdir()
    image = "caddy:2.11.9@sha256:" + "0" * 64
    (tmp_path / "stacks/observability/compose.yaml").write_text(f"    image: {image}\n")
    seen: list[tuple[str, str]] = []
    monkeypatch.setattr(
        make_login, "hash_password", lambda image, password: seen.append((image, password)) or HASH
    )

    linux_only("replacing a read-only file")
    make_login.main(tmp_path)
    make_login.main(tmp_path)

    password = (tmp_path / "secrets/alertmanager_password").read_text().strip()
    assert seen[-1] == (image, password) and len(password) == 64
    assert seen[0][1] != password
    assert HASH in (tmp_path / "secrets/alertmanager_web_config").read_text()
    printed = capsys.readouterr()
    assert all(p not in printed.out + printed.err for _, p in seen)
