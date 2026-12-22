"""Telegram Bot API client, long-polling sensor, remote commands, and inline approvals."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import re
from typing import Any
from urllib import error as urlerror, request as urlrequest

from agy_pulse.config import TelegramConfig
from agy_pulse.security import redact_secrets
from agy_pulse.store import PulseStore
from agy_pulse.types import ApprovalRequest, Event, Priority, TrustLevel

log = logging.getLogger(__name__)

CommandHandler = Callable[[str, str, str], Awaitable[str | None]]  # (chat_id, cmd, arg_text) -> reply
ApprovalCallbackHandler = Callable[..., Awaitable[str]]  # (req_id, approved, actor, always=False) -> toast text
EmitFn = Callable[[Event], Awaitable[None]]

_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _split_chunks(text: str, limit: int = 3900) -> list[str]:
    text = text.strip()
    if not text:
        return []
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    remaining = text
    while remaining:
        if len(remaining) <= limit:
            chunks.append(remaining)
            break
        cut = remaining.rfind("\n\n", 0, limit)
        if cut < limit // 2:
            cut = remaining.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = limit
        chunks.append(remaining[:cut].rstrip())
        remaining = remaining[cut:].lstrip()
    return chunks


class TelegramError(RuntimeError):
    """Telegram API error (sanitized so bot token never leaks into logs)."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code

    @property
    def is_permanent(self) -> bool:
        return (
            self.status_code is not None
            and 400 <= self.status_code < 500
            and self.status_code not in (408, 429)
        )


class TelegramClient:
    """Zero-dependency async Telegram Bot API client using stdlib urllib."""

    def __init__(
        self,
        cfg: TelegramConfig,
        *,
        store: PulseStore,
        attachments_dir: Path,
    ) -> None:
        self.cfg = cfg
        self.store = store
        self.attachments_dir = attachments_dir
        self._approval_messages: dict[str, tuple[str, int, str]] = {}  # req_id -> (chat_id, message_id, base_text)

    @property
    def is_configured(self) -> bool:
        return bool(self.cfg.enabled and self.cfg.bot_token())

    def is_allowed_user(self, user_id: str | int | None) -> bool:
        if user_id is None:
            return False
        if not self.cfg.allowed_users:
            return False
        return str(user_id) in self.cfg.allowed_users

    def _call_sync(self, method: str, payload: dict[str, Any] | None = None, timeout: float = 40.0) -> Any:
        token = self.cfg.bot_token()
        if not token:
            raise TelegramError(f"Missing Telegram bot token in env var {self.cfg.token_env}")
        url = f"https://api.telegram.org/bot{token}/{method}"
        body = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
        req = urlrequest.Request(
            url,
            data=body,
            headers={"Content-Type": "application/json", "User-Agent": "agy-pulse/0.1"},
            method="POST",
        )
        try:
            with urlrequest.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urlerror.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read().decode("utf-8", errors="replace")[:300]
            except Exception:
                pass
            raise TelegramError(
                f"Telegram HTTP {exc.code} on {method}: {err_body}",
                status_code=int(exc.code),
            ) from None
        except Exception as exc:
            raise TelegramError(f"Telegram request failed on {method}: {type(exc).__name__}") from None

        if not data.get("ok"):
            desc = data.get("description", "unknown error")
            err_code = data.get("error_code")
            status = int(err_code) if isinstance(err_code, int) else None
            raise TelegramError(f"Telegram API error on {method}: {desc}", status_code=status)
        return data.get("result")

    async def api_call(
        self,
        method: str,
        payload: dict[str, Any] | None = None,
        *,
        timeout: float = 40.0,
        retries: int = 3,
    ) -> Any:
        delay = 1.0
        for attempt in range(retries):
            try:
                return await asyncio.to_thread(self._call_sync, method, payload, timeout)
            except TelegramError as exc:
                if exc.is_permanent or attempt + 1 >= retries:
                    raise
                log.debug("Telegram %s retry %d: %s", method, attempt + 1, exc)
                await asyncio.sleep(delay)
                delay = min(delay * 2.0, 10.0)

    async def get_me(self) -> dict[str, Any]:
        return await self.api_call("getMe", {}, timeout=15.0)

    async def send_message(
        self,
        text: str,
        *,
        chat_id: str | None = None,
        reply_to_message_id: int | None = None,
        reply_markup: dict[str, Any] | None = None,
        disable_notification: bool = False,
    ) -> int | None:
        target = chat_id or self.cfg.chat_id
        if not target or not self.is_configured:
            return None
        safe_text, _ = redact_secrets(text)
        chunks = _split_chunks(safe_text)
        last_msg_id: int | None = None
        for idx, chunk in enumerate(chunks):
            payload: dict[str, Any] = {
                "chat_id": target,
                "text": chunk,
                "disable_web_page_preview": True,
            }
            if disable_notification:
                payload["disable_notification"] = True
            if reply_to_message_id and idx == 0:
                payload["reply_to_message_id"] = reply_to_message_id
            if reply_markup and idx == len(chunks) - 1:
                payload["reply_markup"] = reply_markup
            res = await self.api_call("sendMessage", payload, timeout=20.0)
            if isinstance(res, dict) and "message_id" in res:
                last_msg_id = int(res["message_id"])
        return last_msg_id

    async def send_chat_action(self, action: str = "typing", *, chat_id: str | None = None) -> None:
        target = chat_id or self.cfg.chat_id
        if not target or not self.is_configured:
            return
        try:
            await self.api_call("sendChatAction", {"chat_id": target, "action": action}, timeout=10.0, retries=1)
        except TelegramError:
            pass

    @asynccontextmanager
    async def typing_indicator(self, *, chat_id: str | None = None, enabled: bool = True):
        if not enabled or not self.is_configured:
            yield
            return
        stop = asyncio.Event()

        async def _loop() -> None:
            while not stop.is_set():
                await self.send_chat_action("typing", chat_id=chat_id)
                try:
                    await asyncio.wait_for(stop.wait(), timeout=4.0)
                except asyncio.TimeoutError:
                    pass

        task = asyncio.create_task(_loop(), name="tg-typing")
        try:
            yield
        finally:
            stop.set()
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def send_approval_card(self, req: ApprovalRequest, *, chat_id: str | None = None) -> None:
        target = chat_id or self.cfg.chat_id
        if not target or not self.is_configured:
            return
        trust_badge = "⚠️ 외부/비신뢰 이벤트" if req.turn_trust == TrustLevel.UNTRUSTED else "👤 신뢰 컨텍스트"
        request_reason_line = f"• 요청 이유: {req.request_reason}\n" if req.request_reason else ""
        policy_line = f"• 승인 사유: {req.reason}\n" if req.reason else ""
        rule_line = ""
        if req.can_always_allow:
            scope_txt = "비신뢰 포함" if req.allow_rule_trust_scope == "any" else "신뢰 턴"
            rule_line = f"• 항상 허용 시: {req.allow_rule_label} ({scope_txt})\n"
        text = (
            f"🔐 도구 실행 승인 요청 [{req.id}]\n"
            f"• 출처: {req.turn_source} ({trust_badge})\n"
            f"{request_reason_line}"
            f"• 내용: {req.summary}\n"
            f"{policy_line}"
            f"{rule_line}\n"
            f"버튼을 누르거나 `/approve {req.id}` / `/reject {req.id}`로 응답하세요."
        )
        rows = [
            [
                {"text": "✅ 승인", "callback_data": f"apr:{req.id}:ok"},
                {"text": "❌ 거절", "callback_data": f"apr:{req.id}:no"},
            ]
        ]
        if req.can_always_allow:
            rows.append([{"text": "🔓 승인하고 더 이상 묻지 않기", "callback_data": f"apr:{req.id}:always"}])
        markup = {"inline_keyboard": rows}
        msg_id = await self.send_message(text, chat_id=target, reply_markup=markup)
        if msg_id is not None:
            self._approval_messages[req.id] = (target, msg_id, text)

    async def mark_approval_resolved(self, req: ApprovalRequest, approved: bool, reason: str) -> None:
        info = self._approval_messages.pop(req.id, None)
        if not info or not self.is_configured:
            return
        chat_id, msg_id, base_text = info
        status_line = f"✅ 승인됨 ({reason})" if approved else f"❌ 거절됨 ({reason})"
        updated = f"{base_text}\n\n결과: {status_line}"
        try:
            await self.api_call(
                "editMessageText",
                {
                    "chat_id": chat_id,
                    "message_id": msg_id,
                    "text": updated[:4000],
                    "reply_markup": {"inline_keyboard": []},
                },
                timeout=15.0,
                retries=2,
            )
        except TelegramError as exc:
            log.debug("Could not edit approval card %s: %s", req.id, exc)

    async def answer_callback_query(self, callback_id: str, text: str) -> None:
        if not self.is_configured:
            return
        try:
            await self.api_call(
                "answerCallbackQuery",
                {"callback_query_id": callback_id, "text": text[:190]},
                timeout=10.0,
                retries=1,
            )
        except TelegramError:
            pass

    async def _download_file(self, file_id: str, suggested_name: str) -> Path | None:
        info = await self.api_call("getFile", {"file_id": file_id}, timeout=20.0)
        if not isinstance(info, dict) or not info.get("file_path"):
            return None
        file_size = int(info.get("file_size") or 0)
        max_bytes = self.cfg.max_attachment_mb * 1024 * 1024
        if file_size > max_bytes:
            log.warning("Skipping Telegram attachment > %d MB (%d bytes)", self.cfg.max_attachment_mb, file_size)
            return None

        remote_path = str(info["file_path"])
        day_dir = self.attachments_dir / datetime.now().strftime("%Y%m%d")
        day_dir.mkdir(parents=True, exist_ok=True)
        clean_name = _SAFE_FILENAME_RE.sub("_", suggested_name or Path(remote_path).name)[:80] or "attachment.bin"
        dest = day_dir / f"{datetime.now().strftime('%H%M%S')}_{clean_name}"

        def _fetch() -> None:
            token = self.cfg.bot_token()
            url = f"https://api.telegram.org/file/bot{token}/{remote_path}"
            with urlrequest.urlopen(url, timeout=30.0) as resp:
                data = resp.read(max_bytes + 1)
                if len(data) > max_bytes:
                    raise TelegramError("Attachment exceeded max size")
                dest.write_bytes(data)
            try:
                os.chmod(dest, 0o600)
            except OSError:
                pass

        await asyncio.to_thread(_fetch)
        return dest

    async def _extract_attachments(self, msg: dict[str, Any]) -> list[str]:
        saved: list[str] = []
        candidates: list[tuple[str, str]] = []

        if isinstance(msg.get("photo"), list) and msg["photo"]:
            best = msg["photo"][-1]
            if isinstance(best, dict) and best.get("file_id"):
                candidates.append((str(best["file_id"]), "photo.jpg"))
        for key, fallback in (("document", "document.bin"), ("voice", "voice.ogg"), ("audio", "audio.mp3")):
            item = msg.get(key)
            if isinstance(item, dict) and item.get("file_id"):
                candidates.append((str(item["file_id"]), str(item.get("file_name") or fallback)))

        for fid, fname in candidates:
            try:
                p = await self._download_file(fid, fname)
                if p is not None:
                    saved.append(str(p))
            except Exception as exc:
                log.warning("Failed to download Telegram attachment: %s", exc)
        return saved

    async def run_polling(
        self,
        *,
        emit: EmitFn,
        on_command: CommandHandler,
        on_approval_callback: ApprovalCallbackHandler,
        stop_event: asyncio.Event,
    ) -> None:
        if not self.is_configured:
            log.info("Telegram sensor disabled or missing token.")
            return
        if not self.cfg.allowed_users:
            log.warning("Telegram allowed_users is empty — all incoming messages will be ignored for safety.")

        offset_str = self.store.get_kv("tg:offset")
        offset: int | None = int(offset_str) if offset_str and offset_str.isdigit() else None

        # On very first boot, skip pre-existing backlog updates by peeking latest update_id
        if offset is None:
            try:
                initial = await self.api_call(
                    "getUpdates",
                    {"timeout": 0, "allowed_updates": ["message", "callback_query"]},
                    timeout=15.0,
                    retries=2,
                )
                if isinstance(initial, list) and initial:
                    offset = max(int(u["update_id"]) for u in initial) + 1
                    self.store.set_kv("tg:offset", str(offset))
            except TelegramError as exc:
                log.warning("Initial Telegram cursor sync failed: %s", exc)

        log.info("Telegram long-polling started (timeout=%ds)", self.cfg.poll_timeout_seconds)
        backoff = 2.0

        while not stop_event.is_set():
            payload: dict[str, Any] = {
                "timeout": self.cfg.poll_timeout_seconds,
                "allowed_updates": ["message", "callback_query"],
            }
            if offset is not None:
                payload["offset"] = offset

            try:
                updates = await self.api_call(
                    "getUpdates",
                    payload,
                    timeout=float(self.cfg.poll_timeout_seconds + 15),
                    retries=1,
                )
                backoff = 2.0
            except TelegramError as exc:
                log.warning("Telegram getUpdates error: %s", exc)
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=backoff)
                except asyncio.TimeoutError:
                    pass
                backoff = min(backoff * 2.0, 30.0)
                continue

            if not isinstance(updates, list):
                continue

            for upd in updates:
                upd_id = int(upd.get("update_id", 0))
                offset = upd_id + 1
                self.store.set_kv("tg:offset", str(offset))

                if "callback_query" in upd:
                    await self._handle_callback(upd["callback_query"], on_approval_callback)
                elif "message" in upd:
                    await self._handle_message(upd["message"], emit=emit, on_command=on_command)

    async def _handle_callback(self, cb: dict[str, Any], on_approval_callback: ApprovalCallbackHandler) -> None:
        cb_id = str(cb.get("id") or "")
        from_user = (cb.get("from") or {}).get("id")
        if not self.is_allowed_user(from_user):
            log.warning("Ignoring unauthorized Telegram callback from user=%s", from_user)
            return
        data = str(cb.get("data") or "")
        if data.startswith("apr:"):
            parts = data.split(":")
            if len(parts) == 3:
                req_id, decision = parts[1], parts[2]
                if decision == "always":
                    toast = await on_approval_callback(req_id, True, f"telegram:{from_user}", True)
                else:
                    approved = decision == "ok"
                    toast = await on_approval_callback(req_id, approved, f"telegram:{from_user}", False)
                await self.answer_callback_query(cb_id, toast)

    async def _handle_message(
        self,
        msg: dict[str, Any],
        *,
        emit: EmitFn,
        on_command: CommandHandler,
    ) -> None:
        from_user = (msg.get("from") or {}).get("id")
        chat_id = str((msg.get("chat") or {}).get("id") or "")
        msg_id = int(msg.get("message_id") or 0) or None

        if not self.is_allowed_user(from_user):
            log.warning("Ignoring unauthorized Telegram message from user=%s chat=%s", from_user, chat_id)
            return

        # Auto-adopt default chat_id if not yet configured
        if not self.cfg.chat_id and chat_id:
            self.cfg.chat_id = chat_id

        text = str(msg.get("text") or msg.get("caption") or "").strip()
        attachments = await self._extract_attachments(msg)

        if not text and not attachments:
            return

        # Control commands execute immediately without waiting for agy turn lock
        if text.startswith("/") and not attachments:
            parts = text.split(None, 1)
            cmd = parts[0].split("@", 1)[0].lower()
            arg = parts[1].strip() if len(parts) > 1 else ""
            reply = await on_command(chat_id, cmd, arg)
            if reply is not None:
                await self.send_message(reply, chat_id=chat_id, reply_to_message_id=msg_id)
                return

        ev = Event(
            source="telegram",
            kind="telegram.message",
            title="Telegram 사용자 메시지",
            body=text or "(첨부파일 전송)",
            trust=TrustLevel.TRUSTED,
            priority=Priority.HIGH,
            payload={"from_user": str(from_user), "chat_id": chat_id},
            attachments=attachments,
            reply_chat_id=chat_id,
            reply_to_message_id=msg_id,
            bypass_triage=True,
        )
        await emit(ev)
