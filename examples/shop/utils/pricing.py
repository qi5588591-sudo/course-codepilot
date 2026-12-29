"""Existing pricing rule shared by the checkout and order views."""


def discount_percent(member_type):
    """Return an integer percentage, e.g. 10 means a 10% reduction."""
    return 5 if member_type == "VIP" else 0
