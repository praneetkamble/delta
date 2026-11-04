from datetime import datetime

from delta.util import fmt_bytes, fmt_duration, fmt_dt


def test_fmt_bytes_basic_units():
    assert fmt_bytes(0) == "0 B"
    assert fmt_bytes(512) == "512 B"
    assert fmt_bytes(1024) == "1.0 KB"
    assert fmt_bytes(1536) == "1.5 KB"
    assert fmt_bytes(3 * 1024**3) == "3.0 GB"


def test_fmt_bytes_rolls_over_instead_of_printing_1024():
    assert fmt_bytes(1023.6) == "1.0 KB"
    assert fmt_bytes(1048575) == "1.0 MB"
    assert fmt_bytes(1024**3 - 1) == "1.0 GB"
    assert fmt_bytes(1023) == "1023 B"


def test_fmt_bytes_caps_at_tb():
    assert fmt_bytes(5 * 1024**5) == "5120.0 TB"


def test_fmt_duration():
    assert fmt_duration(0) == "0s"
    assert fmt_duration(45) == "45s"
    assert fmt_duration(125) == "2m 5s"
    assert fmt_duration(3725) == "1h 2m"


def test_fmt_dt_today_and_tomorrow():
    now = datetime(2026, 11, 4, 10, 0)
    assert fmt_dt(datetime(2026, 11, 4, 18, 5), now) == "today 6:05 PM"
    assert fmt_dt(datetime(2026, 11, 5, 9, 0), now) == "tomorrow 9:00 AM"
