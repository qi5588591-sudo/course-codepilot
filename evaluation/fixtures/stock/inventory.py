from warehouse import available, NotEnoughStock


def reserve(item, quantity):
    item["on_hand"] -= quantity
    return item["on_hand"]
