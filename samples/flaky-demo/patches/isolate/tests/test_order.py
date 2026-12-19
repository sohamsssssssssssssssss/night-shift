import pytest

import demo


@pytest.fixture(autouse=True)
def fresh_queue(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(demo, "queue", [])


def test_enqueue() -> None:
    demo.queue.append("night")
    assert demo.queue[-1] == "night"


def test_empty() -> None:
    assert demo.queue == []
