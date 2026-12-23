import os
import time

import pytest

VARIANT = os.environ.get("VARIANT", "")


@pytest.mark.skipif(not VARIANT.startswith("slow"), reason="variant")
@pytest.mark.parametrize("n", range(5))
def test_slow(n: int) -> None:
    # About 2.8 s alone.
    total = 0
    for i in range(31_000_000):
        total += i * i % 7
    assert total


@pytest.mark.skipif(not VARIANT.startswith("sleep"), reason="variant")
def test_sleep() -> None:
    time.sleep(6)
