from __future__ import annotations

from datetime import datetime, timedelta


def fmt_bytes(n: float) -> str:
    units = ("B", "KB", "MB", "GB", "TB")
    for i, unit in enumerate(units):
        # Compare the value as it will be printed, so 1023.6 B or 1048575 B
        # roll over to the next unit instead of showing "1024 B" / "1024.0 KB".
        shown = round(n) if unit == "B" else round(n, 1)
        if abs(shown) < 1024 or i == len(units) - 1:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def fmt_dt(dt: datetime, now: datetime | None = None) -> str:
    now = now or datetime.now()
    if dt.date() == now.date():
        return dt.strftime("today %I:%M %p").replace(" 0", " ")
    if dt.date() == (now + timedelta(days=1)).date():
        return dt.strftime("tomorrow %I:%M %p").replace(" 0", " ")
    return dt.strftime("%a %d %b %I:%M %p").replace(" 0", " ")


def fmt_duration(secs: float) -> str:
    secs = int(secs)
    h, r = divmod(secs, 3600)
    m, s = divmod(r, 60)
    parts = []
    if h:
        parts.append(f"{h}h")
    if m:
        parts.append(f"{m}m")
    if s and not h:
        parts.append(f"{s}s")
    return " ".join(parts) or "0s"
