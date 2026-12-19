"""Tests for WebSocket server, AndroidSensor, local IPC bridge, CLI, Policy, and Daemon integration."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from urllib import request as urlrequest

import pytest

from agy_pulse.cli import main as cli_main
from agy_pulse.config import AndroidSensorConfig, PolicyConfig, PulseConfig, load_config
from agy_pulse.daemon import PulseDaemon
from agy_pulse.doctor import run_doctor
from agy_pulse.policy import PolicyEngine
from agy_pulse.sensors.android import (
    PROTOCOL_VERSION,
    AndroidCommandError,
    AndroidSensor,
    call_android_ipc,
)
from agy_pulse.store import PulseStore
from agy_pulse.types import ActiveTurnContext, Event, Priority, TrustLevel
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
