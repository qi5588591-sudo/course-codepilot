import pytest
from grades import summarize
from policy import result_band


def test_absence():
    assert summarize([]) is None and summarize([None]) is None
    assert summarize([None, 58, 62]) == (60.0, "C")


def test_invalid():
    for value in [-1, 101]:
        with pytest.raises(ValueError):
            summarize([80, value])


def test_rounding():
    assert summarize([84, 85, 84]) == (84.3, "B")


def test_shared_bands():
    assert [result_band(x) for x in [0, 60, 70, 85, 100]] == ["D", "C", "B", "A", "A"]
    assert summarize([85, 85]) == (85.0, "A")
