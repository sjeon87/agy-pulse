"""CalDAV + ICS URL/file proactive calendar sensor."""

from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
from urllib import request as urlrequest
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

from agy_pulse.config import CalendarSensorConfig, CalendarSourceConfig
from agy_pulse.sensors.base import EmitFn, Sensor
from agy_pulse.sensors.ics import CalendarOccurrence, parse_ics_events
from agy_pulse.store import PulseStore
from agy_pulse.types import Event, Priority, TrustLevel

log = logging.getLogger(__name__)


def _auth_header(username: str, password: str) -> str | None:
    if not username and not password:
        return None
    token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
    return f"Basic {token}"


def _fetch_caldav_ics_blobs(src: CalendarSourceConfig, window_start: datetime, window_end: datetime) -> list[str]:
    start_str = window_start.strftime("%Y%m%dT%H%M%SZ")
    end_str = window_end.strftime("%Y%m%dT%H%M%SZ")
    report_xml = f"""<?xml version="1.0" encoding="utf-8"?>
<c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">
  <d:prop>
    <d:getetag/>
    <c:calendar-data/>
  </d:prop>
  <c:filter>
    <c:comp-filter name="VCALENDAR">
      <c:comp-filter name="VEVENT">
        <c:time-range start="{start_str}" end="{end_str}"/>
      </c:comp-filter>
    </c:comp-filter>
  </c:filter>
</c:calendar-query>""".encode("utf-8")

    headers = {
        "Content-Type": "application/xml; charset=utf-8",
        "Depth": "1",
        "User-Agent": "agy-pulse/0.1",
    }
    auth = _auth_header(src.username, src.password())
    if auth:
        headers["Authorization"] = auth

    req = urlrequest.Request(src.url, data=report_xml, headers=headers, method="REPORT")
    with urlrequest.urlopen(req, timeout=25.0) as resp:
        xml_bytes = resp.read()

    root = ET.fromstring(xml_bytes)
    blobs: list[str] = []
    for elem in root.iter():
        if elem.tag.endswith("calendar-data") and elem.text:
            blobs.append(elem.text)
    return blobs


def _fetch_source_events_sync(
    src: CalendarSourceConfig,
    *,
    window_start: datetime,
    window_end: datetime,
    default_tz: str,
) -> list[CalendarOccurrence]:
    blobs: list[str] = []
    kind = src.kind.lower()
    if kind == "ics_file":
        p = Path(src.path).expanduser()
        if p.is_file():
            blobs.append(p.read_text(encoding="utf-8", errors="replace"))
    elif kind == "ics_url":
        headers: dict[str, str] = {"User-Agent": "agy-pulse/0.1"}
        auth = _auth_header(src.username, src.password())
        if auth:
            headers["Authorization"] = auth
        req = urlrequest.Request(src.url, headers=headers, method="GET")
        with urlrequest.urlopen(req, timeout=25.0) as resp:
            blobs.append(resp.read().decode("utf-8", errors="replace"))
    elif kind == "caldav":
        blobs = _fetch_caldav_ics_blobs(src, window_start, window_end)
    else:
        raise ValueError(f"Unsupported calendar source kind: {src.kind}")

    events: list[CalendarOccurrence] = []
    for blob in blobs:
        events.extend(
            parse_ics_events(
                blob,
                window_start=window_start,
                window_end=window_end,
                default_tz=default_tz,
                source=src.name,
            )
        )
    events.sort(key=lambda e: e.start)
    return events


class CalendarSensor(Sensor):
    name = "calendar"

    def __init__(self, cfg: CalendarSensorConfig, store: PulseStore, *, timezone_name: str = "Asia/Seoul") -> None:
        self.cfg = cfg
        self.store = store
        self.timezone_name = timezone_name

    async def poll_once(self, emit: EmitFn, now_utc: datetime | None = None) -> int:
        now = now_utc or datetime.now(timezone.utc)
        window_start = now - timedelta(minutes=5)
        window_end = now + timedelta(hours=self.cfg.lookahead_hours)
        tz = ZoneInfo(self.timezone_name)
        emitted = 0

        for src in self.cfg.sources:
            try:
                occurrences = await asyncio.to_thread(
                    _fetch_source_events_sync,
                    src,
                    window_start=window_start,
                    window_end=window_end,
                    default_tz=self.timezone_name,
                )
            except Exception as exc:
                log.warning("CalendarSensor fetch failed (%s): %s", src.name, exc)
                continue

            # 1. Upcoming reminders (always evaluate only the tightest matching lead window)
            for occ in occurrences:
                delta_min = (occ.start - now).total_seconds() / 60.0
                if delta_min < -1.0:
                    continue
                matching = [lead for lead in sorted(self.cfg.remind_minutes) if delta_min <= lead]
                if not matching:
                    continue
                tightest = matching[0]
                seen_key = f"{src.name}:{occ.uid}:{occ.start.isoformat()}:{tightest}"
                if self.store.is_seen("cal_rem", seen_key):
                    continue
                # Mark tightest and all wider lead windows seen so a 60m reminder never fires after 15m
                for lead in matching:
                    self.store.mark_seen("cal_rem", f"{src.name}:{occ.uid}:{occ.start.isoformat()}:{lead}")
                start_local = occ.start.astimezone(tz).strftime("%Y-%m-%d %H:%M")
                loc_line = f"\n장소: {occ.location}" if occ.location else ""
                desc_line = f"\n메모: {occ.description}" if occ.description else ""
                ev = Event(
                    source="calendar",
                    kind="calendar.upcoming",
                    title=f"임박 일정 ({max(0, int(round(delta_min)))}분 전): {occ.summary}",
                    body=f"일정: {occ.summary}\n시작: {start_local} ({self.timezone_name}){loc_line}{desc_line}",
                    trust=TrustLevel.TRUSTED,
                    priority=Priority.HIGH if tightest <= 15 else Priority.NORMAL,
                    payload={
                        "source": src.name,
                        "uid": occ.uid,
                        "summary": occ.summary,
                        "start": occ.start.isoformat(),
                        "end": occ.end.isoformat(),
                        "lead_minutes": tightest,
                        "location": occ.location,
                    },
                    dedupe_key=f"cal_rem:{seen_key}",
                    bypass_triage=True,
                )
                await emit(ev)
                emitted += 1

            # 2. Change detection (added / modified / removed within lookahead window)
            if self.cfg.notify_changes:
                snap_key = f"cal_snap:{src.name}"
                current_map = {f"{o.uid}|{o.start.isoformat()}": o.fingerprint for o in occurrences}
                prev_raw = self.store.get_kv(snap_key)
                self.store.set_kv(snap_key, json.dumps(current_map, ensure_ascii=False))
                if prev_raw is not None:
                    prev_map = json.loads(prev_raw)
                    added = [o for o in occurrences if f"{o.uid}|{o.start.isoformat()}" not in prev_map]
                    changed = [
                        o
                        for o in occurrences
                        if (k := f"{o.uid}|{o.start.isoformat()}") in prev_map and prev_map[k] != o.fingerprint
                    ]
                    for o in added[:5]:
                        start_local = o.start.astimezone(tz).strftime("%Y-%m-%d %H:%M")
                        await emit(
                            Event(
                                source="calendar",
                                kind="calendar.changed",
                                title=f"새 일정 감지: {o.summary}",
                                body=f"[{src.name}] 새 일정이 추가되었습니다: {o.summary} ({start_local})",
                                trust=TrustLevel.TRUSTED,
                                priority=Priority.LOW,
                                payload={"change": "added", "uid": o.uid, "summary": o.summary, "start": o.start.isoformat()},
                                dedupe_key=f"cal_add:{src.name}:{o.fingerprint}",
                            )
                        )
                        emitted += 1
                    for o in changed[:5]:
                        start_local = o.start.astimezone(tz).strftime("%Y-%m-%d %H:%M")
                        await emit(
                            Event(
                                source="calendar",
                                kind="calendar.changed",
                                title=f"일정 변경 감지: {o.summary}",
                                body=f"[{src.name}] 일정이 변경되었습니다: {o.summary} ({start_local})",
                                trust=TrustLevel.TRUSTED,
                                priority=Priority.LOW,
                                payload={"change": "modified", "uid": o.uid, "summary": o.summary, "start": o.start.isoformat()},
                                dedupe_key=f"cal_mod:{src.name}:{o.fingerprint}",
                            )
                        )
                        emitted += 1

        return emitted

    async def run(self, emit: EmitFn, stop_event: asyncio.Event) -> None:
        if not self.cfg.enabled or not self.cfg.sources:
            return
        log.info("CalendarSensor started (%d source(s), interval=%.0fs)", len(self.cfg.sources), self.cfg.poll_interval_seconds)
        while not stop_event.is_set():
            try:
                await self.poll_once(emit)
            except Exception as exc:
                log.exception("CalendarSensor loop error: %s", exc)
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=self.cfg.poll_interval_seconds)
            except asyncio.TimeoutError:
                pass
