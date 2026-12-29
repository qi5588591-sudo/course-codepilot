from datetime import date, timedelta
import pytest
from loans import return_book
from calendar_rules import deadline

D = date(2024, 2, 25)


def item():
    return {"start": D, "category": "periodical", "status": "open"}


def test_early():
    row = item()
    assert return_book(row, D) == 0
    assert row["status"] == "closed" and row["returned"] == D


def test_exact_and_late():
    assert return_book(item(), D + timedelta(days=7)) == 0
    assert return_book(item(), D + timedelta(days=10)) == 3
    assert deadline(D, "book") == D + timedelta(days=21)
    assert deadline(D, "periodical") == D + timedelta(days=7)


def test_invalid_state():
    row = item()
    prior = row.copy()
    with pytest.raises(ValueError):
        return_book(row, D - timedelta(days=1))
    assert row == prior
    return_book(row, D)
    prior = row.copy()
    with pytest.raises(ValueError):
        return_book(row, D + timedelta(days=1))
    assert row == prior
