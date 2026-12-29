import pytest
from inventory import reserve
from warehouse import NotEnoughStock


def test_stock():
    row = {"on_hand": 10, "reserved": 3, "minimum": 2}
    assert reserve(row, 2) == 3
    assert row == {"on_hand": 10, "reserved": 5, "minimum": 2}
    assert reserve(row, 3) == 0


def test_new():
    row = {"on_hand": 2}
    assert reserve(row, 1) == 1 and row["reserved"] == 1


def test_exceptions():
    for q, exc in [(False, ValueError), (1.2, ValueError), (0, ValueError), (-2, ValueError), (4, NotEnoughStock)]:
        row = {"on_hand": 5, "minimum": 2}
        with pytest.raises(exc):
            reserve(row, q)
        assert row == {"on_hand": 5, "minimum": 2}
