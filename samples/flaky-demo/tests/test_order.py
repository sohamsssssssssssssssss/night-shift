import demo


def test_enqueue() -> None:
    demo.queue.append("night")
    assert demo.queue[-1] == "night"


def test_empty() -> None:
    assert demo.queue == []
