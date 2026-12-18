"""Zero-dependency 5-field cron & one-shot time expression parser."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
from zoneinfo import ZoneInfo

_ALIASES: dict[str, str] = {
    "@hourly": "0 * * * *",
    "@daily": "0 0 * * *",
    "@midnight": "0 0 * * *",
    "@weekly": "0 0 * * 0",
    "@monthly": "0 0 1 * *",
}

_DOW_NAMES: dict[str, int] = {
    "sun": 0,
    "mon": 1,
    "tue": 2,
    "wed": 3,
    "thu": 4,
    "fri": 5,
    "sat": 6,
}

_MONTH_NAMES: dict[str, int] = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}

_DURATION_RE = re.compile(r"^\+?(\d+)\s*([smhd])$", re.IGNORECASE)


def _parse_field(expr: str, min_val: int, max_val: int, names: dict[str, int] | None = None, wrap_7: bool = False) -> set[int]:
    values: set[int] = set()
    for part in expr.lower().split(","):
        part = part.strip()
        if not part:
            raise ValueError(f"Empty cron token in {expr!r}")
        step = 1
        if "/" in part:
            base, step_str = part.split("/", 1)
            step = int(step_str)
            if step <= 0:
                raise ValueError(f"Invalid step {step} in {expr!r}")
        else:
            base = part

        if base == "*":
            start, end = min_val, max_val
        elif "-" in base:
            s_str, e_str = base.split("-", 1)
            start = _parse_atom(s_str, min_val, max_val, names, wrap_7)
            end = _parse_atom(e_str, min_val, max_val, names, wrap_7)
            if start > end:
                raise ValueError(f"Range start > end in {expr!r}")
        else:
            val = _parse_atom(base, min_val, max_val, names, wrap_7)
            if "/" in part:
                start, end = val, max_val
            else:
                values.add(val)
                continue

        for v in range(start, end + 1, step):
            values.add(0 if (wrap_7 and v == 7) else v)
    return values


def _parse_atom(tok: str, min_val: int, max_val: int, names: dict[str, int] | None, wrap_7: bool) -> int:
    if names and tok in names:
        return names[tok]
    v = int(tok)
    if wrap_7 and v == 7:
        return 0
    if v < min_val or v > max_val:
        raise ValueError(f"Value {v} out of range [{min_val}, {max_val}]")
    return v


def parse_cron(expr: str) -> tuple[set[int], set[int], set[int], set[int], set[int]]:
    normalized = _ALIASES.get(expr.strip().lower(), expr.strip())
    fields = normalized.split()
    if len(fields) != 5:
        raise ValueError(f"Cron expression must have 5 fields, got {expr!r}")
    minutes = _parse_field(fields[0], 0, 59)
    hours = _parse_field(fields[1], 0, 23)
    doms = _parse_field(fields[2], 1, 31)
    months = _parse_field(fields[3], 1, 12, _MONTH_NAMES)
    dows = _parse_field(fields[4], 0, 7, _DOW_NAMES, wrap_7=True)
    return minutes, hours, doms, months, dows


def next_cron_time(expr: str, tz_name: str, after_utc: datetime | None = None) -> datetime:
    """Return the next UTC datetime strictly after `after_utc` matching `expr` in `tz_name`."""
    minutes, hours, doms, months, dows = parse_cron(expr)
    tz = ZoneInfo(tz_name)
    base = (after_utc or datetime.now(timezone.utc)).astimezone(tz)
    cur = (base.replace(second=0, microsecond=0) + timedelta(minutes=1))

    # Bound search to 4 years to handle leap years safely
    limit = cur + timedelta(days=366 * 4)
    while cur < limit:
        if cur.month not in months:
            if cur.month == 12:
                cur = cur.replace(year=cur.year + 1, month=1, day=1, hour=0, minute=0)
            else:
                cur = cur.replace(month=cur.month + 1, day=1, hour=0, minute=0)
            continue
        cron_dow = (cur.weekday() + 1) % 7  # Python Mon=0..Sun=6 -> Cron Sun=0..Sat=6
        if cur.day not in doms or cron_dow not in dows:
            cur = (cur + timedelta(days=1)).replace(hour=0, minute=0)
            continue
        if cur.hour not in hours:
            cur = (cur + timedelta(hours=1)).replace(minute=0)
            continue
        if cur.minute not in minutes:
            cur = cur + timedelta(minutes=1)
            continue
        return cur.astimezone(timezone.utc)

    raise ValueError(f"Could not find next occurrence for cron {expr!r}")


def parse_oneshot_time(spec: str, tz_name: str, now_utc: datetime | None = None) -> datetime:
    """Parse relative ('30m', '+2h', '45s', '1d') or wall-clock ('HH:MM', 'YYYY-MM-DD HH:MM', ISO) into UTC."""
    s = spec.strip()
    tz = ZoneInfo(tz_name)
    now = (now_utc or datetime.now(timezone.utc)).astimezone(tz)

    m = _DURATION_RE.match(s)
    if m:
        amount = int(m.group(1))
        unit = m.group(2).lower()
        delta = {
            "s": timedelta(seconds=amount),
            "m": timedelta(minutes=amount),
            "h": timedelta(hours=amount),
            "d": timedelta(days=amount),
        }[unit]
        return (now + delta).astimezone(timezone.utc)

    if s.isdigit():
        return (now + timedelta(minutes=int(s))).astimezone(timezone.utc)

    if re.fullmatch(r"\d{1,2}:\d{2}", s):
        hh, mm = (int(x) for x in s.split(":"))
        candidate = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if candidate <= now:
            candidate += timedelta(days=1)
        return candidate.astimezone(timezone.utc)

    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            dt = datetime.strptime(s, fmt).replace(tzinfo=tz)
            return dt.astimezone(timezone.utc)
        except ValueError:
            pass

    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(timezone.utc)
