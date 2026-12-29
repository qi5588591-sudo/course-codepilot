"""Demo input. Prices are expressed in cents."""
from utils.pricing import discount_percent


def order_total(unit_price, quantity, member_type):
    """Return the total price in whole cents after the member discount."""
    rate = discount_percent(member_type)
    return unit_price * (100 - rate) // 100
