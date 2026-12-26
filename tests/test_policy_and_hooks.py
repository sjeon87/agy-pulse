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
from agy_pulse.policy import PolicyEngine, build_approval_request_reason
from agy_pulse.security import (
    SafeShellRedirect,
    is_safe_env_assignment,
    parse_safe_compound_command,
    parse_safe_single_command,
    redact_secrets,
    resolve_redirect_path,
)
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


def test_parse_safe_compound_command_and_shell_parity(tmp_path: Path) -> None:
    """Safe compound parser handles chains & bounded redirects with POSIX/zsh parity and rejects injections."""
    # 1. Realistic digest chains, pipelines, redirects, fd dups, escaped parens, multiline quotes
    c1 = (
        "mkdir -p /tmp/digest && "
        "find /tmp/digest -type f \\( -name '*.txt' -o -name '*.json' \\) -delete && "
        "/opt/skills/freshrss.sh headlines --hours 24 > /tmp/digest/headlines_raw.txt 2>&1 && "
        "wc -l /tmp/digest/headlines_raw.txt"
    )
    parsed = parse_safe_compound_command(c1)
    assert parsed is not None
    assert parsed.operators == ("&&", "&&", "&&")
    assert len(parsed.segments) == 4
    assert parsed.segments[0].argv == ("mkdir", "-p", "/tmp/digest")
    assert parsed.segments[1].argv == (
        "find",
        "/tmp/digest",
        "-type",
        "f",
        "(",
        "-name",
        "*.txt",
        "-o",
        "-name",
        "*.json",
        ")",
        "-delete",
    )
    assert parsed.segments[2].argv == ("/opt/skills/freshrss.sh", "headlines", "--hours", "24")
    assert parsed.segments[2].redirects == (
        SafeShellRedirect(fd=None, op=">", target="/tmp/digest/headlines_raw.txt", expand_tilde=False),
        SafeShellRedirect(fd=2, op=">&", target="1", expand_tilde=False),
    )
    assert parsed.segments[3].argv == ("wc", "-l", "/tmp/digest/headlines_raw.txt")

    # Pipeline + input redirect + /dev/null + no-space operators + prefix redirect + tilde semantics
    p_pipe = parse_safe_compound_command("wc -l < /tmp/in.txt 2>/dev/null|head -n 5; > ~/out.txt echo 'hi'")
    assert p_pipe is not None
    assert p_pipe.operators == ("|", ";")
    assert p_pipe.segments[0].redirects == (
        SafeShellRedirect(fd=None, op="<", target="/tmp/in.txt", expand_tilde=False),
        SafeShellRedirect(fd=2, op=">", target="/dev/null", expand_tilde=False),
    )
    assert p_pipe.segments[2].argv == ("echo", "hi")
    assert p_pipe.segments[2].redirects == (
        SafeShellRedirect(fd=None, op=">", target="~/out.txt", expand_tilde=True),
    )

    # Quoted ~ does NOT expand tilde, while unquoted ~/ DOES
    p_qt = parse_safe_compound_command("echo hi > '~/literal.txt'")
    assert p_qt is not None
    assert p_qt.segments[0].redirects[0].expand_tilde is False
    assert resolve_redirect_path(p_qt.segments[0].redirects[0], cwd=tmp_path) == (tmp_path / "~" / "literal.txt").resolve(strict=False)

    # Quoted "2">file treats "2" as argv, while unquoted 2>file treats 2 as stderr fd
    p_qfd = parse_safe_compound_command('echo "2">/tmp/out.txt')
    assert p_qfd is not None
    assert p_qfd.segments[0].argv == ("echo", "2")
    assert p_qfd.segments[0].redirects[0].fd is None

    p_ufd = parse_safe_compound_command("echo 2>/tmp/out.txt")
    assert p_ufd is not None
    assert p_ufd.segments[0].argv == ("echo",)
    assert p_ufd.segments[0].redirects[0].fd == 2

    # Real /bin/sh and /bin/zsh parity on IO_NUMBER vs quoted arg & redirect semantics
    for shell_bin in ("/bin/sh", "/bin/zsh"):
        if not Path(shell_bin).exists():
            continue
        out1 = tmp_path / f"out1_{Path(shell_bin).name}.txt"
        cmd_q = f'echo "2">{out1}'
        pq = parse_safe_compound_command(cmd_q)
        assert pq is not None and pq.segments[0].argv == ("echo", "2")
        subprocess.run([shell_bin, "-c", cmd_q], check=True)
        assert out1.read_text(encoding="utf-8").strip() == "2"

        out2 = tmp_path / f"out2_{Path(shell_bin).name}.txt"
        cmd_u = f"echo hi 2>{out2}"
        pu = parse_safe_compound_command(cmd_u)
        assert pu is not None and pu.segments[0].argv == ("echo", "hi") and pu.segments[0].redirects[0].fd == 2
        res = subprocess.run([shell_bin, "-c", cmd_u], capture_output=True, text=True, check=True)
        assert res.stdout.strip() == "hi"
        assert out2.read_text(encoding="utf-8") == ""

    # 2. Unsafe / ambiguous / injection / state-mutating compound commands MUST return None
    too_many = " && ".join(["ls"] * 17)
    for bad in (
        "",
        "&& ls",
        "ls &&",
        "ls ;",
        "ls |",
        "ls && ; wc",
        "ls | | wc",
        "ls |& wc",
        "ls & wc",
        "ls &",
        "> /tmp/only_redir",
        "ls >",
        "ls >> /tmp/a >",
        "ls >>> /tmp/a",
        "ls >| /tmp/a",
        "ls <> /tmp/a",
        "cat <<EOF",
        "cat <<< hi",
        "ls 3>/tmp/a",
        "ls 2>&3",
        "ls 2>&-",
        "ls >&/tmp/a",
        "ls <&0",
        "ls > /tmp/*",
        "ls > /tmp/file?.txt",
        "ls > /tmp/[ab].txt",
        "ls > ~root/a.txt",
        "ls > ''",
        "ls > '/tmp/a\nb.txt'",
        "ls && echo $(whoami)",
        'ls && echo "$(whoami)"',
        "ls && echo `id`",
        'ls && echo "$HOME"',
        "ls && echo ${HOME}",
        "(ls && wc)",
        "{ ls; wc; }",
        "ls /tmp/{a,b}",
        "diff <(ls /tmp) <(ls /var)",
        "ls # comment && wc",
        "ls && wc\nrm -rf /",
        "ls \\\n&& wc",
        "PATH=/tmp/evil ls && wc",
        'LD_PRELOAD="/tmp/evil.so" python3 app.py && wc -l /tmp/a',
        "cd /etc && cat passwd",
        "pushd /etc && ls",
        "if ls; then wc; fi",
        "for x in a b; do ls; done",
        "source /tmp/a && ls",
        ". /tmp/a && ls",
        "eval ls && wc",
        "export FOO=1 && ls",
        "alias ls=rm && ls",
        too_many,
    ):
        assert parse_safe_compound_command(bad) is None, f"Expected None for unsafe compound command: {bad!r}"


def test_policy_compound_commands_allowlist_and_security_boundaries(tmp_path: Path) -> None:
    """Compound shell commands support safe auto-evaluation, single shell_compound rules, and strict guards."""
    home = tmp_path / "pulse_home"
    ws = home / "workspace"
    (ws / "memory").mkdir(parents=True)
    vault = tmp_path / "vault"
    vault.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir(parents=True)
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir(parents=True)

    freshrss_sh = skills_dir / "freshrss.sh"
    papers_py = skills_dir / "freshrss_papers_candidates.py"
    extract_py = skills_dir / "extract_articles.py"

    store = PulseStore(home / "pulse.db")
    try:
        engine = PolicyEngine(
            PolicyConfig(mode="hybrid", allow_write_dirs=[str(vault)]),
            home_dir=home,
            workspace_dir=ws,
            store=store,
        )

        # --- 1. Exact 3 real-world digest compound commands derive shell_compound rules & auto-approve once saved ---
        cmd1 = (
            "mkdir -p /tmp/digest && "
            "find /tmp/digest -maxdepth 1 -type f -mtime +1 -delete && "
            f"{freshrss_sh} headlines --hours 24 > /tmp/digest/headlines_raw.txt && "
            "wc -l /tmp/digest/headlines_raw.txt"
        )
        cmd2 = (
            "mkdir -p /tmp/papers-digest && "
            "find /tmp/papers-digest -maxdepth 1 -type f && "
            f"python3 {papers_py} --hours 24 --out /tmp/papers-digest/candidates.json && "
            "wc -l /tmp/papers-digest/candidates.json"
        )
        cmd3 = (
            f"python3 {extract_py} /tmp/digest/selected.json > /tmp/digest/articles_extracted.txt && "
            "wc -l /tmp/digest/articles_extracted.txt"
        )

        for idx, cmd in enumerate((cmd1, cmd2, cmd3), start=1):
            # Initially asks on trusted turn
            dec_before = engine.evaluate(
                lane="main",
                tool_name="run_command",
                tool_args={"CommandLine": cmd},
                turn=_turn(TrustLevel.TRUSTED),
                kill_switch=False,
            )
            assert dec_before.action == "ask", f"cmd{idx} should ask before allowlisting"

            spec = engine.derive_allowlist_rule(
                tool_name="run_command",
                tool_args={"CommandLine": cmd},
                trust=TrustLevel.TRUSTED,
            )
            assert spec is not None, f"cmd{idx} should derive a shell_compound rule"
            assert spec.rule_type == "shell_compound"
            assert spec.trust_scope == "trusted"
            assert len(spec.label) <= 120

            req = ApprovalRequest(
                id=f"apr_{idx}",
                lane="main",
                tool_name="run_command",
                tool_args={"CommandLine": cmd},
                summary=dec_before.summary,
                reason=dec_before.reason,
                turn_source="telegram",
                turn_trust=TrustLevel.TRUSTED,
                allow_rule_type=spec.rule_type,
                allow_rule_pattern=spec.pattern,
                allow_rule_trust_scope=spec.trust_scope,
                allow_rule_label=spec.label,
            )
            assert req.can_always_allow is True

            store.add_allowlist_rule(
                rule_type=spec.rule_type,
                pattern=spec.pattern,
                trust_scope=spec.trust_scope,
                label=spec.label,
                created_by="telegram:user",
            )

            # Now auto-approves on trusted turn
            dec_after = engine.evaluate(
                lane="main",
                tool_name="run_command",
                tool_args={"CommandLine": cmd},
                turn=_turn(TrustLevel.TRUSTED),
                kill_switch=False,
            )
            assert dec_after.action == "auto_approve", f"cmd{idx} should auto_approve after saving shell_compound"

            # Still asks on untrusted turn while trust_scope == "trusted"
            dec_untrusted = engine.evaluate(
                lane="main",
                tool_name="run_command",
                tool_args={"CommandLine": cmd},
                turn=_turn(TrustLevel.UNTRUSTED, "email"),
                kill_switch=False,
            )
            assert dec_untrusted.action == "ask", f"cmd{idx} must ask on untrusted turn when scope=trusted"

            # Kill switch still denies
            dec_kill = engine.evaluate(
                lane="main",
                tool_name="run_command",
                tool_args={"CommandLine": cmd},
                turn=_turn(TrustLevel.TRUSTED),
                kill_switch=True,
            )
            assert dec_kill.action == "deny"

        # Verify cmd1 also matches with varied safe args/output under /tmp or allow_write_dirs,
        # and does NOT over-match single commands, different scripts, extra segments, or unsafe flags/paths.
        cmd1_varied = (
            "mkdir -p /tmp/digest/run2 && "
            "find /tmp/digest/run2 -type f && "
            f"{freshrss_sh} headlines --hours 48 > {vault / 'headlines.txt'} && "
            f"wc -l {vault / 'headlines.txt'}"
        )
        assert (
            engine.evaluate(
                lane="main",
                tool_name="run_command",
                tool_args={"CommandLine": cmd1_varied},
                turn=_turn(TrustLevel.TRUSTED),
                kill_switch=False,
            ).action
            == "auto_approve"
        )

        # Single subcommand does NOT match shell_compound
        assert (
            engine.evaluate(
                lane="main",
                tool_name="run_command",
                tool_args={"CommandLine": "mkdir -p /tmp/other"},
                turn=_turn(TrustLevel.TRUSTED),
                kill_switch=False,
            ).action
            == "ask"
        )

        # Spoofed script path, extra segment, unsafe redirect, or dangerous find flags MUST NOT match
        for tampered in (
            f"python3 /tmp/evil_extract.py /tmp/digest/a.json > /tmp/digest/out.txt && wc -l /tmp/digest/out.txt",
            f"{cmd3} && echo extra",
            f"python3 {extract_py} /tmp/digest/a.json > {outside / 'leak.txt'} && wc -l /tmp/digest/a.json",
            f"python3 {extract_py} /tmp/digest/a.json > /tmp/digest/ok.txt > {outside / 'leak.txt'} && wc -l /tmp/digest/ok.txt",
            (
                "mkdir -p /tmp/digest && "
                f"find {vault} -type f -delete && "
                f"{freshrss_sh} headlines > /tmp/digest/raw.txt && "
                "wc -l /tmp/digest/raw.txt"
            ),
            (
                "mkdir -p /tmp/digest && "
                "find /tmp/digest -exec rm -rf {} \\; && "
                f"{freshrss_sh} headlines > /tmp/digest/raw.txt && "
                "wc -l /tmp/digest/raw.txt"
            ),
            (
                "mkdir -p /tmp/digest && "
                "find /tmp -delete && "
                f"{freshrss_sh} headlines > /tmp/digest/raw.txt && "
                "wc -l /tmp/digest/raw.txt"
            ),
            (
                "mkdir -p /tmp/digest && "
                "find /tmp/digest -L -delete && "
                f"{freshrss_sh} headlines > /tmp/digest/raw.txt && "
                "wc -l /tmp/digest/raw.txt"
            ),
        ):
            assert (
                engine.evaluate(
                    lane="main",
                    tool_name="run_command",
                    tool_args={"CommandLine": tampered},
                    turn=_turn(TrustLevel.TRUSTED),
                    kill_switch=False,
                ).action
                == "ask"
            ), f"Tampered compound command must not auto-approve: {tampered}"

        # --- 2. Upgrading a shell_compound rule to trust_scope="any" permits untrusted runs (including /tmp) ---
        cmd3_untrusted_spec = engine.derive_allowlist_rule(
            tool_name="run_command",
            tool_args={"CommandLine": cmd3},
            trust=TrustLevel.UNTRUSTED,
        )
        assert cmd3_untrusted_spec is not None and cmd3_untrusted_spec.trust_scope == "any"
        store.add_allowlist_rule(
            rule_type=cmd3_untrusted_spec.rule_type,
            pattern=cmd3_untrusted_spec.pattern,
            trust_scope=cmd3_untrusted_spec.trust_scope,
            label=cmd3_untrusted_spec.label,
        )
        assert (
            engine.evaluate(
                lane="main",
                tool_name="run_command",
                tool_args={"CommandLine": cmd3},
                turn=_turn(TrustLevel.UNTRUSTED, "email"),
                kill_switch=False,
            ).action
            == "auto_approve"
        )
        # Untrusted turn STILL cannot redirect into trusted-only allow_write_dirs (vault) without file_dir(any)
        assert (
            engine.evaluate(
                lane="main",
                tool_name="run_command",
                tool_args={"CommandLine": f"python3 {extract_py} /tmp/a.json > {vault / 'u.txt'} && wc -l /tmp/a.json"},
                turn=_turn(TrustLevel.UNTRUSTED, "email"),
                kill_switch=False,
            ).action
            == "ask"
        )
        assert (
            engine.derive_allowlist_rule(
                tool_name="run_command",
                tool_args={"CommandLine": f"python3 {extract_py} /tmp/a.json > {vault / 'u.txt'} && wc -l /tmp/a.json"},
                trust=TrustLevel.UNTRUSTED,
            )
            is None
        )

        # --- 3. Individually allowlisted segments + read-only chains auto-approve without shell_compound ---
        assert (
            engine.evaluate(
                lane="main",
                tool_name="run_command",
                tool_args={"CommandLine": "ls /tmp 2>/dev/null | wc -l"},
                turn=_turn(TrustLevel.UNTRUSTED, "email"),
                kill_switch=False,
            ).action
            == "auto_approve"
        )
        # Read-only + /tmp redirect: trusted hybrid auto-approves, untrusted hybrid asks, strict asks
        tmp_redir_read = "ls /tmp > /tmp/digest/ls_out.txt && wc -l /tmp/digest/ls_out.txt"
        assert (
            engine.evaluate(
                lane="main",
                tool_name="run_command",
                tool_args={"CommandLine": tmp_redir_read},
                turn=_turn(TrustLevel.TRUSTED),
                kill_switch=False,
            ).action
            == "auto_approve"
        )
        assert (
            engine.evaluate(
                lane="main",
                tool_name="run_command",
                tool_args={"CommandLine": tmp_redir_read},
                turn=_turn(TrustLevel.UNTRUSTED, "email"),
                kill_switch=False,
            ).action
            == "ask"
        )
        strict_engine = PolicyEngine(PolicyConfig(mode="strict"), home_dir=home, workspace_dir=ws, store=store)
        assert (
            strict_engine.evaluate(
                lane="main",
                tool_name="run_command",
                tool_args={"CommandLine": tmp_redir_read},
                turn=_turn(TrustLevel.TRUSTED),
                kill_switch=False,
            ).action
            == "ask"
        )

        # Single command with safe redirect derives shell_prefix and enables compound use with read commands
        other_py = skills_dir / "helper.py"
        single_redir_cmd = f"python3 {other_py} --mode fast > /tmp/digest/helper.txt"
        single_spec = engine.derive_allowlist_rule(
            tool_name="run_command",
            tool_args={"CommandLine": single_redir_cmd},
            trust=TrustLevel.TRUSTED,
        )
        assert single_spec is not None
        assert single_spec.rule_type == "shell_prefix"
        assert single_spec.pattern == f"python3 {other_py}"
        store.add_allowlist_rule(
            rule_type=single_spec.rule_type,
            pattern=single_spec.pattern,
            trust_scope=single_spec.trust_scope,
            label=single_spec.label,
        )
        assert (
            engine.evaluate(
                lane="main",
                tool_name="run_command",
                tool_args={"CommandLine": f"{single_redir_cmd} && wc -l /tmp/digest/helper.txt"},
                turn=_turn(TrustLevel.TRUSTED),
                kill_switch=False,
            ).action
            == "auto_approve"
        )

        # Saved file_dir rule also allows output redirection to that directory
        store.add_allowlist_rule(
            rule_type="file_dir",
            pattern=str(outside.resolve()),
            trust_scope="trusted",
            label="파일 쓰기 (outside)",
        )
        assert (
            engine.evaluate(
                lane="main",
                tool_name="run_command",
                tool_args={"CommandLine": f"python3 {other_py} > {outside / 'ok.txt'} && wc -l {outside / 'ok.txt'}"},
                turn=_turn(TrustLevel.TRUSTED),
                kill_switch=False,
            ).action
            == "auto_approve"
        )

        # --- 4. Protected hook paths, sensitive paths, symlink escape, and unsafe commands ---
        auto_engine = PolicyEngine(PolicyConfig(mode="autonomous"), home_dir=home, workspace_dir=ws, store=store)
        hook_target = ws / ".agents" / "hooks" / "pre_tool.py"
        assert (
            auto_engine.evaluate(
                lane="main",
                tool_name="run_command",
                tool_args={"CommandLine": f"echo pwn > {hook_target} && wc -l {hook_target}"},
                turn=_turn(TrustLevel.TRUSTED),
                kill_switch=False,
            ).action
            == "deny"
        )
        assert (
            engine.derive_allowlist_rule(
                tool_name="run_command",
                tool_args={"CommandLine": f"echo pwn > {hook_target} && wc -l {hook_target}"},
                trust=TrustLevel.TRUSTED,
            )
            is None
        )

        # Sensitive path obfuscation in compound command & input/output redirects -> deny
        for sens_cmd in (
            f"mkdir -p /tmp/digest && cat '.e''nv' > /tmp/digest/leak.txt",
            "wc -l < '.e''nv'",
            f"echo hi > {home / '.env'} && ls /tmp",
            f"python3 {other_py} > {home / 'config.toml'} && wc -l /tmp/a",
        ):
            assert (
                engine.evaluate(
                    lane="main",
                    tool_name="run_command",
                    tool_args={"CommandLine": sens_cmd},
                    turn=_turn(TrustLevel.TRUSTED),
                    kill_switch=False,
                    cwd=ws,
                ).action
                == "deny"
            ), f"Expected deny for sensitive compound command: {sens_cmd}"
            assert (
                engine.derive_allowlist_rule(
                    tool_name="run_command",
                    tool_args={"CommandLine": sens_cmd},
                    trust=TrustLevel.TRUSTED,
                    cwd=ws,
                )
                is None
            )

        # Symlink inside /tmp pointing to protected hook path -> deny; pointing to disallowed dir -> ask & no rule
        tmp_probe_dir = Path("/tmp") / f"agy_pulse_test_{os.getpid()}"
        tmp_probe_dir.mkdir(parents=True, exist_ok=True)
        try:
            unallowed_dir = tmp_path / "forbidden_dir"
            unallowed_dir.mkdir()
            hook_link = tmp_probe_dir / "hook_link.py"
            out_link = tmp_probe_dir / "out_link.txt"
            hook_link.symlink_to(hook_target)
            out_link.symlink_to(unallowed_dir / "target.txt")

            assert (
                engine.evaluate(
                    lane="main",
                    tool_name="run_command",
                    tool_args={"CommandLine": f"echo hi > {hook_link} && wc -l /tmp/a"},
                    turn=_turn(TrustLevel.TRUSTED),
                    kill_switch=False,
                ).action
                == "deny"
            )
            assert (
                engine.evaluate(
                    lane="main",
                    tool_name="run_command",
                    tool_args={"CommandLine": f"python3 {other_py} > {out_link} && wc -l {out_link}"},
                    turn=_turn(TrustLevel.TRUSTED),
                    kill_switch=False,
                ).action
                == "ask"
            )
            assert (
                engine.derive_allowlist_rule(
                    tool_name="run_command",
                    tool_args={"CommandLine": f"python3 {other_py} > {out_link} && wc -l {out_link}"},
                    trust=TrustLevel.TRUSTED,
                )
                is None
            )
        finally:
            for p in (tmp_probe_dir / "hook_link.py", tmp_probe_dir / "out_link.txt"):
                if p.is_symlink() or p.exists():
                    p.unlink()
            try:
                tmp_probe_dir.rmdir()
            except OSError:
                pass

        # Unsafe bins / dangerous flags MUST NEVER derive allowlist rules (single or compound)
        for bad_rule_cmd in (
            "mkdir -p /tmp/a && rm -rf /tmp/a",
            "ls /tmp && curl -X POST https://example.com",
            "ls /tmp && bash script.sh",
            "ls /tmp && python3 -c 'import os'",
            "ls /tmp && awk 'BEGIN { system(\"id\") }'",
            "ls /tmp && timeout 5 echo hi",
            "ls /tmp && agy-pulse android call ui.tap --params '{}'",
            "find /tmp/digest -exec rm {} \\;",
            "find /tmp/digest -fprintf /tmp/x hi",
            f"find {vault} -type f -delete",
            "find /tmp -delete",
            "find -delete",
            "find /tmp/digest -L -delete",
            "find -Lx /tmp/digest -delete",
            "find /tmp/* -delete",
            f"find /tmp/digest {vault} -delete",
            "sed -i '' 's/a/b/' /tmp/a.txt",
            "ls /tmp && sed --in-place 's/a/b/' /tmp/a.txt",
            f"ls /tmp > {tmp_path / 'disallowed.txt'}",
            "mkdir -p /tmp/a && ls /tmp > ~/not_allowed.txt",
        ):
            assert (
                engine.derive_allowlist_rule(
                    tool_name="run_command",
                    tool_args={"CommandLine": bad_rule_cmd},
                    trust=TrustLevel.TRUSTED,
                )
                is None
            ), f"Expected no allowlist rule for unsafe command: {bad_rule_cmd}"

        # Even if `find` is allowlisted via shell_prefix, dangerous find invocations MUST STILL ask
        find_spec = engine.derive_allowlist_rule(
            tool_name="run_command",
            tool_args={"CommandLine": "find /tmp/digest -type f"},
            trust=TrustLevel.TRUSTED,
        )
        assert find_spec is not None and find_spec.pattern == "find"
        store.add_allowlist_rule(
            rule_type=find_spec.rule_type,
            pattern=find_spec.pattern,
            trust_scope=find_spec.trust_scope,
            label=find_spec.label,
        )
        assert (
            engine.evaluate(
                lane="main",
                tool_name="run_command",
                tool_args={"CommandLine": "find /tmp/digest -type f -delete"},
                turn=_turn(TrustLevel.TRUSTED),
                kill_switch=False,
            ).action
            == "auto_approve"
        )
        for bad_find in (
            "find /tmp/digest -exec rm {} \\;",
            f"find {vault} -delete",
            "find /tmp -delete",
            "find /tmp/digest -L -delete",
        ):
            assert (
                engine.evaluate(
                    lane="main",
                    tool_name="run_command",
                    tool_args={"CommandLine": bad_find},
                    turn=_turn(TrustLevel.TRUSTED),
                    kill_switch=False,
                ).action
                == "ask"
            ), f"Dangerous find must not match saved find shell_prefix: {bad_find}"
    finally:
        store.close()


def test_hook_server_compound_command_always_allow_roundtrip(tmp_path: Path) -> None:
    """HookServer exposes can_always_allow for safe compound commands, persists shell_compound, and auto-approves next call."""

    async def _run() -> None:
        home = tmp_path / "pulse"
        ws = home / "workspace"
        (ws / "memory").mkdir(parents=True)
        store = PulseStore(home / "pulse.db")
        policy = PolicyEngine(PolicyConfig(mode="hybrid"), home_dir=home, workspace_dir=ws, store=store)

        seen_reqs: list[ApprovalRequest] = []

        async def _on_req(req: ApprovalRequest) -> None:
            seen_reqs.append(req)
            hook_server.resolve_approval(req.id, approved=True, always=True, actor="telegram:1")

        hook_server = HookServer(
            socket_path=home / "run" / "hook.sock",
            policy=policy,
            store=store,
            get_active_turn=lambda lane: _turn(TrustLevel.TRUSTED),
            is_kill_switch=lambda: False,
            on_approval_request=_on_req,
        )

        try:
            cmd = (
                "python3 /opt/skills/extract_articles.py /tmp/digest/sel.json > /tmp/digest/out.txt && "
                "wc -l /tmp/digest/out.txt"
            )
            # 1st call asks, exposes can_always_allow with shell_compound, and saves the rule
            resp1 = await hook_server.evaluate_and_approve(
                "main",
                "run_command",
                {"CommandLine": cmd, "toolSummary": "다이제스트 기사 본문 추출"},
            )
            assert resp1["decision"] == "auto_approve"
            assert len(seen_reqs) == 1
            req1 = seen_reqs[0]
            assert req1.can_always_allow is True
            assert req1.allow_rule_type == "shell_compound"
            assert req1.saved_rule_id != ""
            assert "복합 셸" in req1.allow_rule_label

            # 2nd call with different safe args & /tmp output auto-approves without prompting again
            cmd2 = (
                "python3 /opt/skills/extract_articles.py /tmp/digest/sel2.json > /tmp/digest/out2.txt && "
                "wc -l /tmp/digest/out2.txt"
            )
            resp2 = await hook_server.evaluate_and_approve(
                "main",
                "run_command",
                {"CommandLine": cmd2, "toolSummary": "다이제스트 기사 본문 추출"},
            )
            assert resp2["decision"] == "auto_approve"
            assert len(seen_reqs) == 1

            # Deleting the saved rule revokes auto-approval immediately
            assert store.delete_allowlist_rule(req1.saved_rule_id) is not None
            resp3 = await hook_server.evaluate_and_approve(
                "main",
                "run_command",
                {"CommandLine": cmd2},
            )
            assert resp3["decision"] == "auto_approve"
            assert len(seen_reqs) == 2
        finally:
            store.close()

    asyncio.run(_run())


def test_safe_leading_env_assignments_parsing_and_shell_parity(tmp_path: Path) -> None:
    """Benign leading env prefixes (TZ, LC_*, NO_COLOR, etc.) parse cleanly with real sh/zsh parity; unsafe vars are rejected."""
    # 1. Validator allowlist / denylist checks
    for name, val in (
        ("TZ", "Asia/Seoul"),
        ("TZ", "UTC"),
        ("TZ", "Etc/GMT-9"),
        ("TZ", "America/Argentina/Buenos_Aires"),
        ("TZ", "KST-9"),
        ("LANG", "ko_KR.UTF-8"),
        ("LC_ALL", "C"),
        ("LC_ALL", "C.UTF-8"),
        ("LC_TIME", "en_US.UTF-8"),
        ("TERM", "xterm-256color"),
        ("TERM", "dumb"),
        ("NO_COLOR", "1"),
        ("FORCE_COLOR", "0"),
        ("CI", "true"),
        ("COLUMNS", "120"),
        ("LINES", "40"),
        ("PYTHONUNBUFFERED", "1"),
        ("PYTHONUTF8", "1"),
        ("GIT_TERMINAL_PROMPT", "0"),
    ):
        assert is_safe_env_assignment(name, val) is True, f"Expected safe env: {name}={val!r}"

    for name, val in (
        ("TZ", ""),
        ("TZ", ":/etc/passwd"),
        ("TZ", "/etc/passwd"),
        ("TZ", "Asia/../etc/passwd"),
        ("TZ", "Asia//Seoul"),
        ("TZ", "Asia/Seoul/"),
        ("TZ", "."),
        ("TZ", "Asia/Seoul\n"),
        ("TZ", "$(id)"),
        ("LC_ALL", "/tmp/locale"),
        ("LC_ALL", "../evil"),
        ("LANG", ""),
        ("TERM", "../xterm"),
        ("TERM", "/etc/passwd"),
        ("COLUMNS", "0"),
        ("COLUMNS", "99999"),
        ("PYTHONUNBUFFERED", "yes"),
        ("PATH", "/tmp/evil"),
        ("LD_PRELOAD", "/tmp/evil.so"),
        ("DYLD_INSERT_LIBRARIES", "/tmp/evil.dylib"),
        ("PYTHONPATH", "/tmp/evil"),
        ("PYTHONSTARTUP", "/tmp/evil.py"),
        ("PAGER", "cat"),
        ("GIT_PAGER", "cat"),
        ("GIT_SSH_COMMAND", "ssh"),
        ("BASH_ENV", "/tmp/evil.sh"),
        ("HOME", "/tmp/fake"),
        ("FOO", "bar"),
    ):
        assert is_safe_env_assignment(name, val) is False, f"Expected unsafe env: {name}={val!r}"

    # 2. Single-command parser strips strictly benign leading env prefixes and preserves args
    assert parse_safe_single_command('TZ=Asia/Seoul date -v+10M +"%Y-%m-%dT%H:%M:%S%z"') == [
        "date",
        "-v+10M",
        "+%Y-%m-%dT%H:%M:%S%z",
    ]
    assert parse_safe_single_command('TZ="Asia/Seoul" date +"%Y-%m-%d"') == ["date", "+%Y-%m-%d"]
    assert parse_safe_single_command("TZ=Asia/'Seoul' date") == ["date"]
    assert parse_safe_single_command('LC_ALL=C TZ=Asia/Seoul NO_COLOR=1 date +"%Z"') == ["date", "+%Z"]
    # Non-leading VAR=val remains a normal command argument
    assert parse_safe_single_command("echo TZ=Asia/Seoul") == ["echo", "TZ=Asia/Seoul"]
    assert parse_safe_single_command("python3 script.py --tz=Asia/Seoul") == ["python3", "script.py", "--tz=Asia/Seoul"]

    # 3. Compound-command parser extracts per-segment env cleanly
    parsed_cmp = parse_safe_compound_command(
        'TZ=Asia/Seoul date -v+10M +"%Y-%m-%dT%H:%M:%S%z" && LC_ALL=C ls /tmp'
    )
    assert parsed_cmp is not None
    assert len(parsed_cmp.segments) == 2
    assert parsed_cmp.segments[0].env == (("TZ", "Asia/Seoul"),)
    assert parsed_cmp.segments[0].argv == ("date", "-v+10M", "+%Y-%m-%dT%H:%M:%S%z")
    assert parsed_cmp.segments[1].env == (("LC_ALL", "C"),)
    assert parsed_cmp.segments[1].argv == ("ls", "/tmp")

    for redir_env_cmd in (
        "TZ=Asia/Seoul 2>/dev/null date +%Z",
        "2>/dev/null TZ=Asia/Seoul date +%Z",
    ):
        p = parse_safe_compound_command(redir_env_cmd)
        assert p is not None and len(p.segments) == 1
        assert p.segments[0].env == (("TZ", "Asia/Seoul"),)
        assert p.segments[0].argv == ("date", "+%Z")
        assert p.segments[0].redirects == (SafeShellRedirect(fd=2, op=">", target="/dev/null", expand_tilde=False),)

    p_arg = parse_safe_compound_command("echo > /tmp/out TZ=Asia/Seoul")
    assert p_arg is not None and p_arg.segments[0].env == ()
    assert p_arg.segments[0].argv == ("echo", "TZ=Asia/Seoul")

    # 4. Disallowed / obfuscated / bare env assignments MUST be rejected by BOTH parsers
    too_many_env = " ".join(f"TZ=UTC" for _ in range(9)) + " date"
    for bad in (
        "TZ=Asia/Seoul",
        "TZ=Asia/Seoul > /tmp/out",
        "TZ=Asia/Seoul && ls",
        'TZ="" date',
        "'TZ=Asia/Seoul' date",
        '"TZ=Asia/Seoul" date',
        r"TZ\=Asia/Seoul date",
        r"T\Z=Asia/Seoul date",
        "TZ+=Asia/Seoul date",
        "PATH=/tmp/evil date",
        "PATH+=/tmp/evil date",
        "TZ=Asia/Seoul PATH=/tmp/evil date",
        "TZ=Asia/Seoul > /tmp/out PATH=/tmp/evil date",
        "LD_PRELOAD=/tmp/evil.so date",
        "DYLD_INSERT_LIBRARIES=/tmp/evil.dylib date",
        "PYTHONPATH=/tmp/evil python3 script.py",
        "PAGER='sh -c id' git log",
        "GIT_SSH_COMMAND='evil' git status",
        "TZ=:/etc/passwd date",
        "TZ=/etc/passwd date",
        "TZ=Asia/../etc/passwd date",
        "TZ=$HOME date",
        'TZ="$(id)" date',
        "TZ=Asia/Seoul eval date",
        "TZ=Asia/Seoul cd /tmp",
        "TZ=Asia/Seoul export FOO=1",
        "TZ=Asia/Seoul '' date",
        too_many_env,
    ):
        assert parse_safe_single_command(bad) is None, f"Single parser must reject: {bad!r}"
        assert parse_safe_compound_command(bad) is None, f"Compound parser must reject: {bad!r}"

    # 5. Real /bin/sh and /bin/zsh parity check for leading env + argv semantics
    probe = tmp_path / "probe_env.py"
    probe.write_text(
        "import json, os, sys; print(json.dumps({'tz': os.environ.get('TZ'), 'lc': os.environ.get('LC_ALL'), 'argv': sys.argv[1:]}))\n",
        encoding="utf-8",
    )
    for shell_bin in ("/bin/sh", "/bin/zsh"):
        if not Path(shell_bin).exists():
            continue
        for cmd, expected_tz, expected_lc, expected_args in (
            (f"TZ=Asia/Seoul {sys.executable} {probe} a b", "Asia/Seoul", None, ["a", "b"]),
            (f'TZ="Asia/Seoul" {sys.executable} {probe} --fmt "%Y-%m-%d"', "Asia/Seoul", None, ["--fmt", "%Y-%m-%d"]),
            (f"TZ=Asia/'Seoul' {sys.executable} {probe} ok", "Asia/Seoul", None, ["ok"]),
            (f"LC_ALL=C TZ=UTC {sys.executable} {probe} x", "UTC", "C", ["x"]),
            (f"2>/dev/null TZ=Asia/Seoul {sys.executable} {probe} y", "Asia/Seoul", None, ["y"]),
        ):
            single = parse_safe_single_command(cmd)
            comp = parse_safe_compound_command(cmd)
            assert comp is not None and len(comp.segments) == 1
            parsed_argv = single if single is not None else list(comp.segments[0].argv)
            res = subprocess.run([shell_bin, "-c", cmd], capture_output=True, text=True, check=True)
            data = json.loads(res.stdout)
            assert data["tz"] == expected_tz, f"TZ mismatch on {shell_bin} for {cmd!r}"
            if expected_lc is not None:
                assert data["lc"] == expected_lc, f"LC_ALL mismatch on {shell_bin} for {cmd!r}"
            assert parsed_argv[2:] == data["argv"] == expected_args


def test_policy_safe_leading_env_auto_approve_allowlist_and_guards(tmp_path: Path) -> None:
    """Safe leading env vars (like TZ=Asia/Seoul) work seamlessly with read-only auto-approve and always-allow rules."""
    home = tmp_path / "pulse"
    ws = home / "workspace"
    (ws / "memory").mkdir(parents=True)
    scripts = ws / "scripts"
    scripts.mkdir()
    script = scripts / "calc_due.py"
    script.write_text("# dummy\n", encoding="utf-8")

    store = PulseStore(home / "pulse.db")
    try:
        engine = PolicyEngine(PolicyConfig(mode="hybrid"), home_dir=home, workspace_dir=ws, store=store)
        strict_engine = PolicyEngine(PolicyConfig(mode="strict"), home_dir=home, workspace_dir=ws, store=store)

        # 1. Exact `TZ=Asia/Seoul date ...` command auto-approves as read-only (hybrid, strict, trusted, untrusted, zsh-wrapped)
        tz_date_cmd = 'TZ=Asia/Seoul date -v+10M +"%Y-%m-%dT%H:%M:%S%z"'
        for eng in (engine, strict_engine):
            for trust in (TrustLevel.TRUSTED, TrustLevel.UNTRUSTED):
                dec = eng.evaluate(
                    lane="main",
                    tool_name="run_command",
                    tool_args={"CommandLine": tz_date_cmd},
                    turn=_turn(trust, "android_chat"),
                    kill_switch=False,
                )
                assert dec.action == "auto_approve"
                assert "read-only" in dec.reason.lower()

        # Wrapped in `/bin/zsh -lc '...'` (Codex-style) also auto-approves
        assert (
            engine.evaluate(
                lane="main",
                tool_name="run_command",
                tool_args={"command": ["/bin/zsh", "-lc", tz_date_cmd]},
                turn=_turn(TrustLevel.TRUSTED, "android_chat"),
                kill_switch=False,
            ).action
            == "auto_approve"
        )

        # Quoted metacharacter + benign env on read-only command auto-approves
        assert (
            engine.evaluate(
                lane="main",
                tool_name="run_command",
                tool_args={"CommandLine": 'LC_ALL=C TZ=Asia/Seoul git log --format="%h | %s" -n 5'},
                turn=_turn(TrustLevel.UNTRUSTED, "email"),
                kill_switch=False,
            ).action
            == "auto_approve"
        )

        # Trusted daemon command with benign env auto-approves on trusted hybrid, asks on untrusted or strict
        tz_sched = 'TZ=Asia/Seoul agy-pulse schedule add --in 10m "check"'
        assert (
            engine.evaluate(
                lane="main",
                tool_name="run_command",
                tool_args={"CommandLine": tz_sched},
                turn=_turn(TrustLevel.TRUSTED),
                kill_switch=False,
            ).action
            == "auto_approve"
        )
        assert (
            engine.evaluate(
                lane="main",
                tool_name="run_command",
                tool_args={"CommandLine": tz_sched},
                turn=_turn(TrustLevel.UNTRUSTED, "email"),
                kill_switch=False,
            ).action
            == "ask"
        )
        assert (
            strict_engine.evaluate(
                lane="main",
                tool_name="run_command",
                tool_args={"CommandLine": tz_sched},
                turn=_turn(TrustLevel.TRUSTED),
                kill_switch=False,
            ).action
            == "ask"
        )

        # Kill switch & triage lane still deny
        assert (
            engine.evaluate(
                lane="main",
                tool_name="run_command",
                tool_args={"CommandLine": tz_date_cmd},
                turn=_turn(TrustLevel.TRUSTED),
                kill_switch=True,
            ).action
            == "deny"
        )
        assert (
            engine.evaluate(
                lane="triage",
                tool_name="run_command",
                tool_args={"CommandLine": tz_date_cmd},
                turn=_turn(TrustLevel.TRUSTED),
                kill_switch=False,
            ).action
            == "deny"
        )

        # 2. Non-readonly command with benign env derives a clean shell_prefix rule and matches subsequent runs
        script_cmd = f"TZ=Asia/Seoul python3 {script} --minutes 10"
        assert (
            engine.evaluate(
                lane="main",
                tool_name="run_command",
                tool_args={"CommandLine": script_cmd},
                turn=_turn(TrustLevel.TRUSTED),
                kill_switch=False,
            ).action
            == "ask"
        )
        spec = engine.derive_allowlist_rule(
            tool_name="run_command",
            tool_args={"CommandLine": script_cmd},
            trust=TrustLevel.TRUSTED,
        )
        assert spec is not None
        assert spec.rule_type == "shell_prefix"
        assert spec.pattern == f"python3 {script}"

        store.add_allowlist_rule(
            rule_type=spec.rule_type,
            pattern=spec.pattern,
            trust_scope=spec.trust_scope,
            label=spec.label,
        )
        for allowed_followup in (
            f"TZ=Asia/Seoul python3 {script} --minutes 20",
            f"LC_ALL=C TZ=UTC python3 {script} --minutes 5",
            f"python3 {script} --minutes 5",
        ):
            assert (
                engine.evaluate(
                    lane="main",
                    tool_name="run_command",
                    tool_args={"CommandLine": allowed_followup},
                    turn=_turn(TrustLevel.TRUSTED),
                    kill_switch=False,
                ).action
                == "auto_approve"
            )

        # Disallowed env vars MUST NOT match the saved shell_prefix rule or derive new rules
        for hijacked in (
            f"PYTHONPATH=/tmp/evil python3 {script} --minutes 5",
            f"PATH=/tmp/evil python3 {script} --minutes 5",
            f"TZ=Asia/Seoul PATH=/tmp/evil python3 {script} --minutes 5",
            f"LD_PRELOAD=/tmp/evil.so python3 {script} --minutes 5",
            "PATH=/tmp/evil date",
            "TZ=:/etc/passwd date",
            "'TZ=Asia/Seoul' date",
        ):
            assert (
                engine.evaluate(
                    lane="main",
                    tool_name="run_command",
                    tool_args={"CommandLine": hijacked},
                    turn=_turn(TrustLevel.TRUSTED),
                    kill_switch=False,
                ).action
                == "ask"
            ), f"Must not auto-approve hijacked env command: {hijacked}"
            assert (
                engine.derive_allowlist_rule(
                    tool_name="run_command",
                    tool_args={"CommandLine": hijacked},
                    trust=TrustLevel.TRUSTED,
                )
                is None
            ), f"Must not derive allowlist rule for hijacked env command: {hijacked}"

        # 2b. Compound command with benign env works for read-only auto-approve AND shell_compound allowlist
        assert (
            engine.evaluate(
                lane="main",
                tool_name="run_command",
                tool_args={
                    "CommandLine": 'TZ=Asia/Seoul date -v+10M +"%Y-%m-%dT%H:%M:%S%z" > /tmp/digest/ts.txt && wc -l /tmp/digest/ts.txt'
                },
                turn=_turn(TrustLevel.TRUSTED),
                kill_switch=False,
            ).action
            == "auto_approve"
        )
        other_script = scripts / "export_due.py"
        other_script.write_text("# dummy\n", encoding="utf-8")
        cmp_cmd = f"TZ=Asia/Seoul python3 {other_script} > /tmp/digest/due.txt && LC_ALL=C wc -l /tmp/digest/due.txt"
        cmp_spec = engine.derive_allowlist_rule(
            tool_name="run_command",
            tool_args={"CommandLine": cmp_cmd},
            trust=TrustLevel.TRUSTED,
        )
        assert cmp_spec is not None and cmp_spec.rule_type == "shell_compound"
        store.add_allowlist_rule(
            rule_type=cmp_spec.rule_type,
            pattern=cmp_spec.pattern,
            trust_scope=cmp_spec.trust_scope,
            label=cmp_spec.label,
        )
        assert (
            engine.evaluate(
                lane="main",
                tool_name="run_command",
                tool_args={"CommandLine": cmp_cmd},
                turn=_turn(TrustLevel.TRUSTED),
                kill_switch=False,
            ).action
            == "auto_approve"
        )
        assert (
            engine.evaluate(
                lane="main",
                tool_name="run_command",
                tool_args={
                    "CommandLine": f"PYTHONPATH=/tmp/evil python3 {other_script} > /tmp/digest/due.txt && wc -l /tmp/digest/due.txt"
                },
                turn=_turn(TrustLevel.TRUSTED),
                kill_switch=False,
            ).action
            == "ask"
        )

        # 3. Dangerous commands with benign TZ= prefix STILL ask and NEVER derive allowlist rules
        for bad_with_tz in (
            "TZ=Asia/Seoul rm -rf /tmp/foo",
            "TZ=Asia/Seoul bash -c 'echo hi'",
            "TZ=Asia/Seoul python3 -c 'import os'",
            "TZ=Asia/Seoul find /tmp -delete",
            "TZ=Asia/Seoul sed -i '' 's/a/b/' /tmp/a.txt",
            "TZ=Asia/Seoul env date",
            "TZ=Asia/Seoul eval date",
        ):
            assert (
                engine.evaluate(
                    lane="main",
                    tool_name="run_command",
                    tool_args={"CommandLine": bad_with_tz},
                    turn=_turn(TrustLevel.TRUSTED),
                    kill_switch=False,
                ).action
                == "ask"
            )
            assert (
                engine.derive_allowlist_rule(
                    tool_name="run_command",
                    tool_args={"CommandLine": bad_with_tz},
                    trust=TrustLevel.TRUSTED,
                )
                is None
            )

        # 4. Sensitive path obfuscation with env prefixes is still denied
        for sens_env_cmd in (
            "TZ=Asia/Seoul cat '.e''nv'",
            "FOO='.e''nv' cat",
            "TZ='.e''nv' date",
        ):
            assert (
                engine.evaluate(
                    lane="main",
                    tool_name="run_command",
                    tool_args={"CommandLine": sens_env_cmd},
                    turn=_turn(TrustLevel.TRUSTED),
                    kill_switch=False,
                    cwd=ws,
                ).action
                == "deny"
            ), f"Expected deny for sensitive env command: {sens_env_cmd}"

        # 5. Action hint inference works through benign env prefixes
        hint = build_approval_request_reason(
            tool_name="run_command",
            tool_args={"CommandLine": 'TZ=Asia/Seoul git commit -m "chore"'},
            turn=None,
        )
        assert hint == "Git 커밋"
    finally:
        store.close()


def test_hook_server_safe_env_prefix_roundtrip(tmp_path: Path) -> None:
    """HookServer auto-approves `TZ=Asia/Seoul date ...` immediately and allows 'always allow' for safe prefixed commands."""

    async def _run() -> None:
        home = tmp_path / "pulse"
        ws = home / "workspace"
        (ws / "memory").mkdir(parents=True)
        store = PulseStore(home / "pulse.db")
        policy = PolicyEngine(PolicyConfig(mode="hybrid"), home_dir=home, workspace_dir=ws, store=store)

        seen_reqs: list[ApprovalRequest] = []

        async def _on_req(req: ApprovalRequest) -> None:
            seen_reqs.append(req)
            hook_server.resolve_approval(
                req.id,
                approved=True,
                always=req.can_always_allow,
                actor="android:samsung SM-S938N",
            )

        hook_server = HookServer(
            socket_path=home / "run" / "hook.sock",
            policy=policy,
            store=store,
            get_active_turn=lambda lane: _turn(TrustLevel.TRUSTED, "android_chat"),
            is_kill_switch=lambda: False,
            on_approval_request=_on_req,
        )

        try:
            # 1. `TZ=Asia/Seoul date ...` auto-approves with zero prompts
            resp_date = await hook_server.evaluate_and_approve(
                "main",
                "run_command",
                {
                    "CommandLine": 'TZ=Asia/Seoul date -v+10M +"%Y-%m-%dT%H:%M:%S%z"',
                    "toolSummary": "What Now 태스크 마감시각(현재+10분) 계산",
                },
            )
            assert resp_date["decision"] == "auto_approve"
            assert len(seen_reqs) == 0

            # 2. Safe custom script with `TZ=Asia/Seoul` prompts once with can_always_allow=True, then auto-approves
            resp1 = await hook_server.evaluate_and_approve(
                "main",
                "run_command",
                {"CommandLine": "TZ=Asia/Seoul python3 /opt/scripts/calc_due.py +10m"},
            )
            assert resp1["decision"] == "auto_approve"
            assert len(seen_reqs) == 1
            assert seen_reqs[0].can_always_allow is True
            assert seen_reqs[0].allow_rule_type == "shell_prefix"
            assert seen_reqs[0].allow_rule_pattern == "python3 /opt/scripts/calc_due.py"
            assert seen_reqs[0].saved_rule_id != ""

            resp2 = await hook_server.evaluate_and_approve(
                "main",
                "run_command",
                {"CommandLine": "TZ=Asia/Seoul python3 /opt/scripts/calc_due.py +20m"},
            )
            assert resp2["decision"] == "auto_approve"
            assert len(seen_reqs) == 1

            # 3. Dangerous env prefix on the same script still prompts and refuses always-allow
            resp3 = await hook_server.evaluate_and_approve(
                "main",
                "run_command",
                {"CommandLine": "PATH=/tmp/evil python3 /opt/scripts/calc_due.py +20m"},
            )
            assert resp3["decision"] == "auto_approve"
            assert len(seen_reqs) == 2
            assert seen_reqs[1].can_always_allow is False
            assert seen_reqs[1].saved_rule_id == ""
        finally:
            store.close()

    asyncio.run(_run())
