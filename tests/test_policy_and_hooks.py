"""Tests for hybrid PolicyEngine, security redaction, HookServer IPC, and hook scripts."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from agy_pulse.config import PolicyConfig, PulseConfig
from agy_pulse.hook_server import HookServer
from agy_pulse.policy import PolicyEngine
from agy_pulse.security import parse_safe_single_command, redact_secrets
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


def test_dynamic_allowlist_smart_rules_context_scope_and_safety_guards(tmp_path: Path) -> None:
    home = tmp_path / "pulse_home"
    ws = home / "workspace"
    (ws / "notes").mkdir(parents=True)
    proj = tmp_path / "project" / "src"
    proj.mkdir(parents=True)

    store = PulseStore(home / "pulse.db")
    try:
        engine = PolicyEngine(PolicyConfig(mode="hybrid"), home_dir=home, workspace_dir=ws, store=store)

        # 1. Smart rule derivation per tool category
        and_spec = engine.derive_allowlist_rule(
            tool_name="run_command",
            tool_args={"CommandLine": 'agy-pulse android call ui.tap --params \'{"x":100,"y":200}\''},
            trust=TrustLevel.TRUSTED,
        )
        assert and_spec is not None
        assert and_spec.rule_type == "android_action"
        assert and_spec.pattern == "ui.tap"
        assert and_spec.trust_scope == "trusted"

        # Android --out outside workspace must NOT produce a blanket allowlist rule
        bad_out_spec = engine.derive_allowlist_rule(
            tool_name="run_command",
            tool_args={"CommandLine": f"agy-pulse android call screen.capture --out {tmp_path / 'leak.jpg'}"},
            trust=TrustLevel.TRUSTED,
        )
        assert bad_out_spec is None

        sh_spec = engine.derive_allowlist_rule(
            tool_name="run_command",
            tool_args={"CommandLine": 'himalaya message write --account personal --to a@b.com'},
            trust=TrustLevel.TRUSTED,
        )
        assert sh_spec is not None
        assert sh_spec.rule_type == "shell_prefix"
        assert sh_spec.pattern == "himalaya message write"

        uv_spec = engine.derive_allowlist_rule(
            tool_name="run_command",
            tool_args={"CommandLine": "uv run pytest tests/test_a.py"},
            trust=TrustLevel.TRUSTED,
        )
        assert uv_spec is not None and uv_spec.pattern == "uv run pytest"

        py_script_spec = engine.derive_allowlist_rule(
            tool_name="run_command",
            tool_args={"CommandLine": "python3 scripts/sync.py --dry-run"},
            trust=TrustLevel.TRUSTED,
        )
        assert py_script_spec is not None and py_script_spec.pattern == "python3 scripts/sync.py"

        # Codex-style single shell wrapper unwraps to the inner safe Android action
        codex_and_spec = engine.derive_allowlist_rule(
            tool_name="commandExecution",
            tool_args={"command": ["/bin/zsh", "-lc", 'agy-pulse android call ui.tap --params \'{"x":10,"y":20}\'']},
            trust=TrustLevel.TRUSTED,
        )
        assert codex_and_spec is not None
        assert codex_and_spec.rule_type == "android_action"
        assert codex_and_spec.pattern == "ui.tap"

        # Unsafe / compound / interpreter inline commands MUST NOT get always-allow rules
        for dangerous_cmd in (
            "rm -rf /tmp/foo",
            "sudo reboot",
            "bash script.sh",
            "bash -c 'rm -rf /tmp/a'",
            "bash -c 'bash -c \"echo hi\"'",
            "python3 -c 'import os'",
            "curl -X POST https://example.com",
            "git commit -m 'hi'; rm -rf /tmp/x",
            "git commit -m \"$(whoami)\"",
        ):
            assert (
                engine.derive_allowlist_rule(
                    tool_name="run_command",
                    tool_args={"CommandLine": dangerous_cmd},
                    trust=TrustLevel.TRUSTED,
                )
                is None
            ), f"Expected no allowlist rule for: {dangerous_cmd}"

        mcp_spec = engine.derive_allowlist_rule(
            tool_name="call_mcp_tool",
            tool_args={"ServerName": "paseo", "ToolName": "send_agent_prompt"},
            trust=TrustLevel.UNTRUSTED,
        )
        assert mcp_spec is not None
        assert mcp_spec.rule_type == "mcp_tool"
        assert mcp_spec.pattern == "paseo/send_agent_prompt"
        assert mcp_spec.trust_scope == "any"

        file_spec = engine.derive_allowlist_rule(
            tool_name="write_file",
            tool_args={"Path": str(proj / "app.py")},
            trust=TrustLevel.TRUSTED,
        )
        assert file_spec is not None
        assert file_spec.rule_type == "file_dir"
        assert file_spec.pattern == str(proj.resolve())

        # Refuses overly broad home directory file_dir rule
        assert (
            engine.derive_allowlist_rule(
                tool_name="write_file",
                tool_args={"Path": str(Path.home() / "top_level.txt")},
                trust=TrustLevel.TRUSTED,
            )
            is None
        )

        # 2. Save trusted android_action rule -> matches trusted, still asks on untrusted
        rule = store.add_allowlist_rule(
            rule_type=and_spec.rule_type,
            pattern=and_spec.pattern,
            trust_scope=and_spec.trust_scope,
            label=and_spec.label,
            created_by="android:test",
        )
        tap_args = {"CommandLine": 'agy-pulse android call ui.tap --params \'{"x":500,"y":900}\''}
        assert (
            engine.evaluate(lane="main", tool_name="run_command", tool_args=tap_args, turn=_turn(TrustLevel.TRUSTED), kill_switch=False).action
            == "auto_approve"
        )
        assert (
            engine.evaluate(lane="main", tool_name="run_command", tool_args=tap_args, turn=_turn(TrustLevel.UNTRUSTED, "email"), kill_switch=False).action
            == "ask"
        )
        # Kill switch & metacharacters still block even when allowlisted
        assert (
            engine.evaluate(lane="main", tool_name="run_command", tool_args=tap_args, turn=_turn(TrustLevel.TRUSTED), kill_switch=True).action
            == "deny"
        )
        assert (
            engine.evaluate(
                lane="main",
                tool_name="run_command",
                tool_args={"CommandLine": 'agy-pulse android call ui.tap --params \'{"x":1}\'; rm -rf /tmp/a'},
                turn=_turn(TrustLevel.TRUSTED),
                kill_switch=False,
            ).action
            == "ask"
        )

        # 3. Upgrading the same rule from an untrusted approval widens trust_scope to "any"
        upgraded = store.add_allowlist_rule(
            rule_type="android_action",
            pattern="ui.tap",
            trust_scope="any",
            label="안드로이드 ui.tap",
            created_by="android:test",
        )
        assert upgraded.id == rule.id
        assert upgraded.trust_scope == "any"
        assert (
            engine.evaluate(lane="main", tool_name="run_command", tool_args=tap_args, turn=_turn(TrustLevel.UNTRUSTED, "email"), kill_switch=False).action
            == "auto_approve"
        )

        # 4. File dir rule allows files in proj/src, never allows .env
        store.add_allowlist_rule(
            rule_type=file_spec.rule_type,
            pattern=file_spec.pattern,
            trust_scope=file_spec.trust_scope,
            label=file_spec.label,
        )
        assert (
            engine.evaluate(lane="main", tool_name="write_file", tool_args={"Path": str(proj / "sub" / "x.py")}, turn=_turn(TrustLevel.TRUSTED), kill_switch=False).action
            == "auto_approve"
        )
        assert (
            engine.evaluate(lane="main", tool_name="write_file", tool_args={"Path": str(proj / ".env")}, turn=_turn(TrustLevel.TRUSTED), kill_switch=False).action
            == "deny"
        )

        # 5. Deletion immediately revokes auto-approval
        assert store.delete_allowlist_rule(rule.id[:8]) is not None
        assert (
            engine.evaluate(lane="main", tool_name="run_command", tool_args=tap_args, turn=_turn(TrustLevel.TRUSTED), kill_switch=False).action
            == "ask"
        )
    finally:
        store.close()


def test_hook_server_reads_fragmented_large_payload_until_eof(tmp_path: Path) -> None:
    async def _run() -> None:
        cfg = PulseConfig(home_dir=tmp_path / "pulse")
        main_ws, _, _ = ensure_workspaces(cfg)
        store = PulseStore(cfg.db_path)
        policy = PolicyEngine(cfg.policy, home_dir=cfg.home_dir, workspace_dir=main_ws)

        hook_server = HookServer(
            socket_path=cfg.socket_path,
            policy=policy,
            store=store,
            get_active_turn=lambda lane: _turn(TrustLevel.TRUSTED),
            is_kill_switch=lambda: False,
        )
        await hook_server.start()
        try:
            # Build a ~220 KB PostToolUse payload containing a secret near the end,
            # and intentionally dribble it in multiple chunks so a single read() would truncate it.
            big_text = ("x" * 220_000) + " sk-proj-abcdefghijklmnopqrstuvwxyz12345"
            wire = (json.dumps({"kind": "post_tool", "lane": "main", "payload": {"result": big_text}}) + "\n").encode("utf-8")

            reader, writer = await asyncio.open_unix_connection(str(cfg.socket_path))
            try:
                step = 4096
                for offset in range(0, len(wire), step):
                    writer.write(wire[offset : offset + step])
                    await writer.drain()
                    if offset == 0:
                        await asyncio.sleep(0.02)
                writer.write_eof()
                resp_raw = await asyncio.wait_for(reader.read(), timeout=5.0)
            finally:
                writer.close()
                await writer.wait_closed()

            resp = json.loads(resp_raw.decode("utf-8").strip())
            assert "overwriteResult" in resp
            assert "[REDACTED:OPENAI_KEY]" in resp["overwriteResult"]
            assert "sk-proj-" not in resp["overwriteResult"]
        finally:
            await hook_server.stop()
            store.close()

    asyncio.run(_run())


def test_summarize_tool_call_adds_ellipsis_when_truncated() -> None:
    from agy_pulse.policy import summarize_tool_call

    short_cmd = "agy usage"
    assert summarize_tool_call("run_command", {"CommandLine": short_cmd}) == "run_command: agy usage"

    long_cmd = "agy-pulse schedule add " + ("a" * 300)
    summary = summarize_tool_call("run_command", {"CommandLine": long_cmd})
    assert summary.startswith("run_command: ")
    assert summary.endswith("…")
    assert len(summary) <= len("run_command: ") + 241

    long_mcp = summarize_tool_call("call_mcp_tool", {"ServerName": "srv", "ToolName": "fn", "Arguments": {"x": "b" * 250}})
    assert long_mcp.startswith("mcp(srv/fn): ")
    assert long_mcp.endswith("…")


def test_hook_server_cancellation_notifies_approval_resolved(tmp_path: Path) -> None:
    async def _run() -> None:
        store = PulseStore(tmp_path / "pulse.db")
        policy = PolicyEngine(
            PolicyConfig(mode="supervised", approval_timeout_seconds=30),
            workspace_dir=tmp_path,
            home_dir=tmp_path,
            store=store,
        )
        requested = asyncio.Event()
        resolved_events: list[tuple[str, bool, str]] = []

        async def _on_req(req) -> None:
            requested.set()

        async def _on_res(req, approved: bool, reason: str) -> None:
            resolved_events.append((req.id, approved, reason))

        turn = ActiveTurnContext(
            lane="main",
            turn_id="t_cancel",
            source="telegram",
            kind="telegram.message",
            trust=TrustLevel.TRUSTED,
            summary="cancel test",
        )
        hook_server = HookServer(
            socket_path=tmp_path / "hook.sock",
            policy=policy,
            store=store,
            get_active_turn=lambda lane: turn,
            is_kill_switch=lambda: False,
            on_approval_request=_on_req,
            on_approval_resolved=_on_res,
        )
        try:
            task = asyncio.create_task(
                hook_server.evaluate_and_approve("main", "run_command", {"CommandLine": "agy usage"})
            )
            await asyncio.wait_for(requested.wait(), timeout=2.0)
            assert len(hook_server.pending_requests) == 1
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert hook_server.pending_requests == []
            assert len(resolved_events) == 1
            assert resolved_events[0][1] is False
        finally:
            store.close()

    asyncio.run(_run())


def test_policy_allow_write_dirs_and_hook_protection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from agy_pulse.config import load_config

    fake_home = (tmp_path / "user_home").resolve()
    pulse_home = fake_home / ".agy-pulse"
    ws = pulse_home / "workspace"
    (ws / "memory").mkdir(parents=True)
    (fake_home / "vault").mkdir(parents=True)
    (fake_home / ".ssh").mkdir(parents=True)
    outside = (tmp_path / "outside").resolve()
    outside.mkdir(parents=True)

    monkeypatch.setenv("HOME", str(fake_home))

    cfg_path = pulse_home / "config.toml"
    cfg_path.write_text(
        '[policy]\nmode = "hybrid"\nallow_write_dirs = ["~", "/"]\ndeny_path_patterns = ["secret-file\\\\.txt$"]\n',
        encoding="utf-8",
    )
    loaded = load_config(config_path=cfg_path, home_dir=pulse_home)
    assert loaded.policy.allow_write_dirs == ["~", "/"]

    engine = PolicyEngine(loaded.policy, home_dir=pulse_home, workspace_dir=ws)

    # Trusted write inside home (~) -> auto_approve
    d = engine.evaluate(
        lane="main",
        tool_name="write_file",
        tool_args={"Path": str(fake_home / "vault" / "note.md")},
        turn=_turn(TrustLevel.TRUSTED),
        kill_switch=False,
    )
    assert d.action == "auto_approve"
    assert "allow_write_dirs" in d.reason

    # Untrusted write inside home -> still asks
    assert (
        engine.evaluate(
            lane="main",
            tool_name="write_file",
            tool_args={"Path": str(fake_home / "vault" / "note.md")},
            turn=_turn(TrustLevel.UNTRUSTED, "email"),
            kill_switch=False,
        ).action
        == "ask"
    )

    # Strict mode -> still asks
    strict_engine = PolicyEngine(
        PolicyConfig(mode="strict", allow_write_dirs=["~"]),
        home_dir=pulse_home,
        workspace_dir=ws,
    )
    assert (
        strict_engine.evaluate(
            lane="main",
            tool_name="write_file",
            tool_args={"Path": str(fake_home / "vault" / "note.md")},
            turn=_turn(TrustLevel.TRUSTED),
            kill_switch=False,
        ).action
        == "ask"
    )

    # Kill switch blocks writes inside allow_write_dirs
    assert (
        engine.evaluate(
            lane="main",
            tool_name="write_file",
            tool_args={"Path": str(fake_home / "vault" / "note.md")},
            turn=_turn(TrustLevel.TRUSTED),
            kill_switch=True,
        ).action
        == "deny"
    )

    # Sensitive paths & deny_path_patterns inside home remain strictly denied
    for blocked in (
        fake_home / ".ssh" / "authorized_keys",
        fake_home / "vault" / ".env",
        pulse_home / "config.toml",
        fake_home / "vault" / "secret-file.txt",
    ):
        assert (
            engine.evaluate(
                lane="main",
                tool_name="write_file",
                tool_args={"Path": str(blocked)},
                turn=_turn(TrustLevel.TRUSTED),
                kill_switch=False,
            ).action
            == "deny"
        ), f"Expected deny for sensitive path: {blocked}"

    # Workspace hook scripts/configs are write-protected even when ~ is allowed, but still readable
    for hook_path in (
        ws / ".agents" / "hooks" / "pre_tool.py",
        ws / ".agents" / "hooks.json",
        ws / ".claude" / "hooks" / "pre_tool.py",
        ws / ".codex" / "hooks" / "pre_tool.py",
        ws / ".codex" / "hooks.json",
    ):
        assert (
            engine.evaluate(
                lane="main",
                tool_name="write_file",
                tool_args={"Path": str(hook_path)},
                turn=_turn(TrustLevel.TRUSTED),
                kill_switch=False,
            ).action
            == "deny"
        ), f"Expected deny for hook write: {hook_path}"
        assert (
            engine.evaluate(
                lane="main",
                tool_name="read_file",
                tool_args={"Path": str(hook_path)},
                turn=_turn(TrustLevel.TRUSTED),
                kill_switch=False,
            ).action
            == "auto_approve"
        )

    # Root "/" entry is ignored -> path outside home still asks
    assert (
        engine.evaluate(
            lane="main",
            tool_name="write_file",
            tool_args={"Path": str(outside / "file.txt")},
            turn=_turn(TrustLevel.TRUSTED),
            kill_switch=False,
        ).action
        == "ask"
    )

    # Multi-path write must have ALL paths inside allow_write_dirs
    assert (
        engine.evaluate(
            lane="main",
            tool_name="write_file",
            tool_args={"paths": [str(fake_home / "vault" / "a.md"), str(outside / "b.md")]},
            turn=_turn(TrustLevel.TRUSTED),
            kill_switch=False,
        ).action
        == "ask"
    )

    # Symlink escaping home directory is not auto-approved
    escape_link = fake_home / "vault" / "escape.txt"
    escape_link.symlink_to(outside / "target.txt")
    assert (
        engine.evaluate(
            lane="main",
            tool_name="write_file",
            tool_args={"Path": str(escape_link)},
            turn=_turn(TrustLevel.TRUSTED),
            kill_switch=False,
        ).action
        == "ask"
    )


def test_build_approval_request_reason_across_sources_and_backends() -> None:
    from agy_pulse.policy import build_approval_request_reason

    # 1. Proactive android event + agy run_command toolSummary + triage brief
    android_turn = ActiveTurnContext(
        lane="main",
        turn_id="t_and",
        source="android",
        kind="android.notification.posted",
        trust=TrustLevel.UNTRUSTED,
        summary="토스 쉐어링크 출석 알림",
        request_context="MEMORY.md 규칙 일치 → 알림 dismiss 필요",
    )
    r1 = build_approval_request_reason(
        tool_name="run_command",
        tool_args={
            "CommandLine": 'agy-pulse android dismiss --key "0|viva.republica.toss|1|null|100"',
            "toolSummary": "규칙에 따라 토스 출석 알림 닫기",
        },
        turn=android_turn,
    )
    assert "규칙에 따라 토스 출석 알림 닫기" in r1
    assert "MEMORY.md 규칙 일치" in r1

    # Overlap deduplication: when toolSummary already contains background text, don't repeat it
    r1_dup = build_approval_request_reason(
        tool_name="run_command",
        tool_args={
            "CommandLine": 'agy-pulse android dismiss --key "k1"',
            "toolSummary": "MEMORY.md 규칙 일치 → 알림 dismiss 필요",
        },
        turn=android_turn,
    )
    assert r1_dup == "MEMORY.md 규칙 일치 → 알림 dismiss 필요"

    # 2. Direct user chat with specific toolSummary -> crisp single phrase without echoing chat prompt
    chat_turn = ActiveTurnContext(
        lane="main",
        turn_id="t_chat",
        source="android_chat",
        kind="android_chat.message",
        trust=TrustLevel.TRUSTED,
        summary="안드로이드 채팅 (Galaxy S25)",
        request_context="어제 온 쿠팡 프로모션 메일 3통 지워줘",
    )
    r2 = build_approval_request_reason(
        tool_name="run_command",
        tool_args={
            "CommandLine": "himalaya message delete 10 11 12",
            "toolSummary": "쿠팡 프로모션 메일 3건 삭제",
        },
        turn=chat_turn,
    )
    assert r2 == "쿠팡 프로모션 메일 3건 삭제"

    # 3. Direct chat + write_file (no toolSummary) -> falls back to action hint + user request
    r3 = build_approval_request_reason(
        tool_name="write_file",
        tool_args={"Path": "/Users/jeon/vault/meeting.md", "Content": "hello"},
        turn=chat_turn,
    )
    assert "meeting.md 파일 저장" in r3
    assert "요청: 어제 온 쿠팡 프로모션 메일 3통 지워줘" in r3

    # 4. Pre-tool commentary beats generic/missing toolSummary
    r4 = build_approval_request_reason(
        tool_name="write_file",
        tool_args={"Path": "/Users/jeon/vault/meeting.md"},
        turn=chat_turn,
        commentary="먼저 기존 메모를 읽었습니다.\n오늘 회의록을 meeting.md에 저장합니다.",
    )
    assert r4 == "오늘 회의록을 meeting.md에 저장합니다."

    # 5. Claude Bash description & Codex fileChange reason
    r_claude = build_approval_request_reason(
        tool_name="Bash",
        tool_args={"command": "himalaya message delete 99", "description": "스팸 메일 삭제"},
        turn=chat_turn,
    )
    assert r_claude == "스팸 메일 삭제"

    r_codex = build_approval_request_reason(
        tool_name="fileChange",
        tool_args={"paths": ["notes/todo.md"], "reason": "내일 미팅 할 일 항목 추가"},
        turn=chat_turn,
    )
    assert r_codex == "내일 미팅 할 일 항목 추가"

    # 6. Schedule turn with generic English toolSummary falls back cleanly
    sched_turn = ActiveTurnContext(
        lane="main",
        turn_id="t_sched",
        source="schedule",
        kind="schedule.main",
        trust=TrustLevel.TRUSTED,
        summary="agy-usage-watch",
        request_context="agy usage 확인해서 쿼터 80% 넘으면 알려줘",
    )
    r_sched = build_approval_request_reason(
        tool_name="run_command",
        tool_args={"CommandLine": "agy usage", "toolSummary": "Run command"},
        turn=sched_turn,
    )
    assert "agy-usage-watch" in r_sched
    assert "쿼터 80%" in r_sched

    # 7. Secrets in toolSummary are redacted before display
    r_secret = build_approval_request_reason(
        tool_name="run_command",
        tool_args={
            "CommandLine": "curl https://example.com",
            "toolSummary": "토큰 sk-proj-abcdefghijklmnopqrstuvwxyz12345 테스트",
        },
        turn=chat_turn,
    )
    assert "sk-proj-" not in r_secret
    assert "[REDACTED:OPENAI_KEY]" in r_secret


def test_hook_server_extracts_request_reason_from_transcript_and_installs_rule(tmp_path: Path) -> None:
    async def _run() -> None:
        cfg = PulseConfig(home_dir=tmp_path / "pulse")
        main_ws, triage_ws, _ = ensure_workspaces(cfg)
        # Approval reason rule is installed on main workspace only
        rule_file = main_ws / ".agents" / "rules" / "pulse-approval-reason.md"
        assert rule_file.is_file()
        assert "trigger: always_on" in rule_file.read_text(encoding="utf-8")
        assert not (triage_ws / ".agents" / "rules" / "pulse-approval-reason.md").exists()

        store = PulseStore(cfg.db_path)
        policy = PolicyEngine(cfg.policy, home_dir=cfg.home_dir, workspace_dir=main_ws)
        seen: list[ApprovalRequest] = []

        async def _on_req(req: ApprovalRequest) -> None:
            seen.append(req)
            hook_server.resolve_approval(req.id, approved=True, reason="ok")

        turn = ActiveTurnContext(
            lane="main",
            turn_id="t_tr",
            source="telegram",
            kind="telegram.message",
            trust=TrustLevel.TRUSTED,
            summary="Telegram 사용자 메시지",
            request_context="회의록 저장해줘",
        )
        hook_server = HookServer(
            socket_path=cfg.socket_path,
            policy=policy,
            store=store,
            get_active_turn=lambda lane: turn,
            is_kill_switch=lambda: False,
            on_approval_request=_on_req,
        )
        try:
            # 1. agy transcript PLANNER_RESPONSE with visible content (never exposes internal thinking)
            agy_tr = tmp_path / "agy_transcript.jsonl"
            agy_tr.write_text(
                "\n".join(
                    [
                        json.dumps({"type": "USER_INPUT", "content": "회의록 저장해줘"}),
                        json.dumps(
                            {
                                "type": "PLANNER_RESPONSE",
                                "thinking": "Internal English chain-of-thought that should not leak",
                                "content": "정리한 회의록을 vault 노트에 저장합니다.",
                            },
                            ensure_ascii=False,
                        ),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            await hook_server._handle_pre_tool(
                "main",
                {
                    "toolCall": {
                        "id": "tc_1",
                        "name": "write_file",
                        "args": {"Path": str(tmp_path / "meeting.md")},
                    },
                    "transcriptPath": str(agy_tr),
                },
            )
            assert len(seen) == 1
            assert seen[-1].request_reason == "정리한 회의록을 vault 노트에 저장합니다."

            # 2. agy transcript with ONLY thinking (empty content) -> falls back to action hint + user request, not raw thinking
            agy_tr_think = tmp_path / "agy_think_only.jsonl"
            agy_tr_think.write_text(
                "\n".join(
                    [
                        json.dumps({"type": "USER_INPUT", "content": "회의록 저장해줘"}),
                        json.dumps(
                            {
                                "type": "PLANNER_RESPONSE",
                                "thinking": "Internal English chain-of-thought that should not leak",
                                "content": "",
                            },
                            ensure_ascii=False,
                        ),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            await hook_server._handle_pre_tool(
                "main",
                {
                    "toolCall": {
                        "id": "tc_2",
                        "name": "write_file",
                        "args": {"Path": str(tmp_path / "meeting.md")},
                    },
                    "transcriptPath": str(agy_tr_think),
                },
            )
            assert "Internal English" not in seen[-1].request_reason
            assert "회의록 저장해줘" in seen[-1].request_reason

            # 3. Claude transcript assistant text paired with tool_use
            claude_tr = tmp_path / "claude_transcript.jsonl"
            claude_tr.write_text(
                "\n".join(
                    [
                        json.dumps({"type": "user", "message": {"content": "노트 수정해줘"}}),
                        json.dumps(
                            {
                                "type": "assistant",
                                "message": {
                                    "content": [
                                        {"type": "text", "text": "요청하신 마감 일자를 반영합니다."},
                                        {"type": "tool_use", "id": "toolu_9", "name": "Edit", "input": {"file_path": str(tmp_path / "meeting.md")}},
                                    ]
                                },
                            },
                            ensure_ascii=False,
                        ),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            await hook_server._handle_pre_tool(
                "main",
                {
                    "tool_name": "Edit",
                    "tool_use_id": "toolu_9",
                    "tool_input": {"file_path": str(tmp_path / "meeting.md")},
                    "transcript_path": str(claude_tr),
                },
            )
            assert seen[-1].request_reason == "요청하신 마감 일자를 반영합니다."
        finally:
            store.close()

    asyncio.run(_run())


def test_parse_safe_single_command_quoted_multiline_and_shell_parity(tmp_path: Path) -> None:
    """Quoted literal newlines are safe and match real POSIX/zsh tokenization; injection tricks remain blocked."""
    # 1. Safe quoted multiline commands
    multiline_json_cmd = (
        "python3 /Users/jeon/.agy-pulse/workspace/scripts/asset_ledger.py add --json '{\n"
        '  "date": "2026-12-23",\n'
        '  "amount": 15000,\n'
        '  "memo": "#점심 | 커피"\n'
        "}'"
    )
    toks = parse_safe_single_command(multiline_json_cmd)
    assert toks == [
        "python3",
        "/Users/jeon/.agy-pulse/workspace/scripts/asset_ledger.py",
        "add",
        "--json",
        '{\n  "date": "2026-12-23",\n  "amount": 15000,\n  "memo": "#점심 | 커피"\n}',
    ]

    dq_multiline_cmd = 'agy-pulse android reply --key "0|com.kakao.talk|42" --text "안녕하세요\n#일정 확인 부탁드립니다"'
    toks_dq = parse_safe_single_command(dq_multiline_cmd)
    assert toks_dq == [
        "agy-pulse",
        "android",
        "reply",
        "--key",
        "0|com.kakao.talk|42",
        "--text",
        "안녕하세요\n#일정 확인 부탁드립니다",
    ]

    # Escaped backslash followed by literal newline inside double quotes -> literal `\` + `\n`
    escaped_bs_cmd = 'python3 script.py --msg "line1\\\\\nline2"'
    toks_bs = parse_safe_single_command(escaped_bs_cmd)
    assert toks_bs == ["python3", "script.py", "--msg", "line1\\\nline2"]

    # Verify exact argv parity against real /bin/sh and /bin/zsh
    dump_argv = tmp_path / "dump_argv.py"
    dump_argv.write_text("import json, sys; print(json.dumps(sys.argv[1:]))\n", encoding="utf-8")
    for shell_bin in ("/bin/sh", "/bin/zsh"):
        if not Path(shell_bin).exists():
            continue
        for arg_expr in (
            "'{\n  \"a\": 1,\n  \"memo\": \"#tag | ok\"\n}'",
            '"안녕\n하세요"',
            '"line1\\\\\nline2"',
            r"\#literal-hash",
        ):
            cmd = f"{sys.executable} {dump_argv} --payload {arg_expr}"
            parsed = parse_safe_single_command(cmd)
            assert parsed is not None
            res = subprocess.run([shell_bin, "-c", cmd], capture_output=True, text=True, check=True)
            actual_args = json.loads(res.stdout)
            assert parsed[2:] == actual_args, f"Shell parity mismatch on {shell_bin} for {arg_expr!r}"

    # 2. Unsafe multiline / comment-smuggling / line-continuation / control-char commands MUST be rejected
    for bad in (
        # Unquoted newline = command separator
        "python3 script.py --json '{}'\nrm -rf /",
        # Carriage returns anywhere (spoofing / CRLF differential)
        "python3 script.py --json '{\r\n  \"a\": 1\r\n}'",
        'python3 script.py --msg "a\rb"',
        "python3 script.py --msg a\rb",
        # NUL byte
        "python3 script.py --msg 'a\x00b'",
        # Unquoted backslash-newline line continuation
        "python3 script.py \\\n--json '{}'",
        "python3 .en\\\nv",
        # Double-quoted backslash-newline line continuation (POSIX removes \<LF>)
        'python3 script.py ".en\\\nv"',
        # Unquoted '#' comment smuggling a quote to hide a second line command!
        "python3 script.py # '\nrm -rf /\n# '",
        "python3 script.py # trailing comment",
        # Command / variable expansion inside multiline double quotes
        'python3 script.py --msg "hello\n$(id)"',
        'python3 script.py --msg "hello\n`whoami`"',
        'python3 script.py --msg "hello\n$HOME"',
        # Unclosed multiline quote
        "python3 script.py --json '{\n  \"a\": 1",
    ):
        assert parse_safe_single_command(bad) is None, f"Expected None for unsafe command: {bad!r}"


def test_policy_quoted_multiline_allowlist_and_sensitive_path_guards(tmp_path: Path) -> None:
    home = tmp_path / "pulse_home"
    ws = home / "workspace"
    (ws / "scripts").mkdir(parents=True)
    script = ws / "scripts" / "asset_ledger.py"
    script.write_text("# dummy\n", encoding="utf-8")

    store = PulseStore(home / "pulse.db")
    try:
        engine = PolicyEngine(PolicyConfig(mode="hybrid"), home_dir=home, workspace_dir=ws, store=store)

        # 1. Multiline single-quoted JSON derives a normal script-runner shell_prefix rule
        multiline_cmd = (
            f"python3 {script} add --json '{{\n"
            '  "date": "2026-12-23",\n'
            '  "amount": 15000\n'
            "}'"
        )
        spec = engine.derive_allowlist_rule(
            tool_name="run_command",
            tool_args={"CommandLine": multiline_cmd},
            trust=TrustLevel.TRUSTED,
        )
        assert spec is not None
        assert spec.rule_type == "shell_prefix"
        assert spec.pattern == f"python3 {script}"

        # Save rule and verify subsequent multiline calls auto-approve while injections still ask
        store.add_allowlist_rule(
            rule_type=spec.rule_type,
            pattern=spec.pattern,
            trust_scope=spec.trust_scope,
            label=spec.label,
            created_by="android:test",
        )
        assert (
            engine.evaluate(
                lane="main",
                tool_name="run_command",
                tool_args={"CommandLine": multiline_cmd},
                turn=_turn(TrustLevel.TRUSTED),
                kill_switch=False,
            ).action
            == "auto_approve"
        )
        for injected in (
            f"{multiline_cmd}\nrm -rf /tmp/pwn",
            f"python3 {script} # '\nrm -rf /tmp/pwn\n# '",
            f'python3 {script} --json "{{\\\n  \\"a\\": 1}}"',
        ):
            assert (
                engine.evaluate(
                    lane="main",
                    tool_name="run_command",
                    tool_args={"CommandLine": injected},
                    turn=_turn(TrustLevel.TRUSTED),
                    kill_switch=False,
                ).action
                == "ask"
            ), f"Injected multiline command must not auto-approve: {injected!r}"
            assert (
                engine.derive_allowlist_rule(
                    tool_name="run_command",
                    tool_args={"CommandLine": injected},
                    trust=TrustLevel.TRUSTED,
                )
                is None
            )

        # 2. Newlines inside prefix tokens (binary / script name / subcommand / android action / --out) are refused
        for bad_prefix_cmd in (
            "python3 'weird\nscript.py' --dry-run",
            "'bad\nbin' arg",
            "agy-pulse android call 'ui.tap\n' --params '{}'",
            f"agy-pulse android call screen.capture --out '{ws / 'a\nb.jpg'}'",
        ):
            assert (
                engine.derive_allowlist_rule(
                    tool_name="run_command",
                    tool_args={"CommandLine": bad_prefix_cmd},
                    trust=TrustLevel.TRUSTED,
                )
                is None
            ), f"Expected None for newline in rule prefix: {bad_prefix_cmd!r}"

        # Subcommand with trailing newline does not match _SUBCMD_TOKEN_RE (does not include newline in pattern)
        git_nl_spec = engine.derive_allowlist_rule(
            tool_name="run_command",
            tool_args={"CommandLine": "git 'commit\n' -m 'hi'"},
            trust=TrustLevel.TRUSTED,
        )
        assert git_nl_spec is not None and "\n" not in git_nl_spec.pattern

        # 3. Android action with multiline quoted --text derives normal android_action rule
        and_multiline = engine.derive_allowlist_rule(
            tool_name="run_command",
            tool_args={"CommandLine": 'agy-pulse android reply --key "0|com.kakao.talk|1" --text "첫째 줄\n둘째 줄"'},
            trust=TrustLevel.TRUSTED,
        )
        assert and_multiline is not None
        assert and_multiline.rule_type == "android_action"
        assert and_multiline.pattern == "notification.reply"

        # 4. Quote-concatenation sensitive path obfuscation is denied even on an allowlisted script
        for obfuscated in (
            f"python3 {script} '.e''nv'",
            f'python3 {script} --file=".e""nv"',
            f"python3 {script} ./config.toml",
        ):
            cwd = home if "config.toml" in obfuscated else ws
            assert (
                engine.evaluate(
                    lane="main",
                    tool_name="run_command",
                    tool_args={"CommandLine": obfuscated},
                    turn=_turn(TrustLevel.TRUSTED),
                    kill_switch=False,
                    cwd=cwd,
                ).action
                == "deny"
            ), f"Expected deny for obfuscated sensitive path: {obfuscated!r}"
    finally:
        store.close()
