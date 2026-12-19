"""Tests for hybrid PolicyEngine, security redaction, HookServer IPC, and hook scripts."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys

from agy_pulse.config import PolicyConfig, PulseConfig
from agy_pulse.hook_server import HookServer
from agy_pulse.policy import PolicyEngine
from agy_pulse.security import redact_secrets
from agy_pulse.store import PulseStore
from agy_pulse.types import ActiveTurnContext, ApprovalRequest, TrustLevel
from agy_pulse.workspace import ensure_workspaces


def _turn(trust: TrustLevel, source: str = "telegram") -> ActiveTurnContext:
    return ActiveTurnContext(lane="main", turn_id="t1", source=source, kind=f"{source}.ev", trust=trust, summary="test")


def test_policy_hybrid_rules(tmp_path: Path) -> None:
    home = tmp_path / "home"
    ws = home / "workspace"
    (ws / "memory").mkdir(parents=True)
    engine = PolicyEngine(PolicyConfig(mode="hybrid"), home_dir=home, workspace_dir=ws)

    # Triage lane always denied
    d = engine.evaluate(lane="triage", tool_name="read_file", tool_args={"Path": "a.txt"}, turn=None, kill_switch=False)
    assert d.action == "deny"

    # Sensitive path always denied (even read-only on trusted turn)
    d = engine.evaluate(
        lane="main",
        tool_name="read_file",
        tool_args={"Path": str(home / ".env")},
        turn=_turn(TrustLevel.TRUSTED),
        kill_switch=False,
    )
    assert d.action == "deny"

    # Read-only tool auto-approved
    d = engine.evaluate(
        lane="main",
        tool_name="read_file",
        tool_args={"Path": str(ws / "AGENTS.md")},
        turn=_turn(TrustLevel.UNTRUSTED, "email"),
        kill_switch=False,
    )
    assert d.action == "auto_approve"

    # Workspace memory/ write: trusted -> auto_approve, untrusted -> ask
    mem_file = str(ws / "memory" / "MEMORY.md")
    assert (
        engine.evaluate(lane="main", tool_name="write_file", tool_args={"Path": mem_file}, turn=_turn(TrustLevel.TRUSTED), kill_switch=False).action
        == "auto_approve"
    )
    assert (
        engine.evaluate(lane="main", tool_name="write_file", tool_args={"Path": mem_file}, turn=_turn(TrustLevel.UNTRUSTED, "email"), kill_switch=False).action
        == "ask"
    )

    # Shell command read-only allowlist vs metacharacter injection
    assert (
        engine.evaluate(lane="main", tool_name="run_command", tool_args={"CommandLine": "himalaya envelope list"}, turn=_turn(TrustLevel.UNTRUSTED, "email"), kill_switch=False).action
        == "auto_approve"
    )
    assert (
        engine.evaluate(lane="main", tool_name="run_command", tool_args={"CommandLine": "himalaya envelope list; rm -rf /"}, turn=_turn(TrustLevel.TRUSTED), kill_switch=False).action
        == "ask"
    )

    # Self-schedule: trusted -> auto_approve, untrusted -> ask
    assert (
        engine.evaluate(lane="main", tool_name="run_command", tool_args={"CommandLine": 'agy-pulse schedule add --in 30m "check"'}, turn=_turn(TrustLevel.TRUSTED), kill_switch=False).action
        == "auto_approve"
    )
    assert (
        engine.evaluate(lane="main", tool_name="run_command", tool_args={"CommandLine": 'agy-pulse schedule add --in 30m "check"'}, turn=_turn(TrustLevel.UNTRUSTED, "email"), kill_switch=False).action
        == "ask"
    )

    # Kill switch blocks side effects but still permits read_file
    assert (
        engine.evaluate(lane="main", tool_name="write_file", tool_args={"Path": mem_file}, turn=_turn(TrustLevel.TRUSTED), kill_switch=True).action
        == "deny"
    )
    assert (
        engine.evaluate(lane="main", tool_name="read_file", tool_args={"Path": mem_file}, turn=_turn(TrustLevel.TRUSTED), kill_switch=True).action
        == "auto_approve"
    )


def test_secret_redaction() -> None:
    text = "token=123456789:ABCdefGHIjklMNOpqrSTUvwxYZ012345678 and Bearer superSecretTokenValue1234567890"
    redacted, labels = redact_secrets(text)
    assert "TELEGRAM_TOKEN" in labels
    assert "BEARER" in labels
    assert "123456789:ABC" not in redacted
    assert "superSecretTokenValue1234567890" not in redacted


def test_hook_server_and_scripts_end_to_end(tmp_path: Path) -> None:
    async def _run() -> None:
        cfg = PulseConfig(home_dir=tmp_path / "pulse")
        main_ws, _, _ = ensure_workspaces(cfg)
        store = PulseStore(cfg.db_path)
        policy = PolicyEngine(cfg.policy, home_dir=cfg.home_dir, workspace_dir=main_ws)

        seen_requests: list[ApprovalRequest] = []
        wait_events: list[str] = []

        async def _on_req(req: ApprovalRequest) -> None:
            seen_requests.append(req)
            # Simulate user clicking "✅ 승인" 100ms later
            await asyncio.sleep(0.1)
            hook_server.resolve_approval(req.id, approved=True, reason="telegram:user1")

        hook_server = HookServer(
            socket_path=cfg.socket_path,
            policy=policy,
            store=store,
            get_active_turn=lambda lane: _turn(TrustLevel.UNTRUSTED, "email"),
            is_kill_switch=lambda: False,
            on_approval_request=_on_req,
            on_wait_start=lambda lane: wait_events.append(f"start:{lane}"),
            on_wait_end=lambda lane: wait_events.append(f"end:{lane}"),
        )
        await hook_server.start()
        try:
            pre_script = main_ws / ".agents" / "hooks" / "pre_tool.py"
            post_script = main_ws / ".agents" / "hooks" / "post_tool.py"

            env = dict(os.environ)
            env["AGY_PULSE_SOCKET"] = str(cfg.socket_path)
            env["AGY_PULSE_LANE"] = "main"

            # 1. Interactive approval triggered by untrusted email shell command -> approved!
            payload = json.dumps({"toolCall": {"name": "run_command", "args": {"CommandLine": "himalaya message write"}}})
            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                str(pre_script),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                env=env,
            )
            stdout, _ = await proc.communicate(payload.encode())
            assert proc.returncode == 0
            out = json.loads(stdout.decode())
            assert out["decision"] == "auto_approve"
            assert len(seen_requests) == 1
            assert wait_events == ["start:main", "end:main"]

            # 2. Fail-closed when socket is broken
            bad_env = dict(env, AGY_PULSE_SOCKET=str(tmp_path / "missing.sock"))
            res = subprocess.run([sys.executable, str(pre_script)], input=payload, text=True, capture_output=True, env=bad_env, check=False)
            assert res.returncode == 0
            assert json.loads(res.stdout)["decision"] == "deny"

            # 3. Passthrough when AGY_PULSE_SOCKET is unset (manual interactive agy)
            manual_env = {k: v for k, v in os.environ.items() if k != "AGY_PULSE_SOCKET"}
            res = subprocess.run([sys.executable, str(pre_script)], input=payload, text=True, capture_output=True, env=manual_env, check=False)
            assert res.returncode == 0
            assert json.loads(res.stdout)["decision"] == "allow"

            # 4. PostToolUse redaction
            post_payload = json.dumps({"result": "Leaked key sk-proj-abcdefghijklmnopqrstuvwxyz12345"})
            proc2 = await asyncio.create_subprocess_exec(
                sys.executable,
                str(post_script),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                env=env,
            )
            stdout2, _ = await proc2.communicate(post_payload.encode())
            assert proc2.returncode == 0
            out2 = json.loads(stdout2.decode())
            assert "overwriteResult" in out2
            assert "[REDACTED:OPENAI_KEY]" in out2["overwriteResult"]
        finally:
            await hook_server.stop()
            store.close()

    asyncio.run(_run())


def test_ensure_workspaces_installs_memory_autoload_rule(tmp_path: Path) -> None:
    cfg = PulseConfig(home_dir=tmp_path / "pulse")
    main_ws, triage_ws, _ = ensure_workspaces(cfg)

    rule_path = main_ws / ".agents" / "rules" / "pulse-memory.md"
    assert rule_path.is_file()
    content = rule_path.read_text(encoding="utf-8")
    assert "trigger: always_on" in content
    assert "@[Durable Memory](../../memory/MEMORY.md)" in content
    assert "@[Active Threads](../../memory/ACTIVE.md)" in content

    # Triage workspace stays strictly isolated without main memory rule
    assert not (triage_ws / ".agents" / "rules" / "pulse-memory.md").exists()

    # Subsequent ensure_workspaces() calls preserve user customizations
    custom = content + "\n# user note\n"
    rule_path.write_text(custom, encoding="utf-8")
    ensure_workspaces(cfg)
    assert rule_path.read_text(encoding="utf-8") == custom
