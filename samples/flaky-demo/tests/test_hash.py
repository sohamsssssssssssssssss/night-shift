from demo import shifts


def test_shift_order() -> None:
    assert list(shifts()) == ["day", "night"]
