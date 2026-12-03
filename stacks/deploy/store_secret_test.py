import json
import subprocess

import pytest

from stacks.deploy import store_secret


def test_sets_beelinks_exact_bytes_as_one_json_string() -> None:
    calls: list[tuple[list[str], dict[str, object]]] = []

    def runner(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, stdout=b"-----BEGIN-----\nab\n")

    store_secret.store("public_stats_key", runner)

    (read, _), (write, options) = calls
    assert read[-1] == "cat ~/code/homelab/secrets/public_stats_key"
    assert write == ["sops", "set", "--value-stdin", "secrets.sops.yaml", '["public_stats_key"]']
    assert isinstance(options["input"], bytes)
    assert json.loads(options["input"]) == "-----BEGIN-----\nab\n"


@pytest.mark.parametrize("name", ["../x", "a b", "x; rm -rf ~"])
def test_refuses_a_name_that_is_no_secret_file(name: str) -> None:
    with pytest.raises(ValueError):
        store_secret.store(name, lambda *_a, **_k: pytest.fail("ran a command"))
