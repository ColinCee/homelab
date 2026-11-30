import re
from pathlib import Path

import pytest

from checks.versions_hash import URLS, VERSIONS, problems
from conftest import ROOT, commit, git

RIGHT = "a" * 64
OLD = f"GH_VERSION=v2.0.0\nGH_SHA256={'0' * 64}\nPYTHON_VERSION=3.15\n"
# Renovate cannot move these hashes: docker and node are not GitHub release assets, and Temurin's
# asset names change with each JDK tag. Their updates fail the check until its hash is pasted in.
HAND_MOVED = {"DOCKER", "JDK", "NODE"}
GH_URL = "https://github.com/cli/cli/releases/download/v2.1.0/gh_2.1.0_linux_amd64.tar.gz"


@pytest.fixture
def base(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    git(tmp_path, "init", "-q")
    monkeypatch.chdir(tmp_path)
    return commit(tmp_path, {VERSIONS: OLD})


def _fetch(url: str) -> str:
    assert url == GH_URL
    return RIGHT


def test_new_version_with_wrong_hash_fails_naming_the_right_one(base: str) -> None:
    head = commit(
        Path.cwd(), {VERSIONS: f"GH_VERSION=v2.1.0\nGH_SHA256={'b' * 64}\nPYTHON_VERSION=3.15\n"}
    )
    assert problems(base, head, _fetch) == [f"GH v2.1.0: wrong hash; set GH_SHA256={RIGHT}"]


def test_new_version_with_right_hash_passes(base: str) -> None:
    head = commit(
        Path.cwd(), {VERSIONS: f"GH_VERSION=v2.1.0\nGH_SHA256={RIGHT}\nPYTHON_VERSION=3.16\n"}
    )
    assert problems(base, head, _fetch) == []


def test_unchanged_tools_are_not_downloaded(base: str) -> None:
    head = commit(Path.cwd(), {VERSIONS: OLD + "# a comment\n"})

    def no_fetch(url: str) -> str:
        raise AssertionError(url)

    assert problems(base, head, no_fetch) == []


def test_a_failed_download_fails_naming_the_tool(base: str) -> None:
    head = commit(Path.cwd(), {VERSIONS: f"GH_VERSION=v2.1.0\nGH_SHA256={RIGHT}\n"})

    def offline(url: str) -> str:
        raise OSError("HTTP Error 404")

    assert problems(base, head, offline) == [f"GH: could not download {GH_URL}: HTTP Error 404"]


def test_a_new_tool_without_a_url_fails(base: str) -> None:
    head = commit(Path.cwd(), {VERSIONS: OLD + f"NEWTOOL_VERSION=1\nNEWTOOL_SHA256={RIGHT}\n"})
    assert problems(base, head, _fetch) == [
        "NEWTOOL: no download URL known; add it to URLS in checks/versions_hash.py"
    ]


def test_every_pinned_tool_here_has_a_url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # This checkout's pins, committed in a repository of the test's own, so it runs wherever the
    # checkout's own git does not (a Windows worktree read from WSL).
    pinned = (ROOT / VERSIONS).read_text(encoding="utf-8")
    git(tmp_path, "init", "-q")
    monkeypatch.chdir(tmp_path)
    empty = commit(tmp_path, {VERSIONS: ""})
    head = commit(tmp_path, {VERSIONS: pinned})
    found = problems(empty, head, lambda url: "")
    assert found and all("wrong hash" in line for line in found), found


def test_the_python_build_standalone_asset_is_named_by_python_version_and_tag(base: str) -> None:
    pbs = "PBS_VERSION=20261110\nPBS_SHA256=" + "b" * 64 + "\nPBS_PYTHON=3.15.2\n"
    head = commit(Path.cwd(), {VERSIONS: OLD + pbs})
    urls: list[str] = []

    def fetch(url: str) -> str:
        urls.append(url)
        return "b" * 64

    assert problems(base, head, fetch) == []
    assert urls == [
        "https://github.com/astral-sh/python-build-standalone/releases/download/20261110"
        "/cpython-3.15.2%2B20261110-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz"
    ]


def test_a_version_written_bare_or_as_its_release_tag_downloads_the_same_file() -> None:
    # CI judges a pull request with main's copy of this file, so the one moving a pin to its tag
    # form is judged by the URL builder from before.
    assert URLS["BUN"]("1.4.5") == URLS["BUN"]("bun-v1.4.5")
    assert URLS["PNPM"]("12.23.0") == URLS["PNPM"]("v12.23.0")


def test_renovate_moves_every_hash_it_can() -> None:
    """A plain `# renovate:` marker moves the version but not the hash, so its update fails
    this check until someone pastes the hash in."""
    marker = ""
    plain = set()
    for line in (ROOT / VERSIONS).read_text().splitlines():
        if line.startswith("# renovate"):
            marker = line
        elif m := re.fullmatch(r"([A-Z]+)_SHA256=\S+", line):
            if not marker.startswith("# renovate-hash:"):
                plain.add(m[1])
            marker = ""
    assert plain == HAND_MOVED
