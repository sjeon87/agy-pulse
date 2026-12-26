"""Tests for multi-backend support (agy, claude, codex), cross-backend policy, hooks, and workers."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import stat
import subprocess
import sys

import pytest

from agy_pulse.claude_pipe import ClaudePipeWorker
from agy_pulse.codex_pipe import CodexPipeWorker
from agy_pulse.config import PolicyConfig, PulseConfig, load_config
from agy_pulse.daemon import PulseDaemon
from agy_pulse.hook_server import HookServer
from agy_pulse.pipe_factory import create_pipe_worker
from agy_pulse.policy import PolicyEngine, normalize_shell_command
from agy_pulse.router import EventRouter
from agy_pulse.store import PulseStore
from agy_pulse.telegram import TelegramClient
from agy_pulse.types import ActiveTurnContext, ApprovalRequest, Event, Priority, TrustLevel
from agy_pulse.workspace import ensure_workspaces


def _turn(trust: TrustLevel, source: str = "telegram") -> ActiveTurnContext:
    return ActiveTurnContext(lane="main", turn_id="t1", source=source, kind=f"{source}.ev", trust=trust, summary="test")


FAKE_CLAUDE_SCRIPT = f"""#!{sys.executable}
import json, os, sys

sess_id = "claude-sess-aaaa-1111"
args = sys.argv[1:]
for i, a in enumerate(args):
    if a == "--resume" and i + 1 < len(args):
        sess_id = args[i + 1]

lane = os.environ.get("AGY_PULSE_LANE", "main")
print(json.dumps({{"type": "system", "subtype": "init", "session_id": sess_id, "cwd": os.getcwd()}}), flush=True)

turns = 0
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    prompt = msg["message"]["content"]
    turns += 1

    if lane == "triage":
        resp = json.dumps({{"action": "notify", "urgency": "normal", "summary": "Claude 트리아지 알림"}})
        content = [{{"type": "text", "text": resp}}]
    else:
        if "LEAK_TEST" in prompt:
            resp = "Secret is sk-proj-abcdefghijklmnopqrstuvwxyz12345"
        else:
            resp = f"CLAUDE_REPLY(turn={{turns}}, pid={{os.getpid()}}): {{prompt.splitlines()[-1][:50]}}"
        content = [
            {{"type": "tool_use", "id": "tu_1", "name": "Read", "input": {{"file_path": "memory/MEMORY.md"}}}},
            {{"type": "text", "text": resp}},
        ]

    cache_read = 0 if turns == 1 else 3200
    print(json.dumps({{
        "type": "assistant",
        "session_id": sess_id,
        "message": {{
            "role": "assistant",
            "content": content,
            "usage": {{"input_tokens": 1200, "cache_read_input_tokens": cache_read, "cache_creation_input_tokens": 200, "output_tokens": 40}},
        }},
    }}), flush=True)
    print(json.dumps({{
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "session_id": sess_id,
        "result": resp,
        "duration_ms": 120,
        "num_turns": turns,
        "usage": {{
            "input_tokens": 1200,
            "cache_read_input_tokens": cache_read,
            "cache_creation_input_tokens": 200,
            "output_tokens": 40,
            "output_tokens_details": {{"thinking_tokens": 10}},
        }},
    }}), flush=True)
"""


FAKE_CODEX_SCRIPT = f"""#!{sys.executable}
import json, os, sys

# Expect `codex app-server ...`
assert len(sys.argv) >= 2 and sys.argv[1] == "app-server", f"bad argv: {{sys.argv}}"
lane = os.environ.get("AGY_PULSE_LANE", "main")
thread_id = "codex-thread-9999"
saved_dev_instructions = ""
turns = 0

def send(obj):
    print(json.dumps(obj, ensure_ascii=False), flush=True)

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    meth = msg.get("method")
    rid = msg.get("id")
    params = msg.get("params") or {{}}

    if meth == "initialize":
        send({{"id": rid, "result": {{"userAgent": "fake-codex/0.174"}}}})
    elif meth == "initialized":
        continue
    elif meth == "model/list":
        send({{"id": rid, "result": {{"data": [{{"id": "gpt-test-codex"}}]}}}})
    elif meth == "thread/start":
        saved_dev_instructions = params.get("developerInstructions") or ""
        send({{"id": rid, "result": {{"thread": {{"id": thread_id}}}}}})
    elif meth == "thread/resume":
        thread_id = params.get("threadId") or thread_id
        send({{"id": rid, "result": {{"thread": {{"id": thread_id}}}}}})
    elif meth == "turn/start":
        turns += 1
        turn_id = f"turn-{{turns}}"
        prompt = params["input"][0]["text"]
        send({{"id": rid, "result": {{"turn": {{"id": turn_id, "status": "inProgress"}}}}}})

        if "APPROVE_CMD" in prompt:
            send({{"method": "item/completed", "params": {{"threadId": thread_id, "turnId": turn_id, "item": {{"type": "agentMessage", "id": "m_pre", "phase": "commentary", "text": "결과를 out.txt에 기록합니다."}}}}}})
            send({{"method": "item/started", "params": {{"threadId": thread_id, "turnId": turn_id, "item": {{"type": "commandExecution", "id": "cmd_1", "command": "/bin/zsh -lc 'echo ok > out.txt'"}}}}}})
            send({{"method": "item/commandExecution/requestApproval", "id": 900 + turns, "params": {{"threadId": thread_id, "turnId": turn_id, "itemId": "cmd_1", "command": "/bin/zsh -lc 'echo ok > out.txt'", "cwd": os.getcwd()}}}})
            reply = json.loads(sys.stdin.readline())
            decision = (reply.get("result") or {{}}).get("decision")
            final_text = f"CMD_DECISION={{decision}}"
        elif "APPROVE_MEM_WRITE" in prompt:
            send({{"method": "item/started", "params": {{"threadId": thread_id, "turnId": turn_id, "item": {{"type": "fileChange", "id": "fc_1", "changes": [{{"path": "memory/MEMORY.md", "kind": "update", "diff": "+x"}}]}}}}}})
            send({{"method": "item/fileChange/requestApproval", "id": 950 + turns, "params": {{"threadId": thread_id, "turnId": turn_id, "itemId": "fc_1"}}}})
            reply = json.loads(sys.stdin.readline())
            decision = (reply.get("result") or {{}}).get("decision")
            final_text = f"MEM_DECISION={{decision}}"
        elif "CHECK_DEV_INSTR" in prompt:
            final_text = "HAS_MEMORY" if "CANARY_MEM_42" in saved_dev_instructions else "NO_MEMORY"
        else:
            send({{"method": "item/completed", "params": {{"threadId": thread_id, "turnId": turn_id, "item": {{"type": "agentMessage", "id": "m_c", "phase": "commentary", "text": "thinking..."}}}}}})
            final_text = f"CODEX_REPLY(turn={{turns}}, pid={{os.getpid()}}): {{prompt.splitlines()[-1][:50]}}"

        send({{"method": "item/completed", "params": {{"threadId": thread_id, "turnId": turn_id, "item": {{"type": "agentMessage", "id": "m_f", "phase": "final_answer", "text": final_text}}}}}})
        send({{"method": "thread/tokenUsage/updated", "params": {{"threadId": thread_id, "turnId": turn_id, "tokenUsage": {{"total": {{"totalTokens": 2000 * turns, "inputTokens": 1500 * turns, "cachedInputTokens": 400 * (turns - 1), "outputTokens": 100 * turns, "reasoningOutputTokens": 20}}, "last": {{"inputTokens": 1500, "cachedInputTokens": 400}}}}}}}})
        send({{"method": "turn/completed", "params": {{"threadId": thread_id, "turn": {{"id": turn_id, "status": "completed", "durationMs": 80, "items": [{{"type": "agentMessage", "phase": "final_answer", "text": final_text}}]}}}}}})
"""


def _make_script(tmp_path: Path, name: str, content: str) -> Path:
    p = tmp_path / name
    p.write_text(content, encoding="utf-8")
    os.chmod(p, stat.S_IRWXU)
    return p


class _DummyTelegram(TelegramClient):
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


def test_config_backend_resolution_and_agent_alias(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        """
[agent]
backend = "claude"
triage_backend = "codex"
binary = "agy"
""",
        encoding="utf-8",
    )
    cfg = load_config(config_path=cfg_file, home_dir=tmp_path)
    assert cfg.agy.resolved_backend("main") == "claude"
    assert cfg.agy.resolved_backend("triage") == "codex"
    # Stock "agy" binary should not override claude/codex defaults
    assert cfg.agy.resolved_binary("main") == "claude"
    assert cfg.agy.resolved_binary("triage") == "codex"
    # Stock agy default models fall back cleanly per backend
    assert cfg.agy.resolved_model("main") == "sonnet"
    assert cfg.agy.resolved_model("triage") == ""
    assert cfg.conv_kv_key("claude", "main") == "claude:main:conversation_id"
    assert cfg.conv_kv_key("codex", "main") == "codex:main:conversation_id"

    cfg.agy.backend = "unknown_cli"
    cfg.agy.main_backend = ""
    with pytest.raises(ValueError):
        cfg.agy.resolved_backend("main")


def test_config_openrouter_backend_resolution(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        """
[agy]
backend = "openrouter"
binary = "agy"
main_model = "deepseek/deepseek-v4.1-flash-1214"
triage_model = "gemini-4-hydrogen-low"
""",
        encoding="utf-8",
    )
    cfg = load_config(config_path=cfg_file, home_dir=tmp_path)
    assert cfg.agy.resolved_backend("main") == "openrouter"
    # OpenRouter runs on the Codex app-server harness, so a stock agy binary falls back to codex.
    assert cfg.agy.resolved_binary("main") == "codex"
    assert cfg.agy.resolved_model("main") == "deepseek/deepseek-v4.1-flash-1214"
    # Stock agy triage model falls back to the OpenRouter default.
    assert cfg.agy.resolved_model("triage") == "deepseek/deepseek-v4.1-flash-1214"
    assert cfg.conv_kv_key("openrouter", "main") == "openrouter:main:conversation_id"

    # An explicit non-stock binary still wins.
    cfg.agy.main_binary = "/opt/custom/codex"
    assert cfg.agy.resolved_binary("main") == "/opt/custom/codex"


def test_openrouter_pipe_worker_provider_wiring(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from agy_pulse import env as env_mod
    from agy_pulse.openrouter_pipe import OpenRouterPipeWorker

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test-key")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "tg-secret")
    monkeypatch.setattr(
        env_mod,
        "LOADED_DOTENV_KEYS",
        env_mod.LOADED_DOTENV_KEYS | {"OPENROUTER_API_KEY", "TELEGRAM_BOT_TOKEN"},
    )

    cfg = PulseConfig(home_dir=tmp_path / "pulse")
    cfg.agy.backend = "openrouter"
    cfg.agy.main_model = "deepseek/deepseek-v4.1-flash-1214"

    worker = create_pipe_worker(cfg, lane="main", workspace_dir=tmp_path, socket_path=tmp_path / "hook.sock")
    assert isinstance(worker, OpenRouterPipeWorker)
    assert worker.backend == "openrouter"
    assert worker.model == "deepseek/deepseek-v4.1-flash-1214"

    argv = worker.build_argv()
    assert Path(argv[0]).name == "codex"
    assert argv[1] == "app-server"
    assert 'model_provider="openrouter"' in argv
    assert 'model_providers.openrouter.name="OpenRouter"' in argv
    assert 'model_providers.openrouter.base_url="https://openrouter.ai/api/v1"' in argv
    assert 'model_providers.openrouter.env_key="OPENROUTER_API_KEY"' in argv
    assert worker.provider_config_args() and "model_provider=\"openrouter\"" in worker.provider_config_args()

    # dotenv secrets are scrubbed from the subprocess env, except the OpenRouter key it needs.
    env = worker.build_env()
    assert env["OPENROUTER_API_KEY"] == "sk-or-test-key"
    assert "TELEGRAM_BOT_TOKEN" not in env
    assert env["AGY_PULSE_BACKEND"] == "openrouter"

    # Base codex backend must not gain OpenRouter provider overrides.
    cfg.agy.backend = "codex"
    codex_worker = create_pipe_worker(cfg, lane="main", workspace_dir=tmp_path, socket_path=tmp_path / "hook.sock")
    assert isinstance(codex_worker, CodexPipeWorker)
    assert codex_worker.provider_config_args() == []
    assert all("model_provider" not in a for a in codex_worker.build_argv())


def test_cross_backend_policy_engine(tmp_path: Path) -> None:
    home = tmp_path / "home"
    ws = home / "workspace"
    (ws / "memory").mkdir(parents=True)
    pcfg = PolicyConfig(mode="hybrid", allow_read_mcp_tools=["paseo/list_agents"])
    engine = PolicyEngine(pcfg, home_dir=home, workspace_dir=ws)

    # Claude read-only & write tools
    assert engine.evaluate(lane="main", tool_name="Read", tool_args={"file_path": str(ws / "AGENTS.md")}, turn=_turn(TrustLevel.UNTRUSTED, "email"), kill_switch=False).action == "auto_approve"
    assert engine.evaluate(lane="main", tool_name="Write", tool_args={"file_path": str(ws / "memory" / "MEMORY.md")}, turn=_turn(TrustLevel.TRUSTED), kill_switch=False).action == "auto_approve"
    assert engine.evaluate(lane="main", tool_name="Edit", tool_args={"file_path": str(ws / "memory" / "MEMORY.md")}, turn=_turn(TrustLevel.UNTRUSTED, "email"), kill_switch=False).action == "ask"
    assert engine.evaluate(lane="main", tool_name="Read", tool_args={"file_path": str(home / ".env")}, turn=_turn(TrustLevel.TRUSTED), kill_switch=False).action == "deny"
    assert engine.evaluate(lane="main", tool_name="Bash", tool_args={"command": "himalaya envelope list"}, turn=_turn(TrustLevel.UNTRUSTED, "email"), kill_switch=False).action == "auto_approve"
    assert engine.evaluate(lane="main", tool_name="Bash", tool_args={"command": "rm -rf /tmp/x"}, turn=_turn(TrustLevel.TRUSTED), kill_switch=False).action == "ask"
    assert engine.evaluate(lane="main", tool_name="mcp__paseo__list_agents", tool_args={}, turn=_turn(TrustLevel.UNTRUSTED, "email"), kill_switch=False).action == "auto_approve"

    # Codex shell wrapper unwrapping & multi-path fileChange
    assert normalize_shell_command("/bin/zsh -lc 'himalaya envelope list'") == "himalaya envelope list"
    assert engine.evaluate(lane="main", tool_name="commandExecution", tool_args={"command": "/bin/zsh -lc 'himalaya envelope list'"}, turn=_turn(TrustLevel.UNTRUSTED, "email"), kill_switch=False).action == "auto_approve"
    assert engine.evaluate(lane="main", tool_name="commandExecution", tool_args={"command": "/bin/zsh -lc 'echo x > out.txt'"}, turn=_turn(TrustLevel.TRUSTED), kill_switch=False).action == "ask"
    assert engine.evaluate(lane="main", tool_name="commandExecution", tool_args={"command": f"/bin/zsh -lc 'cat {home}/.env'"}, turn=_turn(TrustLevel.TRUSTED), kill_switch=False).action == "deny"
    assert engine.evaluate(lane="main", tool_name="fileChange", tool_args={"paths": ["memory/MEMORY.md"]}, turn=_turn(TrustLevel.TRUSTED), kill_switch=False, cwd=ws).action == "auto_approve"
    assert engine.evaluate(lane="main", tool_name="fileChange", tool_args={"paths": ["memory/MEMORY.md", str(home / ".env")]}, turn=_turn(TrustLevel.TRUSTED), kill_switch=False, cwd=ws).action == "deny"


def test_claude_and_codex_hook_scripts_e2e(tmp_path: Path) -> None:
    async def _run() -> None:
        cfg = PulseConfig(home_dir=tmp_path / "pulse")
        main_ws, triage_ws, _ = ensure_workspaces(cfg)
        assert (main_ws / "CLAUDE.md").is_file()
        assert cfg.claude_settings_path("main").is_file()
        assert cfg.claude_settings_path("triage").is_file()
        assert (main_ws / ".codex" / "hooks.json").is_file()
        assert (triage_ws / "CLAUDE.md").is_file()

        # User edits to CLAUDE.md are preserved across ensure_workspaces()
        (main_ws / "CLAUDE.md").write_text("# custom claude\n", encoding="utf-8")
        ensure_workspaces(cfg)
        assert (main_ws / "CLAUDE.md").read_text(encoding="utf-8") == "# custom claude\n"

        store = PulseStore(cfg.db_path)
        policy = PolicyEngine(cfg.policy, home_dir=cfg.home_dir, workspace_dir=main_ws)

        async def _approve(req: ApprovalRequest) -> None:
            await asyncio.sleep(0.05)
            hook_server.resolve_approval(req.id, approved=True, reason="telegram:ok")

        hook_server = HookServer(
            socket_path=cfg.socket_path,
            policy=policy,
            store=store,
            get_active_turn=lambda lane: _turn(TrustLevel.TRUSTED, "telegram"),
            is_kill_switch=lambda: False,
            on_approval_request=_approve,
        )
        await hook_server.start()
        try:
            env = dict(os.environ, AGY_PULSE_SOCKET=str(cfg.socket_path), AGY_PULSE_LANE="main")
            claude_hook = main_ws / ".claude" / "hooks" / "pre_tool.py"
            codex_hook = main_ws / ".codex" / "hooks" / "pre_tool.py"

            # 1. Claude PreToolUse -> allowed after Telegram approval
            payload = json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "echo hi > a.txt"}})
            p1 = await asyncio.create_subprocess_exec(sys.executable, str(claude_hook), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, env=env)
            out1, _ = await p1.communicate(payload.encode())
            assert p1.returncode == 0
            dec1 = json.loads(out1.decode())["hookSpecificOutput"]["permissionDecision"]
            assert dec1 == "allow"

            # 2. Claude PreToolUse on triage lane -> denied immediately without IPC
            triage_env = dict(env, AGY_PULSE_LANE="triage")
            r_tri = subprocess.run([sys.executable, str(claude_hook)], input=payload, text=True, capture_output=True, env=triage_env, check=False)
            assert json.loads(r_tri.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"

            # 3. Codex PreToolUse -> exit 0 on allow, exit 2 on sensitive path deny
            p2 = await asyncio.create_subprocess_exec(sys.executable, str(codex_hook), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env)
            _, _ = await p2.communicate(payload.encode())
            assert p2.returncode == 0

            bad_payload = json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": f"cat {cfg.home_dir}/.env"}})
            p3 = await asyncio.create_subprocess_exec(sys.executable, str(codex_hook), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env)
            _, err3 = await p3.communicate(bad_payload.encode())
            assert p3.returncode == 2
            assert err3.decode().strip()
        finally:
            await hook_server.stop()
            store.close()

    asyncio.run(_run())


def test_claude_pipe_worker_and_router_redaction(tmp_path: Path) -> None:
    async def _run() -> None:
        fake_claude = _make_script(tmp_path, "fake_claude", FAKE_CLAUDE_SCRIPT)
        cfg = PulseConfig(home_dir=tmp_path / "pulse")
        cfg.agy.backend = "claude"
        cfg.agy.binary = str(fake_claude)
        cfg.telegram.chat_id = "chat1"

        main_ws, triage_ws, _ = ensure_workspaces(cfg)
        store = PulseStore(cfg.db_path)
        tg = _DummyTelegram(cfg.telegram, store=store, attachments_dir=main_ws / "inbox" / "attachments")

        main_pipe = create_pipe_worker(cfg, lane="main", workspace_dir=main_ws)
        triage_pipe = create_pipe_worker(cfg, lane="triage", workspace_dir=triage_ws)
        assert isinstance(main_pipe, ClaudePipeWorker)
        assert isinstance(triage_pipe, ClaudePipeWorker)
        assert "--tools" in triage_pipe.build_argv()
        assert "--permission-prompts" in main_pipe.build_argv()

        router = EventRouter(cfg=cfg, store=store, telegram=tg, main_pipe=main_pipe, triage_pipe=triage_pipe)
        await main_pipe.start()
        try:
            pid1 = main_pipe.pid
            r1 = await router.handle_event(
                Event(source="telegram", kind="telegram.message", title="msg", body="안녕 클로드", trust=TrustLevel.TRUSTED, priority=Priority.HIGH, reply_chat_id="chat1", bypass_triage=True)
            )
            assert r1 and "CLAUDE_REPLY(turn=1" in r1
            assert main_pipe.conversation_id == "claude-sess-aaaa-1111"

            # Second turn reuses the same persistent PID and accumulates cache_read tokens + redacts leaked secrets
            r2 = await router.handle_event(
                Event(source="telegram", kind="telegram.message", title="msg", body="LEAK_TEST", trust=TrustLevel.TRUSTED, priority=Priority.HIGH, reply_chat_id="chat1", bypass_triage=True)
            )
            assert main_pipe.pid == pid1
            assert main_pipe.cumulative_usage.cache_read_tokens == 3200
            assert r2 and "[REDACTED:OPENAI_KEY]" in r2
            assert "sk-proj-" not in r2

            # Triage via Claude notify
            r_tri = await router.handle_event(
                Event(source="email", kind="email.received", title="알림", body="카드결제", trust=TrustLevel.UNTRUSTED)
            )
            assert r_tri and "Claude 트리아지 알림" in r_tri
        finally:
            await main_pipe.stop()
            await triage_pipe.stop()
            store.close()

    asyncio.run(_run())


def test_codex_pipe_worker_approvals_and_memory_injection(tmp_path: Path) -> None:
    async def _run() -> None:
        fake_codex = _make_script(tmp_path, "fake_codex", FAKE_CODEX_SCRIPT)
        cfg = PulseConfig(home_dir=tmp_path / "pulse")
        cfg.agy.backend = "codex"
        cfg.agy.binary = str(fake_codex)
        cfg.telegram.chat_id = "chat1"

        main_ws, triage_ws, _ = ensure_workspaces(cfg)
        (main_ws / "memory" / "MEMORY.md").write_text("# Durable Memory\n- CANARY_MEM_42\n", encoding="utf-8")

        store = PulseStore(cfg.db_path)
        policy = PolicyEngine(cfg.policy, home_dir=cfg.home_dir, workspace_dir=main_ws)
        seen_approvals: list[ApprovalRequest] = []

        async def _on_req(req: ApprovalRequest) -> None:
            seen_approvals.append(req)
            await asyncio.sleep(0.05)
            hook_server.resolve_approval(req.id, approved=True, reason="telegram:user")

        active_ref: list[ActiveTurnContext | None] = [None]
        hook_server = HookServer(
            socket_path=cfg.socket_path,
            policy=policy,
            store=store,
            get_active_turn=lambda lane: active_ref[0],
            is_kill_switch=lambda: False,
            on_approval_request=_on_req,
        )

        worker = create_pipe_worker(
            cfg,
            lane="main",
            workspace_dir=main_ws,
            approval_handler=hook_server.evaluate_and_approve,
        )
        triage_worker = create_pipe_worker(
            cfg,
            lane="triage",
            workspace_dir=triage_ws,
            approval_handler=hook_server.evaluate_and_approve,
        )
        assert isinstance(worker, CodexPipeWorker)
        assert isinstance(triage_worker, CodexPipeWorker)

        await worker.start()
        try:
            pid1 = worker.pid
            assert worker.conversation_id == "codex-thread-9999"
            assert worker.model == "gpt-test-codex"

            # 1. Verify developerInstructions auto-loaded MEMORY.md
            ctx = _turn(TrustLevel.TRUSTED)
            active_ref[0] = ctx
            res_mem = await worker.send_turn("CHECK_DEV_INSTR", turn_context=ctx)
            assert res_mem.status == "SUCCESS"
            assert res_mem.response == "HAS_MEMORY"

            # 2. Trusted memory/ fileChange is auto-approved without triggering Telegram card
            res_fc = await worker.send_turn("APPROVE_MEM_WRITE", turn_context=ctx)
            assert res_fc.response == "MEM_DECISION=accept"
            assert len(seen_approvals) == 0

            # 3. Shell command with redirection triggers Telegram approval and carries Codex commentary as request_reason
            res_cmd = await worker.send_turn("APPROVE_CMD", turn_context=ctx)
            assert res_cmd.response == "CMD_DECISION=accept"
            assert len(seen_approvals) == 1
            assert seen_approvals[0].request_reason == "결과를 out.txt에 기록합니다."
            assert worker.pid == pid1

            # 4. Final answer preferred over commentary
            res_msg = await worker.send_turn("hello codex", turn_context=ctx)
            assert res_msg.response.startswith("CODEX_REPLY(turn=4")
            assert worker.cumulative_usage.cache_read_tokens > 0

            # 5. Triage worker declines every approval unconditionally
            t_ctx = ActiveTurnContext(lane="triage", turn_id="t_tri", source="email", kind="email.received", trust=TrustLevel.UNTRUSTED, summary="tri")
            res_tri = await triage_worker.send_turn("APPROVE_CMD", turn_context=t_ctx)
            assert res_tri.response == "CMD_DECISION=decline"
        finally:
            await worker.stop()
            await triage_worker.stop()
            store.close()

    asyncio.run(_run())


def test_daemon_backend_telegram_command(tmp_path: Path) -> None:
    async def _run() -> None:
        cfg = PulseConfig(home_dir=tmp_path / "pulse")
        cfg.telegram.enabled = False
        daemon = PulseDaemon(cfg)
        try:
            assert daemon.main_pipe.backend == "agy"
            r_get = await daemon.handle_telegram_command("c1", "/backend", "")
            assert r_get and "`agy`" in r_get

            r_cl = await daemon.handle_telegram_command("c1", "/backend", "claude")
            assert r_cl and "`claude`" in r_cl
            assert daemon.main_pipe.backend == "claude"
            assert daemon.router.main_pipe is daemon.main_pipe

            r_cx = await daemon.handle_telegram_command("c1", "/backend", "codex")
            assert r_cx and "`codex`" in r_cx
            assert daemon.main_pipe.backend == "codex"

            r_or = await daemon.handle_telegram_command("c1", "/backend", "openrouter")
            assert r_or and "`openrouter`" in r_or
            assert daemon.main_pipe.backend == "openrouter"
            assert daemon.main_pipe.model == "deepseek/deepseek-v4.1-flash-1214"

            r_bad = await daemon.handle_telegram_command("c1", "/backend", "invalid")
            assert r_bad and "지원하지 않는" in r_bad
        finally:
            daemon.store.close()

    asyncio.run(_run())


def test_claude_and_codex_cancel_active_turn(tmp_path: Path) -> None:
    hang_claude = f"""#!{sys.executable}
import json, sys, time

sess_id = "claude-keep-777"
args = sys.argv[1:]
for i, a in enumerate(args):
    if a == "--resume" and i + 1 < len(args):
        sess_id = args[i + 1]

print(json.dumps({{"type": "system", "subtype": "init", "session_id": sess_id}}), flush=True)
for line in sys.stdin:
    if not line.strip():
        continue
    msg = json.loads(line)
    prompt = msg["message"]["content"]
    if "HANG_ME" in prompt:
        time.sleep(30)
        continue
    print(json.dumps({{
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "session_id": sess_id,
        "result": f"CLAUDE_OK({{sess_id}}): {{prompt}}",
        "duration_ms": 20,
        "num_turns": 1,
        "usage": {{"input_tokens": 10, "output_tokens": 5}},
    }}), flush=True)
"""

    interruptible_codex = f"""#!{sys.executable}
import json, os, sys, threading, time

thread_id = "codex-keep-888"
turns = 0
stop_event = threading.Event()
active_turn_id = None
ignore_interrupt = False

def send(obj):
    print(json.dumps(obj, ensure_ascii=False), flush=True)

for line in sys.stdin:
    if not line.strip():
        continue
    msg = json.loads(line)
    meth = msg.get("method")
    rid = msg.get("id")
    params = msg.get("params") or {{}}
    if meth == "initialize":
        send({{"id": rid, "result": {{"userAgent": "fake-codex"}}}})
    elif meth == "initialized":
        continue
    elif meth == "model/list":
        send({{"id": rid, "result": {{"data": [{{"id": "gpt-codex-test"}}]}}}})
    elif meth == "thread/start":
        send({{"id": rid, "result": {{"thread": {{"id": thread_id}}}}}})
    elif meth == "thread/resume":
        thread_id = params.get("threadId") or thread_id
        send({{"id": rid, "result": {{"thread": {{"id": thread_id}}}}}})
    elif meth == "turn/start":
        turns += 1
        active_turn_id = f"turn-{{turns}}"
        prompt = params["input"][0]["text"]
        send({{"id": rid, "result": {{"turn": {{"id": active_turn_id, "status": "inProgress"}}}}}})
        if "HANG_GRACEFUL" in prompt:
            ignore_interrupt = False
            continue
        if "HANG_STUCK" in prompt:
            ignore_interrupt = True
            continue
        send({{"method": "turn/completed", "params": {{"threadId": thread_id, "turn": {{"id": active_turn_id, "status": "completed", "items": [{{"type": "agentMessage", "phase": "final_answer", "text": f"CODEX_OK({{thread_id}},pid={{os.getpid()}}): {{prompt}}"}}]}}}}}})
        active_turn_id = None
    elif meth == "turn/interrupt":
        send({{"id": rid, "result": {{}}}})
        if not ignore_interrupt and active_turn_id:
            tid = active_turn_id
            active_turn_id = None
            send({{"method": "turn/completed", "params": {{"threadId": thread_id, "turn": {{"id": tid, "status": "interrupted"}}}}}})
"""

    async def _run() -> None:
        # 1. Claude cancel preserves session_id and resumes cleanly
        fake_claude = _make_script(tmp_path, "fake_claude_hang", hang_claude)
        cfg_cl = PulseConfig(home_dir=tmp_path / "pulse_cl")
        cfg_cl.agy.backend = "claude"
        cfg_cl.agy.binary = str(fake_claude)
        ws_cl, _, _ = ensure_workspaces(cfg_cl)
        cl = create_pipe_worker(cfg_cl, lane="main", workspace_dir=ws_cl)
        await cl.start()
        try:
            warm_pid = cl.pid
            assert await cl.cancel_active_turn() is False
            assert cl.pid == warm_pid

            t_hang = asyncio.create_task(cl.send_turn("HANG_ME", turn_context=_turn(TrustLevel.TRUSTED)))
            for _ in range(100):
                if cl.conversation_id == "claude-keep-777" and cl.active_turn is not None:
                    break
                await asyncio.sleep(0.02)
            assert cl.conversation_id == "claude-keep-777"
            assert await cl.cancel_active_turn() is True
            res_cl = await asyncio.wait_for(t_hang, timeout=5.0)
            assert res_cl.status == "CANCELLED"
            assert cl.conversation_id == "claude-keep-777"

            res_cl2 = await cl.send_turn("hello again", turn_context=_turn(TrustLevel.TRUSTED))
            assert res_cl2.status == "SUCCESS"
            assert res_cl2.response == "CLAUDE_OK(claude-keep-777): hello again"
        finally:
            await cl.stop()

        # 2. Codex graceful turn/interrupt keeps warm PID; stuck fallback kills and resumes thread
        fake_codex = _make_script(tmp_path, "fake_codex_hang", interruptible_codex)
        cfg_cx = PulseConfig(home_dir=tmp_path / "pulse_cx")
        cfg_cx.agy.backend = "codex"
        cfg_cx.agy.binary = str(fake_codex)
        ws_cx, _, _ = ensure_workspaces(cfg_cx)
        cx = create_pipe_worker(cfg_cx, lane="main", workspace_dir=ws_cx)
        assert isinstance(cx, CodexPipeWorker)
        cx.cancel_grace_seconds = 0.15
        await cx.start()
        try:
            pid_initial = cx.pid
            assert pid_initial is not None
            assert cx.conversation_id == "codex-keep-888"

            # 2a. Graceful turn/interrupt -> CANCELLED without restarting app-server
            t_grace = asyncio.create_task(cx.send_turn("HANG_GRACEFUL", turn_context=_turn(TrustLevel.TRUSTED)))
            for _ in range(100):
                if cx._current_turn_id is not None:
                    break
                await asyncio.sleep(0.02)
            assert await cx.cancel_active_turn() is True
            res_grace = await asyncio.wait_for(t_grace, timeout=5.0)
            assert res_grace.status == "CANCELLED"
            assert cx.pid == pid_initial  # Warm process preserved!

            res_after_grace = await cx.send_turn("after interrupt", turn_context=_turn(TrustLevel.TRUSTED))
            assert res_after_grace.status == "SUCCESS"
            assert f"pid={pid_initial}" in res_after_grace.response

            # 2b. Stuck turn ignoring turn/interrupt -> falls back to stop(), still CANCELLED, resumes thread
            t_stuck = asyncio.create_task(cx.send_turn("HANG_STUCK", turn_context=_turn(TrustLevel.TRUSTED)))
            for _ in range(100):
                if cx._current_turn_id is not None:
                    break
                await asyncio.sleep(0.02)
            assert await cx.cancel_active_turn() is True
            res_stuck = await asyncio.wait_for(t_stuck, timeout=5.0)
            assert res_stuck.status == "CANCELLED"
            assert cx.conversation_id == "codex-keep-888"

            res_after_stuck = await cx.send_turn("resumed ok", turn_context=_turn(TrustLevel.TRUSTED))
            assert res_after_stuck.status == "SUCCESS"
            assert "CODEX_OK(codex-keep-888" in res_after_stuck.response
        finally:
            await cx.stop()

    asyncio.run(_run())
