"""Persistent Claude Code (`claude -p --input-format stream-json`) pipe worker."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
import time
from typing import Any

from agy_pulse.agy_pipe import AgyPipeError, BasePipeWorker, StepCallback
from agy_pulse.types import ActiveTurnContext, TurnResult, TurnUsage
from agy_pulse.workspace import APPROVAL_REASON_PROMPT

log = logging.getLogger(__name__)


class ClaudePipeWorker(BasePipeWorker):
    """Supervises one long-lived `claude` stream-json subprocess with PreToolUse hook gating."""

    backend: str = "claude"

    def build_argv(self, *, resume_conversation_id: str | None = None) -> list[str]:
        binary = self._resolve_binary()
        argv = [
            binary,
            "-p",
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--verbose",
            "--settings",
            str(self.settings_path),
            "--permission-prompts",
            "none",
        ]
        if self.model:
            argv += ["--model", self.model]

        if self.lane == "triage":
            argv += [
                "--tools",
                "",
                "--no-session-persistence",
                "--permission-mode",
                "plan",
                "--effort",
                "low",
            ]
        else:
            perm_mode = "plan" if self.mode == "plan" else "default"
            argv += ["--permission-mode", perm_mode]
            argv += ["--append-system-prompt", APPROVAL_REASON_PROMPT]
            if self.pipe_cfg.claude_effort:
                argv += ["--effort", self.pipe_cfg.claude_effort]
            if resume_conversation_id:
                argv += ["--resume", resume_conversation_id]
            for extra_dir in self.extra_dirs:
                argv += ["--add-dir", str(Path(extra_dir).expanduser().resolve())]

        argv += list(self.pipe_cfg.extra_args)
        return argv

    def build_env(self) -> dict[str, str]:
        env = super().build_env()
        # Prevent Claude Code nested-session refusal when launched from an existing Claude shell.
        env.pop("CLAUDECODE", None)
        return env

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
        last_step_input = self.last_step_input_tokens
        assistant_texts: list[str] = []

        if self._is_turn_cancelled(turn_context.turn_id):
            return self._cancelled_result(
                duration_seconds=time.monotonic() - turn_start,
                last_step_input=last_step_input,
                tools_called=tools_called,
            )

        if not self.is_running:
            await self.start(resume_conversation_id=self.conversation_id)

        proc = self._proc
        if proc is None or proc.stdin is None or proc.stdout is None:
            if self._is_turn_cancelled(turn_context.turn_id):
                return self._cancelled_result(
                    duration_seconds=time.monotonic() - turn_start,
                    last_step_input=last_step_input,
                    tools_called=tools_called,
                )
            raise AgyPipeError(f"[claude/{self.lane}] claude pipe is not running")

        self.active_turn = turn_context
        self._watchdog_paused = False
        self._watchdog_pause_started = None
        self._watchdog_paused_total = 0.0

        msg = {
            "type": "user",
            "message": {
                "role": "user",
                "content": prompt,
            },
        }
        payload_bytes = (json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8")

        try:
            proc.stdin.write(payload_bytes)
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError, RuntimeError) as exc:
            await self.stop()
            if self._is_turn_cancelled(turn_context.turn_id):
                return self._cancelled_result(
                    duration_seconds=time.monotonic() - turn_start,
                    last_step_input=last_step_input,
                    tools_called=tools_called,
                )
            raise AgyPipeError(f"[claude/{self.lane}] Pipe write failed: {exc}") from exc

        try:
            while True:
                if self._is_turn_cancelled(turn_context.turn_id):
                    await self._wait_proc_exit_on_cancel(proc)
                    return self._cancelled_result(
                        duration_seconds=time.monotonic() - turn_start,
                        last_step_input=last_step_input,
                        tools_called=tools_called,
                    )

                remaining = timeout - self._effective_elapsed(turn_start)
                if remaining <= 0:
                    await self.stop()
                    raise AgyPipeError(f"[claude/{self.lane}] Turn timed out after {int(timeout)}s")

                poll_slice = min(1.0, remaining) if self._watchdog_paused else min(5.0, remaining)
                try:
                    raw_line = await asyncio.wait_for(proc.stdout.readline(), timeout=poll_slice)
                except asyncio.TimeoutError:
                    continue

                if not raw_line:
                    rc = await proc.wait()
                    tail = " | ".join(list(self._stderr_tail)[-5:])
                    if self._proc is proc:
                        await self.stop()
                    if self._is_turn_cancelled(turn_context.turn_id):
                        return self._cancelled_result(
                            duration_seconds=time.monotonic() - turn_start,
                            last_step_input=last_step_input,
                            tools_called=tools_called,
                        )
                    raise AgyPipeError(f"[claude/{self.lane}] claude pipe exited unexpectedly (rc={rc}): {tail}")

                line_str = raw_line.decode("utf-8", errors="replace").strip()
                if not line_str:
                    continue
                try:
                    ev = json.loads(line_str)
                except json.JSONDecodeError:
                    log.warning("[claude/%s] Non-JSON stdout line: %s", self.lane, line_str[:200])
                    continue

                sess_id = str(ev.get("session_id") or "")
                if sess_id and sess_id != self.conversation_id and self.lane != "triage":
                    self.conversation_id = sess_id
                    if self.on_conversation_id:
                        self.on_conversation_id(sess_id)

                ev_type = ev.get("type")
                if ev_type == "assistant":
                    message = ev.get("message") or {}
                    content = message.get("content") or []
                    if isinstance(content, list):
                        msg_texts: list[str] = []
                        has_tool_use = False
                        for block in content:
                            if not isinstance(block, dict):
                                continue
                            btype = block.get("type")
                            if btype == "tool_use":
                                has_tool_use = True
                                tname = str(block.get("name") or "")
                                if tname:
                                    tools_called.append(tname)
                            elif btype == "text":
                                txt = str(block.get("text") or "")
                                if txt:
                                    assistant_texts.append(txt)
                                    msg_texts.append(txt)
                        if has_tool_use:
                            turn_context.latest_commentary = "\n".join(msg_texts).strip()
                        else:
                            turn_context.latest_commentary = ""
                    usage = message.get("usage")
                    if isinstance(usage, dict):
                        step_in = (
                            int(usage.get("input_tokens", 0) or 0)
                            + int(usage.get("cache_read_input_tokens", 0) or 0)
                            + int(usage.get("cache_creation_input_tokens", 0) or 0)
                        )
                        if step_in > 0:
                            last_step_input = step_in
                    if on_step is not None:
                        try:
                            await on_step(ev)
                        except Exception as exc:
                            log.debug("on_step callback error: %s", exc)

                elif ev_type == "result":
                    if self._is_turn_cancelled(turn_context.turn_id):
                        await self._wait_proc_exit_on_cancel(proc)
                        return self._cancelled_result(
                            duration_seconds=time.monotonic() - turn_start,
                            last_step_input=last_step_input,
                            tools_called=tools_called,
                        )
                    usage_raw = ev.get("usage") or {}
                    in_tok = int(usage_raw.get("input_tokens", 0) or 0)
                    cache_read = int(usage_raw.get("cache_read_input_tokens", 0) or 0)
                    cache_create = int(usage_raw.get("cache_creation_input_tokens", 0) or 0)
                    out_tok = int(usage_raw.get("output_tokens", 0) or 0)
                    think_tok = int((usage_raw.get("output_tokens_details") or {}).get("thinking_tokens", 0) or 0)
                    turn_total = in_tok + cache_read + cache_create + out_tok

                    self.cumulative_usage = TurnUsage(
                        input_tokens=self.cumulative_usage.input_tokens + in_tok + cache_create,
                        output_tokens=self.cumulative_usage.output_tokens + out_tok,
                        thinking_tokens=self.cumulative_usage.thinking_tokens + think_tok,
                        cache_read_tokens=self.cumulative_usage.cache_read_tokens + cache_read,
                        total_tokens=self.cumulative_usage.total_tokens + turn_total,
                    )
                    if last_step_input == 0 and (in_tok + cache_read + cache_create) > 0:
                        last_step_input = in_tok + cache_read + cache_create
                    self.last_step_input_tokens = last_step_input
                    self.turns_in_session += 1

                    is_error = bool(ev.get("is_error")) or str(ev.get("subtype") or "success") != "success"
                    raw_result = str(ev.get("result") or "")
                    response = raw_result if raw_result else "\n".join(assistant_texts).strip()
                    status = "ERROR" if is_error else "SUCCESS"
                    error = response if is_error else ""
                    duration_s = float(ev.get("duration_ms", 0) or 0) / 1000.0

                    turn_result = TurnResult(
                        conversation_id=self.conversation_id or sess_id,
                        status=status,
                        response="" if is_error else response,
                        error=error,
                        duration_seconds=duration_s,
                        num_turns=int(ev.get("num_turns") or self.turns_in_session),
                        last_step_input_tokens=last_step_input,
                        usage=self.cumulative_usage,
                        tools_called=tools_called,
                    )
                    if status == "ERROR":
                        await self.stop()
                    return turn_result
        finally:
            self.active_turn = None
            self._watchdog_paused = False
            self._watchdog_pause_started = None
            self._watchdog_paused_total = 0.0
