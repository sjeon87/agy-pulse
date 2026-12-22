"""Unix domain socket IPC server handling agy PreToolUse and PostToolUse hooks."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import json
import logging
import os
from pathlib import Path
from typing import Any
import uuid

from agy_pulse.policy import PolicyEngine, build_approval_request_reason
from agy_pulse.security import redact_secrets
from agy_pulse.store import PulseStore
from agy_pulse.types import ActiveTurnContext, ApprovalRequest, TrustLevel

log = logging.getLogger(__name__)

ApprovalNotifier = Callable[[ApprovalRequest], Awaitable[None]]
ApprovalResolvedNotifier = Callable[[ApprovalRequest, bool, str], Awaitable[None]]
WatchdogCallback = Callable[[str], None]


_MAX_HOOK_PAYLOAD_BYTES = 2_000_000
_MAX_TRANSCRIPT_TAIL_BYTES = 32_768


def _extract_transcript_commentary(
    payload: dict[str, Any],
    *,
    tool_name: str = "",
    tool_call_id: str = "",
) -> str:
    """Read the latest pre-tool assistant text from agy/claude transcriptPath, if present."""
    raw_path = payload.get("transcriptPath") or payload.get("transcript_path")
    if not isinstance(raw_path, str) or not raw_path.strip():
        return ""
    path = Path(raw_path.strip())
    try:
        if not path.is_file():
            return ""
        size = path.stat().st_size
        with path.open("rb") as fh:
            if size > _MAX_TRANSCRIPT_TAIL_BYTES:
                fh.seek(size - _MAX_TRANSCRIPT_TAIL_BYTES)
                chunk = fh.read(_MAX_TRANSCRIPT_TAIL_BYTES).decode("utf-8", errors="replace")
                # Drop potentially truncated first line
                if "\n" in chunk:
                    chunk = chunk.split("\n", 1)[1]
            else:
                chunk = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return ""

    for line in reversed(chunk.splitlines()):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue

        rec_type = str(obj.get("type") or "")
        # Antigravity (agy) transcript JSONL
        if rec_type == "USER_INPUT":
            return ""
        if rec_type == "PLANNER_RESPONSE":
            content = obj.get("content")
            if isinstance(content, str) and content.strip():
                return content.strip()
            return ""

        # Claude Code transcript JSONL
        if rec_type == "user":
            return ""
        if rec_type == "assistant":
            message = obj.get("message")
            blocks = message.get("content") if isinstance(message, dict) else None
            if isinstance(blocks, list):
                texts: list[str] = []
                matched_tool = False
                for block in blocks:
                    if not isinstance(block, dict):
                        continue
                    btype = block.get("type")
                    if btype == "text":
                        txt = str(block.get("text") or "").strip()
                        if txt:
                            texts.append(txt)
                    elif btype == "tool_use":
                        bid = str(block.get("id") or "")
                        bname = str(block.get("name") or "")
                        if (tool_call_id and bid == tool_call_id) or (tool_name and bname == tool_name) or (not tool_call_id and not tool_name):
                            matched_tool = True
                if matched_tool and texts:
                    return "\n".join(texts).strip()
            return ""
    return ""


async def _read_stream_bounded(reader: asyncio.StreamReader, max_bytes: int = _MAX_HOOK_PAYLOAD_BYTES) -> bytes:
    """Read an entire Unix-socket message until EOF while enforcing an upper size limit."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await reader.read(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise ValueError(f"Hook payload exceeded {max_bytes} bytes")
        chunks.append(chunk)
    return b"".join(chunks)


class HookServer:
    """Listens on a 0600 Unix socket and gates live agy tool calls."""

    def __init__(
        self,
        *,
        socket_path: Path,
        policy: PolicyEngine,
        store: PulseStore,
        get_active_turn: Callable[[str], ActiveTurnContext | None],
        is_kill_switch: Callable[[], bool],
        on_approval_request: ApprovalNotifier | None = None,
        on_approval_resolved: ApprovalResolvedNotifier | None = None,
        on_wait_start: WatchdogCallback | None = None,
        on_wait_end: WatchdogCallback | None = None,
    ) -> None:
        self.socket_path = socket_path
        self.policy = policy
        self.store = store
        self.get_active_turn = get_active_turn
        self.is_kill_switch = is_kill_switch
        self.on_approval_request = on_approval_request
        self.on_approval_resolved = on_approval_resolved
        self.on_wait_start = on_wait_start
        self.on_wait_end = on_wait_end

        self._server: asyncio.AbstractServer | None = None
        self._pending: dict[str, tuple[ApprovalRequest, asyncio.Future[tuple[bool, str]]]] = {}

    @property
    def pending_requests(self) -> list[ApprovalRequest]:
        return [req for req, _ in self._pending.values()]

    async def start(self) -> None:
        self.socket_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.socket_path.parent, 0o700)
        except OSError:
            pass
        if self.socket_path.exists():
            self.socket_path.unlink()
        self._server = await asyncio.start_unix_server(self._handle_client, path=str(self.socket_path))
        try:
            os.chmod(self.socket_path, 0o600)
        except OSError:
            pass
        log.info("Hook IPC server listening on %s", self.socket_path)

    async def stop(self) -> None:
        for req_id in list(self._pending.keys()):
            self.resolve_approval(req_id, approved=False, reason="Daemon shutting down")
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        if self.socket_path.exists():
            try:
                self.socket_path.unlink()
            except OSError:
                pass

    def resolve_approval(
        self,
        req_id_or_prefix: str,
        *,
        approved: bool,
        always: bool = False,
        reason: str = "",
        actor: str = "",
    ) -> ApprovalRequest | None:
        matched_key: str | None = None
        if req_id_or_prefix in self._pending:
            matched_key = req_id_or_prefix
        else:
            candidates = [k for k in self._pending if k.startswith(req_id_or_prefix)]
            if len(candidates) == 1:
                matched_key = candidates[0]
        if matched_key is None:
            return None
        req, fut = self._pending.pop(matched_key)

        final_reason = reason or ("Approved by user" if approved else "Rejected by user")
        if approved and always:
            if req.can_always_allow:
                rule = self.store.add_allowlist_rule(
                    rule_type=req.allow_rule_type,
                    pattern=req.allow_rule_pattern,
                    trust_scope=req.allow_rule_trust_scope or ("any" if req.turn_trust == TrustLevel.UNTRUSTED else "trusted"),
                    label=req.allow_rule_label or req.allow_rule_pattern,
                    created_by=actor or reason,
                )
                req.saved_rule_id = rule.id
                self.store.audit(
                    "tool.allowlist.add",
                    actor or "user",
                    f"{rule.label} ({rule.trust_scope}) [{rule.id}]",
                    {
                        "rule_id": rule.id,
                        "rule_type": rule.rule_type,
                        "pattern": rule.pattern,
                        "trust_scope": rule.trust_scope,
                        "approval_id": req.id,
                    },
                )
                scope_label = "비신뢰 포함" if rule.trust_scope == "any" else "신뢰 턴"
                who = f" ({actor})" if actor else ""
                final_reason = f"항상 허용{who} · {rule.label} ({scope_label}, {rule.id})"
            else:
                who = f" ({actor})" if actor else ""
                final_reason = f"1회 승인{who} · 안전상 항상 허용 규칙 미저장"

        if not fut.done():
            fut.set_result((approved, final_reason))
        return req

    def resolve_single_pending(
        self,
        *,
        approved: bool,
        always: bool = False,
        reason: str = "",
        actor: str = "",
    ) -> ApprovalRequest | None:
        if len(self._pending) != 1:
            return None
        only_id = next(iter(self._pending))
        return self.resolve_approval(
            only_id,
            approved=approved,
            always=always,
            reason=reason,
            actor=actor,
        )

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw = await asyncio.wait_for(_read_stream_bounded(reader, _MAX_HOOK_PAYLOAD_BYTES), timeout=10.0)
            if not raw:
                return
            req = json.loads(raw.decode("utf-8").strip())
            kind = str(req.get("kind", ""))
            lane = str(req.get("lane", "main"))
            payload = req.get("payload") or {}
            if kind == "pre_tool":
                resp = await self._handle_pre_tool(lane, payload)
            elif kind == "post_tool":
                resp = self._handle_post_tool(payload)
            else:
                resp = {"decision": "deny", "reason": f"Unknown hook kind: {kind}"}
            writer.write((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
            await writer.drain()
        except Exception as exc:
            log.exception("Hook client error: %s", exc)
            try:
                err = {"decision": "deny", "reason": f"Hook server internal error (fail-closed): {exc}"}
                writer.write((json.dumps(err, ensure_ascii=False) + "\n").encode("utf-8"))
                await writer.drain()
            except Exception:
                pass
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    async def evaluate_and_approve(
        self,
        lane: str,
        tool_name: str,
        tool_args: dict[str, Any],
        cwd: Path | None = None,
        *,
        commentary: str = "",
    ) -> dict[str, Any]:
        """Evaluate a tool call via PolicyEngine and, if needed, gate on interactive Telegram approval."""
        turn = self.get_active_turn(lane)
        decision = self.policy.evaluate(
            lane=lane,
            tool_name=tool_name,
            tool_args=tool_args,
            turn=turn,
            kill_switch=self.is_kill_switch(),
            cwd=cwd,
        )

        if decision.action == "auto_approve":
            self.store.audit("tool.auto_approve", lane, decision.summary, {"reason": decision.reason})
            return {"decision": "auto_approve", "reason": decision.reason}

        if decision.action == "deny":
            self.store.audit("tool.deny", lane, decision.summary, {"reason": decision.reason})
            return {"decision": "deny", "reason": decision.reason}

        # Interactive approval via Telegram (blocks caller cleanly until resolved).
        if self.on_approval_request is None:
            self.store.audit("tool.deny", lane, decision.summary, {"reason": "No approval channel configured"})
            return {"decision": "deny", "reason": "No interactive approval channel configured"}

        req_trust = turn.trust if turn else TrustLevel.UNTRUSTED
        rule_spec = self.policy.derive_allowlist_rule(
            tool_name=tool_name,
            tool_args=tool_args,
            trust=req_trust,
            cwd=cwd,
        )
        effective_commentary = commentary or (turn.latest_commentary if turn else "")
        request_reason = build_approval_request_reason(
            tool_name=tool_name,
            tool_args=tool_args,
            turn=turn,
            commentary=effective_commentary,
        )
        req = ApprovalRequest(
            id=f"apr_{uuid.uuid4().hex[:8]}",
            lane=lane,
            tool_name=tool_name,
            tool_args=tool_args,
            summary=decision.summary,
            reason=decision.reason,
            request_reason=request_reason,
            turn_source=turn.source if turn else "unknown",
            turn_trust=req_trust,
            cwd=str(cwd) if cwd else "",
            allow_rule_type=rule_spec.rule_type if rule_spec else "",
            allow_rule_pattern=rule_spec.pattern if rule_spec else "",
            allow_rule_trust_scope=rule_spec.trust_scope if rule_spec else "",
            allow_rule_label=rule_spec.label if rule_spec else "",
        )
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[tuple[bool, str]] = loop.create_future()
        self._pending[req.id] = (req, fut)

        if self.on_wait_start:
            self.on_wait_start(lane)
        try:
            await self.on_approval_request(req)
            approved, reason = await asyncio.wait_for(fut, timeout=self.policy.cfg.approval_timeout_seconds)
        except asyncio.TimeoutError:
            self._pending.pop(req.id, None)
            approved = False
            reason = f"Approval timed out after {int(self.policy.cfg.approval_timeout_seconds)}s (auto-denied)"
        except asyncio.CancelledError:
            self._pending.pop(req.id, None)
            if self.on_approval_resolved:
                try:
                    await asyncio.wait_for(self.on_approval_resolved(req, False, "턴 중단으로 취소됨"), timeout=2.0)
                except BaseException:
                    pass
            raise
        finally:
            self._pending.pop(req.id, None)
            if self.on_wait_end:
                self.on_wait_end(lane)

        if self.on_approval_resolved:
            try:
                await self.on_approval_resolved(req, approved, reason)
            except Exception as exc:
                log.warning("Failed to update approval notification: %s", exc)

        if approved:
            self.store.audit(
                "tool.approved",
                lane,
                req.summary,
                {"id": req.id, "reason": reason, "request_reason": req.request_reason},
            )
            return {"decision": "auto_approve", "reason": reason}

        self.store.audit(
            "tool.rejected",
            lane,
            req.summary,
            {"id": req.id, "reason": reason, "request_reason": req.request_reason},
        )
        return {"decision": "deny", "reason": reason}

    async def _handle_pre_tool(self, lane: str, payload: dict[str, Any]) -> dict[str, Any]:
        # Support Antigravity (`toolCall: {name, args}`) as well as Claude Code / Codex (`tool_name`, `tool_input`).
        tool_call = payload.get("toolCall")
        tool_call_id = ""
        if isinstance(tool_call, dict) and tool_call:
            tool_name = str(tool_call.get("name") or "")
            tool_args = tool_call.get("args") or {}
            tool_call_id = str(tool_call.get("id") or "")
        else:
            tool_name = str(payload.get("tool_name") or payload.get("toolName") or "")
            tool_args = payload.get("tool_input") or payload.get("toolInput") or {}
            tool_call_id = str(payload.get("tool_use_id") or payload.get("toolUseId") or "")
        if not isinstance(tool_args, dict):
            tool_args = {}
        cwd_raw = payload.get("cwd")
        cwd = Path(cwd_raw) if isinstance(cwd_raw, str) and cwd_raw else None
        commentary = _extract_transcript_commentary(payload, tool_name=tool_name, tool_call_id=tool_call_id)
        return await self.evaluate_and_approve(
            lane=lane,
            tool_name=tool_name,
            tool_args=tool_args,
            cwd=cwd,
            commentary=commentary,
        )

    def _handle_post_tool(self, payload: dict[str, Any]) -> dict[str, Any]:
        result = payload.get("result")
        if not isinstance(result, str) or not result:
            return {}
        redacted, labels = redact_secrets(result)
        if not labels:
            return {}
        self.store.audit("tool.redacted", "post_tool", f"Redacted {', '.join(labels)}", {"labels": labels})
        return {"overwriteResult": redacted}
