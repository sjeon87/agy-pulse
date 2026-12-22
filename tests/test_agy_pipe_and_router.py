"""Tests for persistent AgyPipeWorker (mock stream-json CLI) and EventRouter."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import stat
import sys

from agy_pulse.agy_pipe import AgyPipeWorker
from agy_pulse.config import PulseConfig
from agy_pulse.router import EventRouter, format_triage_prompt, is_quiet_hours, parse_triage_result
from agy_pulse.store import PulseStore
from agy_pulse.telegram import TelegramClient
from agy_pulse.types import ActiveTurnContext, Event, Priority, TriageAction, TrustLevel
from agy_pulse.workspace import ensure_workspaces, load_triage_memory_text

FAKE_AGY_SCRIPT = f"""#!{sys.executable}
import json, os, sys

conv_id = "conv-test-1111-2222-3333"
args = sys.argv[1:]
for i, a in enumerate(args):
    if a == "--conversation" and i + 1 < len(args):
        conv_id = args[i + 1]

lane = os.environ.get("AGY_PULSE_LANE", "main")
print(json.dumps({{"event": "init", "conversation_id": conv_id, "init": {{"cwd": os.getcwd()}}}}), flush=True)

turns = 0
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    prompt = msg["message"]["content"]
    turns += 1

    if lane == "triage":
        if "NEWSLETTER" in prompt:
            resp = json.dumps({{"action": "drop", "urgency": "low", "summary": "광고 뉴스레터"}})
        elif "RECEIPT" in prompt:
            resp = json.dumps({{"action": "notify", "urgency": "normal", "summary": "카드 결제 15,000원"}})
        elif "DIGEST_ME" in prompt:
            resp = json.dumps({{"action": "digest", "urgency": "low", "summary": "주간 통계 보고서 도착"}})
        else:
            resp = json.dumps({{"action": "escalate", "urgency": "high", "summary": "긴급 서버 장애", "brief": "즉시 로그 확인 필요"}})
    else:
        if "세션 롤오버" in prompt:
            resp = "[SILENT]"
        elif "SILENT_EVENT" in prompt:
            resp = "[SILENT]"
        else:
            resp = f"MAIN_REPLY(turn={{turns}}, pid={{os.getpid()}}): {{prompt.splitlines()[-1][:60]}}"

    step_in = 5000 if turns == 1 else 600
    cache_read = 0 if turns == 1 else 4500
    print(json.dumps({{
        "event": "step_update",
        "step_update": {{
            "conversation_id": conv_id,
            "step_index": turns * 2,
            "state": "DONE",
            "step_type": "agent_response",
            "text_delta": resp,
            "usage": {{"input_tokens": step_in, "output_tokens": 20, "cache_read_tokens": cache_read, "total_tokens": step_in + 20}},
        }},
    }}), flush=True)
    print(json.dumps({{
        "event": "result",
        "result": {{
            "conversation_id": conv_id,
            "status": "SUCCESS",
            "response": resp,
            "duration_seconds": 0.05,
            "num_turns": turns,
            "usage": {{"input_tokens": step_in * turns, "output_tokens": 20 * turns, "cache_read_tokens": cache_read, "total_tokens": (step_in + 20) * turns}},
        }},
    }}), flush=True)
"""


def _make_fake_agy(tmp_path: Path) -> Path:
    script = tmp_path / "fake_agy"
    script.write_text(FAKE_AGY_SCRIPT, encoding="utf-8")
    os.chmod(script, stat.S_IRWXU)
    return script


class FakeTelegram(TelegramClient):
    def __init__(self, cfg, store, attachments_dir) -> None:
        super().__init__(cfg, store=store, attachments_dir=attachments_dir)
        self.sent: list[tuple[str | None, str]] = []

    @property
    def is_configured(self) -> bool:
        return True

    async def send_message(self, text: str, *, chat_id: str | None = None, reply_to_message_id: int | None = None, reply_markup=None) -> int | None:
        self.sent.append((chat_id, text))
        return len(self.sent)

    async def send_chat_action(self, action: str = "typing", *, chat_id: str | None = None) -> None:
        return None


def test_parse_triage_result_variants() -> None:
    r1 = parse_triage_result('```json\n{"action":"escalate","urgency":"high","summary":"장애","brief":"확인"}\n```')
    assert r1.action == TriageAction.ESCALATE
    assert r1.urgency == "high"

    r2 = parse_triage_result("not json at all", fallback_title="fallback")
    assert r2.action == TriageAction.NOTIFY
    assert "not json" in r2.summary


def test_pipe_persistence_and_router_4way_triage(tmp_path: Path) -> None:
    async def _run() -> None:
        fake_bin = _make_fake_agy(tmp_path)
        cfg = PulseConfig(home_dir=tmp_path / "pulse")
        cfg.agy.binary = str(fake_bin)
        cfg.agy.rollover_max_turns = 10
        cfg.telegram.chat_id = "chat1"

        main_ws, triage_ws, settings_path = ensure_workspaces(cfg)
        store = PulseStore(cfg.db_path)
        tg = FakeTelegram(cfg.telegram, store=store, attachments_dir=main_ws / "inbox" / "attachments")

        main_pipe = AgyPipeWorker(
            lane="main",
            model=cfg.agy.main_model,
            workspace_dir=main_ws,
            settings_path=settings_path,
            socket_path=cfg.socket_path,
            home_dir=cfg.home_dir,
            pipe_cfg=cfg.agy,
        )
        triage_pipe = AgyPipeWorker(
            lane="triage",
            model=cfg.agy.triage_model,
            workspace_dir=triage_ws,
            settings_path=settings_path,
            socket_path=cfg.socket_path,
            home_dir=cfg.home_dir,
            pipe_cfg=cfg.agy,
        )
        router = EventRouter(cfg=cfg, store=store, telegram=tg, main_pipe=main_pipe, triage_pipe=triage_pipe)

        await main_pipe.start()
        await triage_pipe.start()
        try:
            pid1 = main_pipe.pid
            assert pid1 is not None

            # 1. Telegram user message bypasses triage -> runs directly on main pipe
            out1 = await router.handle_event(
                Event(source="telegram", kind="telegram.message", title="msg", body="안녕 비서야", trust=TrustLevel.TRUSTED, priority=Priority.HIGH, reply_chat_id="chat1", bypass_triage=True)
            )
            assert out1 and "MAIN_REPLY(turn=1" in out1
            assert main_pipe.turns_in_session == 1
            assert triage_pipe.turns_in_session == 0

            # 2. Triage DROP: does not wake main pipe, does not message Telegram
            out_drop = await router.handle_event(
                Event(source="email", kind="email.received", title="광고", body="NEWSLETTER 할인", trust=TrustLevel.UNTRUSTED)
            )
            assert out_drop is None
            assert main_pipe.turns_in_session == 1
            assert triage_pipe.turns_in_session == 1

            # 3. Triage NOTIFY: notifies Telegram directly without waking main pipe
            out_notify = await router.handle_event(
                Event(source="email", kind="email.received", title="결제", body="RECEIPT 15000원", trust=TrustLevel.UNTRUSTED)
            )
            assert out_notify and "카드 결제 15,000원" in out_notify
            assert main_pipe.turns_in_session == 1

            # 4. Triage DIGEST: buffers in SQLite without notifying
            out_dig = await router.handle_event(
                Event(source="webhook", kind="webhook.analytics", title="통계", body="DIGEST_ME", trust=TrustLevel.UNTRUSTED)
            )
            assert out_dig is None
            assert store.count_unflushed_digest() == 1

            # 5. Triage ESCALATE: wakes main pipe (reusing SAME PID & conversation!)
            out_esc = await router.handle_event(
                Event(source="webhook", kind="webhook.ops", title="장애", body="500 error spike", trust=TrustLevel.UNTRUSTED)
            )
            assert out_esc and "MAIN_REPLY(turn=2" in out_esc
            assert main_pipe.pid == pid1  # Same persistent process!
            assert main_pipe.cumulative_usage.cache_read_tokens == 4500

            # 6. [SILENT] response sends nothing to Telegram
            sent_before = len(tg.sent)
            out_silent = await router.handle_event(
                Event(source="calendar", kind="calendar.upcoming", title="SILENT_EVENT", body="SILENT_EVENT", trust=TrustLevel.TRUSTED, bypass_triage=True)
            )
            assert out_silent is None
            assert len(tg.sent) == sent_before

            # 7. Digest flush wakes main pipe with buffered item
            digest_out = await router.run_digest_briefing(reply_chat_id="chat1")
            assert digest_out is not None
            assert store.count_unflushed_digest() == 0

            # 8. Rollover flushes memory and resets conversation_id
            assert main_pipe.conversation_id == "conv-test-1111-2222-3333"
            await router.flush_and_rotate_main()
            assert main_pipe.conversation_id is None
            assert main_pipe.turns_in_session == 0
        finally:
            await main_pipe.stop()
            await triage_pipe.stop()
            store.close()

    asyncio.run(_run())


def test_quiet_hours_overnight_wrap() -> None:
    from datetime import datetime
    from zoneinfo import ZoneInfo

    cfg = PulseConfig()
    cfg.router.quiet_hours_enabled = True
    cfg.router.quiet_hours_start = "23:00"
    cfg.router.quiet_hours_end = "07:30"
    tz = ZoneInfo("Asia/Seoul")

    assert is_quiet_hours(cfg, datetime(2026, 12, 19, 23, 30, tzinfo=tz)) is True
    assert is_quiet_hours(cfg, datetime(2026, 12, 19, 2, 15, tzinfo=tz)) is True
    assert is_quiet_hours(cfg, datetime(2026, 12, 19, 10, 0, tzinfo=tz)) is False


def test_agy_pipe_build_argv_sandbox_and_skip_permissions(tmp_path: Path) -> None:
    cfg = PulseConfig(home_dir=tmp_path / "pulse")
    main_ws, triage_ws, settings_path = ensure_workspaces(cfg)

    # Default main (sandbox=False, mode=auto): disables agy internal sandbox/classifier so PreToolUse is sole gate
    main_default = AgyPipeWorker(
        lane="main",
        model=cfg.agy.main_model,
        workspace_dir=main_ws,
        settings_path=settings_path,
        socket_path=cfg.socket_path,
        home_dir=cfg.home_dir,
        pipe_cfg=cfg.agy,
        sandbox=False,
        mode="auto",
    )
    argv_default = main_default.build_argv()
    assert "--dangerously-skip-permissions" in argv_default
    assert "--sandbox" not in argv_default

    # Sandboxed main: passes --sandbox, never skips permissions
    main_sandboxed = AgyPipeWorker(
        lane="main",
        model=cfg.agy.main_model,
        workspace_dir=main_ws,
        settings_path=settings_path,
        socket_path=cfg.socket_path,
        home_dir=cfg.home_dir,
        pipe_cfg=cfg.agy,
        sandbox=True,
        mode="auto",
    )
    argv_sb = main_sandboxed.build_argv()
    assert "--sandbox" in argv_sb
    assert "--dangerously-skip-permissions" not in argv_sb

    # Plan mode main & triage lane never skip permissions
    main_plan = AgyPipeWorker(
        lane="main",
        model=cfg.agy.main_model,
        workspace_dir=main_ws,
        settings_path=settings_path,
        socket_path=cfg.socket_path,
        home_dir=cfg.home_dir,
        pipe_cfg=cfg.agy,
        sandbox=False,
        mode="plan",
    )
    assert "--dangerously-skip-permissions" not in main_plan.build_argv()

    triage = AgyPipeWorker(
        lane="triage",
        model=cfg.agy.triage_model,
        workspace_dir=triage_ws,
        settings_path=settings_path,
        socket_path=cfg.socket_path,
        home_dir=cfg.home_dir,
        pipe_cfg=cfg.agy,
        sandbox=False,
        mode="auto",
    )
    assert "--dangerously-skip-permissions" not in triage.build_argv()


def test_direct_chat_empty_response_surfaces_step_error(tmp_path: Path) -> None:
    empty_err_script = f"""#!{sys.executable}
import json, sys

conv_id = "conv-empty-err-1"
print(json.dumps({{"event": "init", "conversation_id": conv_id}}), flush=True)
for line in sys.stdin:
    if not line.strip():
        continue
    print(json.dumps({{
        "event": "step_update",
        "step_update": {{
            "conversation_id": conv_id,
            "step_index": 2,
            "state": "ERROR",
            "step_type": "tool",
            "tool_name": "run_command",
            "error": "permission check failed for unsandboxed command",
        }},
    }}), flush=True)
    print(json.dumps({{
        "event": "result",
        "result": {{
            "conversation_id": conv_id,
            "status": "SUCCESS",
            "response": "",
            "duration_seconds": 0.1,
            "num_turns": 1,
            "usage": {{"input_tokens": 100, "output_tokens": 0, "total_tokens": 100}},
        }},
    }}), flush=True)
"""

    async def _run() -> None:
        fake_bin = tmp_path / "fake_agy_empty"
        fake_bin.write_text(empty_err_script, encoding="utf-8")
        os.chmod(fake_bin, stat.S_IRWXU)

        cfg = PulseConfig(home_dir=tmp_path / "pulse")
        cfg.agy.binary = str(fake_bin)
        cfg.telegram.chat_id = "chat1"

        main_ws, _, settings_path = ensure_workspaces(cfg)
        store = PulseStore(cfg.db_path)
        tg = FakeTelegram(cfg.telegram, store=store, attachments_dir=main_ws / "inbox" / "attachments")
        main_pipe = AgyPipeWorker(
            lane="main",
            model=cfg.agy.main_model,
            workspace_dir=main_ws,
            settings_path=settings_path,
            socket_path=cfg.socket_path,
            home_dir=cfg.home_dir,
            pipe_cfg=cfg.agy,
        )
        router = EventRouter(cfg=cfg, store=store, telegram=tg, main_pipe=main_pipe, triage_pipe=None)
        await main_pipe.start()
        try:
            out = await router.handle_event(
                Event(
                    source="telegram",
                    kind="telegram.message",
                    title="msg",
                    body="지금 해봐",
                    trust=TrustLevel.TRUSTED,
                    priority=Priority.HIGH,
                    reply_chat_id="chat1",
                    bypass_triage=True,
                )
            )
            assert out is not None
            assert "응답 없이 중단" in out
            assert "permission check failed" in out
            assert len(tg.sent) == 1
        finally:
            await main_pipe.stop()
            store.close()

    asyncio.run(_run())


def test_triage_loads_workspace_memory_and_rotates_on_rule_change(tmp_path: Path) -> None:
    rule_aware_script = f"""#!{sys.executable}
import json, os, sys

conv_id = "conv-mem-triage"
lane = os.environ.get("AGY_PULSE_LANE", "main")
print(json.dumps({{"event": "init", "conversation_id": conv_id}}), flush=True)

turns = 0
for line in sys.stdin:
    if not line.strip():
        continue
    msg = json.loads(line)
    prompt = msg["message"]["content"]
    turns += 1

    if lane == "triage":
        mem_part = prompt.split("<user_memory>", 1)[1].split("</user_memory>", 1)[0] if "<user_memory>" in prompt else ""
        has_rule = "쉐어링크 출석" in mem_part
        if "쉐어링크 출석" in prompt.split("<untrusted_event", 1)[-1] and has_rule:
            resp = json.dumps({{
                "action": "escalate",
                "urgency": "low",
                "summary": "토스 쉐어링크 출석 알림",
                "brief": f"MEMORY.md 규칙 일치 -> dismiss 필요 (triage_pid={{os.getpid()}}, triage_turn={{turns}})",
            }}, ensure_ascii=False)
        else:
            resp = json.dumps({{
                "action": "drop",
                "urgency": "low",
                "summary": "일반 마케팅 알림",
                "reason": f"no rule (triage_pid={{os.getpid()}}, triage_turn={{turns}})",
            }}, ensure_ascii=False)
    else:
        resp = f"MAIN_HANDLED(turn={{turns}}): {{prompt}}"

    print(json.dumps({{
        "event": "result",
        "result": {{
            "conversation_id": conv_id,
            "status": "SUCCESS",
            "response": resp,
            "duration_seconds": 0.02,
            "num_turns": turns,
            "usage": {{"input_tokens": 100, "output_tokens": 20, "total_tokens": 120}},
        }},
    }}), flush=True)
"""

    async def _run() -> None:
        fake_bin = tmp_path / "fake_agy_rules"
        fake_bin.write_text(rule_aware_script, encoding="utf-8")
        os.chmod(fake_bin, stat.S_IRWXU)

        cfg = PulseConfig(home_dir=tmp_path / "pulse")
        cfg.agy.binary = str(fake_bin)
        cfg.telegram.chat_id = "chat1"

        main_ws, triage_ws, settings_path = ensure_workspaces(cfg)
        # Untouched initial templates are omitted from triage prompt
        assert load_triage_memory_text(main_ws) == ""
        ev_sample = Event(
            source="android",
            kind="android.notification.posted",
            title="📱 [토스] 출석하고 1원",
            body="지금 쉐어링크 출석하면 1원 받을 수 있어요.",
            trust=TrustLevel.UNTRUSTED,
        )
        assert "<user_memory>" not in format_triage_prompt(ev_sample, "Asia/Seoul", memory_text="")

        store = PulseStore(cfg.db_path)
        tg = FakeTelegram(cfg.telegram, store=store, attachments_dir=main_ws / "inbox" / "attachments")
        main_pipe = AgyPipeWorker(
            lane="main",
            model=cfg.agy.main_model,
            workspace_dir=main_ws,
            settings_path=settings_path,
            socket_path=cfg.socket_path,
            home_dir=cfg.home_dir,
            pipe_cfg=cfg.agy,
        )
        triage_pipe = AgyPipeWorker(
            lane="triage",
            model=cfg.agy.triage_model,
            workspace_dir=triage_ws,
            settings_path=settings_path,
            socket_path=cfg.socket_path,
            home_dir=cfg.home_dir,
            pipe_cfg=cfg.agy,
        )
        router = EventRouter(cfg=cfg, store=store, telegram=tg, main_pipe=main_pipe, triage_pipe=triage_pipe)
        await main_pipe.start()
        await triage_pipe.start()
        try:
            # 1. Without any user rule in MEMORY.md -> triage drops promotional notification
            out1 = await router.handle_event(ev_sample)
            assert out1 is None
            assert main_pipe.turns_in_session == 0
            assert triage_pipe.turns_in_session == 1
            triage_pid_before = triage_pipe.pid

            # 2. User adds auto-dismiss rule to MEMORY.md -> next event rotates triage pipe and escalates!
            (main_ws / "memory" / "MEMORY.md").write_text(
                "# Durable Memory\n\n- 토스(Toss)의 '쉐어링크 출석' 관련 알림은 자동 dismiss 처리한다.\n",
                encoding="utf-8",
            )
            mem_loaded = load_triage_memory_text(main_ws)
            assert "쉐어링크 출석" in mem_loaded
            assert "Active Threads" not in mem_loaded  # untouched ACTIVE.md template still omitted

            prompt_with_mem = format_triage_prompt(ev_sample, "Asia/Seoul", memory_text=mem_loaded)
            assert "<user_memory>" in prompt_with_mem
            assert prompt_with_mem.index("<user_memory>") < prompt_with_mem.index("<untrusted_event")

            out2 = await router.handle_event(
                Event(
                    source="android",
                    kind="android.notification.posted",
                    title="📱 [토스] 출석하고 1원",
                    body="지금 쉐어링크 출석하면 1원 받을 수 있어요.\nnotification_key: 0|viva.republica.toss|1|null|100",
                    trust=TrustLevel.UNTRUSTED,
                )
            )
            assert out2 is not None and "MAIN_HANDLED(turn=1)" in out2
            assert main_pipe.turns_in_session == 1
            # Triage rotated so turns_in_session reset and started a fresh process
            assert triage_pipe.turns_in_session == 1
            assert triage_pipe.pid != triage_pid_before
            triage_pid_after_add = triage_pipe.pid

            # 3. Rule removed -> triage rotates again and drops instead of keeping stale rule in history
            (main_ws / "memory" / "MEMORY.md").write_text("# Durable Memory\n\n- 일반 선호만 있음\n", encoding="utf-8")
            out3 = await router.handle_event(
                Event(
                    source="android",
                    kind="android.notification.posted",
                    title="📱 [토스] 출석하고 1원",
                    body="지금 쉐어링크 출석하면 1원 받을 수 있어요.",
                    trust=TrustLevel.UNTRUSTED,
                )
            )
            assert out3 is None
            assert main_pipe.turns_in_session == 1
            assert triage_pipe.turns_in_session == 1
            assert triage_pipe.pid != triage_pid_after_add
        finally:
            await main_pipe.stop()
            await triage_pipe.stop()
            store.close()

    asyncio.run(_run())


def test_router_delivers_proactive_to_android_when_telegram_fails(tmp_path: Path) -> None:
    from agy_pulse.telegram import TelegramError

    class FailingTelegram(TelegramClient):
        @property
        def is_configured(self) -> bool:
            return True

        async def send_message(self, text: str, *, chat_id: str | None = None, reply_to_message_id: int | None = None, reply_markup=None) -> int | None:
            raise TelegramError('Telegram HTTP 403 on sendMessage: {"ok":false,"error_code":403,"description":"Forbidden: bot was blocked by the user"}', status_code=403)

        async def send_chat_action(self, action: str = "typing", *, chat_id: str | None = None) -> None:
            return None

    class FakeAndroidSensor:
        def __init__(self) -> None:
            self.published: list[dict] = []

        async def publish_chat_message(self, **kwargs):
            self.published.append(kwargs)
            return kwargs

        async def send_typing(self, active: bool, label: str = "", *, device_id: str | None = None) -> None:
            return None

    async def _run() -> None:
        fake_bin = _make_fake_agy(tmp_path)
        cfg = PulseConfig(home_dir=tmp_path / "pulse")
        cfg.agy.binary = str(fake_bin)
        cfg.telegram.chat_id = "chat1"
        cfg.android.enabled = True
        cfg.android.push_proactive_to_android = True

        main_ws, triage_ws, settings_path = ensure_workspaces(cfg)
        store = PulseStore(cfg.db_path)
        tg = FailingTelegram(cfg.telegram, store=store, attachments_dir=main_ws / "inbox" / "attachments")
        android = FakeAndroidSensor()

        main_pipe = AgyPipeWorker(
            lane="main",
            model=cfg.agy.main_model,
            workspace_dir=main_ws,
            settings_path=settings_path,
            socket_path=cfg.socket_path,
            home_dir=cfg.home_dir,
            pipe_cfg=cfg.agy,
        )
        triage_pipe = AgyPipeWorker(
            lane="triage",
            model=cfg.agy.triage_model,
            workspace_dir=triage_ws,
            settings_path=settings_path,
            socket_path=cfg.socket_path,
            home_dir=cfg.home_dir,
            pipe_cfg=cfg.agy,
        )
        router = EventRouter(
            cfg=cfg,
            store=store,
            telegram=tg,
            main_pipe=main_pipe,
            triage_pipe=triage_pipe,
            android_sensor=android,  # type: ignore[arg-type]
        )

        await main_pipe.start()
        await triage_pipe.start()
        try:
            # 1. schedule.main
            out_main = await router.handle_event(
                Event(
                    source="schedule",
                    kind="schedule.main",
                    title="agy-usage-watch",
                    body="Check quota",
                    trust=TrustLevel.TRUSTED,
                    bypass_triage=True,
                )
            )
            assert out_main and "MAIN_REPLY" in out_main

            # 2. schedule.notify
            out_notify = await router.handle_event(
                Event(
                    source="schedule",
                    kind="schedule.notify",
                    title="물 마시기",
                    body="한 잔",
                    trust=TrustLevel.TRUSTED,
                    bypass_triage=True,
                )
            )
            assert out_notify and "물 마시기" in out_notify

            # 3. TriageAction.NOTIFY
            out_triage = await router.handle_event(
                Event(
                    source="email",
                    kind="email.received",
                    title="결제",
                    body="RECEIPT 15000원",
                    trust=TrustLevel.UNTRUSTED,
                )
            )
            assert out_triage and "카드 결제 15,000원" in out_triage

            # 4. Digest briefing
            store.add_digest_item("webhook", "webhook.analytics", "통계", "주간 리포트", urgency="low")
            out_digest = await router.run_digest_briefing(reply_chat_id="chat1")
            assert out_digest and "MAIN_REPLY" in out_digest

            assert len(android.published) == 4
            assert all(item["is_proactive"] is True for item in android.published)
            assert [(item["source"], item["kind"]) for item in android.published] == [
                ("schedule", "schedule.main"),
                ("schedule", "schedule.notify"),
                ("email", "email.received"),
                ("schedule", "schedule.digest"),
            ]

            audits = store.recent_audits(limit=30)
            tg_errors = [a for a in audits if a["category"] == "telegram.send_error"]
            assert len(tg_errors) == 4
            assert all("403" in a["summary"] for a in tg_errors)
        finally:
            await main_pipe.stop()
            await triage_pipe.stop()
            store.close()

    asyncio.run(_run())


def test_quiet_hours_digest_vs_silent_mode_and_kv_persistence(tmp_path: Path, monkeypatch) -> None:
    class RecordingTelegram(TelegramClient):
        def __init__(self, cfg, store, attachments_dir) -> None:
            super().__init__(cfg, store=store, attachments_dir=attachments_dir)
            self.sent: list[dict] = []

        @property
        def is_configured(self) -> bool:
            return True

        async def send_message(
            self,
            text: str,
            *,
            chat_id: str | None = None,
            reply_to_message_id: int | None = None,
            reply_markup=None,
            disable_notification: bool = False,
        ) -> int | None:
            self.sent.append({"chat_id": chat_id, "text": text, "disable_notification": disable_notification})
            return len(self.sent)

        async def send_chat_action(self, action: str = "typing", *, chat_id: str | None = None) -> None:
            return None

    class FakeAndroidSensor:
        def __init__(self) -> None:
            self.published: list[dict] = []

        async def publish_chat_message(self, **kwargs):
            self.published.append(kwargs)
            return kwargs

        async def send_typing(self, active: bool, label: str = "", *, device_id: str | None = None) -> None:
            return None

    async def _run() -> None:
        monkeypatch.setattr("agy_pulse.router.is_quiet_hours", lambda cfg, now=None: bool(cfg.router.quiet_hours_enabled))

        fake_bin = _make_fake_agy(tmp_path)
        cfg = PulseConfig(home_dir=tmp_path / "pulse")
        cfg.agy.binary = str(fake_bin)
        cfg.telegram.chat_id = "chat1"
        cfg.android.enabled = True
        cfg.android.push_proactive_to_android = True
        cfg.router.quiet_hours_enabled = True
        cfg.router.quiet_hours_start = "23:30"
        cfg.router.quiet_hours_end = "07:30"
        cfg.router.quiet_hours_mode = "digest"

        main_ws, triage_ws, settings_path = ensure_workspaces(cfg)
        store = PulseStore(cfg.db_path)
        tg = RecordingTelegram(cfg.telegram, store=store, attachments_dir=main_ws / "inbox" / "attachments")
        android = FakeAndroidSensor()

        main_pipe = AgyPipeWorker(
            lane="main",
            model=cfg.agy.main_model,
            workspace_dir=main_ws,
            settings_path=settings_path,
            socket_path=cfg.socket_path,
            home_dir=cfg.home_dir,
            pipe_cfg=cfg.agy,
        )
        triage_pipe = AgyPipeWorker(
            lane="triage",
            model=cfg.agy.triage_model,
            workspace_dir=triage_ws,
            settings_path=settings_path,
            socket_path=cfg.socket_path,
            home_dir=cfg.home_dir,
            pipe_cfg=cfg.agy,
        )
        router = EventRouter(
            cfg=cfg,
            store=store,
            telegram=tg,
            main_pipe=main_pipe,
            triage_pipe=triage_pipe,
            android_sensor=android,  # type: ignore[arg-type]
        )

        await main_pipe.start()
        await triage_pipe.start()
        try:
            # 1. Digest mode buffers schedule.notify, triage notify, and escalated main replies
            assert (
                await router.handle_event(
                    Event(source="schedule", kind="schedule.notify", title="약 먹기", body="비타민", trust=TrustLevel.TRUSTED, bypass_triage=True)
                )
                is None
            )
            assert (
                await router.handle_event(
                    Event(source="email", kind="email.received", title="결제", body="RECEIPT 9900원", trust=TrustLevel.UNTRUSTED)
                )
                is None
            )
            assert (
                await router.handle_event(
                    Event(source="email", kind="email.received", title="장애", body="500 spike", trust=TrustLevel.UNTRUSTED)
                )
                is None
            )
            assert store.count_unflushed_digest() == 3
            assert len(tg.sent) == 0
            assert len(android.published) == 0

            # 2. Switch to silent mode -> persists in KV and delivers silently without buffering
            updated = router.update_quiet_hours(enabled=True, start="22:00", end="06:45", mode="silent", actor="test")
            assert updated["mode"] == "silent"
            assert updated["start"] == "22:00"
            assert updated["end"] == "06:45"

            out_sched = await router.handle_event(
                Event(source="schedule", kind="schedule.notify", title="알람", body="테스트", trust=TrustLevel.TRUSTED, bypass_triage=True)
            )
            out_triage = await router.handle_event(
                Event(source="email", kind="email.received", title="영수증", body="RECEIPT 12000원", trust=TrustLevel.UNTRUSTED)
            )
            out_main = await router.handle_event(
                Event(source="email", kind="email.received", title="3GPP 삭제", body="3GPP deleted", trust=TrustLevel.UNTRUSTED)
            )
            assert out_sched and out_triage and out_main
            assert store.count_unflushed_digest() == 3  # no new digest items buffered
            assert len(tg.sent) == 3
            assert all(item["disable_notification"] is True for item in tg.sent)
            assert len(android.published) == 3
            assert all(item["silent"] is True for item in android.published)

            # 3. Direct Android chat reply is never silenced even during quiet hours
            out_chat = await router.handle_event(
                Event(
                    source="android_chat",
                    kind="android_chat.message",
                    title="채팅",
                    body="지금 몇 시야?",
                    trust=TrustLevel.TRUSTED,
                    priority=Priority.HIGH,
                    reply_device_id="dev-1",
                    bypass_triage=True,
                )
            )
            assert out_chat
            assert android.published[-1].get("silent", False) is False

            # 4. Reloading EventRouter from a fresh PulseConfig restores persisted quiet hours from KV
            cfg_reloaded = PulseConfig(home_dir=tmp_path / "pulse")
            cfg_reloaded.router.quiet_hours_enabled = False
            cfg_reloaded.router.quiet_hours_start = "23:00"
            cfg_reloaded.router.quiet_hours_end = "07:30"
            cfg_reloaded.router.quiet_hours_mode = "digest"
            router2 = EventRouter(
                cfg=cfg_reloaded,
                store=store,
                telegram=tg,
                main_pipe=main_pipe,
                triage_pipe=triage_pipe,
            )
            qh2 = router2.quiet_hours_dict()
            assert qh2["enabled"] is True
            assert qh2["start"] == "22:00"
            assert qh2["end"] == "06:45"
            assert qh2["mode"] == "silent"
        finally:
            await main_pipe.stop()
            await triage_pipe.stop()
            store.close()

    asyncio.run(_run())


def test_agy_pipe_cancel_active_turn_preserves_conversation_and_avoids_error(tmp_path: Path) -> None:
    hangable_script = f"""#!{sys.executable}
import json, os, sys, time

conv_id = "conv-keep-123"
args = sys.argv[1:]
for i, a in enumerate(args):
    if a == "--conversation" and i + 1 < len(args):
        conv_id = args[i + 1]

print(json.dumps({{"event": "init", "conversation_id": conv_id}}), flush=True)

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    prompt = msg["message"]["content"]
    if "HANG_ME" in prompt:
        print(json.dumps({{
            "event": "step_update",
            "step_update": {{
                "conversation_id": conv_id,
                "step_index": 1,
                "state": "ACTIVE",
                "step_type": "agent_response",
                "text_delta": "생각하는 중...",
            }},
        }}), flush=True)
        time.sleep(30)
        continue
    print(json.dumps({{
        "event": "result",
        "result": {{
            "conversation_id": conv_id,
            "status": "SUCCESS",
            "response": f"RESUMED({{conv_id}}): {{prompt.splitlines()[-1]}}",
            "duration_seconds": 0.02,
            "num_turns": 1,
            "usage": {{"input_tokens": 50, "output_tokens": 10, "total_tokens": 60}},
        }},
    }}), flush=True)
"""

    async def _run() -> None:
        fake_bin = tmp_path / "fake_agy_hang"
        fake_bin.write_text(hangable_script, encoding="utf-8")
        os.chmod(fake_bin, stat.S_IRWXU)

        cfg = PulseConfig(home_dir=tmp_path / "pulse")
        cfg.agy.binary = str(fake_bin)
        cfg.telegram.chat_id = "chat1"

        main_ws, _, settings_path = ensure_workspaces(cfg)
        store = PulseStore(cfg.db_path)
        tg = FakeTelegram(cfg.telegram, store=store, attachments_dir=main_ws / "inbox" / "attachments")
        main_pipe = AgyPipeWorker(
            lane="main",
            model=cfg.agy.main_model,
            workspace_dir=main_ws,
            settings_path=settings_path,
            socket_path=cfg.socket_path,
            home_dir=cfg.home_dir,
            pipe_cfg=cfg.agy,
        )
        router = EventRouter(cfg=cfg, store=store, telegram=tg, main_pipe=main_pipe, triage_pipe=None)

        await main_pipe.start()
        try:
            idle_pid = main_pipe.pid
            assert idle_pid is not None
            # Idle cancel is a no-op and preserves the warm subprocess
            assert await main_pipe.cancel_active_turn() is False
            assert main_pipe.pid == idle_pid

            # Cancel during turn 0 (before first turn ever finishes):
            # must NOT crash, must NOT wipe conversation_id, must NOT retry, must NOT send error msg
            ev_hang = Event(
                source="telegram",
                kind="telegram.message",
                title="msg",
                body="HANG_ME",
                trust=TrustLevel.TRUSTED,
                priority=Priority.HIGH,
                reply_chat_id="chat1",
                bypass_triage=True,
            )
            turn_task = asyncio.create_task(router.handle_event(ev_hang))
            for _ in range(100):
                if main_pipe.conversation_id == "conv-keep-123" and main_pipe.active_turn is not None:
                    break
                await asyncio.sleep(0.02)
            assert main_pipe.conversation_id == "conv-keep-123"

            assert await main_pipe.cancel_active_turn() is True
            out_cancelled = await asyncio.wait_for(turn_task, timeout=5.0)
            assert out_cancelled is None
            assert tg.sent == []  # No bogus "Agy 메인 파이프 오류" message
            assert main_pipe.conversation_id == "conv-keep-123"
            assert main_pipe.turns_in_session == 0

            audits = store.recent_audits(limit=10)
            assert any(a["category"] == "main.cancelled" for a in audits)

            # Next turn cleanly respawns and resumes the preserved conversation_id
            out_next = await router.handle_event(
                Event(
                    source="telegram",
                    kind="telegram.message",
                    title="msg",
                    body="이어서 대답해줘",
                    trust=TrustLevel.TRUSTED,
                    priority=Priority.HIGH,
                    reply_chat_id="chat1",
                    bypass_triage=True,
                )
            )
            assert out_next == "RESUMED(conv-keep-123): 이어서 대답해줘"
            assert main_pipe.turns_in_session == 1
        finally:
            await main_pipe.stop()
            store.close()

    asyncio.run(_run())
