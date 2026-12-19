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
            # Card WITH can_always_allow includes 2nd keyboard row
            req_allowable = ApprovalRequest(
                id="apr_tg1",
                lane="main",
                tool_name="run_command",
                tool_args={"CommandLine": "git commit -m 'hi'"},
                summary="run_command: git commit -m 'hi'",
                reason="outside allowlist",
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
            assert "항상 허용 시: 셸 명령 (git commit)" in payload1["text"]

            # Card WITHOUT can_always_allow has only Approve / Reject row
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
