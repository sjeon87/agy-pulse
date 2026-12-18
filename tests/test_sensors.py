"""Tests for cron, ScheduleSensor, ICS/CalendarSensor, WebhookSensor, and Email preview."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
from pathlib import Path
from urllib import error as urlerror, request as urlrequest
from zoneinfo import ZoneInfo

from agy_pulse.config import (
    CalendarSensorConfig,
    CalendarSourceConfig,
    ScheduleSensorConfig,
    WebhookRouteConfig,
    WebhookSensorConfig,
)
from agy_pulse.sensors.calendar import CalendarSensor
from agy_pulse.sensors.cron import next_cron_time, parse_oneshot_time
from agy_pulse.sensors.email import _extract_preview
from agy_pulse.sensors.ics import parse_ics_events
from agy_pulse.sensors.schedule import ScheduleSensor
from agy_pulse.sensors.webhook import WebhookSensor
from agy_pulse.store import PulseStore
from agy_pulse.types import Event


def test_cron_and_oneshot_parser() -> None:
    base = datetime(2026, 12, 18, 23, 30, tzinfo=ZoneInfo("Asia/Seoul")).astimezone(timezone.utc)
    nxt = next_cron_time("0 9 * * mon-fri", "Asia/Seoul", after_utc=base)
    nxt_local = nxt.astimezone(ZoneInfo("Asia/Seoul"))
    # 2026-12-19 is Saturday, 20 is Sunday -> next weekday is Monday Dec 21 09:00 KST
    assert (nxt_local.year, nxt_local.month, nxt_local.day, nxt_local.hour, nxt_local.minute) == (2026, 12, 21, 9, 0)

    one = parse_oneshot_time("30m", "Asia/Seoul", now_utc=base)
    assert int((one - base).total_seconds()) == 1800


def test_schedule_sensor_once_and_cron(tmp_path: Path) -> None:
    async def _run() -> None:
        store = PulseStore(tmp_path / "pulse.db")
        try:
            now = datetime(2026, 12, 19, 0, 0, tzinfo=timezone.utc)
            j_once = store.add_schedule(
                name="일회성",
                kind="once",
                expr=(now - timedelta(seconds=5)).isoformat(),
                tz="Asia/Seoul",
                target="notify",
                prompt="세탁기 확인",
                next_run_at=(now - timedelta(seconds=5)).isoformat(),
            )
            j_cron = store.add_schedule(
                name="반복",
                kind="cron",
                expr="*/10 * * * *",
                tz="Asia/Seoul",
                target="main",
                prompt="점검",
                next_run_at=(now - timedelta(seconds=1)).isoformat(),
                max_runs=2,
            )

            emitted: list[Event] = []

            async def _emit(ev: Event) -> None:
                emitted.append(ev)

            sensor = ScheduleSensor(ScheduleSensorConfig(), store)
            count = await sensor.poll_once(_emit, now_utc=now)
            assert count == 2
            assert {e.kind for e in emitted} == {"schedule.notify", "schedule.main"}

            # One-shot is disabled; cron advanced to next 10-min boundary with run_count=1
            once_after = store.find_schedule(j_once.id)
            cron_after = store.find_schedule(j_cron.id)
            assert once_after is not None and not once_after.enabled and once_after.run_count == 1
            assert cron_after is not None and cron_after.enabled and cron_after.run_count == 1
            assert datetime.fromisoformat(cron_after.next_run_at) > now
        finally:
            store.close()

    asyncio.run(_run())


def test_ics_rrule_and_calendar_sensor(tmp_path: Path) -> None:
    ics_file = tmp_path / "test.ics"
    now = datetime(2026, 12, 19, 1, 0, tzinfo=timezone.utc)  # 10:00 KST
    ics_file.write_text(
        "\n".join(
            [
                "BEGIN:VCALENDAR",
                "VERSION:2.0",
                "BEGIN:VEVENT",
                "UID:standup-1",
                "SUMMARY:데일리 스탠드업",
                "DTSTART;TZID=Asia/Seoul:20261218T101000",
                "DTEND;TZID=Asia/Seoul:20261218T103000",
                "RRULE:FREQ=DAILY;COUNT=5",
                "LOCATION:회의실 A",
                "END:VEVENT",
                "END:VCALENDAR",
            ]
        ),
        encoding="utf-8",
    )

    events = parse_ics_events(
        ics_file.read_text(),
        window_start=now - timedelta(minutes=5),
        window_end=now + timedelta(hours=24),
        default_tz="Asia/Seoul",
        source="local",
    )
    assert len(events) >= 1
    assert events[0].summary == "데일리 스탠드업"
    assert events[0].location == "회의실 A"

    async def _run() -> None:
        store = PulseStore(tmp_path / "pulse.db")
        try:
            cfg = CalendarSensorConfig(
                enabled=True,
                remind_minutes=[60, 15],
                sources=[CalendarSourceConfig(name="local", kind="ics_file", path=str(ics_file))],
            )
            sensor = CalendarSensor(cfg, store, timezone_name="Asia/Seoul")
            emitted: list[Event] = []

            async def _emit(ev: Event) -> None:
                emitted.append(ev)

            # Event is 10 minutes away -> fires lead=15 once
            n1 = await sensor.poll_once(_emit, now_utc=now)
            assert n1 == 1
            assert emitted[0].kind == "calendar.upcoming"
            assert "데일리 스탠드업" in emitted[0].title

            # Second poll at same time -> deduped (0 new events)
            n2 = await sensor.poll_once(_emit, now_utc=now)
            assert n2 == 0
        finally:
            store.close()

    asyncio.run(_run())


def test_webhook_sensor_hmac_and_bearer(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("TEST_WH_SECRET", "top-secret-hmac-key")

    async def _run() -> None:
        cfg = WebhookSensorConfig(
            enabled=True,
            host="127.0.0.1",
            port=0,  # ephemeral free port
            require_auth=True,
            default_secret_env="TEST_WH_SECRET",
            routes={"github": WebhookRouteConfig(name="github", secret_env="TEST_WH_SECRET", priority="high")},
        )
        sensor = WebhookSensor(cfg)
        emitted: list[Event] = []

        async def _emit(ev: Event) -> None:
            emitted.append(ev)

        await sensor.start(_emit)
        base = f"http://127.0.0.1:{sensor.bound_port}"
        try:
            # 1. /healthz
            def _get_health() -> tuple[int, dict]:
                with urlrequest.urlopen(f"{base}/healthz", timeout=5) as r:
                    return r.status, json.loads(r.read())

            st, body = await asyncio.to_thread(_get_health)
            assert st == 200 and body["ok"] is True

            # 2. Missing auth -> 401
            def _post(path: str, payload: bytes, headers: dict[str, str]) -> int:
                req = urlrequest.Request(f"{base}{path}", data=payload, headers=headers, method="POST")
                try:
                    with urlrequest.urlopen(req, timeout=5) as r:
                        return r.status
                except urlerror.HTTPError as e:
                    return e.code

            raw = json.dumps({"action": "opened", "title": "PR #42"}).encode()
            assert await asyncio.to_thread(_post, "/hooks/github", raw, {"Content-Type": "application/json"}) == 401

            # 3. Valid HMAC-SHA256 -> 202
            sig = hmac.new(b"top-secret-hmac-key", raw, hashlib.sha256).hexdigest()
            code = await asyncio.to_thread(
                _post,
                "/hooks/github",
                raw,
                {
                    "Content-Type": "application/json",
                    "X-Hub-Signature-256": f"sha256={sig}",
                    "X-GitHub-Delivery": "deliv-123",
                },
            )
            assert code == 202
            assert len(emitted) == 1
            assert emitted[0].kind == "webhook.github"
            assert emitted[0].dedupe_key == "wh:github:deliv-123"

            # 4. Valid Bearer token on dynamic route -> 202
            code2 = await asyncio.to_thread(
                _post,
                "/hooks/custom",
                b'{"event":"deploy_done"}',
                {"Content-Type": "application/json", "Authorization": "Bearer top-secret-hmac-key"},
            )
            assert code2 == 202
            assert len(emitted) == 2
        finally:
            await sensor.stop()

    asyncio.run(_run())


def test_email_preview_extraction() -> None:
    raw = (
        b"From: =?utf-8?B?7ZmN6ri464+Z?= <hong@example.com>\r\n"
        b"Subject: =?utf-8?B?7ZqM7J2YIOyViOuCtA==?=\r\n"
        b"Message-ID: <m1@example.com>\r\n"
        b"Content-Type: text/html; charset=utf-8\r\n\r\n"
        b"<html><body><p>Hello <b>World</b> &amp; team</p></body></html>"
    )
    name, addr, subj, mid, body = _extract_preview(raw)
    assert addr == "hong@example.com"
    assert subj == "회의 안내"
    assert mid == "<m1@example.com>"
    assert "Hello World & team" in body
