"""Fixed acceptance tests, maintained independently of the implementation."""
from order import order_total


def test_regular():
    assert order_total(1200, 1, "REGULAR") == 1200


def test_quantities():
    assert order_total(125, 3, "REGULAR") == 375


def test_vip_price():
    assert order_total(1000, 1, "VIP") == 900


def test_round_after_subtotal():
    assert order_total(105, 3, "VIP") == 283


def test_no_items():
    assert order_total(168, 0, "VIP") == 0
