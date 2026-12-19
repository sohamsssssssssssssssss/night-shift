from demo import shifts


def test_shift_count() -> None:
    assert len(shifts()) == 2
