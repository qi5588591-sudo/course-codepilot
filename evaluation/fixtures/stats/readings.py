from decimal import Decimal


def parse_reading(row):
    if row.get("flag") == "discard" or row.get("value") in (None, "", "NA"):
        return None
    return Decimal(str(row["value"]))
