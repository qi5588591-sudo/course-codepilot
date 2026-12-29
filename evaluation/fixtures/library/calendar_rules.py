from datetime import timedelta


def deadline(start, category):
    days = 7 if category == "periodical" else 21
    return start + timedelta(days=days)
