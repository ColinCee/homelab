import hashlib
import json
import stat
from pathlib import Path

import pytest

from conftest import linux_only
from stacks.deploy import render_secrets

BINARY = b"fake sops"


def _repo(tmp_path: Path, *, encrypted: bool = True) -> Path:
    (tmp_path / "ci-runner").mkdir()
    (tmp_path / "ci-runner" / "versions.env").write_text(
        f"SOPS_VERSION=v9.9.9\nSOPS_SHA256={hashlib.sha256(BINARY).hexdigest()}\n", encoding="utf-8"
    )
    if encrypted:
        (tmp_path / "secrets.sops.yaml").write_text("ciphertext\n", encoding="utf-8")
    return tmp_path


def _decrypting(tree: dict[str, object]) -> render_secrets.Decrypt:
    return lambda _sops, _file: json.dumps({**tree, "sops": {"mac": "x"}}).encode()


def _render(repo: Path, tree: dict[str, object], *, dry_run: bool = False) -> tuple[str, ...]:
    return render_secrets.render(
        repo,
        dry_run=dry_run,
        cache=repo / "cache",
        decrypt=_decrypting(tree),
        fetch=lambda _url: BINARY,
    )


def test_writes_each_value_read_only_with_its_exact_bytes(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    pem = "-----BEGIN KEY-----\nabc\n-----END KEY-----\n"

    assert _render(repo, {"public_stats_key": pem, "restic_password": "pw"}) == (
        "public_stats_key",
        "restic_password",
    )
    assert (repo / "secrets" / "public_stats_key").read_bytes() == pem.encode()
    assert stat.S_IMODE((repo / "secrets" / "restic_password").stat().st_mode) == 0o444


def test_leaves_an_unchanged_file_untouched_so_its_stacks_stay_up(tmp_path: Path) -> None:
    linux_only("replacing a read-only file, which Windows refuses")
    repo = _repo(tmp_path)
    _render(repo, {"a": "same", "b": "old"})
    before = (repo / "secrets" / "a").stat().st_mtime_ns

    assert _render(repo, {"a": "same", "b": "new"}) == ("b",)
    assert (repo / "secrets" / "a").stat().st_mtime_ns == before


def test_dry_run_names_changes_and_writes_nothing(tmp_path: Path) -> None:
    repo = _repo(tmp_path)

    assert _render(repo, {"a": "x"}, dry_run=True) == ("a",)
    assert not (repo / "secrets").exists()


def test_without_an_encrypted_file_renders_nothing(tmp_path: Path) -> None:
    repo = _repo(tmp_path, encrypted=False)

    assert _render(repo, {"a": "x"}) == ()


@pytest.mark.parametrize("tree", [{"../escape": "x"}, {"Upper": "x"}, {"nested": {"a": "b"}}])
def test_refuses_a_name_or_value_that_is_no_plain_file(
    tmp_path: Path, tree: dict[str, object]
) -> None:
    with pytest.raises(render_secrets.RenderError):
        _render(_repo(tmp_path), tree)


def test_refuses_a_sops_download_that_does_not_match_its_pin(tmp_path: Path) -> None:
    repo = _repo(tmp_path)

    with pytest.raises(render_secrets.RenderError, match="SOPS_SHA256"):
        render_secrets.sops_binary(repo, repo / "cache", fetch=lambda _url: b"tampered")
    assert not (repo / "cache" / "sops-v9.9.9").exists()


def test_downloads_sops_once_and_again_if_the_cached_file_changed(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    urls: list[str] = []

    def fetch(url: str) -> bytes:
        urls.append(url)
        return BINARY

    for _ in range(2):
        render_secrets.sops_binary(repo, repo / "cache", fetch=fetch)
    (repo / "cache" / "sops-v9.9.9").write_bytes(b"swapped")
    render_secrets.sops_binary(repo, repo / "cache", fetch=fetch)
    assert (
        urls
        == ["https://github.com/getsops/sops/releases/download/v9.9.9/sops-v9.9.9.linux.amd64"] * 2
    )
    assert (repo / "cache" / "sops-v9.9.9").read_bytes() == BINARY
