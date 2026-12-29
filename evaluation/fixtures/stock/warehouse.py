class NotEnoughStock(Exception):
    pass


def available(item):
    return max(0, item["on_hand"] - item.get("reserved", 0) - item.get("minimum", 0))
