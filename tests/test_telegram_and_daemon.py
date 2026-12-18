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
