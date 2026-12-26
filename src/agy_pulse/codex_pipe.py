"""Persistent OpenAI Codex (`codex app-server`) JSON-RPC 2.0 pipe worker."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
import time
from typing import Any

from agy_pulse import __version__
from agy_pulse.agy_pipe import AgyPipeError, BasePipeWorker, StepCallback
from agy_pulse.types import ActiveTurnContext, TurnResult, TurnUsage
from agy_pulse.workspace import APPROVAL_REASON_PROMPT, TRIAGE_AGENTS_MD, load_workspace_memory_text

log = logging.getLogger(__name__)


class CodexPipeWorker(BasePipeWorker):
    """Supervises one long-lived `codex app-server` subprocess with native JSON-RPC approvals."""

    backend: str = "codex"

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._rpc_id: int = 0
        self._thread_ready: bool = False
        self._current_turn_id: str | None = None
        self.cancel_grace_seconds: float = 2.0

    def _next_id(self) -> int:
        self._rpc_id += 1
        return self._rpc_id

    def provider_config_args(self) -> list[str]:
        """Extra `-c key=value` overrides for alternative model providers (e.g. OpenRouter)."""
        return []

    def build_argv(self, *, resume_conversation_id: str | None = None) -> list[str]:
        binary = self._resolve_binary()
        argv = [binary, "app-server"]
        effort = "low" if self.lane == "triage" else self.pipe_cfg.codex_effort
        if effort:
            argv += ["-c", f'model_reasoning_effort="{effort}"']
        argv += self.provider_config_args()
        argv += list(self.pipe_cfg.extra_args)
        return argv

    def _sandbox_mode(self) -> str:
        if self.lane == "triage":
            return "read-only"
        return "workspace-write" if self.sandbox else "danger-full-access"

    async def _send_rpc(self, obj: dict[str, Any]) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None:
            raise AgyPipeError(f"[codex/{self.lane}] app-server is not running")
        payload = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
        try:
            proc.stdin.write(payload)
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError, RuntimeError) as exc:
            if self._proc is proc:
                await self.stop()
            raise AgyPipeError(f"[codex/{self.lane}] app-server write failed: {exc}") from exc

    async def _readline_json(
        self,
        timeout: float,
        *,
        proc: asyncio.subprocess.Process | None = None,
    ) -> dict[str, Any] | None:
        target = proc or self._proc
        if target is None or target.stdout is None:
            raise AgyPipeError(f"[codex/{self.lane}] app-server is not running")
        try:
            raw = await asyncio.wait_for(target.stdout.readline(), timeout=timeout)
        except asyncio.TimeoutError:
            return None
        if not raw:
            rc = await target.wait()
            tail = " | ".join(list(self._stderr_tail)[-5:])
            if self._proc is target:
                await self.stop()
            raise AgyPipeError(f"[codex/{self.lane}] app-server exited unexpectedly (rc={rc}): {tail}")
        line_str = raw.decode("utf-8", errors="replace").strip()
        if not line_str:
            return {}
        try:
            parsed = json.loads(line_str)
            return parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            log.warning("[codex/%s] Non-JSON stdout line: %s", self.lane, line_str[:200])
            return {}

    async def _rpc_call(self, method: str, params: dict[str, Any], *, timeout: float = 30.0) -> dict[str, Any]:
        req_id = self._next_id()
        await self._send_rpc({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                await self.stop()
                raise AgyPipeError(f"[codex/{self.lane}] RPC {method} timed out after {int(timeout)}s")
            msg = await self._readline_json(min(2.0, remaining))
            if not msg:
                continue
            if msg.get("id") == req_id and "method" not in msg:
                if "error" in msg and msg["error"] is not None:
                    err = msg["error"]
                    detail = err.get("message") if isinstance(err, dict) else str(err)
                    raise AgyPipeError(f"[codex/{self.lane}] RPC {method} error: {detail}")
                res = msg.get("result")
                return res if isinstance(res, dict) else {}
            # Reject any unexpected server requests during handshake fail-closed.
            if "method" in msg and "id" in msg:
                await self._send_rpc(
                    {
                        "jsonrpc": "2.0",
                        "id": msg["id"],
                        "error": {"code": -32000, "message": "Unexpected server request during handshake"},
                    }
                )

    async def start(self, *, resume_conversation_id: str | None = None) -> None:
        if self.is_running and self._thread_ready:
            return
        if resume_conversation_id is not None:
            self.conversation_id = resume_conversation_id

        self._thread_ready = False
        self._current_turn_id = None
        await super().start(resume_conversation_id=self.conversation_id)

        try:
            await self._rpc_call(
                "initialize",
                {"clientInfo": {"name": "agy-pulse", "version": __version__}},
                timeout=20.0,
            )
            await self._send_rpc({"jsonrpc": "2.0", "method": "initialized"})

            if not self.model:
                try:
                    mlist = await self._rpc_call("model/list", {}, timeout=15.0)
                    items = mlist.get("data") or []
                    if isinstance(items, list) and items:
                        first = items[0]
                        if isinstance(first, dict):
                            picked = str(first.get("id") or first.get("model") or "").strip()
                            if picked:
                                self.model = picked
                except AgyPipeError as exc:
                    log.debug("[codex/%s] model/list fallback skipped: %s", self.lane, exc)

            await self._ensure_thread()
            self._thread_ready = True
        except Exception:
            await self.stop()
            raise

    async def _ensure_thread(self) -> None:
        sandbox = self._sandbox_mode()
        base_params: dict[str, Any] = {
            "cwd": str(self.workspace_dir),
            "approvalPolicy": "untrusted",
            "approvalsReviewer": "user",
            "sandbox": sandbox,
        }
        if self.model:
            base_params["model"] = self.model

        # Try resuming an existing thread on main lane first.
        if self.conversation_id and self.lane != "triage":
            try:
                res = await self._rpc_call(
                    "thread/resume",
                    {**base_params, "threadId": self.conversation_id},
                    timeout=20.0,
                )
                tid = str((res.get("thread") or {}).get("id") or self.conversation_id)
                self.conversation_id = tid
                if self.on_conversation_id:
                    self.on_conversation_id(tid)
                return
            except AgyPipeError as exc:
                log.warning("[codex/%s] thread/resume failed (%s); starting fresh thread", self.lane, exc)
                self.conversation_id = None
                if self.on_conversation_id:
                    self.on_conversation_id("")

        start_params = dict(base_params)
        if self.lane == "triage":
            start_params["ephemeral"] = True
            start_params["developerInstructions"] = TRIAGE_AGENTS_MD
        else:
            dev_parts: list[str] = []
            mem_text = load_workspace_memory_text(self.workspace_dir)
            if mem_text:
                dev_parts.append(
                    "# Agy Pulse Auto-Loaded Memory\n"
                    "아래는 워크스페이스 memory/MEMORY.md 및 memory/ACTIVE.md의 최신 내용입니다.\n\n"
                    + mem_text
                )
            dev_parts.append(f"# Tool Approval Reason\n- {APPROVAL_REASON_PROMPT}")
            start_params["developerInstructions"] = "\n\n".join(dev_parts)

        res = await self._rpc_call("thread/start", start_params, timeout=20.0)
        tid = str((res.get("thread") or {}).get("id") or "")
        if not tid:
            raise AgyPipeError(f"[codex/{self.lane}] thread/start did not return thread.id")
        self.conversation_id = tid
        if self.on_conversation_id and self.lane != "triage":
            self.on_conversation_id(tid)

    async def stop(self) -> None:
        self._thread_ready = False
        self._current_turn_id = None
        await super().stop()

    async def cancel_active_turn(self) -> bool:
        if not self.mark_cancel_requested():
            return False
        done_ev = self._turn_done_event
        if self.is_running and self.conversation_id and self._current_turn_id:
            try:
                await self._send_rpc(
                    {
                        "jsonrpc": "2.0",
                        "id": self._next_id(),
                        "method": "turn/interrupt",
                        "params": {"threadId": self.conversation_id, "turnId": self._current_turn_id},
                    }
                )
            except Exception:
                pass
            if done_ev is not None:
                try:
                    await asyncio.wait_for(done_ev.wait(), timeout=self.cancel_grace_seconds)
                    return True
                except asyncio.TimeoutError:
                    pass
        await self.stop()
        return True

    async def _handle_server_request(
        self,
        msg: dict[str, Any],
        pending_items: dict[str, dict[str, Any]],
    ) -> None:
        req_id = msg.get("id")
        method = str(msg.get("method") or "")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

        # Triage lane is strictly tool-free: decline every approval immediately.
        if self.lane == "triage":
            await self._reply_approval(req_id, method, params, approved=False)
            return

        if self.approval_handler is None:
            await self._reply_approval(req_id, method, params, approved=False)
            return

        tool_name, tool_args, cwd = self._extract_approval_tool(method, params, pending_items)
        if tool_name is None:
            await self._send_rpc(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Unsupported interactive request: {method}"},
                }
            )
            return

        try:
            verdict = await self.approval_handler(self.lane, tool_name, tool_args, cwd)
            approved = verdict.get("decision") in ("allow", "auto_approve")
        except Exception as exc:
            log.warning("[codex/%s] approval handler error (fail-closed): %s", self.lane, exc)
            approved = False

        await self._reply_approval(req_id, method, params, approved=approved)

    def _extract_approval_tool(
        self,
        method: str,
        params: dict[str, Any],
        pending_items: dict[str, dict[str, Any]],
    ) -> tuple[str | None, dict[str, Any], Path | None]:
        cwd_raw = params.get("cwd")
        cwd = Path(cwd_raw) if isinstance(cwd_raw, str) and cwd_raw else self.workspace_dir

        if method in ("item/commandExecution/requestApproval", "execCommandApproval"):
            cmd = params.get("command") or ""
            actions = params.get("commandActions") or []
            if not cmd and isinstance(actions, list) and actions and isinstance(actions[0], dict):
                cmd = actions[0].get("command") or ""
            return "commandExecution", {"command": cmd, "reason": params.get("reason") or ""}, cwd

        if method in ("item/fileChange/requestApproval", "applyPatchApproval"):
            paths: list[str] = []
            item_id = str(params.get("itemId") or "")
            cached = pending_items.get(item_id) or {}
            changes = cached.get("changes")
            if isinstance(changes, list):
                for ch in changes:
                    if isinstance(ch, dict) and isinstance(ch.get("path"), str) and ch["path"].strip():
                        paths.append(ch["path"].strip())
            file_changes = params.get("fileChanges")
            if isinstance(file_changes, dict):
                for p in file_changes.keys():
                    if isinstance(p, str) and p.strip():
                        paths.append(p.strip())
            grant_root = params.get("grantRoot")
            args: dict[str, Any] = {"paths": paths, "reason": params.get("reason") or ""}
            if isinstance(grant_root, str) and grant_root.strip():
                args["grantRoot"] = grant_root.strip()
            return "fileChange", args, cwd

        if method == "item/permissions/requestApproval":
            return "permissionsRequest", dict(params), cwd

        if method == "mcpServer/elicitation/request":
            return "mcpElicitation", dict(params), cwd

        return None, {}, cwd

    async def _reply_approval(
        self,
        req_id: Any,
        method: str,
        params: dict[str, Any],
        *,
        approved: bool,
    ) -> None:
        if method in (
            "item/commandExecution/requestApproval",
            "item/fileChange/requestApproval",
            "execCommandApproval",
            "applyPatchApproval",
        ):
            result: dict[str, Any] = {"decision": "accept" if approved else "decline"}
        elif method == "item/permissions/requestApproval":
            result = {
                "permissions": params.get("permissions", {}) if approved else {},
                "scope": "turn",
            }
        elif method == "mcpServer/elicitation/request":
            result = {"action": "accept" if approved else "decline"}
        else:
            await self._send_rpc(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Unsupported request: {method}"},
                }
            )
            return
        await self._send_rpc({"jsonrpc": "2.0", "id": req_id, "result": result})

    async def _run_turn_locked(
        self,
        prompt: str,
        *,
        turn_context: ActiveTurnContext,
        timeout: float,
        on_step: StepCallback | None,
    ) -> TurnResult:
        turn_start = time.monotonic()
        tools_called: list[str] = []
        pending_items: dict[str, dict[str, Any]] = {}
        final_answer_text: str = ""
        last_agent_text: str = ""
        last_step_input = self.last_step_input_tokens
        last_error: str = ""

        if self._is_turn_cancelled(turn_context.turn_id):
            return self._cancelled_result(
                duration_seconds=time.monotonic() - turn_start,
                last_step_input=last_step_input,
                tools_called=tools_called,
            )

        if not self.is_running or not self._thread_ready or not self.conversation_id:
            await self.start(resume_conversation_id=self.conversation_id)

        proc = self._proc
        if proc is None or not self.conversation_id:
            if self._is_turn_cancelled(turn_context.turn_id):
                return self._cancelled_result(
                    duration_seconds=time.monotonic() - turn_start,
                    last_step_input=last_step_input,
                    tools_called=tools_called,
                )
            raise AgyPipeError(f"[codex/{self.lane}] app-server is not ready")

        self.active_turn = turn_context
        self._watchdog_paused = False
        self._watchdog_pause_started = None
        self._watchdog_paused_total = 0.0

        turn_params: dict[str, Any] = {
            "threadId": self.conversation_id,
            "input": [{"type": "text", "text": prompt}],
        }
        if self.model:
            turn_params["model"] = self.model
        effort = "low" if self.lane == "triage" else self.pipe_cfg.codex_effort
        if effort:
            turn_params["effort"] = effort

        req_id = self._next_id()
        try:
            await self._send_rpc({"jsonrpc": "2.0", "id": req_id, "method": "turn/start", "params": turn_params})
        except AgyPipeError:
            if self._is_turn_cancelled(turn_context.turn_id):
                return self._cancelled_result(
                    duration_seconds=time.monotonic() - turn_start,
                    last_step_input=last_step_input,
                    tools_called=tools_called,
                )
            raise

        try:
            while True:
                remaining = timeout - self._effective_elapsed(turn_start)
                if remaining <= 0:
                    await self.stop()
                    raise AgyPipeError(f"[codex/{self.lane}] Turn timed out after {int(timeout)}s")

                poll_slice = min(1.0, remaining) if self._watchdog_paused else min(5.0, remaining)
                try:
                    msg = await self._readline_json(poll_slice, proc=proc)
                except AgyPipeError:
                    if self._is_turn_cancelled(turn_context.turn_id):
                        return self._cancelled_result(
                            duration_seconds=time.monotonic() - turn_start,
                            last_step_input=last_step_input,
                            tools_called=tools_called,
                        )
                    raise
                if not msg:
                    continue

                # 1. Response to our `turn/start` request
                if msg.get("id") == req_id and "method" not in msg:
                    if "error" in msg and msg["error"] is not None:
                        err = msg["error"]
                        detail = err.get("message") if isinstance(err, dict) else str(err)
                        await self.stop()
                        raise AgyPipeError(f"[codex/{self.lane}] turn/start error: {detail}")
                    turn_obj = (msg.get("result") or {}).get("turn") or {}
                    tid = str(turn_obj.get("id") or "")
                    if tid:
                        self._current_turn_id = tid
                    continue

                method = str(msg.get("method") or "")
                params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

                # 2. ServerRequest (e.g. command / fileChange / permissions approval)
                if method and "id" in msg:
                    if self._is_turn_cancelled(turn_context.turn_id):
                        try:
                            await self._reply_approval(msg.get("id"), method, params, approved=False)
                        except Exception:
                            pass
                        continue
                    await self._handle_server_request(msg, pending_items)
                    continue

                # 3. ServerNotification
                if method == "item/started":
                    item = params.get("item")
                    if isinstance(item, dict):
                        item_id = str(item.get("id") or "")
                        if item_id:
                            pending_items[item_id] = item
                        itype = str(item.get("type") or "")
                        if itype in ("commandExecution", "fileChange", "mcpToolCall", "webSearch", "dynamicToolCall", "collabAgentToolCall"):
                            if itype == "mcpToolCall":
                                srv = str(item.get("server") or "")
                                tl = str(item.get("tool") or "")
                                tools_called.append(f"mcp:{srv}/{tl}" if srv else tl or itype)
                            else:
                                tools_called.append(itype)
                    if on_step is not None:
                        try:
                            await on_step(msg)
                        except Exception as exc:
                            log.debug("on_step callback error: %s", exc)

                elif method == "item/completed":
                    item = params.get("item")
                    if isinstance(item, dict):
                        itype = str(item.get("type") or "")
                        if itype == "agentMessage":
                            txt = str(item.get("text") or "")
                            if txt:
                                last_agent_text = txt
                                if item.get("phase") == "final_answer":
                                    final_answer_text = txt
                                    turn_context.latest_commentary = ""
                                elif item.get("phase") == "commentary":
                                    turn_context.latest_commentary = txt.strip()
                        elif itype in ("commandExecution", "fileChange", "mcpToolCall"):
                            turn_context.latest_commentary = ""
                        elif itype == "error":
                            err_txt = str(item.get("message") or "")
                            if err_txt:
                                last_error = err_txt

                elif method == "thread/tokenUsage/updated":
                    tu = params.get("tokenUsage") or {}
                    total = tu.get("total") or {}
                    last = tu.get("last") or {}
                    if isinstance(total, dict) and total:
                        self.cumulative_usage = TurnUsage(
                            input_tokens=int(total.get("inputTokens", 0) or 0),
                            output_tokens=int(total.get("outputTokens", 0) or 0),
                            thinking_tokens=int(total.get("reasoningOutputTokens", 0) or 0),
                            cache_read_tokens=int(total.get("cachedInputTokens", 0) or 0),
                            total_tokens=int(total.get("totalTokens", 0) or 0),
                        )
                    if isinstance(last, dict):
                        step_in = int(last.get("inputTokens", 0) or 0) + int(last.get("cachedInputTokens", 0) or 0)
                        if step_in > 0:
                            last_step_input = step_in

                elif method == "error":
                    err_obj = params.get("error") or params.get("message") or ""
                    if isinstance(err_obj, dict):
                        last_error = str(err_obj.get("message") or err_obj)
                    elif err_obj:
                        last_error = str(err_obj)

                elif method == "turn/completed":
                    turn = params.get("turn") or {}
                    turn_status = str(turn.get("status") or "completed").lower()
                    self._current_turn_id = None
                    if turn_status in ("interrupted", "cancelled", "canceled") or self._is_turn_cancelled(turn_context.turn_id):
                        self.last_step_input_tokens = last_step_input
                        return self._cancelled_result(
                            duration_seconds=time.monotonic() - turn_start,
                            last_step_input=last_step_input,
                            tools_called=tools_called,
                        )
                    # Extract fallback final answer from turn.items if not seen via item/completed
                    if not final_answer_text and isinstance(turn.get("items"), list):
                        for it in turn["items"]:
                            if isinstance(it, dict) and it.get("type") == "agentMessage":
                                txt = str(it.get("text") or "")
                                if txt:
                                    last_agent_text = txt
                                    if it.get("phase") == "final_answer":
                                        final_answer_text = txt

                    turn_err = turn.get("error")
                    if isinstance(turn_err, dict):
                        err_msg = str(turn_err.get("message") or turn_err)
                    elif turn_err:
                        err_msg = str(turn_err)
                    else:
                        err_msg = last_error if turn_status != "completed" else ""

                    status = "SUCCESS" if turn_status == "completed" else "ERROR"
                    response = final_answer_text or last_agent_text
                    duration_ms = turn.get("durationMs")
                    duration_s = (
                        float(duration_ms) / 1000.0
                        if isinstance(duration_ms, (int, float))
                        else (time.monotonic() - turn_start)
                    )

                    self.last_step_input_tokens = last_step_input
                    self.turns_in_session += 1

                    result = TurnResult(
                        conversation_id=self.conversation_id or "",
                        status=status,
                        response="" if status == "ERROR" else response,
                        error=err_msg,
                        duration_seconds=duration_s,
                        num_turns=self.turns_in_session,
                        last_step_input_tokens=last_step_input,
                        usage=self.cumulative_usage,
                        tools_called=tools_called,
                    )
                    if status == "ERROR":
                        await self.stop()
                    return result
        finally:
            self.active_turn = None
            self._current_turn_id = None
            self._watchdog_paused = False
            self._watchdog_pause_started = None
            self._watchdog_paused_total = 0.0
