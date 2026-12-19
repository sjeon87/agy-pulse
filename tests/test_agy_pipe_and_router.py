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
from agy_pulse.router import EventRouter, is_quiet_hours, parse_triage_result
from agy_pulse.store import PulseStore
from agy_pulse.telegram import TelegramClient
from agy_pulse.types import ActiveTurnContext, Event, Priority, TriageAction, TrustLevel
from agy_pulse.workspace import ensure_workspaces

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
