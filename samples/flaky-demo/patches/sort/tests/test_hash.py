from demo import shifts


def test_shift_order() -> None:
    assert sorted(shifts()) == ["day", "night"]
