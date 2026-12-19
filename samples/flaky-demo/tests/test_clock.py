import time


def test_clock() -> None:
    start = time.monotonic_ns()
    time.sleep(0.0004)
    end = time.monotonic_ns()
    assert start // 1_000_000 == end // 1_000_000
