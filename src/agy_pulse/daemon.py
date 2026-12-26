"""Always-on daemon orchestrating sensors, hook IPC gate, Telegram UX, and Agy pipes."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import itertools
import logging
import signal
from typing import Any
from zoneinfo import ZoneInfo

from agy_pulse.agy_pipe import BasePipeWorker
from agy_pulse.config import SUPPORTED_BACKENDS, PulseConfig
from agy_pulse.env import ProcessLock
from agy_pulse.hook_server import HookServer
from agy_pulse.pipe_factory import create_pipe_worker
from agy_pulse.policy import PolicyEngine
from agy_pulse.router import EventRouter
from agy_pulse.sensors.android import AndroidCommandError, AndroidSensor
from agy_pulse.sensors.calendar import CalendarSensor
from agy_pulse.sensors.email import EmailSensor
from agy_pulse.sensors.schedule import ScheduleSensor
from agy_pulse.sensors.webhook import WebhookSensor
from agy_pulse.store import PulseStore
from agy_pulse.telegram import TelegramClient
from agy_pulse.types import ActiveTurnContext, ApprovalRequest, Event

log = logging.getLogger(__name__)

HELP_TEXT = """🤖 agy-pulse 원격 제어 명령
• /status — 데몬·파이프·토큰·예약·승인 대기 상태
• /stop — 킬 스위치 ON (모든 쓰기/외부 도구 즉시 차단)
• /resume — 킬 스위치 OFF
• /approve [id] [always] — 대기 중인 도구 실행 승인 (always: 항상 허용 규칙 저장)
• /reject [id] — 대기 중인 도구 실행 거절
• /allowlist [rm <id>|clear] — 저장된 "항상 허용" 도구 규칙 조회·삭제
• /new — 메인 agy 세션을 새 대화로 초기화
• /rotate — memory/ 정리 후 새 세션으로 롤오버
• /model [slug] — 메인 파이프 모델 조회 또는 즉시 변경
• /backend [agy|claude|codex] — 메인 파이프 백엔드 조회 또는 즉시 전환
• /triage [on|off] — 경량 트리아지 파이프 켜기/끄기
• /quiet [on|off|HH:MM-HH:MM|digest|silent] — 방해 금지 시간 조회·변경
• /schedule — 등록된 예약 작업 목록
• /digest — 누적된 다이제스트 브리핑 즉시 실행
• /android [status|notifs] — 연결된 안드로이드 기기·상태·활성 알림 조회
• /cancel — 현재 실행 중인 메인 턴 강제 중단
• /help — 도움말"""


class PulseDaemon:
    """Thin always-on supervisor gluing sensors, Telegram, hooks, and persistent agy pipes."""

    def __init__(self, cfg: PulseConfig) -> None:
        self.cfg = cfg
        self.started_at = datetime.now(timezone.utc)
        self.stop_event = asyncio.Event()
        self._queue: asyncio.PriorityQueue[tuple[int, int, Event]] = asyncio.PriorityQueue()
        self._seq = itertools.count()
        self._cancelling_main: bool = False

        self.lock = ProcessLock(cfg.lock_path)
        self.store = PulseStore(cfg.db_path)

        from agy_pulse.workspace import ensure_workspaces

        self.main_ws, self.triage_ws, self.settings_path = ensure_workspaces(cfg)
        self.policy = PolicyEngine(cfg.policy, home_dir=cfg.home_dir, workspace_dir=self.main_ws, store=self.store)
        self.telegram = TelegramClient(
            cfg.telegram,
            store=self.store,
            attachments_dir=self.main_ws / "inbox" / "attachments",
        )

        self.hook_server = HookServer(
            socket_path=cfg.socket_path,
            policy=self.policy,
            store=self.store,
            get_active_turn=self._get_active_turn,
            is_kill_switch=self.is_kill_switch,
            on_approval_request=self._on_approval_request,
            on_approval_resolved=self._on_approval_resolved,
            on_wait_start=self._on_wait_start,
            on_wait_end=self._on_wait_end,
        )

        self.main_pipe: BasePipeWorker = self._build_pipe("main")
        self.triage_pipe: BasePipeWorker | None = None
        if cfg.agy.triage_enabled:
            self.triage_pipe = self._build_pipe("triage")

        self.android_sensor = AndroidSensor(
            cfg.android,
            self.store,
            socket_path=cfg.android_socket_path,
            attachments_dir=self.main_ws / "inbox" / "attachments",
            on_chat_command=self.handle_android_chat_command,
            on_chat_cancel=self.handle_android_chat_cancel,
            on_approval_decision=self.handle_approval_callback,
            get_pending_approvals=lambda: self.hook_server.pending_requests,
            get_typing_state=self._get_android_typing_state,
            get_daemon_prefs=self._get_daemon_prefs,
            on_daemon_prefs_update=self._handle_android_daemon_prefs_update,
        )

        self.router = EventRouter(
            cfg=cfg,
            store=self.store,
            telegram=self.telegram,
            main_pipe=self.main_pipe,
            triage_pipe=self.triage_pipe,
            android_sensor=self.android_sensor,
        )

        self.sensors = [
            ScheduleSensor(cfg.schedule, self.store),
            EmailSensor(cfg.email, self.store),
            CalendarSensor(cfg.calendar, self.store, timezone_name=cfg.router.timezone),
            WebhookSensor(cfg.webhook),
            self.android_sensor,
        ]

    def _build_pipe(self, lane: str, *, backend_override: str | None = None) -> BasePipeWorker:
        backend = (backend_override or self.cfg.agy.resolved_backend(lane)).strip().lower()
        ws = self.triage_ws if lane == "triage" else self.main_ws
        on_conv = (lambda cid, be=backend: self._persist_main_conv_id(cid, be)) if lane == "main" else None
        return create_pipe_worker(
            self.cfg,
            lane=lane,
            workspace_dir=ws,
            backend_override=backend,
            on_conversation_id=on_conv,
            approval_handler=self.hook_server.evaluate_and_approve,
        )

    def _persist_main_conv_id(self, conv_id: str, backend: str | None = None) -> None:
        key = self.cfg.conv_kv_key(backend or self.main_pipe.backend, "main")
        if conv_id:
            self.store.set_kv(key, conv_id)
        else:
            self.store.delete_kv(key)

    def is_kill_switch(self) -> bool:
        return self.store.get_kv("daemon:kill_switch") == "1"

    def set_kill_switch(self, active: bool) -> None:
        self.store.set_kv("daemon:kill_switch", "1" if active else "0")

    def _get_daemon_prefs(self) -> dict[str, Any]:
        return {"quiet_hours": self.router.quiet_hours_dict()}

    async def _handle_android_daemon_prefs_update(
        self,
        device_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        qh = payload.get("quiet_hours")
        if not isinstance(qh, dict):
            raise ValueError("quiet_hours 설정 객체가 필요합니다.")
        updated = self.router.update_quiet_hours(
            enabled=bool(qh["enabled"]) if "enabled" in qh and qh["enabled"] is not None else None,
            start=str(qh["start"]) if "start" in qh and qh["start"] is not None else None,
            end=str(qh["end"]) if "end" in qh and qh["end"] is not None else None,
            mode=str(qh["mode"]) if "mode" in qh and qh["mode"] is not None else None,
            actor=f"android:{device_id}",
        )
        log.info(
            "Updated quiet hours from Android (%s): enabled=%s %s-%s mode=%s",
            device_id,
            updated["enabled"],
            updated["start"],
            updated["end"],
            updated["mode"],
        )
        return {"quiet_hours": updated}

    def _get_active_turn(self, lane: str) -> ActiveTurnContext | None:
        if lane == "triage" and self.triage_pipe is not None:
            return self.triage_pipe.active_turn
        return self.main_pipe.active_turn

    def _on_wait_start(self, lane: str) -> None:
        if lane == "main":
            self.main_pipe.pause_watchdog()

    def _on_wait_end(self, lane: str) -> None:
        if lane == "main":
            self.main_pipe.resume_watchdog()

    async def _on_approval_request(self, req: ApprovalRequest) -> None:
        chat_id = self.main_pipe.active_turn.reply_chat_id if self.main_pipe.active_turn else None
        if self.cfg.telegram.enabled:
            try:
                await self.telegram.send_approval_card(req, chat_id=chat_id)
            except Exception as exc:
                log.warning("Failed to send Telegram approval card: %s", exc)
        if self.cfg.android.enabled:
            try:
                await self.android_sensor.broadcast_approval_request(req)
                await self.android_sensor.send_typing(True, "도구 승인 대기 중…")
            except Exception as exc:
                log.warning("Failed to broadcast Android approval card: %s", exc)

    def _get_android_typing_state(self, device_id: str) -> tuple[bool, str]:
        if self._cancelling_main:
            return False, ""
        if self.hook_server.pending_requests:
            return True, "도구 승인 대기 중…"
        turn = self.main_pipe.active_turn
        if turn is None:
            return False, ""
        if turn.source == "android_chat":
            if not turn.reply_device_id or turn.reply_device_id == device_id:
                return True, "생각 중…"
        elif turn.kind == "schedule.digest" and turn.reply_device_id == device_id:
            return True, "브리핑 생성 중…"
        return False, ""

    async def _sync_android_typing_after_approval(self) -> None:
        if self._cancelling_main:
            await self.android_sensor.send_typing(False, "")
            return
        if self.hook_server.pending_requests:
            await self.android_sensor.send_typing(True, "도구 승인 대기 중…")
            return
        turn = self.main_pipe.active_turn
        if turn is not None and turn.source == "android_chat":
            connected_ids = [d["device_id"] for d in self.android_sensor.connected_devices_summary()]
            if turn.reply_device_id and connected_ids:
                for dev_id in connected_ids:
                    if dev_id == turn.reply_device_id:
                        await self.android_sensor.send_typing(True, "생각 중…", device_id=dev_id)
                    else:
                        await self.android_sensor.send_typing(False, "", device_id=dev_id)
            else:
                await self.android_sensor.send_typing(True, "생각 중…", device_id=turn.reply_device_id)
        else:
            await self.android_sensor.send_typing(False, "")

    async def cancel_active_turn(
        self,
        *,
        actor: str = "command",
        device_id: str | None = None,
    ) -> dict[str, Any]:
        """Cancel the active main-pipe turn and any pending approvals cleanly."""
        active_turn = self.main_pipe.active_turn
        had_active_turn = bool(
            active_turn is not None or getattr(self.main_pipe, "is_busy", False)
        )
        reason_txt = "사용자가 응답을 중지함" if actor.startswith("android:") else "턴 중단 (/cancel)"
        rejected_approvals = 0
        cancelled_pipe = False

        self._cancelling_main = True
        try:
            if had_active_turn and hasattr(self.main_pipe, "mark_cancel_requested"):
                self.main_pipe.mark_cancel_requested()

            for pending_req in list(self.hook_server.pending_requests):
                resolved = self.hook_server.resolve_approval(
                    pending_req.id,
                    approved=False,
                    actor=actor,
                    reason=reason_txt,
                )
                if resolved is not None:
                    rejected_approvals += 1

            if had_active_turn:
                pipe_res = await self.main_pipe.cancel_active_turn()
                cancelled_pipe = True if pipe_res is None else bool(pipe_res)

            if self.cfg.android.enabled:
                await self.android_sensor.send_typing(False, "")
        finally:
            self._cancelling_main = False

        cancelled = bool(cancelled_pipe or had_active_turn or rejected_approvals > 0)
        if cancelled:
            self.store.audit(
                "daemon.cancel",
                actor,
                f"Cancelled active turn (approvals_rejected={rejected_approvals})",
                {
                    "source": active_turn.source if active_turn else "",
                    "approvals_rejected": rejected_approvals,
                    "device_id": device_id or "",
                },
            )
            # Cross-channel notification when cancelled from the other channel
            if (
                active_turn is not None
                and active_turn.source == "telegram"
                and actor.startswith("android:")
                and self.cfg.telegram.enabled
            ):
                try:
                    await self.telegram.send_message(
                        "⏹ 안드로이드에서 현재 응답을 중지했습니다.",
                        chat_id=active_turn.reply_chat_id,
                    )
                except Exception as exc:
                    log.debug("Failed to notify Telegram of Android cancel: %s", exc)
            elif (
                active_turn is not None
                and active_turn.source == "android_chat"
                and not actor.startswith("android:")
                and self.cfg.android.enabled
            ):
                try:
                    await self.android_sensor.publish_chat_message(
                        role="system",
                        source="android_chat",
                        kind="chat.cancelled",
                        title="응답 중지됨",
                        text="⏹ 텔레그램(/cancel)에서 현재 응답을 중지했습니다.",
                        device_id=active_turn.reply_device_id,
                        is_proactive=False,
                    )
                except Exception as exc:
                    log.debug("Failed to notify Android of Telegram cancel: %s", exc)

        return {
            "cancelled": cancelled,
            "approvals_rejected": rejected_approvals,
            "active_source": active_turn.source if active_turn else "",
        }

    async def _on_approval_resolved(self, req: ApprovalRequest, approved: bool, reason: str) -> None:
        if self.cfg.telegram.enabled:
            try:
                await self.telegram.mark_approval_resolved(req, approved, reason)
            except Exception as exc:
                log.warning("Failed to update Telegram approval card: %s", exc)
        if self.cfg.android.enabled:
            try:
                await self.android_sensor.broadcast_approval_resolved(req, approved, reason)
                await self._sync_android_typing_after_approval()
            except Exception as exc:
                log.warning("Failed to broadcast Android approval resolution: %s", exc)

    async def emit(self, ev: Event) -> None:
        # Higher Priority enum value runs first -> negate for min-heap PriorityQueue
        await self._queue.put((-int(ev.priority), next(self._seq), ev))

    async def handle_approval_callback(
        self,
        req_id: str,
        approved: bool,
        actor: str,
        always: bool = False,
    ) -> str:
        req = self.hook_server.resolve_approval(
            req_id,
            approved=approved,
            always=always,
            actor=actor,
            reason=f"{'승인' if approved else '거절'} ({actor})",
        )
        if req is None:
            return "이미 처리되었거나 만료된 요청입니다."
        if approved and always:
            if req.saved_rule_id:
                return f"🔓 승인 + 항상 허용 저장됨 ({req.allow_rule_label})"
            return "✅ 1회 승인됨 (안전상 항상 허용 규칙 미저장)"
        return "✅ 승인 처리됨" if approved else "❌ 거절 처리됨"

    async def handle_telegram_command(self, chat_id: str, cmd: str, arg: str) -> str | None:
        if cmd in ("/help", "/start"):
            return HELP_TEXT

        if cmd == "/status":
            return self.format_status()

        if cmd in ("/stop", "/pause"):
            self.set_kill_switch(True)
            self.store.audit("daemon.kill_switch", "telegram", "Kill switch enabled")
            return "🛑 킬 스위치가 켜졌습니다. 모든 쓰기·외부 도구 실행이 차단됩니다. (`/resume`으로 해제)"

        if cmd == "/resume":
            self.set_kill_switch(False)
            self.store.audit("daemon.kill_switch", "telegram", "Kill switch disabled")
            return "▶️ 킬 스위치가 해제되었습니다."

        if cmd == "/approve":
            tokens = arg.split()
            always = False
            req_id_arg = ""
            for tok in tokens:
                low_tok = tok.lower()
                if low_tok in ("always", "--always", "항상"):
                    always = True
                elif not req_id_arg:
                    req_id_arg = tok
            req = (
                self.hook_server.resolve_approval(
                    req_id_arg,
                    approved=True,
                    always=always,
                    actor="command",
                    reason="Telegram /approve",
                )
                if req_id_arg
                else self.hook_server.resolve_single_pending(
                    approved=True,
                    always=always,
                    actor="command",
                    reason="Telegram /approve",
                )
            )
            if req is None:
                pending = self.hook_server.pending_requests
                if not pending:
                    return "대기 중인 승인 요청이 없습니다."
                ids = ", ".join(r.id for r in pending)
                return f"여러 요청이 대기 중입니다. ID를 지정하세요: {ids}"
            if always and req.saved_rule_id:
                scope_txt = "비신뢰 포함" if req.allow_rule_trust_scope == "any" else "신뢰 턴"
                return f"🔓 항상 허용 저장 및 승인됨: {req.id} ({req.allow_rule_label}, {scope_txt}, `{req.saved_rule_id}`)"
            if always and not req.saved_rule_id:
                return f"✅ 1회 승인됨: {req.id} ({req.tool_name}) — 안전상 항상 허용 규칙은 저장되지 않았습니다."
            return f"✅ 승인됨: {req.id} ({req.tool_name})"

        if cmd == "/allowlist":
            return self._handle_allowlist_command(arg)

        if cmd == "/reject":
            req = (
                self.hook_server.resolve_approval(arg, approved=False, reason="Telegram /reject")
                if arg
                else self.hook_server.resolve_single_pending(approved=False, reason="Telegram /reject")
            )
            if req is None:
                return "대기 중인 해당 승인 요청을 찾을 수 없습니다."
            return f"❌ 거절됨: {req.id} ({req.tool_name})"

        if cmd == "/new":
            await self.main_pipe.rotate_session()
            return "🆕 메인 agy 세션을 새 대화로 초기화했습니다."

        if cmd == "/rotate":
            asyncio.create_task(self._bg_rotate(chat_id))
            return "🔄 memory/ 정리 후 새 세션으로 롤오버를 진행합니다…"

        if cmd == "/model":
            if not arg:
                t_info = f"{self.triage_pipe.backend}:{self.triage_pipe.model or 'default'}" if self.triage_pipe else "disabled"
                return f"현재 모델\n• main: `{self.main_pipe.backend}:{self.main_pipe.model or 'default'}`\n• triage: `{t_info}`"
            await self.main_pipe.switch_model(arg)
            return f"🎛 메인 파이프({self.main_pipe.backend}) 모델을 `{arg}`로 전환했습니다 (기존 대화 유지)."

        if cmd == "/backend":
            if not arg:
                t_be = self.triage_pipe.backend if self.triage_pipe else "disabled"
                return f"현재 백엔드\n• main: `{self.main_pipe.backend}` (model={self.main_pipe.model or 'default'})\n• triage: `{t_be}`\n전환: `/backend {'|'.join(SUPPORTED_BACKENDS)}`"
            target = arg.strip().lower()
            if target not in SUPPORTED_BACKENDS:
                return f"지원하지 않는 백엔드입니다: `{arg}` (가능: {', '.join(SUPPORTED_BACKENDS)})"
            old_pipe = self.main_pipe
            was_running = old_pipe.is_running
            await old_pipe.stop()
            new_pipe = self._build_pipe("main", backend_override=target)
            saved_conv = self.store.get_kv(self.cfg.conv_kv_key(target, "main"))
            if saved_conv:
                new_pipe.conversation_id = saved_conv
            if was_running:
                await new_pipe.start(resume_conversation_id=saved_conv)
            self.main_pipe = new_pipe
            self.router.main_pipe = new_pipe
            self.store.audit("daemon.backend", "telegram", f"Switched main backend to {target}")
            return f"🔌 메인 파이프 백엔드를 `{target}`(model={new_pipe.model or 'default'})로 전환했습니다."

        if cmd == "/triage":
            low = arg.lower()
            if low == "on":
                if self.triage_pipe is None:
                    return "트리아지 파이프가 설정에서 비활성화되어 있습니다 (`[agy] triage_enabled = true` 필요)."
                self.router.triage_enabled = True
                return "🟢 경량 트리아지 파이프 활성화됨"
            if low == "off":
                self.router.triage_enabled = False
                return "⚪ 경량 트리아지 파이프 비활성화됨 (모든 이벤트가 메인 파이프로 직접 전달)"
            state = "ON" if self.router.triage_enabled else "OFF"
            return f"트리아지 상태: {state} (`/triage on` 또는 `/triage off`)"

        if cmd == "/quiet":
            return await self._handle_quiet_command(arg)

        if cmd == "/schedule":
            jobs = self.store.list_schedules(include_disabled=False)
            if not jobs:
                return "등록된 활성 예약 작업이 없습니다."
            tz = ZoneInfo(self.cfg.router.timezone)
            lines = ["📅 활성 예약 작업"]
            for j in jobs[:15]:
                nxt = datetime.fromisoformat(j.next_run_at).astimezone(tz).strftime("%m-%d %H:%M")
                lines.append(f"• {j.id} [{j.kind}:{j.target}] {j.name} (다음: {nxt})")
            return "\n".join(lines)

        if cmd == "/digest":
            count = self.store.count_unflushed_digest()
            if count == 0:
                return "누적된 다이제스트 항목이 없습니다."
            asyncio.create_task(self.router.run_digest_briefing(reply_chat_id=chat_id))
            return f"📰 다이제스트 {count}건을 정리해 브리핑을 생성합니다…"

        if cmd == "/android":
            return await self._handle_android_telegram_command(arg)

        if cmd == "/cancel":
            res = await self.cancel_active_turn(actor="telegram")
            if res["cancelled"]:
                return "⏹ 현재 메인 파이프 턴을 중단했습니다. 다음 메시지에서 기존 대화를 이어갑니다."
            return "ℹ️ 현재 실행 중인 메인 턴이 없습니다."

        # Unknown slash command -> let agy handle it normally if desired
        return None

    async def _handle_android_telegram_command(self, arg: str) -> str:
        if not self.cfg.android.enabled:
            return "📱 안드로이드 센서가 비활성화되어 있습니다 (`[android] enabled = true` 필요)."
        parts = arg.strip().split()
        sub = parts[0].lower() if parts else ""
        device_id = parts[1] if len(parts) > 1 else None

        if not sub or sub == "devices":
            devs = self.android_sensor.connected_devices_summary()
            if not devs:
                return f"📱 연결된 안드로이드 기기가 없습니다 (대기: ws://{self.cfg.android.host}:{self.android_sensor.bound_port}/ws)."
            lines = [f"📱 연결된 안드로이드 기기 ({len(devs)})"]
            for d in devs:
                ctx = d.get("context") or {}
                batt = f"배터리 {ctx['battery_pct']}%" if "battery_pct" in ctx else "컨텍스트 대기"
                net = ctx.get("network_type") or "-"
                caps = len(d.get("capabilities") or [])
                lines.append(f"• {d['device_name']} (`{d['device_id']}`) — {batt} | {net} | 행동 {caps}개")
            return "\n".join(lines)

        if sub == "status":
            try:
                res = await self.android_sensor.send_command("device.status", {}, device_id=device_id)
            except AndroidCommandError as exc:
                return f"📱 조회 실패: {exc}"
            if not res.get("ok"):
                return f"📱 기기 오류: {res.get('error') or res.get('error_code')}"
            data = res.get("data") or {}
            ap = data.get("action_policies")
            if isinstance(ap, dict):
                parts_desc = [
                    f"답장 {'ON' if ap.get('reply') else 'OFF'}",
                ]
                if "action" in ap:
                    parts_desc.append(f"빠른액션 {'ON' if ap.get('action') else 'OFF'}")
                parts_desc.extend(
                    [
                        f"삭제 {'ON' if ap.get('dismiss') else 'OFF'}",
                        f"열기 {'ON' if ap.get('open') else 'OFF'}",
                    ]
                )
                if "screen_read" in ap:
                    parts_desc.append(f"화면읽기 {'ON' if ap.get('screen_read') else 'OFF'}")
                if "ui_control" in ap:
                    parts_desc.append(f"화면조작 {'ON' if ap.get('ui_control') else 'OFF'}")
                act_desc = " · ".join(parts_desc)
                overrides = int(ap.get("per_app_overrides") or 0)
                if overrides > 0:
                    act_desc += f" (앱별 예외 {overrides}개)"
            else:
                act_desc = "허용" if data.get("actions_enabled") else "읽기 전용"
            acc_line = ""
            if "accessibility_service_connected" in data:
                acc_state = "연결됨" if data.get("accessibility_service_connected") else "미연결"
                fg = str(data.get("foreground_package") or "").strip()
                acc_line = f" | 접근성: {acc_state}" + (f" ({fg})" if fg else "")
            nf = data.get("notification_filter")
            nf_line = ""
            if isinstance(nf, dict):
                nf_mode = str(nf.get("mode") or "").lower()
                nf_cnt = int(nf.get("package_count") or 0)
                if nf_mode == "allowlist":
                    nf_line = f"\n• 알림 필터: 허용 목록 (선택 {nf_cnt}개)"
                elif nf_mode == "blocklist":
                    nf_line = f"\n• 알림 필터: 차단 목록 (제외 {nf_cnt}개)"
            return (
                f"📱 {res['device_name']} 실시간 상태\n"
                f"• 배터리: {data.get('battery_pct', '?')}% ({'충전 중' if data.get('is_charging') else '배터리'})\n"
                f"• 네트워크: {data.get('network_type', '?')} | 화면: {'ON' if data.get('screen_on') else 'OFF'} | 벨소리: {data.get('ringer_mode', '?')}\n"
                f"• 알림 리스너: {'연결됨' if data.get('notification_listener_connected') else '미연결'}{acc_line}{nf_line}\n"
                f"• 원격 행동: {act_desc}"
            )

        if sub in ("notifs", "notifications"):
            try:
                res = await self.android_sensor.send_command("notifications.list", {}, device_id=device_id)
            except AndroidCommandError as exc:
                return f"📱 조회 실패: {exc}"
            if not res.get("ok"):
                return f"📱 기기 오류: {res.get('error') or res.get('error_code')}"
            items = (res.get("data") or {}).get("notifications") or []
            if not items:
                return f"📱 {res['device_name']}: 현재 활성 알림이 없습니다."
            lines = [f"📱 {res['device_name']} 활성 알림 ({len(items)}건)"]
            for it in items[:12]:
                app = it.get("app_name") or it.get("package_name") or "?"
                title = it.get("title") or ""
                text = (it.get("text") or "").replace("\n", " ")[:70]
                reply = " ↩️" if it.get("can_reply") else ""
                lines.append(f"• [{app}]{reply} {title}: {text}")
            return "\n".join(lines)

        return "사용법: `/android`, `/android status [device_id]`, `/android notifs [device_id]`"

    async def handle_android_chat_command(self, device_id: str, cmd: str, arg: str) -> str | None:
        if cmd == "/rotate":
            asyncio.create_task(self._bg_rotate_android(device_id))
            return "🔄 memory/ 정리 후 새 세션으로 롤오버를 진행합니다…"
        if cmd == "/digest":
            count = self.store.count_unflushed_digest()
            if count == 0:
                return "누적된 다이제스트 항목이 없습니다."
            asyncio.create_task(self.router.run_digest_briefing(reply_device_id=device_id))
            return f"📰 다이제스트 {count}건을 정리해 브리핑을 생성합니다…"
        if cmd == "/cancel":
            res = await self.cancel_active_turn(actor=f"android:{device_id}", device_id=device_id)
            if res["cancelled"]:
                return "⏹ 현재 메인 파이프 턴을 중단했습니다. 다음 메시지에서 기존 대화를 이어갑니다."
            return "ℹ️ 현재 실행 중인 메인 턴이 없습니다."
        return await self.handle_telegram_command("", cmd, arg)

    async def handle_android_chat_cancel(self, device_id: str) -> dict[str, Any]:
        return await self.cancel_active_turn(actor=f"android:{device_id}", device_id=device_id)

    async def _bg_rotate_android(self, device_id: str) -> None:
        await self.router.flush_and_rotate_main()
        await self.android_sensor.publish_chat_message(
            role="system",
            source="android_chat",
            kind="chat.command_reply",
            text="✅ memory/ 정리 및 새 세션 롤오버 완료.",
            device_id=device_id,
            is_proactive=False,
        )

    async def _bg_rotate(self, chat_id: str) -> None:
        await self.router.flush_and_rotate_main()
        try:
            await self.telegram.send_message("✅ memory/ 정리 및 새 세션 롤오버 완료.", chat_id=chat_id)
        except Exception as exc:
            log.warning("Failed to send rollover completion message to Telegram: %s", exc)

    async def _handle_quiet_command(self, arg: str) -> str:
        def _mode_label(mode: str) -> str:
            return "무음 기록 (silent)" if mode == "silent" else "버퍼 보류 (digest)"

        tokens = arg.strip().split()
        if not tokens:
            qh = self.router.quiet_hours_dict()
            active_txt = " · 현재 적용 중" if qh["active_now"] else ""
            return (
                f"🌙 방해 금지 시간: {'ON' if qh['enabled'] else 'OFF'}{active_txt}\n"
                f"• 시간대: {qh['start']} ~ {qh['end']} ({qh['timezone']})\n"
                f"• 동작 모드: {_mode_label(qh['mode'])}\n"
                "변경 예: `/quiet on`, `/quiet off`, `/quiet 23:30-07:30`, `/quiet silent`, `/quiet digest`"
            )

        enabled: bool | None = None
        start: str | None = None
        end: str | None = None
        mode: str | None = None
        bare_times: list[str] = []

        for tok in tokens:
            low = tok.lower()
            if low in ("on", "enable", "enabled", "켜기"):
                enabled = True
            elif low in ("off", "disable", "disabled", "끄기"):
                enabled = False
            elif low in ("digest", "buffer", "보류"):
                mode = "digest"
            elif low in ("silent", "mute", "무음"):
                mode = "silent"
            elif "-" in tok or "~" in tok:
                sep = "-" if "-" in tok else "~"
                parts = tok.split(sep, 1)
                if len(parts) != 2 or not parts[0] or not parts[1]:
                    return f"⚠️ 잘못된 시간 범위 형식입니다: `{tok}` (예: `23:30-07:30`)"
                start, end = parts[0], parts[1]
            elif ":" in tok:
                bare_times.append(tok)
            else:
                return (
                    f"⚠️ 알 수 없는 `/quiet` 인자입니다: `{tok}`\n"
                    "사용법: `/quiet [on|off] [HH:MM-HH:MM] [digest|silent]`"
                )

        if bare_times:
            if len(bare_times) != 2 or start is not None or end is not None:
                return "⚠️ 시작·종료 시각을 모두 지정하세요 (예: `/quiet 23:30-07:30`)."
            start, end = bare_times[0], bare_times[1]

        try:
            updated = self.router.update_quiet_hours(
                enabled=enabled,
                start=start,
                end=end,
                mode=mode,
                actor="command",
            )
        except ValueError as exc:
            return f"⚠️ 방해 금지 시간 설정 오류: {exc}"

        if self.cfg.android.enabled:
            await self.android_sensor.broadcast_daemon_prefs({"quiet_hours": updated})

        active_txt = " (현재 적용 중)" if updated["active_now"] else ""
        return (
            f"🌙 방해 금지 시간 업데이트 완료: {'ON' if updated['enabled'] else 'OFF'}{active_txt}\n"
            f"• 시간대: {updated['start']} ~ {updated['end']} ({updated['timezone']})\n"
            f"• 동작 모드: {_mode_label(updated['mode'])}"
        )

    def _handle_allowlist_command(self, arg: str) -> str:
        parts = arg.strip().split()
        sub = parts[0].lower() if parts else "list"

        if sub in ("list", "ls", "show"):
            rules = self.store.list_allowlist_rules()
            if not rules:
                return "🔓 저장된 '항상 허용' 규칙이 없습니다."
            lines = [f"🔓 저장된 항상 허용 규칙 ({len(rules)}개)"]
            for r in rules[:30]:
                scope_txt = "비신뢰 포함" if r.trust_scope == "any" else "신뢰 턴"
                lines.append(f"• `{r.id}` [{scope_txt}] {r.label or r.pattern} (`{r.rule_type}:{r.pattern}`)")
            lines.append("\n삭제: `/allowlist rm <id>` · 전체 삭제: `/allowlist clear`")
            return "\n".join(lines)

        if sub in ("rm", "del", "delete", "remove"):
            if len(parts) < 2:
                return "삭제할 규칙 ID를 지정하세요: `/allowlist rm <id>`"
            deleted = self.store.delete_allowlist_rule(parts[1])
            if deleted is None:
                return f"일치하는 규칙을 찾을 수 없습니다: `{parts[1]}`"
            self.store.audit("tool.allowlist.delete", "command", f"Deleted {deleted.id} ({deleted.label})")
            return f"🗑 항상 허용 규칙 삭제됨: `{deleted.id}` ({deleted.label})"

        if sub == "clear":
            count = self.store.clear_allowlist_rules()
            self.store.audit("tool.allowlist.clear", "command", f"Cleared {count} allowlist rules")
            return f"🧹 항상 허용 규칙 {count}개를 모두 삭제했습니다."

        return "사용법: `/allowlist`, `/allowlist rm <id>`, `/allowlist clear`"

    def format_status(self) -> str:
        uptime_s = int((datetime.now(timezone.utc) - self.started_at).total_seconds())
        h, rem = divmod(uptime_s, 3600)
        m, s = divmod(rem, 60)
        ms = self.main_pipe.status_dict()
        ts = self.triage_pipe.status_dict() if self.triage_pipe else None
        pending = len(self.hook_server.pending_requests)
        allow_count = len(self.store.list_allowlist_rules())
        digests = self.store.count_unflushed_digest()
        scheds = len(self.store.list_schedules(include_disabled=False))

        lines = [
            f"⚡ agy-pulse 상태 (가동 {h}h {m}m {s}s)",
            f"• 킬 스위치: {'🛑 ON' if self.is_kill_switch() else '🟢 OFF'} | 정책: {self.cfg.policy.mode}",
            f"• Main 파이프: {'실행중' if ms['running'] else '대기'} ({ms['backend']}/{ms['model']}, turns={ms['turns_in_session']}, cache_read={ms['cumulative_cache_read_tokens']:,}, conv={(ms['conversation_id'] or '-')[:8]})",
        ]
        if ts:
            lines.append(
                f"• Triage 파이프: {'ON' if self.router.triage_enabled else 'OFF'} ({ts['backend']}/{ts['model']}, turns={ts['turns_in_session']})"
            )
        qh = self.router.quiet_hours_dict()
        qh_mode = "무음 기록" if qh["mode"] == "silent" else "버퍼 보류"
        qh_active = ", 현재 적용 중" if qh["active_now"] else ""
        lines.append(
            f"• 방해 금지: {'ON' if qh['enabled'] else 'OFF'} ({qh['start']}~{qh['end']}, {qh_mode}{qh_active})"
        )
        lines.append(
            f"• 대기 큐: {self._queue.qsize()} | 승인 대기: {pending} | 항상 허용 규칙: {allow_count} | 다이제스트 버퍼: {digests} | 활성 예약: {scheds}"
        )
        if self.cfg.android.enabled:
            devs = self.android_sensor.connected_devices_summary()
            if devs:
                names = ", ".join(d["device_name"] for d in devs)
                lines.append(f"• Android 브리지: 연결 {len(devs)}대 ({names})")
            else:
                lines.append(f"• Android 브리지: 대기 중 ({self.cfg.android.host}:{self.android_sensor.bound_port})")
        return "\n".join(lines)

    async def _consumer_loop(self) -> None:
        while not self.stop_event.is_set():
            get_task = asyncio.create_task(self._queue.get())
            stop_task = asyncio.create_task(self.stop_event.wait())
            done, pending = await asyncio.wait({get_task, stop_task}, return_when=asyncio.FIRST_COMPLETED)
            for p in pending:
                p.cancel()
            if stop_task in done:
                break
            _, _, ev = get_task.result()
            try:
                await self.router.handle_event(ev)
            except Exception as exc:
                log.exception("Unhandled error routing event %s: %s", ev.id, exc)
            finally:
                self._queue.task_done()

    async def run(self) -> None:
        with self.lock:
            loop = asyncio.get_running_loop()
            for sig in (signal.SIGINT, signal.SIGTERM):
                try:
                    loop.add_signal_handler(sig, self.stop_event.set)
                except NotImplementedError:
                    pass

            await self.hook_server.start()

            saved_conv = self.store.get_kv(self.cfg.conv_kv_key(self.main_pipe.backend, "main"))
            await self.main_pipe.start(resume_conversation_id=saved_conv)
            if self.triage_pipe is not None:
                await self.triage_pipe.start()

            tasks: list[asyncio.Task[Any]] = [
                asyncio.create_task(self._consumer_loop(), name="event-consumer"),
                asyncio.create_task(
                    self.telegram.run_polling(
                        emit=self.emit,
                        on_command=self.handle_telegram_command,
                        on_approval_callback=self.handle_approval_callback,
                        stop_event=self.stop_event,
                    ),
                    name="sensor-telegram",
                ),
            ]
            for sensor in self.sensors:
                tasks.append(asyncio.create_task(sensor.run(self.emit, self.stop_event), name=f"sensor-{sensor.name}"))

            self.store.audit("daemon.start", "system", "agy-pulse daemon started")
            log.info("agy-pulse daemon ready (workspace=%s)", self.main_ws)

            try:
                await self.stop_event.wait()
            finally:
                log.info("Shutting down agy-pulse daemon...")
                self.stop_event.set()
                for t in tasks:
                    t.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                await self.hook_server.stop()
                await self.main_pipe.stop()
                if self.triage_pipe is not None:
                    await self.triage_pipe.stop()
                self.store.audit("daemon.stop", "system", "agy-pulse daemon stopped")
                self.store.close()
