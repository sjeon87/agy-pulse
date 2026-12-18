"""SQLite-backed persistent Cron & one-shot schedule sensor."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging

from agy_pulse.config import ScheduleSensorConfig
from agy_pulse.sensors.base import EmitFn, Sensor
from agy_pulse.sensors.cron import next_cron_time
from agy_pulse.store import PulseStore, ScheduleJob
from agy_pulse.types import Event, Priority, TrustLevel

log = logging.getLogger(__name__)


class ScheduleSensor(Sensor):
    name = "schedule"

    def __init__(self, cfg: ScheduleSensorConfig, store: PulseStore) -> None:
        self.cfg = cfg
        self.store = store

    async def poll_once(self, emit: EmitFn, now_utc: datetime | None = None) -> int:
        now = now_utc or datetime.now(timezone.utc)
        now_iso = now.isoformat()
        due = self.store.get_due_schedules(now_iso)
        fired = 0
        for job in due:
            self._advance_job(job, now)
            ev = Event(
                source="schedule",
                kind=f"schedule.{job.target}",
                title=f"예약 작업 실행: {job.name}",
                body=job.prompt,
                trust=TrustLevel.TRUSTED,
                priority=Priority.NORMAL,
                payload={
                    "schedule_id": job.id,
                    "name": job.name,
                    "kind": job.kind,
                    "expr": job.expr,
                    "target": job.target,
                    "run_count": job.run_count + 1,
                },
                dedupe_key=f"sch:{job.id}:{job.run_count + 1}",
                bypass_triage=True,
            )
            await emit(ev)
            fired += 1
        return fired

    def _advance_job(self, job: ScheduleJob, now: datetime) -> None:
        new_count = job.run_count + 1
        now_iso = now.isoformat()
        if job.kind == "once":
            self.store.advance_schedule(
                job.id,
                run_count=new_count,
                last_run_at=now_iso,
                next_run_at=job.next_run_at,
                enabled=False,
            )
            return

        still_enabled = job.max_runs is None or new_count < job.max_runs
        if still_enabled:
            try:
                next_dt = next_cron_time(job.expr, job.tz, after_utc=now)
                next_iso = next_dt.isoformat()
            except Exception as exc:
                log.error("Failed to compute next cron time for %s (%s): %s", job.id, job.expr, exc)
                still_enabled = False
                next_iso = job.next_run_at
        else:
            next_iso = job.next_run_at

        self.store.advance_schedule(
            job.id,
            run_count=new_count,
            last_run_at=now_iso,
            next_run_at=next_iso,
            enabled=still_enabled,
        )

    async def run(self, emit: EmitFn, stop_event: asyncio.Event) -> None:
        if not self.cfg.enabled:
            return
        log.info("ScheduleSensor started (interval=%.1fs)", self.cfg.poll_interval_seconds)
        while not stop_event.is_set():
            try:
                await self.poll_once(emit)
            except Exception as exc:
                log.exception("ScheduleSensor error: %s", exc)
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=self.cfg.poll_interval_seconds)
            except asyncio.TimeoutError:
                pass
