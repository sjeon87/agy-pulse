"""Persistent agent pipe base class and Antigravity (`agy`) stream-json worker."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import shutil
import signal
import sys
import time
from typing import Any

from agy_pulse.config import AgyPipeConfig
from agy_pulse.env import scrub_env_for_agy
from agy_pulse.types import ActiveTurnContext, TurnResult, TurnUsage

log = logging.getLogger(__name__)

StepCallback = Callable[[dict[str, Any]], Awaitable[None]]
ApprovalHandler = Callable[[str, str, dict[str, Any], Path | None], Awaitable[dict[str, Any]]]


class AgyPipeError(RuntimeError):
    """Raised when a persistent agent pipe fails or times out."""


class BasePipeWorker:
    """Common lifecycle, watchdog, env scrubbing, and turn serialization for CLI agent pipes."""

    backend: str = "agy"

    def __init__(
        self,
        *,
        lane: str,
        model: str,
        workspace_dir: Path,
        settings_path: Path,
        socket_path: Path,
        home_dir: Path,
        pipe_cfg: AgyPipeConfig,
        hook_timeout_seconds: int = 300,
        sandbox: bool | None = None,
        mode: str | None = None,
        extra_dirs: list[str] | None = None,
        on_conversation_id: Callable[[str], None] | None = None,
        approval_handler: ApprovalHandler | None = None,
    ) -> None:
        self.lane = lane
        self.model = model
        self.workspace_dir = workspace_dir.resolve()
        self.settings_path = settings_path.resolve()
        self.socket_path = socket_path.resolve()
        self.home_dir = home_dir.resolve()
        self.pipe_cfg = pipe_cfg
        self.hook_timeout_seconds = hook_timeout_seconds
        self.sandbox = pipe_cfg.sandbox if sandbox is None else sandbox
        self.mode = mode or pipe_cfg.mode
        self.extra_dirs = list(extra_dirs or [])
        self.on_conversation_id = on_conversation_id
        self.approval_handler = approval_handler

        self._proc: asyncio.subprocess.Process | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._stderr_tail: deque[str] = deque(maxlen=40)
        self._turn_lock = asyncio.Lock()

        self.conversation_id: str | None = None
        self.turns_in_session: int = 0
        self.last_step_input_tokens: int = 0
        self.cumulative_usage: TurnUsage = TurnUsage()
        self.started_at: datetime | None = None
        self.active_turn: ActiveTurnContext | None = None

        # Watchdog pause state (paused while waiting for human Telegram approval)
        self._watchdog_paused: bool = False
        self._watchdog_pause_started: float | None = None
        self._watchdog_paused_total: float = 0.0

        # Active turn cancellation coordination
        self._cancel_requested_turn_id: str | None = None
        self._cancel_requested_any: bool = False
        self._turn_done_event: asyncio.Event | None = None

    @property
    def is_running(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    @property
    def is_busy(self) -> bool:
        return self.active_turn is not None or self._turn_lock.locked()

    @property
    def pid(self) -> int | None:
        return self._proc.pid if self.is_running and self._proc is not None else None

    def mark_cancel_requested(self) -> bool:
        """Synchronously mark any active turn as cancelled before unblocking hooks/pipes."""
        turn = self.active_turn
        if turn is not None:
            self._cancel_requested_turn_id = turn.turn_id
            return True
        if self._turn_lock.locked():
            self._cancel_requested_any = True
            return True
        return False

    def _is_turn_cancelled(self, turn_id: str) -> bool:
        return self._cancel_requested_any or self._cancel_requested_turn_id == turn_id

    def _cancelled_result(
        self,
        *,
        duration_seconds: float,
        last_step_input: int,
        tools_called: list[str],
    ) -> TurnResult:
        return TurnResult(
            conversation_id=self.conversation_id or "",
            status="CANCELLED",
            response="",
            error="Turn cancelled by user",
            duration_seconds=duration_seconds,
            num_turns=self.turns_in_session,
            last_step_input_tokens=last_step_input,
            usage=self.cumulative_usage,
            tools_called=tools_called,
        )

    def pause_watchdog(self) -> None:
        if not self._watchdog_paused:
            self._watchdog_paused = True
            self._watchdog_pause_started = time.monotonic()

    def resume_watchdog(self) -> None:
        if self._watchdog_paused:
            if self._watchdog_pause_started is not None:
                self._watchdog_paused_total += max(0.0, time.monotonic() - self._watchdog_pause_started)
            self._watchdog_paused = False
            self._watchdog_pause_started = None

    def _effective_elapsed(self, turn_start: float) -> float:
        now = time.monotonic()
        paused = self._watchdog_paused_total
        if self._watchdog_paused and self._watchdog_pause_started is not None:
            paused += max(0.0, now - self._watchdog_pause_started)
        return max(0.0, (now - turn_start) - paused)

    def _resolve_binary(self) -> str:
        raw = self.pipe_cfg.resolved_binary(self.lane, backend_override=self.backend)
        return shutil.which(raw) or raw

    def build_argv(self, *, resume_conversation_id: str | None = None) -> list[str]:
        raise NotImplementedError

    def build_env(self) -> dict[str, str]:
        env = scrub_env_for_agy()
        venv_bin = str(Path(sys.executable).parent)
        cur_path = env.get("PATH", "")
        if venv_bin not in cur_path.split(os.pathsep):
            env["PATH"] = f"{venv_bin}{os.pathsep}{cur_path}" if cur_path else venv_bin
        env["AGY_PULSE_SOCKET"] = str(self.socket_path)
        env["AGY_PULSE_LANE"] = self.lane
        env["AGY_PULSE_BACKEND"] = self.backend
        env["AGY_PULSE_HOME"] = str(self.home_dir)
        env["AGY_PULSE_HOOK_TIMEOUT"] = str(max(10, self.hook_timeout_seconds - 10))
        return env

    async def start(self, *, resume_conversation_id: str | None = None) -> None:
        if self.is_running:
            return
        if resume_conversation_id is not None:
            self.conversation_id = resume_conversation_id

        argv = self.build_argv(resume_conversation_id=self.conversation_id)
        env = self.build_env()
        self._stderr_tail.clear()

        log.info(
            "[%s/%s] Spawning pipe (model=%s, resume=%s)",
            self.backend,
            self.lane,
            self.model or "default",
            self.conversation_id or "new",
        )
        self._proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(self.workspace_dir),
            env=env,
            limit=4 * 1024 * 1024,  # 4 MB line buffer for large NDJSON events
            start_new_session=True,
        )
        self.started_at = datetime.now(timezone.utc)
        self._stderr_task = asyncio.create_task(self._drain_stderr(self._proc), name=f"{self.backend}-stderr-{self.lane}")

    async def _drain_stderr(self, proc: asyncio.subprocess.Process) -> None:
        if proc.stderr is None:
            return
        try:
            while True:
                line = await proc.stderr.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="replace").rstrip()
                if text:
                    self._stderr_tail.append(text)
                    log.debug("[%s/%s stderr] %s", self.backend, self.lane, text)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.debug("[%s/%s stderr reader stopped] %s", self.backend, self.lane, exc)

    async def stop(self) -> None:
        proc = self._proc
        self._proc = None
        stderr_task = self._stderr_task
        self._stderr_task = None
        if proc is not None:
            try:
                if proc.stdin and not proc.stdin.is_closing():
                    proc.stdin.close()
            except Exception:
                pass
            if proc.returncode is None:
                try:
                    try:
                        os.killpg(proc.pid, signal.SIGTERM)
                    except (ProcessLookupError, PermissionError, OSError):
                        proc.terminate()
                    await asyncio.wait_for(proc.wait(), timeout=3.0)
                except asyncio.TimeoutError:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except (ProcessLookupError, PermissionError, OSError):
                        proc.kill()
                    await proc.wait()
                except ProcessLookupError:
                    pass
        if stderr_task is not None:
            stderr_task.cancel()
            try:
                await stderr_task
            except asyncio.CancelledError:
                pass

    async def rotate_session(self) -> None:
        async with self._turn_lock:
            await self.stop()
            self.conversation_id = None
            self.turns_in_session = 0
            self.last_step_input_tokens = 0
            self.cumulative_usage = TurnUsage()
            if self.on_conversation_id:
                self.on_conversation_id("")

    async def switch_model(self, model: str) -> None:
        async with self._turn_lock:
            self.model = model
            saved_conv = self.conversation_id
            await self.stop()
            await self.start(resume_conversation_id=saved_conv)

    async def cancel_active_turn(self) -> bool:
        """Force-stop an active turn while preserving the saved conversation ID for the next turn."""
        if not self.mark_cancel_requested():
            return False
        await self.stop()
        return True

    async def send_turn(
        self,
        prompt: str,
        *,
        turn_context: ActiveTurnContext,
        timeout: float | None = None,
        on_step: StepCallback | None = None,
    ) -> TurnResult:
        effective_timeout = timeout or (
            self.pipe_cfg.triage_timeout_seconds if self.lane == "triage" else self.pipe_cfg.turn_timeout_seconds
        )
        async with self._turn_lock:
            self.active_turn = turn_context
            self._turn_done_event = asyncio.Event()
            turn_start = time.monotonic()
            try:
                try:
                    return await self._run_turn_locked(
                        prompt,
                        turn_context=turn_context,
                        timeout=effective_timeout,
                        on_step=on_step,
                    )
                except AgyPipeError:
                    if self._is_turn_cancelled(turn_context.turn_id):
                        return self._cancelled_result(
                            duration_seconds=time.monotonic() - turn_start,
                            last_step_input=self.last_step_input_tokens,
                            tools_called=[],
                        )
                    # If resuming an old conversation failed immediately, retry once on a fresh conversation.
                    if self.conversation_id and self.turns_in_session == 0:
                        log.warning(
                            "[%s/%s] Resume failed on %s; retrying with fresh session",
                            self.backend,
                            self.lane,
                            self.conversation_id,
                        )
                        await self.stop()
                        self.conversation_id = None
                        if self.on_conversation_id:
                            self.on_conversation_id("")
                        self.active_turn = turn_context
                        try:
                            return await self._run_turn_locked(
                                prompt,
                                turn_context=turn_context,
                                timeout=effective_timeout,
                                on_step=on_step,
                            )
                        except AgyPipeError:
                            if self._is_turn_cancelled(turn_context.turn_id):
                                return self._cancelled_result(
                                    duration_seconds=time.monotonic() - turn_start,
                                    last_step_input=self.last_step_input_tokens,
                                    tools_called=[],
                                )
                            raise
                    raise
            finally:
                if self._cancel_requested_turn_id == turn_context.turn_id:
                    self._cancel_requested_turn_id = None
                self._cancel_requested_any = False
                self.active_turn = None
                self._watchdog_paused = False
                self._watchdog_pause_started = None
                self._watchdog_paused_total = 0.0
                done_ev = self._turn_done_event
                self._turn_done_event = None
                if done_ev is not None:
                    done_ev.set()

    async def _run_turn_locked(
        self,
        prompt: str,
        *,
        turn_context: ActiveTurnContext,
        timeout: float,
        on_step: StepCallback | None,
    ) -> TurnResult:
        raise NotImplementedError

    async def _wait_proc_exit_on_cancel(self, proc: asyncio.subprocess.Process) -> None:
        if proc.returncode is not None:
            return
        if self._proc is proc:
            await self.stop()
            return
        try:
            await asyncio.wait_for(proc.wait(), timeout=3.5)
        except asyncio.TimeoutError:
            pass

    def status_dict(self) -> dict[str, Any]:
        return {
            "backend": self.backend,
            "lane": self.lane,
            "running": self.is_running,
            "pid": self.pid,
            "model": self.model or "default",
            "conversation_id": self.conversation_id,
            "turns_in_session": self.turns_in_session,
            "last_step_input_tokens": self.last_step_input_tokens,
            "cumulative_total_tokens": self.cumulative_usage.total_tokens,
            "cumulative_cache_read_tokens": self.cumulative_usage.cache_read_tokens,
            "busy": self.active_turn is not None,
            "active_source": self.active_turn.source if self.active_turn else None,
        }


class AgyPipeWorker(BasePipeWorker):
    """Supervises one long-lived `agy` stream-json subprocess with prompt caching and resume."""

    backend: str = "agy"

    def build_argv(self, *, resume_conversation_id: str | None = None) -> list[str]:
        binary = self._resolve_binary()
        argv = [
            binary,
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--model",
            self.model,
            "--mode",
            self.mode,
            "--settings",
            str(self.settings_path),
            "--print-timeout",
            "0s",
        ]
        if self.pipe_cfg.use_shared_server:
            argv.append("--server")
        else:
            argv.append("--no-server")
        if self.sandbox:
            argv.append("--sandbox")
        elif self.lane != "triage" and self.mode != "plan":
            # In agy CLI, `--mode auto` turns on the OS terminal sandbox and a secondary
            # headless permission classifier that soft-denies unsandboxed commands even after
            # our PreToolUse hook approves them. When sandbox=False on the main lane, disable
            # agy's internal permission prompt/sandbox so agy-pulse's fail-closed PreToolUse
            # hook (PolicyEngine + Telegram/Android approval cards) acts as the single gate.
            argv.append("--dangerously-skip-permissions")
        if resume_conversation_id:
            argv += ["--conversation", resume_conversation_id]
        for extra_dir in self.extra_dirs:
            argv += ["--add-dir", str(Path(extra_dir).expanduser().resolve())]
        argv += list(self.pipe_cfg.extra_args)
        return argv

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
        last_step_error = ""
        commentary_step_idx: Any = None
        commentary_chunks: list[str] = []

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
            raise AgyPipeError(f"[{self.lane}] agy pipe is not running")

        self.active_turn = turn_context
        self._watchdog_paused = False
        self._watchdog_pause_started = None
        self._watchdog_paused_total = 0.0

        msg = {"event": "user", "message": {"content": prompt}}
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
            raise AgyPipeError(f"[{self.lane}] Pipe write failed: {exc}") from exc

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
                    raise AgyPipeError(f"[{self.lane}] Turn timed out after {int(timeout)}s")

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
                    raise AgyPipeError(f"[{self.lane}] agy pipe exited unexpectedly (rc={rc}): {tail}")

                line_str = raw_line.decode("utf-8", errors="replace").strip()
                if not line_str:
                    continue
                try:
                    ev = json.loads(line_str)
                except json.JSONDecodeError:
                    log.warning("[%s] Non-JSON stdout line: %s", self.lane, line_str[:200])
                    continue

                ev_type = ev.get("event")
                if ev_type == "init":
                    conv_id = str(ev.get("conversation_id") or "")
                    if conv_id and conv_id != self.conversation_id:
                        self.conversation_id = conv_id
                        if self.on_conversation_id:
                            self.on_conversation_id(conv_id)
                elif ev_type == "step_update":
                    step = ev.get("step_update") or {}
                    conv_id = str(step.get("conversation_id") or "")
                    if conv_id and conv_id != self.conversation_id:
                        self.conversation_id = conv_id
                        if self.on_conversation_id:
                            self.on_conversation_id(conv_id)
                    step_type = step.get("step_type")
                    step_state = step.get("state")
                    if step_type == "agent_response":
                        sidx = step.get("step_index")
                        if sidx != commentary_step_idx:
                            commentary_step_idx = sidx
                            commentary_chunks.clear()
                        delta = str(step.get("text_delta") or "")
                        if delta:
                            commentary_chunks.append(delta)
                            turn_context.latest_commentary = "".join(commentary_chunks).strip()
                    elif step_type == "tool":
                        if step_state == "ACTIVE":
                            tname = str(step.get("tool_name") or "")
                            if tname:
                                tools_called.append(tname)
                        elif step_state in ("DONE", "ERROR"):
                            commentary_chunks.clear()
                            turn_context.latest_commentary = ""
                    step_err = str(step.get("error") or "").strip()
                    if step.get("state") == "ERROR" or step_err:
                        last_step_error = step_err or str(step.get("tool_name") or "step error")
                    usage = step.get("usage")
                    if isinstance(usage, dict):
                        step_in = int(usage.get("input_tokens", 0) or 0) + int(usage.get("cache_read_tokens", 0) or 0)
                        if step_in > 0:
                            last_step_input = step_in
                    if on_step is not None:
                        try:
                            await on_step(step)
                        except Exception as exc:
                            log.debug("on_step callback error: %s", exc)
                elif ev_type == "result":
                    res = ev.get("result") or {}
                    conv_id = str(res.get("conversation_id") or self.conversation_id or "")
                    if conv_id and conv_id != self.conversation_id:
                        self.conversation_id = conv_id
                        if self.on_conversation_id:
                            self.on_conversation_id(conv_id)
                    if self._is_turn_cancelled(turn_context.turn_id):
                        await self._wait_proc_exit_on_cancel(proc)
                        return self._cancelled_result(
                            duration_seconds=time.monotonic() - turn_start,
                            last_step_input=last_step_input,
                            tools_called=tools_called,
                        )
                    usage_obj = TurnUsage.from_dict(res.get("usage"))
                    self.cumulative_usage = usage_obj
                    self.last_step_input_tokens = last_step_input
                    self.turns_in_session += 1
                    status = str(res.get("status") or "ERROR")
                    response = str(res.get("response") or "")
                    error = str(res.get("error") or "")
                    if not error and not response.strip() and last_step_error:
                        error = last_step_error
                    turn_result = TurnResult(
                        conversation_id=conv_id,
                        status=status,
                        response=response,
                        error=error,
                        duration_seconds=float(res.get("duration_seconds") or 0.0),
                        num_turns=int(res.get("num_turns") or self.turns_in_session),
                        last_step_input_tokens=last_step_input,
                        usage=usage_obj,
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
