from events import format_event


def test_normal():
    event = {"level": "warn", "message": " a   b\nc ", "trace": "T9"}
    original = event.copy()
    assert format_event(event) == "[WARN] T9 a b c"
    assert event == original


def test_defaults():
    assert format_event({}) == "[INFO] -"
    assert format_event({"trace": "", "message": "  item "}) == "[INFO] - item"


def test_limit():
    assert format_event({"message": "x"*30}) == "[INFO] - " + "x"*24
