"""Tests for WebSocket server, AndroidSensor, local IPC bridge, CLI, Policy, and Daemon integration."""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from urllib import request as urlrequest

import pytest

from agy_pulse.cli import main as cli_main
from agy_pulse.config import AndroidSensorConfig, PolicyConfig, PulseConfig, load_config
from agy_pulse.daemon import PulseDaemon
from agy_pulse.doctor import run_doctor
from agy_pulse.policy import PolicyEngine
from agy_pulse.router import EventRouter
from agy_pulse.security import parse_safe_single_command
from agy_pulse.sensors.android import (
    PROTOCOL_VERSION,
    AndroidCommandError,
    AndroidSensor,
    call_android_ipc,
)
from agy_pulse.store import PulseStore
from agy_pulse.telegram import TelegramClient
from agy_pulse.types import ActiveTurnContext, Event, Priority, TrustLevel, TurnResult
from agy_pulse.ws_server import OP_CONT, OP_TEXT, WebSocketError, compute_ws_accept, connect_websocket, encode_ws_frame


def _hello_payload(device_id: str = "s25u-1", device_name: str = "Galaxy S25 Ultra") -> dict:
    return {
        "v": PROTOCOL_VERSION,
        "type": "hello",
        "device_id": device_id,
        "device_name": device_name,
        "model": "SM-S938N",
        "android_version": "15",
        "sdk_int": 35,
        "app_version": "0.1.0",
        "sensors": ["notification", "device_state"],
        "capabilities": [
            {"name": "device.status", "kind": "read", "description": "Read device status", "params_schema": {}},
            {"name": "notifications.list", "kind": "read", "description": "List active notifications", "params_schema": {}},
            {"name": "notification.reply", "kind": "action", "description": "Reply to notification", "params_schema": {"key": "string", "text": "string"}},
            {"name": "notification.dismiss", "kind": "action", "description": "Dismiss notification", "params_schema": {"key": "string"}},
        ],
    }


def test_rfc6455_accept_key_vector() -> None:
    # Official RFC 6455 Section 1.3 test vector
    assert compute_ws_accept("dGhlIHNhbXBsZSBub25jZQ==") == "s3pPLMBiTxaQ9kYGzzhZRbK+xOo="


def test_android_sensor_ws_events_filter_dedupe_and_context(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("TEST_ANDROID_TOKEN", "android-secret-token-123456")

    async def _run() -> None:
        store = PulseStore(tmp_path / "pulse.db")
        cfg = AndroidSensorConfig(
            enabled=True,
            host="127.0.0.1",
            port=0,
            token_env="TEST_ANDROID_TOKEN",
            require_auth=True,
            vip_packages=["com.kakao.talk"],
            ignore_packages=["com.android.systemui"],
            ignore_ongoing=True,
            ignore_group_summary=True,
        )
        sensor = AndroidSensor(cfg, store, socket_path=PulseConfig(home_dir=tmp_path).android_socket_path)
        emitted: list[Event] = []

        async def _emit(ev: Event) -> None:
            emitted.append(ev)

        await sensor.start(_emit)
        try:
            # 1. /healthz
            def _health() -> tuple[int, dict]:
                with urlrequest.urlopen(f"http://127.0.0.1:{sensor.bound_port}/healthz", timeout=5) as r:
                    return r.status, json.loads(r.read())

            st, health = await asyncio.to_thread(_health)
            assert st == 200
            assert health["ok"] is True
            assert health["protocol_version"] == PROTOCOL_VERSION
            assert health["connected_devices"] == 0

            # 2. Unauthorized WS upgrade rejected with 401
            with pytest.raises(WebSocketError, match="401"):
                await connect_websocket("127.0.0.1", sensor.bound_port, "/ws")

            # 3. Authorized WS connection + hello handshake
            ws = await connect_websocket(
                "127.0.0.1",
                sensor.bound_port,
                "/ws",
                headers={"Authorization": "Bearer android-secret-token-123456"},
            )
            try:
                await ws.send_json(_hello_payload())
                ack = await ws.recv_json(timeout=5.0)
                assert ack["type"] == "hello_ack"
                assert ack["protocol_version"] == PROTOCOL_VERSION
                assert len(sensor.connected_devices) == 1

                # 4. Context update does NOT emit an Event
                await ws.send_json(
                    {
                        "v": 1,
                        "type": "context",
                        "device_id": "s25u-1",
                        "timestamp_ms": 1797660000000,
                        "data": {"battery_pct": 82, "is_charging": True, "network_type": "wifi"},
                    }
                )
                await ws.send_json({"v": 1, "type": "ping", "ts_ms": 12345})
                pong = await ws.recv_json(timeout=5.0)
                assert pong["type"] == "pong" and pong["ts_ms"] == 12345
                assert sensor.connected_devices[0].context["battery_pct"] == 82
                assert len(emitted) == 0

                # 5. VIP messaging notification -> accepted, Priority.HIGH, messages formatted
                notif_msg = {
                    "v": 1,
                    "type": "event",
                    "event_id": "evt_1",
                    "device_id": "s25u-1",
                    "timestamp_ms": 1797660001000,
                    "kind": "notification.posted",
                    "dedupe_key": "kakao-msg-1",
                    "priority": "normal",
                    "data": {
                        "key": "0|com.kakao.talk|99|null|10001",
                        "package_name": "com.kakao.talk",
                        "app_name": "카카오톡",
                        "title": "홍길동",
                        "conversation_title": "개발팀",
                        "text": "저녁 7시 가능하세요?",
                        "messages": [
                            {"sender": "홍길동", "text": "저녁 7시 가능하세요?", "timestamp_ms": 1797660001000}
                        ],
                        "is_ongoing": False,
                        "is_group_summary": False,
                        "can_reply": True,
                        "reply_action_title": "답장",
                        "actions": ["답장", "읽음 표시"],
                    },
                }
                await ws.send_json(notif_msg)
                ev_ack = await ws.recv_json(timeout=5.0)
                assert ev_ack == {"v": 1, "type": "event_ack", "event_id": "evt_1", "status": "accepted"}
                assert len(emitted) == 1
                assert emitted[0].source == "android"
                assert emitted[0].kind == "android.notification.posted"
                assert emitted[0].priority == Priority.HIGH
                assert emitted[0].trust == TrustLevel.UNTRUSTED
                assert "notification_key: 0|com.kakao.talk|99|null|10001" in emitted[0].body
                assert "빠른 답장 가능: 예" in emitted[0].body

                # 6. Offline replay with same dedupe_key -> status=duplicate, not re-emitted
                await ws.send_json({**notif_msg, "event_id": "evt_1_replay"})
                dup_ack = await ws.recv_json(timeout=5.0)
                assert dup_ack["status"] == "duplicate"
                assert len(emitted) == 1

                # 7. Ignored package & ongoing notification -> status=filtered
                await ws.send_json(
                    {
                        "v": 1,
                        "type": "event",
                        "event_id": "evt_sys",
                        "kind": "notification.posted",
                        "dedupe_key": "sys-1",
                        "data": {"package_name": "com.android.systemui", "title": "USB 충전"},
                    }
                )
                filt_ack = await ws.recv_json(timeout=5.0)
                assert filt_ack["status"] == "filtered"
                assert len(emitted) == 1

                # 8. Fragmented large (>125 byte) WebSocket frame works cleanly
                big_text = "안녕하세요! " * 60
                frag_payload = json.dumps(
                    {
                        "v": 1,
                        "type": "event",
                        "event_id": "evt_frag",
                        "kind": "device.battery",
                        "dedupe_key": "batt-low-15",
                        "priority": "high",
                        "data": {"title": "배터리 부족 (15%)", "summary": big_text},
                    },
                    ensure_ascii=False,
                ).encode("utf-8")
                mid = len(frag_payload) // 2
                # Build 2 masked frames manually: FIN=0 OP_TEXT, then FIN=1 OP_CONT
                f1 = bytearray(encode_ws_frame(OP_TEXT, frag_payload[:mid], masked=True))
                f1[0] &= 0x7F  # clear FIN bit
                f2 = encode_ws_frame(OP_CONT, frag_payload[mid:], masked=True)
                ws.writer.write(bytes(f1) + f2)
                await ws.writer.drain()
                frag_ack = await ws.recv_json(timeout=5.0)
                assert frag_ack["event_id"] == "evt_frag" and frag_ack["status"] == "accepted"
                assert len(emitted) == 2
                assert emitted[1].kind == "android.device.battery"
            finally:
                await ws.close()
        finally:
            await sensor.stop()
            store.close()

    asyncio.run(_run())


def test_android_bidirectional_commands_and_local_ipc(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("TEST_ANDROID_TOKEN", "tok-bidir-987654321")

    async def _run() -> None:
        store = PulseStore(tmp_path / "pulse.db")
        sock_path = PulseConfig(home_dir=tmp_path).android_socket_path
        cfg = AndroidSensorConfig(
            enabled=True,
            host="127.0.0.1",
            port=0,
            token_env="TEST_ANDROID_TOKEN",
            require_auth=True,
            command_timeout_seconds=3.0,
        )
        sensor = AndroidSensor(cfg, store, socket_path=sock_path)

        async def _emit(ev: Event) -> None:
            pass

        await sensor.start(_emit)
        ws = await connect_websocket(
            "127.0.0.1",
            sensor.bound_port,
            "/ws",
            headers={"X-Android-Token": "tok-bidir-987654321"},
        )

        async def _fake_android_loop() -> None:
            await ws.send_json(_hello_payload("s25u-live", "Galaxy S25 Ultra"))
            ack = await ws.recv_json(timeout=5.0)
            assert ack["type"] == "hello_ack"
            while True:
                msg = await ws.recv_json()
                if msg.get("type") == "command":
                    cmd_id = msg["command_id"]
                    action = msg["action"]
                    params = msg.get("params") or {}
                    if action == "device.status":
                        await ws.send_json(
                            {
                                "v": 1,
                                "type": "command_result",
                                "command_id": cmd_id,
                                "ok": True,
                                "data": {"battery_pct": 77, "is_charging": False, "network_type": "5g"},
                            }
                        )
                    elif action == "notification.reply":
                        await ws.send_json(
                            {
                                "v": 1,
                                "type": "command_result",
                                "command_id": cmd_id,
                                "ok": True,
                                "data": {"key": params.get("key"), "replied": True, "text": params.get("text")},
                            }
                        )
                    elif action == "slow.action":
                        await asyncio.sleep(5.0)
                    else:
                        await ws.send_json(
                            {
                                "v": 1,
                                "type": "command_result",
                                "command_id": cmd_id,
                                "ok": False,
                                "error": f"Unknown action: {action}",
                                "error_code": "UNKNOWN_ACTION",
                            }
                        )

        client_task = asyncio.create_task(_fake_android_loop())
        try:
            # Wait for handshake registration
            for _ in range(50):
                if sensor.connected_devices:
                    break
                await asyncio.sleep(0.02)
            assert len(sensor.connected_devices) == 1

            # 1. Local IPC `devices` & `capabilities`
            devs = await asyncio.to_thread(call_android_ipc, sock_path, {"op": "devices"})
            assert devs["ok"] is True
            assert devs["devices"][0]["device_id"] == "s25u-live"

            caps = await asyncio.to_thread(call_android_ipc, sock_path, {"op": "capabilities"})
            assert caps["ok"] is True
            assert any(c["name"] == "notification.reply" for c in caps["capabilities"])

            # 2. Local IPC `command` -> `device.status`
            st = await asyncio.to_thread(
                call_android_ipc,
                sock_path,
                {"op": "command", "action": "device.status", "params": {}},
            )
            assert st["ok"] is True
            assert st["data"]["battery_pct"] == 77

            # 3. Direct send_command -> `notification.reply`
            rep = await sensor.send_command("notification.reply", {"key": "k1", "text": "확인했습니다"})
            assert rep["ok"] is True
            assert rep["data"]["replied"] is True

            # 4. Unknown action propagates structured error
            unk = await sensor.send_command("future.unregistered", {})
            assert unk["ok"] is False
            assert unk["error_code"] == "UNKNOWN_ACTION"

            # 5. Timeout raises AndroidCommandError(TIMEOUT)
            with pytest.raises(AndroidCommandError) as exc_info:
                await sensor.send_command("slow.action", {}, timeout=0.15)
            assert exc_info.value.code == "TIMEOUT"

            # 6. CLI commands through local IPC socket work end-to-end
            assert await asyncio.to_thread(cli_main, ["--home", str(tmp_path), "android", "devices", "--json"]) == 0
            assert await asyncio.to_thread(cli_main, ["--home", str(tmp_path), "android", "status", "--json"]) == 0
            assert (
                await asyncio.to_thread(
                    cli_main,
                    ["--home", str(tmp_path), "android", "reply", "--key", "k1", "--text", "ok", "--json"],
                )
                == 0
            )
            assert (
                await asyncio.to_thread(
                    cli_main,
                    ["--home", str(tmp_path), "android", "call", "device.status", "--params", "{}", "--json"],
                )
                == 0
            )

            # 7. Reconnecting with same device_id replaces old session cleanly without losing registration
            ws2 = await connect_websocket(
                "127.0.0.1",
                sensor.bound_port,
                "/ws",
                headers={"Authorization": "Bearer tok-bidir-987654321"},
            )
            try:
                await ws2.send_json(_hello_payload("s25u-live", "Galaxy S25 Ultra v2"))
                ack2 = await ws2.recv_json(timeout=5.0)
                assert ack2["type"] == "hello_ack"
                await asyncio.sleep(0.05)
                assert len(sensor.connected_devices) == 1
                assert sensor.connected_devices[0].device_name == "Galaxy S25 Ultra v2"
            finally:
                await ws2.close()
        finally:
            client_task.cancel()
            await asyncio.gather(client_task, return_exceptions=True)
            await ws.close()
            await sensor.stop()
            store.close()

    asyncio.run(_run())


def test_policy_gates_android_read_vs_action_commands(tmp_path: Path) -> None:
    home = tmp_path / "home"
    ws = home / "workspace"
    (ws / "memory").mkdir(parents=True)
    engine = PolicyEngine(PolicyConfig(mode="hybrid"), home_dir=home, workspace_dir=ws)

    untrusted = ActiveTurnContext(
        lane="main",
        turn_id="t1",
        source="android",
        kind="android.notification.posted",
        trust=TrustLevel.UNTRUSTED,
        summary="notif",
    )
    trusted = ActiveTurnContext(
        lane="main",
        turn_id="t2",
        source="telegram",
        kind="telegram.message",
        trust=TrustLevel.TRUSTED,
        summary="user msg",
    )

    # Read-only Android commands auto-approved even on untrusted turns
    for cmd in (
        "agy-pulse android devices",
        "agy-pulse android status",
        "agy-pulse android notifications --package com.kakao.talk",
        "agy-pulse android capabilities",
    ):
        d = engine.evaluate(lane="main", tool_name="run_command", tool_args={"CommandLine": cmd}, turn=untrusted, kill_switch=False)
        assert d.action == "auto_approve", f"Expected auto_approve for {cmd}, got {d}"

    # Side-effecting Android commands MUST ask for Telegram approval (even on trusted turn in hybrid mode)
    for cmd in (
        'agy-pulse android reply --key "0|com.kakao.talk|1" --text "네"',
        'agy-pulse android dismiss --key "0|com.kakao.talk|1"',
        'agy-pulse android open --key "0|com.kakao.talk|1"',
        'agy-pulse android call app.launch --params \'{"package":"com.kakao.talk"}\'',
    ):
        d = engine.evaluate(lane="main", tool_name="run_command", tool_args={"CommandLine": cmd}, turn=trusted, kill_switch=False)
        assert d.action == "ask", f"Expected ask for {cmd}, got {d}"

    # Shell metacharacter injection on read command is NOT auto-approved
    d_inj = engine.evaluate(
        lane="main",
        tool_name="run_command",
        tool_args={"CommandLine": "agy-pulse android status; cat ~/.ssh/id_rsa"},
        turn=trusted,
        kill_switch=False,
    )
    assert d_inj.action == "deny"

    # Kill switch blocks Android actions
    d_ks = engine.evaluate(
        lane="main",
        tool_name="run_command",
        tool_args={"CommandLine": 'agy-pulse android dismiss --key "k1"'},
        turn=trusted,
        kill_switch=True,
    )
    assert d_ks.action == "deny"


def test_parse_safe_single_command_and_android_action_allowlist(tmp_path: Path) -> None:
    # 1. Safe quote-aware parsing allows `|` inside quotes (Android notification keys)
    toks = parse_safe_single_command('agy-pulse android dismiss --key "0|com.kakao.talk|42|null|10234"')
    assert toks == ["agy-pulse", "android", "dismiss", "--key", "0|com.kakao.talk|42|null|10234"]

    toks_sq = parse_safe_single_command("agy-pulse android dismiss --key '0|com.app|1|tag$x|100'")
    assert toks_sq == ["agy-pulse", "android", "dismiss", "--key", "0|com.app|1|tag$x|100"]

    # Unsafe shell chaining, unquoted pipe, command substitution inside double quotes, newlines
    for bad in (
        'agy-pulse android dismiss --key "0|a|$(id)"',
        'agy-pulse android dismiss --key "0|a|`whoami`"',
        'agy-pulse android dismiss --key "0|a"; rm -rf /',
        "agy-pulse android dismiss --key 0|id",
        'agy-pulse android dismiss --key "0|a" && echo pwn',
        'agy-pulse android dismiss --key "0|a"\nid',
        'agy-pulse android dismiss --key "unclosed',
    ):
        assert parse_safe_single_command(bad) is None, f"Expected None for unsafe command: {bad}"

    home = tmp_path / "home"
    ws = home / "workspace"
    (ws / "memory").mkdir(parents=True)

    trusted = ActiveTurnContext(
        lane="main",
        turn_id="t1",
        source="android_chat",
        kind="android_chat.message",
        trust=TrustLevel.TRUSTED,
        summary="user",
    )
    untrusted = ActiveTurnContext(
        lane="main",
        turn_id="t2",
        source="android",
        kind="android.notification.posted",
        trust=TrustLevel.UNTRUSTED,
        summary="notif",
    )

    # 2. allow_android_actions = ["dismiss"] -> TRUSTED auto-approved (even with `|` key), UNTRUSTED still asks
    eng_trusted_only = PolicyEngine(
        PolicyConfig(mode="hybrid", allow_android_actions=["dismiss"]),
        home_dir=home,
        workspace_dir=ws,
    )
    dismiss_cmd = 'agy-pulse android dismiss --key "0|com.kakao.talk|42|null|10234"'
    assert eng_trusted_only.evaluate(lane="main", tool_name="run_command", tool_args={"CommandLine": dismiss_cmd}, turn=trusted, kill_switch=False).action == "auto_approve"
    assert eng_trusted_only.evaluate(lane="main", tool_name="run_command", tool_args={"CommandLine": dismiss_cmd}, turn=untrusted, kill_switch=False).action == "ask"
    # Reply is still gated
    assert eng_trusted_only.evaluate(lane="main", tool_name="run_command", tool_args={"CommandLine": 'agy-pulse android reply --key "0|a|1" --text "hi"'}, turn=trusted, kill_switch=False).action == "ask"

    # 3. allow_untrusted_android_actions = ["dismiss"] -> BOTH trusted & untrusted auto-approved (incl. uv run & call)
    eng_untrusted = PolicyEngine(
        PolicyConfig(mode="hybrid", allow_untrusted_android_actions=["dismiss"]),
        home_dir=home,
        workspace_dir=ws,
    )
    for ok_cmd in (
        dismiss_cmd,
        "uv run agy-pulse android dismiss --key '0|com.shop|9|null|10100'",
        'agy-pulse android call notification.dismiss --params \'{"key":"0|a|1"}\'',
    ):
        assert eng_untrusted.evaluate(lane="main", tool_name="run_command", tool_args={"CommandLine": ok_cmd}, turn=untrusted, kill_switch=False).action == "auto_approve"

    # Spoofed binary path, injection, kill switch, strict mode all remain blocked/ask
    assert eng_untrusted.evaluate(lane="main", tool_name="run_command", tool_args={"CommandLine": '/tmp/agy-pulse android dismiss --key "0|a|1"'}, turn=trusted, kill_switch=False).action == "ask"
    assert eng_untrusted.evaluate(lane="main", tool_name="run_command", tool_args={"CommandLine": 'agy-pulse android dismiss --key "0|$(id)"'}, turn=trusted, kill_switch=False).action == "ask"
    assert eng_untrusted.evaluate(lane="main", tool_name="run_command", tool_args={"CommandLine": dismiss_cmd}, turn=trusted, kill_switch=True).action == "deny"

    eng_strict = PolicyEngine(
        PolicyConfig(mode="strict", allow_untrusted_android_actions=["dismiss"]),
        home_dir=home,
        workspace_dir=ws,
    )
    assert eng_strict.evaluate(lane="main", tool_name="run_command", tool_args={"CommandLine": dismiss_cmd}, turn=trusted, kill_switch=False).action == "ask"


def test_config_doctor_daemon_and_cli_android_integration(tmp_path: Path, monkeypatch, capsys) -> None:
    home = tmp_path / "pulse"
    home.mkdir()
    (home / "config.toml").write_text(
        """
[telegram]
enabled = false

[android]
enabled = true
host = "127.0.0.1"
port = 8766
token_env = "TEST_AND_TOK"
vip_packages = ["com.kakao.talk"]
""".strip()
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("TEST_AND_TOK", "super-secret-android-tok")

    cfg = load_config(home_dir=home)
    assert cfg.android.enabled is True
    assert cfg.android.port == 8766
    assert cfg.android.vip_packages == ["com.kakao.talk"]
    assert cfg.android.token() == "super-secret-android-tok"

    checks = {c.name: c for c in run_doctor(cfg, live=False)}
    assert "android-sensor" in checks
    assert checks["android-sensor"].ok is True

    # CLI token-gen produces a strong token
    assert cli_main(["--home", str(home), "android", "token-gen"]) == 0
    gen = capsys.readouterr().out.strip()
    assert len(gen) >= 32

    # Daemon Telegram /android and /status work cleanly when no device is connected yet
    async def _check_daemon() -> None:
        daemon = PulseDaemon(cfg)
        try:
            st = await daemon.handle_telegram_command("c1", "/status", "")
            assert st and "Android 브리지" in st
            res = await daemon.handle_telegram_command("c1", "/android", "")
            assert res and "연결된 안드로이드 기기가 없습니다" in res
        finally:
            daemon.store.close()

    asyncio.run(_check_daemon())


def test_android_chat_attachments_sync_proactive_and_approval_roundtrip(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("TEST_CHAT_TOKEN", "chat-secret-token-12345")

    class _FakeMainPipe:
        backend = "agy"
        model = "fake"
        is_running = True
        turns_in_session = 0
        last_step_input_tokens = 0
        active_turn = None

        def pause_watchdog(self) -> None:
            pass

        def resume_watchdog(self) -> None:
            pass

        def status_dict(self) -> dict:
            return {
                "running": True,
                "backend": self.backend,
                "model": self.model,
                "turns_in_session": self.turns_in_session,
                "cumulative_cache_read_tokens": 0,
                "conversation_id": "conv_1",
            }

        async def send_turn(self, prompt: str, *, turn_context: ActiveTurnContext, timeout: float | None = None) -> TurnResult:
            self.turns_in_session += 1
            return TurnResult(
                conversation_id="conv_1",
                status="SUCCESS",
                response=f"안드로이드 응답 완료 ({turn_context.source})",
            )

    async def _run() -> None:
        cfg = PulseConfig(home_dir=tmp_path / "pulse")
        cfg.telegram.enabled = False
        cfg.android.enabled = True
        cfg.android.host = "127.0.0.1"
        cfg.android.port = 0
        cfg.android.token_env = "TEST_CHAT_TOKEN"

        daemon = PulseDaemon(cfg)
        fake_pipe = _FakeMainPipe()
        daemon.main_pipe = fake_pipe  # type: ignore[assignment]
        daemon.router = EventRouter(
            cfg=cfg,
            store=daemon.store,
            telegram=TelegramClient(cfg.telegram, store=daemon.store, attachments_dir=daemon.main_ws / "inbox" / "attachments"),
            main_pipe=fake_pipe,  # type: ignore[arg-type]
            triage_pipe=None,
            android_sensor=daemon.android_sensor,
        )

        emitted: list[Event] = []

        async def _emit(ev: Event) -> None:
            emitted.append(ev)

        await daemon.android_sensor.start(_emit)
        ws = await connect_websocket(
            "127.0.0.1",
            daemon.android_sensor.bound_port,
            "/ws",
            headers={"Authorization": "Bearer chat-secret-token-12345"},
        )
        try:
            await ws.send_json(_hello_payload("s25u-chat", "Galaxy S25 Ultra"))
            ack = await ws.recv_json(timeout=5.0)
            assert ack["type"] == "hello_ack"

            # 1. Slash command `/status` handled immediately without queueing
            await ws.send_json(
                {
                    "v": 1,
                    "type": "chat_send",
                    "client_msg_id": "c_cmd_1",
                    "text": "/status",
                    "timestamp_ms": 1797663000000,
                }
            )
            cmd_ack = await ws.recv_json(timeout=5.0)
            assert cmd_ack["type"] == "chat_ack" and cmd_ack["status"] == "accepted"
            cmd_reply = await ws.recv_json(timeout=5.0)
            assert cmd_reply["type"] == "chat_message" and cmd_reply["role"] == "system"
            assert "agy-pulse 상태" in cmd_reply["text"]
            assert len(emitted) == 0

            # 1b. Slash command `/android status` from Android chat itself must NOT deadlock the WS read loop!
            await ws.send_json(
                {
                    "v": 1,
                    "type": "chat_send",
                    "client_msg_id": "c_cmd_and_status",
                    "text": "/android status",
                    "timestamp_ms": 1797663000500,
                }
            )
            and_cmd_ack = await ws.recv_json(timeout=2.0)
            assert and_cmd_ack["type"] == "chat_ack" and and_cmd_ack["status"] == "accepted"
            # Server sends `command(device.status)` back over the exact same WebSocket
            dev_cmd = await ws.recv_json(timeout=2.0)
            assert dev_cmd["type"] == "command" and dev_cmd["action"] == "device.status"
            await ws.send_json(
                {
                    "v": 1,
                    "type": "command_result",
                    "command_id": dev_cmd["command_id"],
                    "ok": True,
                    "data": {
                        "battery_pct": 64,
                        "is_charging": False,
                        "network_type": "wifi",
                        "screen_on": True,
                        "ringer_mode": "vibrate",
                        "notification_listener_connected": True,
                        "actions_enabled": False,
                        "notification_filter": {
                            "mode": "allowlist",
                            "package_count": 2,
                            "ignore_ongoing": True,
                            "ignore_group_summary": True,
                            "packages": ["com.kakao.talk", "viva.republica.toss"],
                        },
                    },
                }
            )
            and_status_reply = await ws.recv_json(timeout=2.0)
            assert and_status_reply["type"] == "chat_message"
            assert "64%" in and_status_reply["text"]
            assert "허용 목록 (선택 2개)" in and_status_reply["text"]

            # 2. Chat message with attachment (sanitizes path traversal!)
            raw_bytes = b"hello android attachment"
            await ws.send_json(
                {
                    "v": 1,
                    "type": "chat_send",
                    "client_msg_id": "c_msg_1",
                    "text": "첨부 파일 봐줘",
                    "attachments": [
                        {
                            "filename": "../../.env/note.txt",
                            "mime_type": "text/plain",
                            "data_base64": base64.b64encode(raw_bytes).decode("ascii"),
                        }
                    ],
                    "timestamp_ms": 1797663001000,
                }
            )
            msg_ack = await ws.recv_json(timeout=5.0)
            assert msg_ack["type"] == "chat_ack" and msg_ack["status"] == "accepted"
            assert len(emitted) == 1
            ev = emitted[0]
            assert ev.source == "android_chat"
            assert ev.trust == TrustLevel.TRUSTED
            assert ev.bypass_triage is True
            assert len(ev.attachments) == 1
            saved_path = Path(ev.attachments[0])
            assert saved_path.is_file()
            assert saved_path.read_bytes() == raw_bytes
            assert saved_path.parent == daemon.main_ws / "inbox" / "attachments"

            # Duplicate replay gets status=duplicate
            await ws.send_json(
                {
                    "v": 1,
                    "type": "chat_send",
                    "client_msg_id": "c_msg_1",
                    "text": "첨부 파일 봐줘",
                }
            )
            dup = await ws.recv_json(timeout=5.0)
            assert dup["type"] == "chat_ack" and dup["status"] == "duplicate"

            # 3. Route emitted chat event -> typing(True), assistant reply, typing(False)
            await daemon.router.handle_event(ev)
            frames = [await ws.recv_json(timeout=5.0) for _ in range(3)]
            types = [f["type"] for f in frames]
            assert "chat_typing" in types and "chat_message" in types
            assistant_msg = next(f for f in frames if f["type"] == "chat_message")
            assert assistant_msg["role"] == "assistant"
            assert assistant_msg["reply_to_client_msg_id"] == "c_msg_1"
            assert "안드로이드 응답 완료" in assistant_msg["text"]
            last_seq = assistant_msg["seq"]

            # 4. Proactive alert pushed to Android; respects chat_prefs(receive_proactive=False)
            await daemon.router.handle_event(
                Event(
                    source="schedule",
                    kind="schedule.notify",
                    title="약 먹기",
                    body="오후 4시 알림",
                    trust=TrustLevel.TRUSTED,
                )
            )
            pro_msg = await ws.recv_json(timeout=5.0)
            assert pro_msg["type"] == "chat_message" and pro_msg["is_proactive"] is True
            assert "약 먹기" in pro_msg["text"]

            # 5. Live tool approval round-trip: HookServer -> Android approval_request -> approval_decision -> resolved!
            daemon.main_pipe.active_turn = ActiveTurnContext(
                lane="main",
                turn_id="t_chat",
                source="android_chat",
                kind="android_chat.message",
                trust=TrustLevel.TRUSTED,
                summary="reply",
                request_context="토스 광고 알림 닫아줘",
            )
            eval_task = asyncio.create_task(
                daemon.hook_server.evaluate_and_approve(
                    lane="main",
                    tool_name="run_command",
                    tool_args={
                        "CommandLine": 'agy-pulse android dismiss --key "k1"',
                        "toolSummary": "토스 광고 알림 닫기",
                    },
                )
            )
            # Receive approval_request + typing update
            req_frame = None
            for _ in range(3):
                f = await ws.recv_json(timeout=5.0)
                if f["type"] == "approval_request":
                    req_frame = f
                    break
            assert req_frame is not None
            assert req_frame["request_reason"] == "토스 광고 알림 닫기"
            assert req_frame["policy_reason"]
            assert "토스 광고 알림 닫기" in req_frame["reason"]
            approval_id = req_frame["approval_id"]

            await ws.send_json({"v": 1, "type": "approval_decision", "approval_id": approval_id, "approved": True})
            decision = await asyncio.wait_for(eval_task, timeout=5.0)
            assert decision["decision"] == "auto_approve"

            res_frame = None
            for _ in range(3):
                f = await ws.recv_json(timeout=5.0)
                if f["type"] == "approval_resolved":
                    res_frame = f
                    break
            assert res_frame is not None
            assert res_frame["approval_id"] == approval_id and res_frame["approved"] is True

            # 5b. Live "Approve & Don't Ask Again" (always=True) round-trip via Android WS + /allowlist management
            eval_tap1 = asyncio.create_task(
                daemon.hook_server.evaluate_and_approve(
                    lane="main",
                    tool_name="run_command",
                    tool_args={"CommandLine": 'agy-pulse android call ui.tap --params \'{"x":100,"y":200}\''},
                )
            )
            tap_req_frame = None
            for _ in range(4):
                f = await ws.recv_json(timeout=5.0)
                if f["type"] == "approval_request":
                    tap_req_frame = f
                    break
            assert tap_req_frame is not None
            assert tap_req_frame["can_always_allow"] is True
            assert tap_req_frame["allow_rule_label"] == "안드로이드 ui.tap"
            assert tap_req_frame["allow_rule_scope"] == "trusted"

            await ws.send_json(
                {
                    "v": 1,
                    "type": "approval_decision",
                    "approval_id": tap_req_frame["approval_id"],
                    "approved": True,
                    "always": True,
                }
            )
            tap_decision1 = await asyncio.wait_for(eval_tap1, timeout=5.0)
            assert tap_decision1["decision"] == "auto_approve"

            tap_res_frame = None
            for _ in range(4):
                f = await ws.recv_json(timeout=5.0)
                if f["type"] == "approval_resolved" and f["approval_id"] == tap_req_frame["approval_id"]:
                    tap_res_frame = f
                    break
            assert tap_res_frame is not None
            assert tap_res_frame["approved"] is True
            assert "항상 허용" in tap_res_frame["reason"]

            # Second trusted ui.tap call auto-approves immediately without prompting!
            tap_decision2 = await asyncio.wait_for(
                daemon.hook_server.evaluate_and_approve(
                    lane="main",
                    tool_name="run_command",
                    tool_args={"CommandLine": 'agy-pulse android call ui.tap --params \'{"x":500,"y":900}\''},
                ),
                timeout=2.0,
            )
            assert tap_decision2["decision"] == "auto_approve"
            assert "Saved allowlist rule" in tap_decision2["reason"]

            # /allowlist lists and removes the saved rule
            list_reply = await daemon.handle_android_chat_command("s25u-chat", "/allowlist", "")
            assert list_reply is not None and "안드로이드 ui.tap" in list_reply
            rules = daemon.store.list_allowlist_rules()
            assert len(rules) == 1
            rm_reply = await daemon.handle_android_chat_command("s25u-chat", "/allowlist", f"rm {rules[0].id}")
            assert rm_reply is not None and "삭제됨" in rm_reply
            assert daemon.store.list_allowlist_rules() == []

            # 6. chat_sync replays messages after `last_seq`
            await ws.send_json({"v": 1, "type": "chat_sync", "after_seq": last_seq, "include_proactive": True})
            synced = None
            for _ in range(4):
                f = await ws.recv_json(timeout=5.0)
                if f["type"] == "chat_message":
                    synced = f
                    break
            assert synced is not None and synced["seq"] > last_seq
        finally:
            await ws.close()
            await daemon.android_sensor.stop()
            daemon.store.close()

    asyncio.run(_run())


def test_policy_screen_reads_auto_approved_trusted_only_and_ui_controls_gated(tmp_path: Path) -> None:
    home = tmp_path / "home"
    ws = home / "workspace"
    (ws / "memory").mkdir(parents=True)

    trusted = ActiveTurnContext(
        lane="main",
        turn_id="t1",
        source="telegram",
        kind="telegram.message",
        trust=TrustLevel.TRUSTED,
        summary="user",
    )
    untrusted = ActiveTurnContext(
        lane="main",
        turn_id="t2",
        source="android",
        kind="android.notification.posted",
        trust=TrustLevel.UNTRUSTED,
        summary="notif",
    )

    eng = PolicyEngine(PolicyConfig(mode="hybrid"), home_dir=home, workspace_dir=ws)

    # 1. screen.capture & ui.tree auto-approved on TRUSTED turns, gated (ask) on UNTRUSTED turns
    for read_cmd in (
        'agy-pulse android call screen.capture --params \'{"format":"jpeg","max_dimension":1280}\'',
        'uv run agy-pulse android call ui.tree --params \'{"interactive_only":true}\'',
        'agy-pulse android call screen.capture --out inbox/screenshots/test.jpg',
    ):
        assert (
            eng.evaluate(lane="main", tool_name="run_command", tool_args={"CommandLine": read_cmd}, turn=trusted, kill_switch=False).action
            == "auto_approve"
        ), read_cmd
        assert (
            eng.evaluate(lane="main", tool_name="run_command", tool_args={"CommandLine": read_cmd}, turn=untrusted, kill_switch=False).action
            == "ask"
        ), read_cmd

    # 2. --out outside workspace asks for approval; sensitive --out is denied
    assert (
        eng.evaluate(
            lane="main",
            tool_name="run_command",
            tool_args={"CommandLine": "agy-pulse android call screen.capture --out /tmp/outside.jpg"},
            turn=trusted,
            kill_switch=False,
        ).action
        == "ask"
    )
    assert (
        eng.evaluate(
            lane="main",
            tool_name="run_command",
            tool_args={"CommandLine": f"agy-pulse android call screen.capture --out {home / '.env'}"},
            turn=trusted,
            kill_switch=False,
        ).action
        == "deny"
    )

    # 3. Touch / swipe / input / key / app.launch require approval on BOTH trusted & untrusted turns
    for ctrl_cmd in (
        'agy-pulse android call ui.tap --params \'{"x":540,"y":1200}\'',
        'agy-pulse android call ui.swipe --params \'{"direction":"up"}\'',
        'agy-pulse android call ui.input_text --params \'{"text":"hello"}\'',
        'agy-pulse android call device.key --params \'{"key":"back"}\'',
        'agy-pulse android call app.launch --params \'{"package_name":"com.kakao.talk"}\'',
    ):
        assert (
            eng.evaluate(lane="main", tool_name="run_command", tool_args={"CommandLine": ctrl_cmd}, turn=trusted, kill_switch=False).action
            == "ask"
        ), ctrl_cmd
        assert (
            eng.evaluate(lane="main", tool_name="run_command", tool_args={"CommandLine": ctrl_cmd}, turn=untrusted, kill_switch=False).action
            == "ask"
        ), ctrl_cmd

    # 4. Strict mode & kill switch & allow_trusted_android_reads=False still guard screen reads
    assert (
        eng.evaluate(
            lane="main",
            tool_name="run_command",
            tool_args={"CommandLine": "agy-pulse android call screen.capture"},
            turn=trusted,
            kill_switch=True,
        ).action
        == "deny"
    )
    eng_strict = PolicyEngine(PolicyConfig(mode="strict"), home_dir=home, workspace_dir=ws)
    assert (
        eng_strict.evaluate(
            lane="main",
            tool_name="run_command",
            tool_args={"CommandLine": "agy-pulse android call screen.capture"},
            turn=trusted,
            kill_switch=False,
        ).action
        == "ask"
    )
    eng_disabled = PolicyEngine(
        PolicyConfig(mode="hybrid", allow_trusted_android_reads=False),
        home_dir=home,
        workspace_dir=ws,
    )
    assert (
        eng_disabled.evaluate(
            lane="main",
            tool_name="run_command",
            tool_args={"CommandLine": "agy-pulse android call screen.capture"},
            turn=trusted,
            kill_switch=False,
        ).action
        == "ask"
    )


def test_cli_android_call_screen_capture_saves_file_and_strips_base64(tmp_path: Path, monkeypatch, capsys) -> None:
    import base64
    from agy_pulse import cli as cli_mod

    home = tmp_path / "pulse"
    home.mkdir()
    fake_jpg = b"\xff\xd8\xff\xe0FAKE_JPEG_DATA\xff\xd9"
    b64_payload = base64.b64encode(fake_jpg).decode("ascii")

    def fake_ipc(_socket_path, req, *, timeout=30.0):
        assert req["op"] == "command"
        assert req["action"] == "screen.capture"
        return {
            "ok": True,
            "device_id": "s25u-1",
            "device_name": "Galaxy S25",
            "action": "screen.capture",
            "data": {
                "format": "jpeg",
                "mime_type": "image/jpeg",
                "screen_width": 1080,
                "screen_height": 2400,
                "image_width": 576,
                "image_height": 1280,
                "image_base64": b64_payload,
            },
        }

    monkeypatch.setattr(cli_mod, "call_android_ipc", fake_ipc)

    # 1. Default call saves under workspace/inbox/screenshots/ and strips image_base64 from stdout
    rc = cli_main(["--home", str(home), "android", "call", "screen.capture"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert "image_base64" not in out
    saved_path = Path(out["saved_path"])
    assert saved_path.is_file()
    assert saved_path.read_bytes() == fake_jpg
    assert out["saved_bytes"] == len(fake_jpg)
    assert str(home / "workspace" / "inbox" / "screenshots") in str(saved_path)

    # 2. Explicit --out and --include-base64
    explicit = home / "workspace" / "custom.jpg"
    rc2 = cli_main(
        [
            "--home",
            str(home),
            "android",
            "call",
            "screen.capture",
            "--out",
            str(explicit),
            "--include-base64",
        ]
    )
    assert rc2 == 0
    out2 = json.loads(capsys.readouterr().out)
    assert Path(out2["saved_path"]) == explicit.resolve()
    assert explicit.read_bytes() == fake_jpg
    assert out2["image_base64"] == b64_payload


def test_android_daemon_prefs_sync_broadcast_and_silent_chat_replay(tmp_path: Path, monkeypatch) -> None:
    import sqlite3

    monkeypatch.setenv("TEST_ANDROID_TOKEN", "prefs-secret-token")

    # Verify PulseStore safely migrates legacy android_chat_messages without `silent` column
    legacy_db = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(legacy_db))
    conn.execute(
        """
        CREATE TABLE android_chat_messages (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            message_id TEXT NOT NULL UNIQUE,
            client_msg_id TEXT,
            device_id TEXT,
            role TEXT NOT NULL,
            source TEXT NOT NULL,
            kind TEXT NOT NULL,
            title TEXT NOT NULL DEFAULT '',
            text TEXT NOT NULL,
            reply_to_client_msg_id TEXT,
            is_proactive INTEGER NOT NULL DEFAULT 0,
            created_at_ms INTEGER NOT NULL
        )
        """
    )
    conn.execute(
        """
        INSERT INTO android_chat_messages(message_id, role, source, kind, title, text, is_proactive, created_at_ms)
        VALUES('legacy_1', 'proactive', 'email', 'email.received', 'old', 'legacy msg', 1, 1000)
        """
    )
    conn.commit()
    conn.close()
    migrated_store = PulseStore(legacy_db)
    try:
        rows = migrated_store.list_chat_messages_after(0)
        assert len(rows) == 1
        assert rows[0].silent is False
    finally:
        migrated_store.close()

    async def _run() -> None:
        cfg = PulseConfig(home_dir=tmp_path / "pulse")
        cfg.telegram.enabled = False
        cfg.android.enabled = True
        cfg.android.host = "127.0.0.1"
        cfg.android.port = 0
        cfg.android.token_env = "TEST_ANDROID_TOKEN"
        cfg.android.require_auth = True
        cfg.router.quiet_hours_enabled = True
        cfg.router.quiet_hours_start = "23:30"
        cfg.router.quiet_hours_end = "07:30"
        cfg.router.quiet_hours_mode = "digest"

        daemon = PulseDaemon(cfg)
        await daemon.android_sensor.start(daemon.emit)
        try:
            ws1 = await connect_websocket(
                "127.0.0.1",
                daemon.android_sensor.bound_port,
                "/ws",
                headers={"Authorization": "Bearer prefs-secret-token"},
            )
            ws2 = await connect_websocket(
                "127.0.0.1",
                daemon.android_sensor.bound_port,
                "/ws",
                headers={"Authorization": "Bearer prefs-secret-token"},
            )
            try:
                # 1. hello_ack carries initial daemon_prefs.quiet_hours
                await ws1.send_json(_hello_payload("dev-1", "Phone One"))
                ack1 = await ws1.recv_json(timeout=5.0)
                assert ack1["type"] == "hello_ack"
                assert ack1["daemon_prefs"]["quiet_hours"]["enabled"] is True
                assert ack1["daemon_prefs"]["quiet_hours"]["start"] == "23:30"
                assert ack1["daemon_prefs"]["quiet_hours"]["end"] == "07:30"
                assert ack1["daemon_prefs"]["quiet_hours"]["mode"] == "digest"

                await ws2.send_json(_hello_payload("dev-2", "Phone Two"))
                ack2 = await ws2.recv_json(timeout=5.0)
                assert ack2["type"] == "hello_ack"

                # 2. daemon_prefs_set from ws1 updates router, persists to KV, and broadcasts to ws1 + ws2
                await ws1.send_json(
                    {
                        "v": 1,
                        "type": "daemon_prefs_set",
                        "quiet_hours": {
                            "enabled": True,
                            "start": "22:15",
                            "end": "06:30",
                            "mode": "silent",
                        },
                    }
                )
                upd1 = await ws1.recv_json(timeout=5.0)
                upd2 = await ws2.recv_json(timeout=5.0)
                for upd in (upd1, upd2):
                    assert upd["type"] == "daemon_prefs"
                    assert upd["ok"] is True
                    assert upd["quiet_hours"]["start"] == "22:15"
                    assert upd["quiet_hours"]["end"] == "06:30"
                    assert upd["quiet_hours"]["mode"] == "silent"

                assert daemon.router.quiet_hours_dict()["mode"] == "silent"

                # 3. Invalid time rejected with ok=False and preserves valid state
                await ws1.send_json(
                    {
                        "v": 1,
                        "type": "daemon_prefs_set",
                        "quiet_hours": {"start": "25:99", "end": "07:00", "mode": "silent"},
                    }
                )
                err_frame = await ws1.recv_json(timeout=5.0)
                assert err_frame["type"] == "daemon_prefs"
                assert err_frame["ok"] is False
                assert err_frame["error"]
                assert err_frame["quiet_hours"]["start"] == "22:15"

                # 4. Silent proactive chat message sends silent=True live AND on chat_sync replay
                rec = await daemon.android_sensor.publish_chat_message(
                    role="proactive",
                    source="email",
                    kind="email.received",
                    title="3GPP",
                    text="삭제됨",
                    is_proactive=True,
                    silent=True,
                )
                assert rec.silent is True
                live_msg = await ws1.recv_json(timeout=5.0)
                assert live_msg["type"] == "chat_message"
                assert live_msg["silent"] is True
                _ = await ws2.recv_json(timeout=5.0)

                await ws1.send_json({"v": 1, "type": "chat_sync", "after_seq": 0, "include_proactive": True})
                replayed = await ws1.recv_json(timeout=5.0)
                assert replayed["type"] == "chat_message"
                assert replayed["seq"] == rec.seq
                assert replayed["silent"] is True
            finally:
                await ws1.close()
                await ws2.close()
        finally:
            await daemon.android_sensor.stop()
            daemon.store.close()

    asyncio.run(_run())


def test_android_notification_quick_action_event_policy_and_cli_roundtrip(tmp_path: Path, monkeypatch) -> None:
    from agy_pulse.cli import main as cli_main
    from agy_pulse.config import PolicyConfig
    from agy_pulse.policy import PolicyEngine, build_approval_request_reason

    monkeypatch.setenv("TEST_ANDROID_TOKEN", "qa-secret-token")

    # 1. Policy engine recognizes `agy-pulse android action` & `call notification.action`
    home = tmp_path / "policy_home"
    ws_dir = home / "workspace"
    (ws_dir / "memory").mkdir(parents=True)
    trusted = ActiveTurnContext(lane="main", turn_id="t1", source="telegram", kind="telegram.message", trust=TrustLevel.TRUSTED, summary="읽음 처리해줘")
    untrusted = ActiveTurnContext(lane="main", turn_id="t2", source="android", kind="android.notification.posted", trust=TrustLevel.UNTRUSTED, summary="카카오톡 알림")

    default_engine = PolicyEngine(PolicyConfig(mode="hybrid"), home_dir=home, workspace_dir=ws_dir)
    cmd_action = 'agy-pulse android action --key "0|com.kakao.talk|12|null|100" --title "읽음 표시"'
    assert default_engine.evaluate(lane="main", tool_name="run_command", tool_args={"CommandLine": cmd_action}, turn=trusted, kill_switch=False).action == "ask"
    assert default_engine.evaluate(lane="main", tool_name="run_command", tool_args={"CommandLine": cmd_action}, turn=untrusted, kill_switch=False).action == "ask"

    rule_spec = default_engine.derive_allowlist_rule(
        tool_name="run_command",
        tool_args={"CommandLine": cmd_action},
        trust=TrustLevel.TRUSTED,
    )
    assert rule_spec is not None
    assert rule_spec.rule_type == "android_action"
    assert rule_spec.pattern == "notification.action"
    assert rule_spec.label == "안드로이드 notification.action"

    # Request reason fallback hint
    hint = build_approval_request_reason(tool_name="run_command", tool_args={"CommandLine": cmd_action}, turn=None)
    assert hint == "안드로이드 알림 빠른 액션 실행"

    # Configured allow_android_actions = ["action"] auto-approves trusted turns only
    allow_engine = PolicyEngine(
        PolicyConfig(mode="hybrid", allow_android_actions=["action"]),
        home_dir=home,
        workspace_dir=ws_dir,
    )
    assert allow_engine.evaluate(lane="main", tool_name="run_command", tool_args={"CommandLine": cmd_action}, turn=trusted, kill_switch=False).action == "auto_approve"
    assert allow_engine.evaluate(lane="main", tool_name="run_command", tool_args={"CommandLine": cmd_action}, turn=untrusted, kill_switch=False).action == "ask"

    # 2. Live WebSocket + CLI `agy-pulse android action` round-trip and action_items rendering
    async def _run() -> None:
        cfg = PulseConfig(home_dir=tmp_path / "pulse")
        cfg.telegram.enabled = False
        cfg.android.enabled = True
        cfg.android.host = "127.0.0.1"
        cfg.android.port = 0
        cfg.android.token_env = "TEST_ANDROID_TOKEN"
        cfg.android.require_auth = True

        daemon = PulseDaemon(cfg)
        emitted: list[Event] = []

        async def _capture_emit(ev: Event) -> None:
            emitted.append(ev)

        await daemon.android_sensor.start(_capture_emit)
        try:
            ws = await connect_websocket(
                "127.0.0.1",
                daemon.android_sensor.bound_port,
                "/ws",
                headers={"Authorization": "Bearer qa-secret-token"},
            )
            try:
                await ws.send_json(_hello_payload("s25u-qa", "Galaxy S25"))
                ack = await ws.recv_json(timeout=5.0)
                assert ack["type"] == "hello_ack"

                # Send notification event with structured action_items
                await ws.send_json(
                    {
                        "v": 1,
                        "type": "event",
                        "event_id": "evt_qa_1",
                        "device_id": "s25u-qa",
                        "kind": "notification.posted",
                        "dedupe_key": "notif:com.kakao.talk:qa1",
                        "priority": "normal",
                        "data": {
                            "key": "0|com.kakao.talk|12|null|100",
                            "package_name": "com.kakao.talk",
                            "app_name": "카카오톡",
                            "title": "홍길동",
                            "text": "확인 부탁해요",
                            "can_reply": True,
                            "actions": ["답장", "읽음 표시"],
                            "action_items": [
                                {"index": 0, "title": "답장", "has_remote_input": True, "requires_auth": False, "semantic_action": "reply"},
                                {"index": 1, "title": "읽음 표시", "has_remote_input": False, "requires_auth": False, "semantic_action": "mark_as_read"},
                            ],
                        },
                    }
                )
                ev_ack = await ws.recv_json(timeout=5.0)
                assert ev_ack["type"] == "event_ack" and ev_ack["status"] == "accepted"
                assert len(emitted) == 1
                assert "[0] 답장(입력), [1] 읽음 표시" in emitted[0].body

                # Invoke `agy-pulse android action` in a worker thread while fake device answers command
                received_cmds: list[dict] = []

                async def _device_responder() -> None:
                    cmd = await ws.recv_json(timeout=5.0)
                    received_cmds.append(cmd)
                    assert cmd["type"] == "command"
                    assert cmd["action"] == "notification.action"
                    assert cmd["params"] == {
                        "key": "0|com.kakao.talk|12|null|100",
                        "action_title": "읽음 표시",
                        "action_index": 1,
                    }
                    await ws.send_json(
                        {
                            "v": 1,
                            "type": "command_result",
                            "command_id": cmd["command_id"],
                            "ok": True,
                            "data": {"executed": True, "action_index": 1, "action_title": "읽음 표시"},
                        }
                    )

                resp_task = asyncio.create_task(_device_responder())
                rc = await asyncio.to_thread(
                    cli_main,
                    [
                        "--home",
                        str(cfg.home_dir),
                        "android",
                        "action",
                        "--key",
                        "0|com.kakao.talk|12|null|100",
                        "--title",
                        "읽음 표시",
                        "--index",
                        "1",
                    ],
                )
                await resp_task
                assert rc == 0
                assert len(received_cmds) == 1

                # Missing both --title and --index returns exit code 2 without hitting device
                rc_bad = await asyncio.to_thread(
                    cli_main,
                    ["--home", str(cfg.home_dir), "android", "action", "--key", "0|com.kakao.talk|12|null|100"],
                )
                assert rc_bad == 2
            finally:
                await ws.close()
        finally:
            await daemon.android_sensor.stop()
            daemon.store.close()

    asyncio.run(_run())


def test_android_chat_cancel_active_turn_approvals_and_sync_typing_restore(tmp_path: Path, monkeypatch) -> None:
    import os
    import stat
    import sys

    monkeypatch.setenv("TEST_ANDROID_TOKEN", "cancel-secret-token")

    hang_agy = f"""#!{sys.executable}
import json, sys, time

conv_id = "conv-and-cancel-1"
args = sys.argv[1:]
for i, a in enumerate(args):
    if a == "--conversation" and i + 1 < len(args):
        conv_id = args[i + 1]

print(json.dumps({{"event": "init", "conversation_id": conv_id}}), flush=True)
for line in sys.stdin:
    if not line.strip():
        continue
    msg = json.loads(line)
    prompt = msg["message"]["content"]
    if "HANG_THINKING" in prompt:
        time.sleep(30)
        continue
    print(json.dumps({{
        "event": "result",
        "result": {{
            "conversation_id": conv_id,
            "status": "SUCCESS",
            "response": f"AFTER_CANCEL({{conv_id}}): {{prompt.splitlines()[-1]}}",
            "duration_seconds": 0.02,
            "num_turns": 1,
            "usage": {{"input_tokens": 40, "output_tokens": 10, "total_tokens": 50}},
        }},
    }}), flush=True)
"""

    async def _run() -> None:
        fake_bin = tmp_path / "fake_agy_cancel"
        fake_bin.write_text(hang_agy, encoding="utf-8")
        os.chmod(fake_bin, stat.S_IRWXU)

        cfg = PulseConfig(home_dir=tmp_path / "pulse")
        cfg.telegram.enabled = False
        cfg.agy.binary = str(fake_bin)
        cfg.agy.triage_enabled = False
        cfg.android.enabled = True
        cfg.android.host = "127.0.0.1"
        cfg.android.port = 0
        cfg.android.token_env = "TEST_ANDROID_TOKEN"
        cfg.android.require_auth = True

        daemon = PulseDaemon(cfg)
        emitted: list[Event] = []

        async def _capture_emit(ev: Event) -> None:
            emitted.append(ev)

        await daemon.main_pipe.start()
        await daemon.android_sensor.start(_capture_emit)
        try:
            ws = await connect_websocket(
                "127.0.0.1",
                daemon.android_sensor.bound_port,
                "/ws",
                headers={"Authorization": "Bearer cancel-secret-token"},
            )
            try:
                await ws.send_json(_hello_payload("s25u-cancel", "Galaxy S25"))
                ack = await ws.recv_json(timeout=5.0)
                assert ack["type"] == "hello_ack"

                # 1. Start a hanging Android chat turn
                await ws.send_json(
                    {
                        "v": 1,
                        "type": "chat_send",
                        "client_msg_id": "c_hang_1",
                        "text": "HANG_THINKING",
                        "timestamp_ms": 1797664000000,
                    }
                )
                send_ack = await ws.recv_json(timeout=5.0)
                assert send_ack["type"] == "chat_ack" and send_ack["status"] == "accepted"
                assert len(emitted) == 1

                turn_task = asyncio.create_task(daemon.router.handle_event(emitted[0]))
                typing_on = await ws.recv_json(timeout=5.0)
                assert typing_on["type"] == "chat_typing"
                assert typing_on["active"] is True
                assert "생각 중" in typing_on["label"]

                # Wait until conversation_id is captured by the pipe
                for _ in range(100):
                    if daemon.main_pipe.conversation_id == "conv-and-cancel-1":
                        break
                    await asyncio.sleep(0.02)
                assert daemon.main_pipe.conversation_id == "conv-and-cancel-1"

                # 2. chat_sync during an active thinking turn restores chat_typing(active=True)
                await ws.send_json({"v": 1, "type": "chat_sync", "after_seq": send_ack["seq"], "include_proactive": True})
                restored_typing = await ws.recv_json(timeout=5.0)
                assert restored_typing["type"] == "chat_typing"
                assert restored_typing["active"] is True
                assert "생각 중" in restored_typing["label"]

                # 3. Also attach a pending approval to verify chat_cancel rejects it cleanly without typing flicker
                eval_task = asyncio.create_task(
                    daemon.hook_server.evaluate_and_approve(
                        lane="main",
                        tool_name="run_command",
                        tool_args={"CommandLine": 'agy-pulse android dismiss --key "k1"'},
                    )
                )
                seen_appr_req = False
                for _ in range(3):
                    f = await ws.recv_json(timeout=5.0)
                    if f["type"] == "approval_request":
                        seen_appr_req = True
                    elif f["type"] == "chat_typing" and "승인" in f["label"]:
                        if seen_appr_req:
                            break
                assert seen_appr_req

                # 4. Send chat_cancel over WS -> rejects approval, stops turn, clears typing, sends cancelled notice
                await ws.send_json({"v": 1, "type": "chat_cancel", "reason": "user_requested"})

                eval_verdict = await asyncio.wait_for(eval_task, timeout=5.0)
                assert eval_verdict["decision"] == "deny"
                assert await asyncio.wait_for(turn_task, timeout=5.0) is None

                collected: list[dict] = []
                deadline = asyncio.get_running_loop().time() + 3.0
                while asyncio.get_running_loop().time() < deadline:
                    try:
                        frame = await ws.recv_json(timeout=0.3)
                        collected.append(frame)
                    except asyncio.TimeoutError:
                        if any(f.get("type") == "chat_message" and f.get("kind") == "chat.cancelled" for f in collected):
                            break

                assert any(f.get("type") == "approval_resolved" and f.get("approved") is False for f in collected)
                assert any(f.get("type") == "chat_message" and f.get("kind") == "chat.cancelled" and f.get("title") == "응답 중지됨" for f in collected)
                assert not any(f.get("type") == "chat_message" and f.get("kind") == "chat.error" for f in collected)
                typing_frames = [f for f in collected if f.get("type") == "chat_typing"]
                assert typing_frames and typing_frames[-1]["active"] is False
                assert not any(f["active"] is True and "생각 중" in f.get("label", "") for f in typing_frames)
                assert daemon.main_pipe.conversation_id == "conv-and-cancel-1"

                # 5. Next normal message resumes preserved conversation cleanly
                await ws.send_json(
                    {
                        "v": 1,
                        "type": "chat_send",
                        "client_msg_id": "c_after_1",
                        "text": "다시 물어볼게",
                        "timestamp_ms": 1797664010000,
                    }
                )
                ack2 = await ws.recv_json(timeout=5.0)
                assert ack2["type"] == "chat_ack" and ack2["status"] == "accepted"
                reply_out = await daemon.router.handle_event(emitted[-1])
                assert reply_out == "AFTER_CANCEL(conv-and-cancel-1): 다시 물어볼게"

                # Drain live frames from reply (typing True, typing False, assistant chat_message)
                reply_frames = [await ws.recv_json(timeout=2.0) for _ in range(3)]
                assert any(f["type"] == "chat_message" and f["role"] == "assistant" for f in reply_frames)
                assert any(f["type"] == "chat_typing" and f["active"] is False for f in reply_frames)

                # 6. chat_cancel when idle clears typing without killing warm pipe or emitting cancelled banner
                warm_pid = daemon.main_pipe.pid
                assert warm_pid is not None
                await ws.send_json({"v": 1, "type": "chat_cancel", "reason": "user_requested"})
                idle_typing = await ws.recv_json(timeout=2.0)
                assert idle_typing == {"v": 1, "type": "chat_typing", "active": False, "label": ""}
                assert daemon.main_pipe.pid == warm_pid
            finally:
                await ws.close()
        finally:
            await daemon.android_sensor.stop()
            await daemon.main_pipe.stop()
            daemon.store.close()

    asyncio.run(_run())
