from calendar_rules import deadline


def return_book(record, returned):
    due = deadline(record["start"], record["category"])
    record["status"] = "closed"
    return (returned - due).days
