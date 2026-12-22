"""Tests for Telegram commands, ProcessLock, launchd plist, and CLI subcommands."""

from __future__ import annotations

import asyncio
from pathlib import Path
import pytest

from agy_pulse.cli import main as cli_main
from agy_pulse.config import PulseConfig
from agy_pulse.daemon import PulseDaemon
from agy_pulse.env import ProcessLock
from agy_pulse.service import build_plist
from agy_pulse.telegram import _split_chunks


def test_split_chunks_respects_limit() -> None:
    text = ("가나다라마바사아자차\n" * 600).strip()
    chunks = _split_chunks(text, limit=500)
    assert len(chunks) > 1
    assert all(len(c) <= 500 for c in chunks)


def test_process_lock_prevents_duplicates(tmp_path: Path) -> None:
    lock_path = tmp_path / "pulse.lock"
    l1 = ProcessLock(lock_path)
    l2 = ProcessLock(lock_path)
    l1.acquire()
    try:
        with pytest.raises(RuntimeError):
            l2.acquire()
    finally:
        l1.release()
    # Acquirable again after release
    with l2:
        assert lock_path.exists()


def test_daemon_telegram_remote_commands(tmp_path: Path) -> None:
    async def _run() -> None:
        cfg = PulseConfig(home_dir=tmp_path / "pulse")
        cfg.telegram.enabled = False
        daemon = PulseDaemon(cfg)
        try:
            r_status = await daemon.handle_telegram_command("c1", "/status", "")
            assert r_status and "agy-pulse 상태" in r_status

            r_stop = await daemon.handle_telegram_command("c1", "/stop", "")
            assert r_stop and daemon.is_kill_switch() is True

            r_resume = await daemon.handle_telegram_command("c1", "/resume", "")
            assert r_resume and daemon.is_kill_switch() is False

            r_tri_off = await daemon.handle_telegram_command("c1", "/triage", "off")
            assert r_tri_off and daemon.router.triage_enabled is False

            r_tri_on = await daemon.handle_telegram_command("c1", "/triage", "on")
            assert r_tri_on and daemon.router.triage_enabled is True

            r_quiet_show = await daemon.handle_telegram_command("c1", "/quiet", "")
            assert r_quiet_show and "방해 금지 시간" in r_quiet_show

            r_quiet_set = await daemon.handle_telegram_command("c1", "/quiet", "on 23:15-07:00 silent")
            assert r_quiet_set and "23:15 ~ 07:00" in r_quiet_set and "무음 기록" in r_quiet_set
            qh = daemon.router.quiet_hours_dict()
            assert qh["enabled"] is True and qh["start"] == "23:15" and qh["end"] == "07:00" and qh["mode"] == "silent"

            r_quiet_off = await daemon.handle_telegram_command("c1", "/quiet", "off digest")
            assert r_quiet_off and "OFF" in r_quiet_off and "버퍼 보류" in r_quiet_off
            assert daemon.router.quiet_hours_dict()["enabled"] is False
            assert daemon.router.quiet_hours_dict()["mode"] == "digest"

            r_quiet_bad = await daemon.handle_telegram_command("c1", "/quiet", "99:99-07:00")
            assert r_quiet_bad and "오류" in r_quiet_bad

            r_unknown = await daemon.handle_telegram_command("c1", "/unknown_cmd", "")
            assert r_unknown is None
        finally:
            daemon.store.close()

    asyncio.run(_run())


def test_launchd_plist_and_cli_init_schedule(tmp_path: Path) -> None:
    home = tmp_path / "pulse"
    assert cli_main(["--home", str(home), "init"]) == 0
    assert (home / "config.toml").is_file()
    assert (home / ".env").is_file()
    assert (home / "workspace" / ".agents" / "hooks.json").is_file()
    assert (home / "workspace" / "AGENTS.md").is_file()

    assert cli_main(["--home", str(home), "schedule", "add", "--in", "30m", "--name", "물마시기", "물 한 잔 마시기"]) == 0
    assert cli_main(["--home", str(home), "schedule", "list"]) == 0
    assert cli_main(["--home", str(home), "status"]) == 0

    plist = build_plist(PulseConfig(home_dir=home))
    assert plist["Label"] == "com.agy-pulse.daemon"
    assert plist["KeepAlive"] is True
    assert "AGY_PULSE_HOME" in plist["EnvironmentVariables"]


def test_telegram_always_allow_card_callback_and_cli_allowlist(tmp_path: Path, monkeypatch) -> None:
    from agy_pulse.types import ApprovalRequest, TrustLevel

    async def _run() -> None:
        cfg = PulseConfig(home_dir=tmp_path / "pulse")
        cfg.telegram.enabled = True
        cfg.telegram.chat_id = "1001"
        cfg.telegram.allowed_users = ["42"]
        monkeypatch.setenv(cfg.telegram.token_env, "123456:fake-bot-token")

        daemon = PulseDaemon(cfg)
        sent_payloads: list[tuple[str, dict]] = []

        async def _fake_api(method: str, payload: dict | None = None, **kwargs):
            sent_payloads.append((method, dict(payload or {})))
            if method == "sendMessage":
                return {"message_id": len(sent_payloads)}
            return True

        monkeypatch.setattr(daemon.telegram, "api_call", _fake_api)

        try:
            # Card WITH can_always_allow includes 2nd keyboard row and request_reason line
            req_allowable = ApprovalRequest(
                id="apr_tg1",
                lane="main",
                tool_name="run_command",
                tool_args={"CommandLine": "git commit -m 'hi'"},
                summary="run_command: git commit -m 'hi'",
                reason="읽기 전용 허용 목록 외 셸 명령",
                request_reason="변경된 설정 파일 커밋",
                turn_source="telegram",
                turn_trust=TrustLevel.TRUSTED,
                allow_rule_type="shell_prefix",
                allow_rule_pattern="git commit",
                allow_rule_trust_scope="trusted",
                allow_rule_label="셸 명령 (git commit)",
            )
            await daemon.telegram.send_approval_card(req_allowable)
            _, payload1 = sent_payloads[-1]
            kb1 = payload1["reply_markup"]["inline_keyboard"]
            assert len(kb1) == 2
            assert kb1[1][0]["callback_data"] == "apr:apr_tg1:always"
            assert "• 요청 이유: 변경된 설정 파일 커밋" in payload1["text"]
            assert "항상 허용 시: 셸 명령 (git commit)" in payload1["text"]

            # Card WITHOUT can_always_allow or request_reason has only Approve / Reject row and omits request_reason bullet
            req_unsafe = ApprovalRequest(
                id="apr_tg2",
                lane="main",
                tool_name="run_command",
                tool_args={"CommandLine": "rm -rf /tmp/x"},
                summary="run_command: rm -rf /tmp/x",
                reason="outside allowlist",
                turn_source="telegram",
                turn_trust=TrustLevel.TRUSTED,
            )
            await daemon.telegram.send_approval_card(req_unsafe)
            _, payload2 = sent_payloads[-1]
            kb2 = payload2["reply_markup"]["inline_keyboard"]
            assert len(kb2) == 1
            assert "• 요청 이유:" not in payload2["text"]

            # Callback `apr:<id>:always` passes always=True to callback handler
            captured: list[tuple[str, bool, str, bool]] = []

            async def _fake_cb(req_id: str, approved: bool, actor: str, always: bool = False) -> str:
                captured.append((req_id, approved, actor, always))
                return "ok"

            await daemon.telegram._handle_callback(
                {"id": "cb_1", "from": {"id": 42}, "data": "apr:apr_tg1:always"},
                _fake_cb,
            )
            assert captured == [("apr_tg1", True, "telegram:42", True)]

            # CLI allowlist list/rm/clear
            rule = daemon.store.add_allowlist_rule(
                rule_type="shell_prefix",
                pattern="git commit",
                trust_scope="trusted",
                label="셸 명령 (git commit)",
                created_by="telegram:42",
            )
            assert cli_main(["--home", str(cfg.home_dir), "allowlist", "list"]) == 0
            assert cli_main(["--home", str(cfg.home_dir), "allowlist", "rm", rule.id]) == 0
            assert daemon.store.list_allowlist_rules() == []
            daemon.store.add_allowlist_rule(
                rule_type="android_action",
                pattern="ui.tap",
                trust_scope="trusted",
                label="안드로이드 ui.tap",
            )
            assert cli_main(["--home", str(cfg.home_dir), "allowlist", "clear"]) == 0
            assert daemon.store.list_allowlist_rules() == []
        finally:
            daemon.store.close()

    asyncio.run(_run())


def test_android_typing_cleared_after_non_android_approval_and_multi_device(tmp_path: Path, monkeypatch) -> None:
    from agy_pulse.types import ActiveTurnContext, ApprovalRequest, TrustLevel

    async def _run() -> None:
        cfg = PulseConfig(home_dir=tmp_path / "pulse")
        cfg.telegram.enabled = False
        cfg.android.enabled = True
        daemon = PulseDaemon(cfg)

        typing_calls: list[tuple[bool, str, str | None]] = []
        resolved_cards: list[tuple[str, bool, str]] = []

        async def _fake_send_typing(active: bool, label: str = "", *, device_id: str | None = None) -> None:
            typing_calls.append((active, label, device_id))

        async def _fake_broadcast_req(req: ApprovalRequest) -> None:
            pass

        async def _fake_broadcast_res(req: ApprovalRequest, approved: bool, reason: str) -> None:
            resolved_cards.append((req.id, approved, reason))

        monkeypatch.setattr(daemon.android_sensor, "send_typing", _fake_send_typing)
        monkeypatch.setattr(daemon.android_sensor, "broadcast_approval_request", _fake_broadcast_req)
        monkeypatch.setattr(daemon.android_sensor, "broadcast_approval_resolved", _fake_broadcast_res)

        def _make_req(req_id: str, source: str) -> ApprovalRequest:
            return ApprovalRequest(
                id=req_id,
                lane="main",
                tool_name="run_command",
                tool_args={"CommandLine": "agy usage"},
                summary="run_command: agy usage",
                reason="requires approval",
                turn_source=source,
                turn_trust=TrustLevel.TRUSTED,
            )

        try:
            # 1) Telegram turn: request shows waiting indicator, resolution clears it.
            daemon.main_pipe.active_turn = ActiveTurnContext(
                lane="main",
                turn_id="t_tg",
                source="telegram",
                kind="telegram.message",
                trust=TrustLevel.TRUSTED,
                summary="tg msg",
                reply_chat_id="1001",
            )
            req_tg = _make_req("apr_tg_1", "telegram")
            await daemon._on_approval_request(req_tg)
            assert typing_calls[-1] == (True, "도구 승인 대기 중…", None)

            await daemon._on_approval_resolved(req_tg, True, "승인 (telegram:1)")
            assert typing_calls[-1] == (False, "", None)

            # 2) Concurrent pending approvals: stays waiting until the last pending one resolves.
            req_extra = _make_req("apr_tg_2", "telegram")
            loop = asyncio.get_running_loop()
            daemon.hook_server._pending[req_extra.id] = (req_extra, loop.create_future())
            typing_calls.clear()
            await daemon._on_approval_resolved(req_tg, True, "승인")
            assert typing_calls[-1] == (True, "도구 승인 대기 중…", None)

            daemon.hook_server._pending.pop(req_extra.id, None)
            await daemon._on_approval_resolved(req_extra, True, "승인")
            assert typing_calls[-1] == (False, "", None)

            # 3) Android turn with 2 connected devices: restores thinking only on originating device and clears peer.
            monkeypatch.setattr(
                daemon.android_sensor,
                "connected_devices_summary",
                lambda: [{"device_id": "dev-a"}, {"device_id": "dev-b"}],
            )
            daemon.main_pipe.active_turn = ActiveTurnContext(
                lane="main",
                turn_id="t_and",
                source="android_chat",
                kind="android_chat.message",
                trust=TrustLevel.TRUSTED,
                summary="android msg",
                reply_device_id="dev-a",
            )
            typing_calls.clear()
            req_and = _make_req("apr_and_1", "android_chat")
            await daemon._on_approval_resolved(req_and, True, "승인")
            assert (True, "생각 중…", "dev-a") in typing_calls
            assert (False, "", "dev-b") in typing_calls

            # 4) /cancel rejects any pending approvals, notifies android_chat turn, and clears typing indicator.
            published_notices: list[dict] = []

            async def _fake_publish(**kwargs):
                published_notices.append(kwargs)
                return kwargs

            monkeypatch.setattr(daemon.android_sensor, "publish_chat_message", _fake_publish)

            fut = loop.create_future()
            req_cancel = _make_req("apr_cancel_1", "telegram")
            daemon.hook_server._pending[req_cancel.id] = (req_cancel, fut)
            typing_calls.clear()
            reply = await daemon.handle_telegram_command("1001", "/cancel", "")
            assert reply and "중단" in reply
            assert fut.done() and fut.result()[0] is False
            assert typing_calls[-1] == (False, "", None)
            assert any(p.get("kind") == "chat.cancelled" for p in published_notices)

            # 5) /cancel when idle reports no active turn and still clears typing indicator.
            daemon.main_pipe.active_turn = None
            typing_calls.clear()
            reply_idle = await daemon.handle_telegram_command("1001", "/cancel", "")
            assert reply_idle and "실행 중인 메인 턴이 없습니다" in reply_idle
            assert typing_calls[-1] == (False, "", None)
        finally:
            daemon.store.close()

    asyncio.run(_run())


def test_telegram_api_call_does_not_retry_permanent_4xx_but_retries_transient(tmp_path: Path, monkeypatch) -> None:
    from agy_pulse.store import PulseStore
    from agy_pulse.telegram import TelegramClient, TelegramError

    async def _run() -> None:
        cfg = PulseConfig(home_dir=tmp_path / "pulse")
        cfg.telegram.enabled = True
        store = PulseStore(cfg.db_path)
        client = TelegramClient(cfg.telegram, store=store, attachments_dir=tmp_path / "att")

        async def _no_sleep(_delay: float) -> None:
            return None

        monkeypatch.setattr("agy_pulse.telegram.asyncio.sleep", _no_sleep)

        try:
            # 1. Permanent 403 -> invoked once (no retry)
            calls_403 = 0

            def _sync_403(method, payload, timeout):
                nonlocal calls_403
                calls_403 += 1
                raise TelegramError("Forbidden", status_code=403)

            monkeypatch.setattr(client, "_call_sync", _sync_403)
            with pytest.raises(TelegramError) as exc_info:
                await client.api_call("sendMessage", {"chat_id": "1", "text": "hi"}, retries=3)
            assert exc_info.value.is_permanent is True
            assert calls_403 == 1

            # 2. Retryable 429 -> retried up to `retries`
            calls_429 = 0

            def _sync_429(method, payload, timeout):
                nonlocal calls_429
                calls_429 += 1
                raise TelegramError("Too Many Requests", status_code=429)

            monkeypatch.setattr(client, "_call_sync", _sync_429)
            with pytest.raises(TelegramError) as exc_info:
                await client.api_call("sendMessage", {"chat_id": "1", "text": "hi"}, retries=3)
            assert exc_info.value.is_permanent is False
            assert calls_429 == 3

            # 3. Network/unknown error (status_code=None) -> retried up to `retries`
            calls_net = 0

            def _sync_net(method, payload, timeout):
                nonlocal calls_net
                calls_net += 1
                raise TelegramError("URLError", status_code=None)

            monkeypatch.setattr(client, "_call_sync", _sync_net)
            with pytest.raises(TelegramError) as exc_info:
                await client.api_call("sendMessage", {"chat_id": "1", "text": "hi"}, retries=3)
            assert exc_info.value.is_permanent is False
            assert calls_net == 3
        finally:
            store.close()

    asyncio.run(_run())
