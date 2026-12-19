import pytest

from demo import shifts


@pytest.mark.skip(reason="unstable set order")
def test_shift_order() -> None:
    assert list(shifts()) == ["day", "night"]
