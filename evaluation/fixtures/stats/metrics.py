from readings import parse_reading


def aggregate(rows):
    return sum(row["value"] for row in rows) / len(rows)
