"""Zero-dependency RFC 5545 ICS / RRULE parser for CalendarSensor."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import re
from zoneinfo import ZoneInfo

_WEEKDAY_MAP = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}


@dataclass(slots=True)
class CalendarOccurrence:
    uid: str
    summary: str
    start: datetime  # timezone-aware UTC
    end: datetime  # timezone-aware UTC
    all_day: bool = False
    location: str = ""
    description: str = ""
    source: str = ""

    @property
    def fingerprint(self) -> str:
        return f"{self.uid}|{self.summary}|{self.start.isoformat()}|{self.end.isoformat()}|{self.location}"


def _unfold_ics(text: str) -> list[str]:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines: list[str] = []
    for raw in normalized.split("\n"):
        if raw.startswith((" ", "\t")) and lines:
            lines[-1] += raw[1:]
        else:
            lines.append(raw)
    return lines


def _unescape_ics(val: str) -> str:
    return val.replace("\\n", "\n").replace("\\N", "\n").replace("\\,", ",").replace("\\;", ";").replace("\\\\", "\\")


def _parse_ics_dt(raw_val: str, params: dict[str, str], default_tz: str) -> tuple[datetime, bool]:
    val = raw_val.strip()
    tzid = params.get("TZID", default_tz)
    try:
        tz = ZoneInfo(tzid)
    except Exception:
        tz = ZoneInfo(default_tz)

    if params.get("VALUE", "").upper() == "DATE" or (len(val) == 8 and val.isdigit()):
        d = date(int(val[0:4]), int(val[4:6]), int(val[6:8]))
        dt = datetime(d.year, d.month, d.day, 0, 0, tzinfo=tz)
        return dt.astimezone(timezone.utc), True

    if val.endswith("Z"):
        dt = datetime.strptime(val, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        return dt, False

    if len(val) == 15 and "T" in val:
        dt = datetime.strptime(val, "%Y%m%dT%H%M%S").replace(tzinfo=tz)
        return dt.astimezone(timezone.utc), False

    dt = datetime.fromisoformat(val)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(timezone.utc), False


def _parse_rrule(raw: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for pair in raw.split(";"):
        if "=" in pair:
            k, v = pair.split("=", 1)
            out[k.strip().upper()] = v.strip()
    return out


def _expand_rrule(
    start_local: datetime,
    duration: timedelta,
    rrule_raw: str,
    exdates: set[datetime],
    window_start: datetime,
    window_end: datetime,
) -> list[tuple[datetime, datetime]]:
    rule = _parse_rrule(rrule_raw)
    freq = rule.get("FREQ", "")
    interval = max(1, int(rule.get("INTERVAL", "1") or "1"))
    count = int(rule["COUNT"]) if rule.get("COUNT", "").isdigit() else None
    until: datetime | None = None
    if "UNTIL" in rule:
        try:
            until, _ = _parse_ics_dt(rule["UNTIL"], {}, str(start_local.tzinfo or "UTC"))
        except Exception:
            until = None

    byday_raw = [x.strip() for x in rule.get("BYDAY", "").split(",") if x.strip()]
    byday_nums = [_WEEKDAY_MAP[x[-2:]] for x in byday_raw if len(x) >= 2 and x[-2:] in _WEEKDAY_MAP]

    results: list[tuple[datetime, datetime]] = []
    emitted = 0
    cur = start_local
    tz = start_local.tzinfo or timezone.utc
    max_steps = 2000

    for _ in range(max_steps):
        if until and cur.astimezone(timezone.utc) > until:
            break
        if count is not None and emitted >= count:
            break
        if cur.astimezone(timezone.utc) > window_end:
            break

        candidates: list[datetime] = []
        if freq == "WEEKLY" and byday_nums:
            week_monday = cur - timedelta(days=cur.weekday())
            for wd in sorted(set(byday_nums)):
                cand = week_monday + timedelta(days=wd)
                cand = cand.replace(hour=cur.hour, minute=cur.minute, second=cur.second, tzinfo=tz)
                if cand >= start_local:
                    candidates.append(cand)
        else:
            candidates.append(cur)

        for cand in candidates:
            cand_utc = cand.astimezone(timezone.utc)
            if until and cand_utc > until:
                break
            if count is not None and emitted >= count:
                break
            emitted += 1
            if cand_utc in exdates:
                continue
            cand_end = cand_utc + duration
            if cand_end >= window_start and cand_utc <= window_end:
                results.append((cand_utc, cand_end))

        if freq == "DAILY":
            cur = cur + timedelta(days=interval)
        elif freq == "WEEKLY":
            cur = cur + timedelta(weeks=interval)
        elif freq == "MONTHLY":
            total_months = cur.year * 12 + (cur.month - 1) + interval
            ny, nm = divmod(total_months, 12)
            nm += 1
            nd = min(cur.day, 28)
            cur = cur.replace(year=ny, month=nm, day=nd)
        elif freq == "YEARLY":
            nd = min(cur.day, 28) if cur.month == 2 else cur.day
            cur = cur.replace(year=cur.year + interval, day=nd)
        else:
            break

    return results


def parse_ics_events(
    ics_text: str,
    *,
    window_start: datetime,
    window_end: datetime,
    default_tz: str = "Asia/Seoul",
    source: str = "",
) -> list[CalendarOccurrence]:
    """Parse VEVENT blocks in `ics_text` and return occurrences overlapping [window_start, window_end]."""
    lines = _unfold_ics(ics_text)
    in_event = False
    props: list[tuple[str, dict[str, str], str]] = []
    out: list[CalendarOccurrence] = []

    def _flush() -> None:
        nonlocal props
        if not props:
            return
        uid = ""
        summary = "(제목 없음)"
        location = ""
        description = ""
        dtstart: datetime | None = None
        dtstart_tz = default_tz
        all_day = False
        dtend: datetime | None = None
        rrule = ""
        exdates: set[datetime] = set()
        status = ""

        for name, params, val in props:
            if name == "UID":
                uid = val.strip()
            elif name == "SUMMARY":
                summary = _unescape_ics(val.strip())
            elif name == "LOCATION":
                location = _unescape_ics(val.strip())
            elif name == "DESCRIPTION":
                description = _unescape_ics(val.strip())
            elif name == "STATUS":
                status = val.strip().upper()
            elif name == "DTSTART":
                dtstart, all_day = _parse_ics_dt(val, params, default_tz)
                dtstart_tz = params.get("TZID", default_tz)
            elif name == "DTEND":
                dtend, _ = _parse_ics_dt(val, params, default_tz)
            elif name == "RRULE":
                rrule = val.strip()
            elif name == "EXDATE":
                for item in val.split(","):
                    try:
                        ex, _ = _parse_ics_dt(item.strip(), params, default_tz)
                        exdates.add(ex)
                    except Exception:
                        pass

        props = []
        if status == "CANCELLED" or dtstart is None:
            return
        if not uid:
            uid = f"anon-{dtstart.isoformat()}-{re.sub(r'\\W+', '', summary)[:20]}"

        duration = (dtend - dtstart) if (dtend and dtend > dtstart) else (
            timedelta(days=1) if all_day else timedelta(hours=1)
        )

        if rrule:
            try:
                tz = ZoneInfo(dtstart_tz)
            except Exception:
                tz = ZoneInfo(default_tz)
            spans = _expand_rrule(dtstart.astimezone(tz), duration, rrule, exdates, window_start, window_end)
        else:
            end_utc = dtstart + duration
            spans = [(dtstart, end_utc)] if (end_utc >= window_start and dtstart <= window_end) else []

        for s_utc, e_utc in spans:
            out.append(
                CalendarOccurrence(
                    uid=uid,
                    summary=summary,
                    start=s_utc,
                    end=e_utc,
                    all_day=all_day,
                    location=location,
                    description=description[:500],
                    source=source,
                )
            )

    for line in lines:
        s = line.strip()
        if s == "BEGIN:VEVENT":
            in_event = True
            props = []
            continue
        if s == "END:VEVENT":
            in_event = False
            _flush()
            continue
        if not in_event or ":" not in line:
            continue
        head, val = line.split(":", 1)
        parts = head.split(";")
        name = parts[0].strip().upper()
        params: dict[str, str] = {}
        for p in parts[1:]:
            if "=" in p:
                pk, pv = p.split("=", 1)
                params[pk.strip().upper()] = pv.strip().strip('"')
        props.append((name, params, val))

    out.sort(key=lambda e: e.start)
    return out
