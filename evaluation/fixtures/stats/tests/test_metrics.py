from decimal import Decimal
from metrics import aggregate


def test_missing():
    assert aggregate([]) == {"count": 0, "mean": None}
    assert aggregate([{"value": "NA"}, {}, {"value": "2", "flag": "discard"}]) == {"count": 0, "mean": None}


def test_rounding():
    result = aggregate(iter([{"value": 0}, {"value": "2.01"}, {"value": None}]))
    assert result == {"count": 2, "mean": Decimal("1.01")}
    assert isinstance(result["mean"], Decimal)


def test_negative():
    assert aggregate([{"value": "-3.495"}]) == {"count": 1, "mean": Decimal("-3.50")}
