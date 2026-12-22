"""Bidirectional WebSocket sensor & action bridge for Android companion devices."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
import fnmatch
import hmac
import json
import logging
import os
from pathlib import Path
import re
import socket
import time
from typing import Any
import uuid

from agy_pulse import __version__
from agy_pulse.config import AndroidSensorConfig
from agy_pulse.sensors.base import EmitFn, Sensor
from agy_pulse.store import AndroidChatRecord, PulseStore
from agy_pulse.types import ApprovalRequest, Event, Priority, TrustLevel
from agy_pulse.ws_server import (
    WebSocketClosed,
    WebSocketConnection,
    WebSocketError,
    is_websocket_upgrade,
    read_http_head,
    send_http_json,
)

log = logging.getLogger(__name__)

PROTOCOL_VERSION = 1

_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")

ChatCommandHandler = Callable[[str, str, str], Awaitable[str | None]]
ChatCancelHandler = Callable[[str], Awaitable[dict[str, Any]]]
ApprovalDecisionHandler = Callable[..., Awaitable[str]]
PendingApprovalsProvider = Callable[[], list[ApprovalRequest]]
TypingStateProvider = Callable[[str], tuple[bool, str]]
DaemonPrefsProvider = Callable[[], dict[str, Any]]
DaemonPrefsUpdateHandler = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]

_PRIORITY_MAP = {
    "low": Priority.LOW,
    "normal": Priority.NORMAL,
    "high": Priority.HIGH,
    "critical": Priority.CRITICAL,
}


def verify_android_auth(headers: dict[str, str], expected_token: str) -> bool:
    """Verify Bearer or X-Android-Token header using constant-time comparison."""
    if not expected_token:
        return False

    auth = headers.get("authorization", "").strip()
    if auth:
        candidate = auth[7:].strip() if auth.lower().startswith("bearer ") else auth
        if candidate and hmac.compare_digest(candidate, expected_token):
            return True

    alt = headers.get("x-android-token", "").strip()
    if alt and hmac.compare_digest(alt, expected_token):
        return True

    return False


def _matches_any(value: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatch(value, pat) for pat in patterns if pat)


@dataclass
class AndroidDeviceSession:
    """Live WebSocket session for a connected Android companion device."""

    device_id: str
    session_id: str
    ws: WebSocketConnection
    device_name: str = ""
    model: str = ""
    android_version: str = ""
    sdk_int: int = 0
    app_version: str = ""
    sensors: list[str] = field(default_factory=list)
    capabilities: list[dict[str, Any]] = field(default_factory=list)
    context: dict[str, Any] = field(default_factory=dict)
    context_updated_at: str = ""
    receive_proactive: bool = True
    connected_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    last_seen_monotonic: float = field(default_factory=time.monotonic)
    pending_commands: dict[str, asyncio.Future[dict[str, Any]]] = field(default_factory=dict)

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "device_id": self.device_id,
            "device_name": self.device_name or self.model or self.device_id,
            "model": self.model,
            "android_version": self.android_version,
            "sdk_int": self.sdk_int,
            "app_version": self.app_version,
            "session_id": self.session_id,
            "peer": self.ws.peer_address,
            "connected_at": self.connected_at,
            "sensors": list(self.sensors),
            "capability_names": [str(c.get("name", "")) for c in self.capabilities if isinstance(c, dict)],
            "capabilities": list(self.capabilities),
            "context": dict(self.context),
            "context_updated_at": self.context_updated_at,
        }


class AndroidCommandError(RuntimeError):
    """Raised when dispatching a command to an Android device fails."""

    def __init__(self, message: str, *, code: str = "COMMAND_FAILED") -> None:
        self.code = code
        super().__init__(message)


class AndroidSensor(Sensor):
    """Runs an asyncio RFC 6455 WebSocket server + local 0600 Unix IPC control socket."""

    name = "android"

    def __init__(
        self,
        cfg: AndroidSensorConfig,
        store: PulseStore,
        *,
        socket_path: Path | None = None,
        attachments_dir: Path | None = None,
        on_chat_command: ChatCommandHandler | None = None,
        on_chat_cancel: ChatCancelHandler | None = None,
        on_approval_decision: ApprovalDecisionHandler | None = None,
        get_pending_approvals: PendingApprovalsProvider | None = None,
        get_typing_state: TypingStateProvider | None = None,
        get_daemon_prefs: DaemonPrefsProvider | None = None,
        on_daemon_prefs_update: DaemonPrefsUpdateHandler | None = None,
    ) -> None:
        self.cfg = cfg
        self.store = store
        self.socket_path = socket_path
        self.attachments_dir = attachments_dir
        self.on_chat_command = on_chat_command
        self.on_chat_cancel = on_chat_cancel
        self.on_approval_decision = on_approval_decision
        self.get_pending_approvals = get_pending_approvals
        self.get_typing_state = get_typing_state
        self.get_daemon_prefs = get_daemon_prefs
        self.on_daemon_prefs_update = on_daemon_prefs_update
        self._emit: EmitFn | None = None
        self._ws_server: asyncio.AbstractServer | None = None
        self._ipc_server: asyncio.AbstractServer | None = None
        self._sessions: dict[str, AndroidDeviceSession] = {}
        self._client_tasks: set[asyncio.Task[Any]] = set()
        self.bound_port: int = cfg.port

    @property
    def connected_devices(self) -> list[AndroidDeviceSession]:
        return list(self._sessions.values())

    def connected_devices_summary(self) -> list[dict[str, Any]]:
        return [sess.to_summary_dict() for sess in self._sessions.values()]

    async def start(self, emit: EmitFn) -> None:
        self._emit = emit
        self._ws_server = await asyncio.start_server(
            self._handle_tcp_connection,
            host=self.cfg.host,
            port=self.cfg.port,
        )
        if self._ws_server.sockets:
            self.bound_port = int(self._ws_server.sockets[0].getsockname()[1])
        log.info(
            "AndroidSensor listening on ws://%s:%d/ws (health: /healthz)",
            self.cfg.host,
            self.bound_port,
        )

        if self.socket_path is not None:
            self.socket_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(self.socket_path.parent, 0o700)
            except OSError:
                pass
            if self.socket_path.exists():
                self.socket_path.unlink()
            self._ipc_server = await asyncio.start_unix_server(
                self._handle_ipc_client,
                path=str(self.socket_path),
            )
            try:
                os.chmod(self.socket_path, 0o600)
            except OSError:
                pass
            log.info("Android control IPC listening on %s", self.socket_path)

    async def stop(self) -> None:
        for sess in list(self._sessions.values()):
            self._fail_pending_commands(sess, "Android bridge shutting down")
            await sess.ws.close(1001, "Server shutting down")
        self._sessions.clear()

        for task in list(self._client_tasks):
            task.cancel()
        if self._client_tasks:
            await asyncio.gather(*self._client_tasks, return_exceptions=True)
        self._client_tasks.clear()

        if self._ws_server is not None:
            self._ws_server.close()
            await self._ws_server.wait_closed()
            self._ws_server = None

        if self._ipc_server is not None:
            self._ipc_server.close()
            await self._ipc_server.wait_closed()
            self._ipc_server = None
        if self.socket_path is not None and self.socket_path.exists():
            try:
                self.socket_path.unlink()
            except OSError:
                pass

    async def run(self, emit: EmitFn, stop_event: asyncio.Event) -> None:
        if not self.cfg.enabled:
            return
        await self.start(emit)
        try:
            await stop_event.wait()
        finally:
            await self.stop()

    def _fail_pending_commands(self, sess: AndroidDeviceSession, reason: str) -> None:
        for cmd_id, fut in list(sess.pending_commands.items()):
            sess.pending_commands.pop(cmd_id, None)
            if not fut.done():
                fut.set_exception(AndroidCommandError(reason, code="DEVICE_DISCONNECTED"))

    def _resolve_device(self, device_id: str | None = None) -> AndroidDeviceSession:
        target = (device_id or "").strip() or self.cfg.default_device.strip()
        if target:
            if target in self._sessions:
                return self._sessions[target]
            # Allow unique prefix match or device_name match
            matches = [
                s
                for s in self._sessions.values()
                if s.device_id.startswith(target) or s.device_name.lower() == target.lower()
            ]
            if len(matches) == 1:
                return matches[0]
            if len(matches) > 1:
                ids = ", ".join(m.device_id for m in matches)
                raise AndroidCommandError(f"Ambiguous device {target!r}; matches: {ids}", code="AMBIGUOUS_DEVICE")
            raise AndroidCommandError(f"Android device {target!r} is not connected", code="DEVICE_OFFLINE")

        if not self._sessions:
            raise AndroidCommandError("No Android device is currently connected", code="NO_DEVICE")
        if len(self._sessions) == 1:
            return next(iter(self._sessions.values()))
        ids = ", ".join(sorted(self._sessions.keys()))
        raise AndroidCommandError(
            f"Multiple Android devices connected ({ids}); specify --device or set [android].default_device",
            code="AMBIGUOUS_DEVICE",
        )

    async def send_command(
        self,
        action: str,
        params: dict[str, Any] | None = None,
        *,
        device_id: str | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Send a bidirectional `command` frame to an Android device and await its `command_result`."""
        sess = self._resolve_device(device_id)
        cmd_id = f"cmd_{uuid.uuid4().hex[:10]}"
        eff_timeout = float(timeout or self.cfg.command_timeout_seconds)
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        sess.pending_commands[cmd_id] = fut

        frame = {
            "v": PROTOCOL_VERSION,
            "type": "command",
            "command_id": cmd_id,
            "action": action,
            "params": params or {},
            "timeout_ms": int(eff_timeout * 1000),
        }
        try:
            await sess.ws.send_json(frame)
            result = await asyncio.wait_for(fut, timeout=eff_timeout)
        except asyncio.TimeoutError as exc:
            sess.pending_commands.pop(cmd_id, None)
            self.store.audit(
                "android.command.timeout",
                sess.device_id,
                f"{action} timed out after {eff_timeout:.1f}s",
                {"command_id": cmd_id, "action": action},
            )
            raise AndroidCommandError(
                f"Android command {action!r} timed out after {eff_timeout:.1f}s",
                code="TIMEOUT",
            ) from exc
        except WebSocketError as exc:
            sess.pending_commands.pop(cmd_id, None)
            raise AndroidCommandError(f"Failed to send command to {sess.device_id}: {exc}", code="SEND_FAILED") from exc
        finally:
            sess.pending_commands.pop(cmd_id, None)

        self.store.audit(
            "android.command",
            sess.device_id,
            f"{action} -> ok={bool(result.get('ok'))}",
            {
                "command_id": cmd_id,
                "action": action,
                "ok": bool(result.get("ok")),
                "error_code": result.get("error_code"),
            },
        )
        return {
            "device_id": sess.device_id,
            "device_name": sess.device_name or sess.device_id,
            "command_id": cmd_id,
            "action": action,
            "ok": bool(result.get("ok")),
            "data": result.get("data"),
            "error": result.get("error"),
            "error_code": result.get("error_code"),
        }

    # --- WebSocket / HTTP server ---
    async def _handle_tcp_connection(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._client_tasks.add(task)
        try:
            await self._dispatch_tcp_connection(reader, writer)
        finally:
            if task is not None:
                self._client_tasks.discard(task)

    async def _dispatch_tcp_connection(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await read_http_head(reader, timeout=10.0)
        except WebSocketError as exc:
            await send_http_json(writer, 400, "Bad Request", {"error": str(exc)})
            writer.close()
            await writer.wait_closed()
            return
        if head is None:
            writer.close()
            await writer.wait_closed()
            return

        if head.method == "GET" and head.path == "/healthz":
            await send_http_json(
                writer,
                200,
                "OK",
                {
                    "ok": True,
                    "service": "agy-pulse-android",
                    "version": __version__,
                    "protocol_version": PROTOCOL_VERSION,
                    "connected_devices": len(self._sessions),
                },
            )
            writer.close()
            await writer.wait_closed()
            return

        if head.path != "/ws":
            await send_http_json(writer, 404, "Not Found", {"error": "Use WebSocket GET /ws or GET /healthz"})
            writer.close()
            await writer.wait_closed()
            return

        if not is_websocket_upgrade(head):
            await send_http_json(writer, 426, "Upgrade Required", {"error": "WebSocket upgrade required"})
            writer.close()
            await writer.wait_closed()
            return

        if self.cfg.require_auth:
            if not verify_android_auth(head.headers, self.cfg.token()):
                await send_http_json(writer, 401, "Unauthorized", {"error": "Invalid or missing Android bridge token"})
                writer.close()
                await writer.wait_closed()
                return

        ws = WebSocketConnection(reader, writer, is_server=True, max_frame_bytes=self.cfg.max_frame_bytes)
        try:
            await ws.accept_handshake(head)
            await self._run_ws_session(ws)
        except WebSocketClosed:
            pass
        except Exception as exc:
            log.warning("Android WS session error (%s): %s", ws.peer_address, exc)
        finally:
            await ws.close()

    async def _run_ws_session(self, ws: WebSocketConnection) -> None:
        # Expect `hello` frame within 15s
        try:
            first = await ws.recv_json(timeout=15.0)
        except (asyncio.TimeoutError, WebSocketError, json.JSONDecodeError) as exc:
            await ws.close(1002, f"Expected hello frame: {exc}")
            return

        if first.get("type") != "hello":
            await ws.close(1002, "First frame must be type=hello")
            return

        device_id = str(first.get("device_id") or "").strip() or f"android_{uuid.uuid4().hex[:8]}"
        session_id = f"asess_{uuid.uuid4().hex[:10]}"

        sess = AndroidDeviceSession(
            device_id=device_id,
            session_id=session_id,
            ws=ws,
            device_name=str(first.get("device_name") or "").strip(),
            model=str(first.get("model") or "").strip(),
            android_version=str(first.get("android_version") or "").strip(),
            sdk_int=int(first.get("sdk_int") or 0),
            app_version=str(first.get("app_version") or "").strip(),
            sensors=[str(x) for x in (first.get("sensors") or []) if isinstance(x, str)],
            capabilities=[c for c in (first.get("capabilities") or []) if isinstance(c, dict)],
            receive_proactive=bool(first.get("receive_proactive", True)),
        )

        # Replace any stale connection for the same device_id cleanly
        old = self._sessions.get(device_id)
        self._sessions[device_id] = sess
        if old is not None and old is not sess:
            log.info("Replacing previous Android session for %s (%s -> %s)", device_id, old.session_id, session_id)
            self._fail_pending_commands(old, "Replaced by newer connection from same device")
            await old.ws.close(1001, "Replaced by newer session")

        hello_ack: dict[str, Any] = {
            "v": PROTOCOL_VERSION,
            "type": "hello_ack",
            "server": "agy-pulse",
            "server_version": __version__,
            "protocol_version": PROTOCOL_VERSION,
            "session_id": session_id,
            "heartbeat_interval_sec": int(self.cfg.heartbeat_interval_seconds),
        }
        if self.get_daemon_prefs is not None:
            hello_ack["daemon_prefs"] = self.get_daemon_prefs()
        await ws.send_json(hello_ack)
        self.store.audit(
            "android.connected",
            device_id,
            f"Connected {sess.device_name or sess.model or device_id} ({len(sess.capabilities)} capabilities)",
            {"session_id": session_id, "peer": ws.peer_address, "sensors": sess.sensors},
        )
        log.info(
            "Android device connected: id=%s name=%s capabilities=%d peer=%s",
            device_id,
            sess.device_name or sess.model or "-",
            len(sess.capabilities),
            ws.peer_address,
        )

        hb_task = asyncio.create_task(self._heartbeat_loop(sess), name=f"android-hb-{device_id}")
        try:
            while True:
                msg = await ws.recv_json()
                sess.last_seen_monotonic = time.monotonic()
                await self._handle_ws_message(sess, msg)
        except WebSocketClosed:
            pass
        except (WebSocketError, json.JSONDecodeError) as exc:
            log.warning("Android WS protocol error from %s: %s", device_id, exc)
        finally:
            hb_task.cancel()
            await asyncio.gather(hb_task, return_exceptions=True)
            self._fail_pending_commands(sess, f"Android device {device_id} disconnected")
            if self._sessions.get(device_id) is sess:
                self._sessions.pop(device_id, None)
                self.store.audit("android.disconnected", device_id, f"Disconnected {sess.device_name or device_id}")
                log.info("Android device disconnected: id=%s", device_id)

    async def _heartbeat_loop(self, sess: AndroidDeviceSession) -> None:
        interval = max(5.0, float(self.cfg.heartbeat_interval_seconds))
        dead_after = interval * 2.5 + 15.0
        while not sess.ws.closed:
            await asyncio.sleep(interval)
            last_activity = max(sess.last_seen_monotonic, sess.ws.last_pong_at)
            idle = time.monotonic() - last_activity
            if idle > dead_after:
                log.warning(
                    "Android session %s (%s) heartbeat timed out after %.0fs; closing stale socket",
                    sess.device_id,
                    sess.session_id,
                    idle,
                )
                await sess.ws.close(1001, "Heartbeat timeout")
                return
            try:
                await sess.ws.send_ping(b"hb")
            except Exception:
                return

    async def _handle_ws_message(self, sess: AndroidDeviceSession, msg: dict[str, Any]) -> None:
        mtype = str(msg.get("type") or "").strip().lower()

        if mtype == "ping":
            await sess.ws.send_json(
                {
                    "v": PROTOCOL_VERSION,
                    "type": "pong",
                    "ts_ms": msg.get("ts_ms") or int(time.time() * 1000),
                }
            )
            return

        if mtype == "pong":
            return

        if mtype == "context":
            data = msg.get("data")
            if isinstance(data, dict):
                sess.context = dict(data)
                sess.context_updated_at = datetime.now(timezone.utc).isoformat()
            return

        if mtype == "command_result":
            cmd_id = str(msg.get("command_id") or "")
            fut = sess.pending_commands.pop(cmd_id, None)
            if fut is not None and not fut.done():
                fut.set_result(msg)
            return

        if mtype == "event":
            event_id = str(msg.get("event_id") or f"aevt_{uuid.uuid4().hex[:10]}")
            status = await self._process_android_event(sess, event_id, msg)
            await sess.ws.send_json(
                {
                    "v": PROTOCOL_VERSION,
                    "type": "event_ack",
                    "event_id": event_id,
                    "status": status,
                }
            )
            return

        if mtype == "hello":
            # Allow dynamic capability / preference refresh mid-session
            if isinstance(msg.get("sensors"), list):
                sess.sensors = [str(x) for x in msg["sensors"] if isinstance(x, str)]
            if isinstance(msg.get("capabilities"), list):
                sess.capabilities = [c for c in msg["capabilities"] if isinstance(c, dict)]
            if "receive_proactive" in msg:
                sess.receive_proactive = bool(msg["receive_proactive"])
            return

        if mtype == "chat_prefs":
            if "receive_proactive" in msg:
                sess.receive_proactive = bool(msg["receive_proactive"])
            return

        if mtype == "chat_send":
            await self._handle_chat_send(sess, msg)
            return

        if mtype == "chat_cancel":
            task = asyncio.create_task(
                self._handle_chat_cancel_bg(sess),
                name=f"android-chat-cancel-{sess.device_id}",
            )
            self._client_tasks.add(task)
            task.add_done_callback(self._client_tasks.discard)
            return

        if mtype == "chat_sync":
            await self._handle_chat_sync(sess, msg)
            return

        if mtype == "approval_decision":
            await self._handle_approval_decision(sess, msg)
            return

        if mtype == "daemon_prefs_get":
            prefs = self.get_daemon_prefs() if self.get_daemon_prefs is not None else {}
            await sess.ws.send_json(
                {
                    "v": PROTOCOL_VERSION,
                    "type": "daemon_prefs",
                    **prefs,
                    "ok": True,
                    "error": "",
                }
            )
            return

        if mtype == "daemon_prefs_set":
            await self._handle_daemon_prefs_set(sess, msg)
            return

        log.debug("Ignoring unknown Android WS message type=%r from %s", mtype, sess.device_id)

    # --- Chat & Inline Approval handlers ---
    def _save_chat_attachments(self, raw_attachments: Any) -> tuple[list[str], str | None]:
        if not isinstance(raw_attachments, list) or not raw_attachments:
            return [], None
        if self.attachments_dir is None:
            return [], "Attachment directory is not configured"
        max_bytes = max(1, int(self.cfg.max_attachment_mb)) * 1024 * 1024
        self.attachments_dir.mkdir(parents=True, exist_ok=True)

        saved: list[str] = []
        total_bytes = 0
        for idx, item in enumerate(raw_attachments[:6]):
            if not isinstance(item, dict):
                continue
            b64 = str(item.get("data_base64") or "").strip()
            if not b64:
                continue
            try:
                raw_bytes = base64.b64decode(b64, validate=True)
            except Exception:
                return [], f"Invalid base64 encoding in attachment #{idx + 1}"
            if len(raw_bytes) > max_bytes:
                return [], f"Attachment exceeds {self.cfg.max_attachment_mb} MB limit"
            total_bytes += len(raw_bytes)
            if total_bytes > max_bytes * 2:
                return [], "Combined attachments exceed size limit"

            raw_name = Path(str(item.get("filename") or f"file_{idx + 1}.bin")).name
            safe_name = _SAFE_FILENAME_RE.sub("_", raw_name).strip("._")[:80] or f"file_{idx + 1}.bin"
            dest = self.attachments_dir / f"and_{int(time.time())}_{uuid.uuid4().hex[:6]}_{safe_name}"
            dest.write_bytes(raw_bytes)
            saved.append(str(dest))
        return saved, None

    def _chat_record_to_frame(self, rec: AndroidChatRecord) -> dict[str, Any]:
        return {
            "v": PROTOCOL_VERSION,
            "type": "chat_message",
            "seq": rec.seq,
            "message_id": rec.message_id,
            "client_msg_id": rec.client_msg_id,
            "role": rec.role,
            "source": rec.source,
            "kind": rec.kind,
            "title": rec.title,
            "text": rec.text,
            "reply_to_client_msg_id": rec.reply_to_client_msg_id,
            "is_proactive": rec.is_proactive,
            "silent": rec.silent,
            "timestamp_ms": rec.created_at_ms,
        }

    def _approval_to_frame(self, req: ApprovalRequest) -> dict[str, Any]:
        combined_reason = req.reason
        if req.request_reason:
            combined_reason = f"{req.request_reason} · {req.reason}" if req.reason else req.request_reason
        return {
            "v": PROTOCOL_VERSION,
            "type": "approval_request",
            "approval_id": req.id,
            "lane": req.lane,
            "tool_name": req.tool_name,
            "summary": req.summary,
            "reason": combined_reason,
            "request_reason": req.request_reason,
            "policy_reason": req.reason,
            "turn_source": req.turn_source,
            "turn_trust": req.turn_trust.value,
            "can_always_allow": req.can_always_allow,
            "allow_rule_label": req.allow_rule_label,
            "allow_rule_scope": req.allow_rule_trust_scope,
            "timestamp_ms": int(req.created_at.timestamp() * 1000),
        }

    async def _handle_chat_send(self, sess: AndroidDeviceSession, msg: dict[str, Any]) -> None:
        client_msg_id = str(msg.get("client_msg_id") or f"cmsg_{uuid.uuid4().hex[:10]}").strip()
        if not self.cfg.chat_enabled:
            await sess.ws.send_json(
                {
                    "v": PROTOCOL_VERSION,
                    "type": "chat_ack",
                    "client_msg_id": client_msg_id,
                    "status": "rejected",
                    "error": "Android chat is disabled in daemon config",
                }
            )
            return

        seen_key = f"{sess.device_id}:{client_msg_id}"
        if self.store.is_seen("android_chat_in", seen_key):
            await sess.ws.send_json(
                {
                    "v": PROTOCOL_VERSION,
                    "type": "chat_ack",
                    "client_msg_id": client_msg_id,
                    "status": "duplicate",
                }
            )
            return

        text = str(msg.get("text") or "").strip()
        attachments, att_err = self._save_chat_attachments(msg.get("attachments"))
        if att_err:
            await sess.ws.send_json(
                {
                    "v": PROTOCOL_VERSION,
                    "type": "chat_ack",
                    "client_msg_id": client_msg_id,
                    "status": "rejected",
                    "error": att_err,
                }
            )
            return

        if not text and not attachments:
            await sess.ws.send_json(
                {
                    "v": PROTOCOL_VERSION,
                    "type": "chat_ack",
                    "client_msg_id": client_msg_id,
                    "status": "rejected",
                    "error": "Empty message",
                }
            )
            return

        self.store.mark_seen("android_chat_in", seen_key)
        display_text = text or f"(첨부파일 {len(attachments)}개)"
        ts_ms = int(msg.get("timestamp_ms") or time.time() * 1000)
        rec = self.store.add_chat_message(
            role="user",
            source="android_chat",
            kind="chat.user",
            text=display_text,
            device_id=sess.device_id,
            client_msg_id=client_msg_id,
            is_proactive=False,
            created_at_ms=ts_ms,
        )
        await sess.ws.send_json(
            {
                "v": PROTOCOL_VERSION,
                "type": "chat_ack",
                "client_msg_id": client_msg_id,
                "server_msg_id": rec.message_id,
                "seq": rec.seq,
                "status": "accepted",
            }
        )

        # Handle slash commands off the WS read loop so commands that invoke
        # `send_command` back to the same device (e.g. `/android status`) never deadlock.
        if text.startswith("/") and self.on_chat_command is not None:
            parts = text.split(None, 1)
            cmd = parts[0].split("@", 1)[0].lower()
            arg = parts[1].strip() if len(parts) > 1 else ""
            task = asyncio.create_task(
                self._run_chat_command_bg(
                    sess=sess,
                    client_msg_id=client_msg_id,
                    cmd=cmd,
                    arg=arg,
                    raw_text=text,
                    attachments=attachments,
                ),
                name=f"android-chat-cmd-{sess.device_id}",
            )
            self._client_tasks.add(task)
            task.add_done_callback(self._client_tasks.discard)
            return

        await self._emit_chat_event(sess, client_msg_id=client_msg_id, text=text, attachments=attachments)

    async def _run_chat_command_bg(
        self,
        *,
        sess: AndroidDeviceSession,
        client_msg_id: str,
        cmd: str,
        arg: str,
        raw_text: str,
        attachments: list[str],
    ) -> None:
        assert self.on_chat_command is not None
        try:
            reply = await self.on_chat_command(sess.device_id, cmd, arg)
        except Exception as exc:
            log.exception("Android chat command %s failed: %s", cmd, exc)
            reply = f"⚠️ 명령 실행 오류 ({cmd}): {exc}"
        if reply is not None:
            await self.publish_chat_message(
                role="system",
                source="android_chat",
                kind="chat.command_reply",
                text=reply,
                device_id=sess.device_id,
                reply_to_client_msg_id=client_msg_id,
                is_proactive=False,
            )
            return
        await self._emit_chat_event(sess, client_msg_id=client_msg_id, text=raw_text, attachments=attachments)

    async def _emit_chat_event(
        self,
        sess: AndroidDeviceSession,
        *,
        client_msg_id: str,
        text: str,
        attachments: list[str],
    ) -> None:
        ev = Event(
            source="android_chat",
            kind="android_chat.message",
            title=f"안드로이드 채팅 ({sess.device_name or sess.device_id})",
            body=text or "(첨부파일을 확인해 주세요)",
            trust=TrustLevel.TRUSTED,
            priority=Priority.HIGH,
            attachments=attachments,
            payload={"device_id": sess.device_id, "client_msg_id": client_msg_id},
            reply_device_id=sess.device_id,
            reply_client_msg_id=client_msg_id,
            dedupe_key=f"andchat:{sess.device_id}:{client_msg_id}",
            bypass_triage=True,
        )
        if self._emit is not None:
            await self._emit(ev)

    async def _handle_chat_cancel_bg(self, sess: AndroidDeviceSession) -> None:
        if self.on_chat_cancel is None:
            await self.send_typing(False, "", device_id=sess.device_id)
            return
        try:
            res = await self.on_chat_cancel(sess.device_id)
        except Exception as exc:
            log.exception("Android chat_cancel failed for %s: %s", sess.device_id, exc)
            await self.send_typing(False, "", device_id=sess.device_id)
            await self.publish_chat_message(
                role="system",
                source="android_chat",
                kind="chat.error",
                title="응답 중지 오류",
                text=f"⚠️ 응답 중지 중 오류가 발생했습니다: {exc}",
                device_id=sess.device_id,
                is_proactive=False,
            )
            return
        if res.get("cancelled"):
            await self.publish_chat_message(
                role="system",
                source="android_chat",
                kind="chat.cancelled",
                title="응답 중지됨",
                text="⏹ 생각 중지를 완료했습니다. 다음 메시지에서 기존 대화를 이어갑니다.",
                device_id=sess.device_id,
                is_proactive=False,
            )
        else:
            await self.send_typing(False, "", device_id=sess.device_id)

    async def _handle_chat_sync(self, sess: AndroidDeviceSession, msg: dict[str, Any]) -> None:
        after_seq = int(msg.get("after_seq") or 0)
        limit = max(1, min(200, int(msg.get("limit") or 100)))
        include_proactive = bool(msg.get("include_proactive", sess.receive_proactive))
        sess.receive_proactive = include_proactive

        records = self.store.list_chat_messages_after(
            after_seq,
            include_proactive=include_proactive,
            limit=limit,
        )
        for rec in records:
            try:
                await sess.ws.send_json(self._chat_record_to_frame(rec))
            except Exception:
                return

        if self.get_pending_approvals is not None:
            for req in self.get_pending_approvals():
                try:
                    await sess.ws.send_json(self._approval_to_frame(req))
                except Exception:
                    return

        if self.get_typing_state is not None:
            active, label = self.get_typing_state(sess.device_id)
            if active:
                try:
                    await sess.ws.send_json(
                        {
                            "v": PROTOCOL_VERSION,
                            "type": "chat_typing",
                            "active": True,
                            "label": label,
                        }
                    )
                except Exception:
                    return

    async def _handle_approval_decision(self, sess: AndroidDeviceSession, msg: dict[str, Any]) -> None:
        approval_id = str(msg.get("approval_id") or "").strip()
        approved = bool(msg.get("approved", False))
        always = bool(msg.get("always", False))
        if not approval_id or self.on_approval_decision is None:
            return
        actor = f"android:{sess.device_name or sess.device_id}"
        result_msg = await self.on_approval_decision(approval_id, approved, actor, always)
        log.info(
            "Android approval decision %s approved=%s always=%s -> %s",
            approval_id,
            approved,
            always,
            result_msg,
        )

    async def _handle_daemon_prefs_set(self, sess: AndroidDeviceSession, msg: dict[str, Any]) -> None:
        if self.on_daemon_prefs_update is None:
            current = self.get_daemon_prefs() if self.get_daemon_prefs is not None else {}
            await sess.ws.send_json(
                {
                    "v": PROTOCOL_VERSION,
                    "type": "daemon_prefs",
                    **current,
                    "ok": False,
                    "error": "Daemon preferences update is not supported",
                }
            )
            return
        try:
            updated = await self.on_daemon_prefs_update(sess.device_id, msg)
        except Exception as exc:
            current = self.get_daemon_prefs() if self.get_daemon_prefs is not None else {}
            log.warning("Rejected Android daemon_prefs_set from %s: %s", sess.device_id, exc)
            await sess.ws.send_json(
                {
                    "v": PROTOCOL_VERSION,
                    "type": "daemon_prefs",
                    **current,
                    "ok": False,
                    "error": str(exc),
                }
            )
            return
        await self.broadcast_daemon_prefs(updated)

    async def broadcast_daemon_prefs(self, prefs: dict[str, Any] | None = None) -> None:
        data = prefs if prefs is not None else (self.get_daemon_prefs() if self.get_daemon_prefs is not None else {})
        frame = {
            "v": PROTOCOL_VERSION,
            "type": "daemon_prefs",
            **data,
            "ok": True,
            "error": "",
        }
        for sess in list(self._sessions.values()):
            try:
                await sess.ws.send_json(frame)
            except Exception as exc:
                log.debug("Failed to push daemon_prefs to %s: %s", sess.device_id, exc)

    async def publish_chat_message(
        self,
        *,
        role: str,
        source: str,
        kind: str,
        text: str,
        title: str = "",
        device_id: str | None = None,
        reply_to_client_msg_id: str | None = None,
        is_proactive: bool = False,
        silent: bool = False,
    ) -> AndroidChatRecord:
        """Persist a chat/proactive message and push it over live WebSocket sessions."""
        rec = self.store.add_chat_message(
            role=role,
            source=source,
            kind=kind,
            title=title,
            text=text,
            device_id=device_id,
            reply_to_client_msg_id=reply_to_client_msg_id,
            is_proactive=is_proactive,
            silent=silent,
        )
        frame = self._chat_record_to_frame(rec)
        targets = (
            [self._sessions[device_id]]
            if device_id and device_id in self._sessions
            else list(self._sessions.values())
        )
        for sess in targets:
            if is_proactive and not sess.receive_proactive:
                continue
            try:
                await sess.ws.send_json(frame)
            except Exception as exc:
                log.debug("Failed to push chat_message to %s: %s", sess.device_id, exc)
        return rec

    async def send_typing(self, active: bool, label: str = "", *, device_id: str | None = None) -> None:
        frame = {
            "v": PROTOCOL_VERSION,
            "type": "chat_typing",
            "active": active,
            "label": label,
        }
        targets = (
            [self._sessions[device_id]]
            if device_id and device_id in self._sessions
            else list(self._sessions.values())
        )
        for sess in targets:
            try:
                await sess.ws.send_json(frame)
            except Exception:
                pass

    async def broadcast_approval_request(self, req: ApprovalRequest) -> None:
        frame = self._approval_to_frame(req)
        for sess in list(self._sessions.values()):
            try:
                await sess.ws.send_json(frame)
            except Exception as exc:
                log.debug("Failed to push approval_request to %s: %s", sess.device_id, exc)

    async def broadcast_approval_resolved(self, req: ApprovalRequest, approved: bool, reason: str) -> None:
        frame = {
            "v": PROTOCOL_VERSION,
            "type": "approval_resolved",
            "approval_id": req.id,
            "approved": approved,
            "reason": reason,
        }
        for sess in list(self._sessions.values()):
            try:
                await sess.ws.send_json(frame)
            except Exception as exc:
                log.debug("Failed to push approval_resolved to %s: %s", sess.device_id, exc)

    async def _process_android_event(self, sess: AndroidDeviceSession, event_id: str, msg: dict[str, Any]) -> str:
        raw_kind = str(msg.get("kind") or "unknown").strip()
        data = msg.get("data")
        if not isinstance(data, dict):
            data = {}

        raw_dedupe = str(msg.get("dedupe_key") or event_id).strip()
        seen_key = f"{sess.device_id}:{raw_dedupe}"
        if self.store.is_seen("android_events", seen_key):
            return "duplicate"

        ev = self._build_event(sess, event_id=event_id, raw_kind=raw_kind, msg=msg, data=data, raw_dedupe=raw_dedupe)
        if ev is None:
            self.store.mark_seen("android_events", seen_key)
            return "filtered"

        self.store.mark_seen("android_events", seen_key)
        if self._emit is not None:
            await self._emit(ev)
        return "accepted"

    def _build_event(
        self,
        sess: AndroidDeviceSession,
        *,
        event_id: str,
        raw_kind: str,
        msg: dict[str, Any],
        data: dict[str, Any],
        raw_dedupe: str,
    ) -> Event | None:
        trust = TrustLevel.TRUSTED if self.cfg.trust.lower() == "trusted" else TrustLevel.UNTRUSTED
        raw_priority = str(msg.get("priority") or "normal").strip().lower()
        priority = _PRIORITY_MAP.get(raw_priority, Priority.NORMAL)
        device_label = sess.device_name or sess.model or sess.device_id

        if raw_kind == "notification.removed":
            if not self.cfg.notify_removed:
                return None

        if raw_kind in ("notification.posted", "notification.removed"):
            pkg = str(data.get("package_name") or "").strip()
            if self.cfg.allow_packages and not _matches_any(pkg, self.cfg.allow_packages):
                return None
            if pkg and _matches_any(pkg, self.cfg.ignore_packages):
                return None
            if self.cfg.ignore_ongoing and bool(data.get("is_ongoing")):
                return None
            if self.cfg.ignore_group_summary and bool(data.get("is_group_summary")):
                return None

            if pkg and _matches_any(pkg, self.cfg.vip_packages) and priority < Priority.HIGH:
                priority = Priority.HIGH

            app_name = str(data.get("app_name") or pkg or "Android").strip()
            notif_title = str(data.get("title") or "").strip()
            conv_title = str(data.get("conversation_title") or "").strip()
            text = str(data.get("text") or "").strip()
            big_text = str(data.get("big_text") or "").strip()
            sub_text = str(data.get("sub_text") or "").strip()
            key = str(data.get("key") or "").strip()
            can_reply = bool(data.get("can_reply"))
            actions = [str(a) for a in (data.get("actions") or []) if a]
            action_items = [it for it in (data.get("action_items") or []) if isinstance(it, dict)]
            messages = data.get("messages") if isinstance(data.get("messages"), list) else []

            verb = "알림 제거" if raw_kind == "notification.removed" else "알림"
            headline = conv_title or notif_title or text[:60] or verb
            title = f"📱 [{app_name}] {headline}"

            lines = [
                f"기기: {device_label} ({sess.device_id})",
                f"앱: {app_name} ({pkg or '-'})",
            ]
            if conv_title:
                lines.append(f"대화방: {conv_title}")
            if notif_title:
                lines.append(f"제목: {notif_title}")
            if sub_text:
                lines.append(f"보조: {sub_text}")

            if messages:
                lines.append("메시지:")
                for m in messages[-8:]:
                    if isinstance(m, dict):
                        sender = str(m.get("sender") or "").strip()
                        mtext = str(m.get("text") or "").strip()
                        if mtext:
                            lines.append(f"  - {sender + ': ' if sender else ''}{mtext}")
            else:
                body_content = big_text if len(big_text) > len(text) else text
                if body_content:
                    lines.append(f"내용:\n{body_content[:2400]}")

            if key:
                lines.append(f"notification_key: {key}")
            if can_reply:
                reply_lbl = str(data.get("reply_action_title") or "답장")
                lines.append(f"빠른 답장 가능: 예 ({reply_lbl})")
            if action_items:
                rendered_actions: list[str] = []
                for it in action_items[:8]:
                    idx = it.get("index")
                    lbl = str(it.get("title") or "").strip() or f"액션 #{idx}"
                    tags: list[str] = []
                    if it.get("has_remote_input"):
                        tags.append("입력")
                    if it.get("requires_auth"):
                        tags.append("잠금해제 필요")
                    suffix = f"({', '.join(tags)})" if tags else ""
                    rendered_actions.append(f"[{idx}] {lbl}{suffix}")
                lines.append(f"알림 액션: {', '.join(rendered_actions)}")
            elif actions:
                lines.append(f"알림 액션: {', '.join(actions[:6])}")

            return Event(
                source="android",
                kind=f"android.{raw_kind}",
                title=title,
                body="\n".join(lines)[:3500],
                trust=trust,
                priority=priority,
                payload={"device_id": sess.device_id, "event_id": event_id, "data": data},
                dedupe_key=f"android:{sess.device_id}:{raw_dedupe}",
                bypass_triage=self.cfg.bypass_triage,
            )

        # Generic Android sensor event (e.g., device.battery, device.connectivity, future sensors)
        summary_title = str(data.get("title") or raw_kind).strip()
        summary_body = str(data.get("summary") or "").strip()
        pretty = summary_body or json.dumps(data, ensure_ascii=False, indent=2)[:2800]
        return Event(
            source="android",
            kind=f"android.{raw_kind}",
            title=f"📱 [{device_label}] {summary_title}",
            body=f"기기: {device_label} ({sess.device_id})\n종류: {raw_kind}\n{pretty}"[:3500],
            trust=trust,
            priority=priority,
            payload={"device_id": sess.device_id, "event_id": event_id, "data": data},
            dedupe_key=f"android:{sess.device_id}:{raw_dedupe}",
            bypass_triage=self.cfg.bypass_triage,
        )

    # --- Local Unix domain socket control IPC (for `agy-pulse android ...`) ---
    async def _handle_ipc_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw = await asyncio.wait_for(reader.readline(), timeout=10.0)
            if not raw:
                return
            req = json.loads(raw.decode("utf-8").strip())
            op = str(req.get("op") or "").strip()
            if op == "devices":
                resp: dict[str, Any] = {"ok": True, "devices": self.connected_devices_summary()}
            elif op == "capabilities":
                dev_id = req.get("device_id")
                if dev_id:
                    sess = self._resolve_device(str(dev_id))
                    resp = {"ok": True, "device_id": sess.device_id, "capabilities": list(sess.capabilities)}
                elif len(self._sessions) == 1:
                    sess = next(iter(self._sessions.values()))
                    resp = {"ok": True, "device_id": sess.device_id, "capabilities": list(sess.capabilities)}
                else:
                    resp = {
                        "ok": True,
                        "devices": [
                            {"device_id": s.device_id, "device_name": s.device_name, "capabilities": list(s.capabilities)}
                            for s in self._sessions.values()
                        ],
                    }
            elif op == "command":
                action = str(req.get("action") or "").strip()
                if not action:
                    raise AndroidCommandError("Missing action name", code="INVALID_PARAMS")
                params = req.get("params") if isinstance(req.get("params"), dict) else {}
                dev_id = str(req.get("device_id") or "").strip() or None
                timeout = float(req.get("timeout") or self.cfg.command_timeout_seconds)
                resp = await self.send_command(action, params, device_id=dev_id, timeout=timeout)
            else:
                resp = {"ok": False, "error": f"Unknown IPC op: {op}", "error_code": "UNKNOWN_OP"}
        except AndroidCommandError as exc:
            resp = {"ok": False, "error": str(exc), "error_code": exc.code}
        except Exception as exc:
            log.exception("Android IPC error: %s", exc)
            resp = {"ok": False, "error": str(exc), "error_code": "INTERNAL_ERROR"}

        try:
            writer.write((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
            await writer.drain()
        except Exception:
            pass
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass


def call_android_ipc(socket_path: Path, request: dict[str, Any], *, timeout: float = 30.0) -> dict[str, Any]:
    """Synchronous Unix-socket client used by `agy-pulse android ...` CLI commands."""
    if not socket_path.exists():
        raise AndroidCommandError(
            f"Android bridge IPC socket not found ({socket_path}). "
            "Make sure [android] enabled = true and `agy-pulse run` is active.",
            code="BRIDGE_NOT_RUNNING",
        )
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(str(socket_path))
        sock.sendall((json.dumps(request, ensure_ascii=False) + "\n").encode("utf-8"))
        chunks: list[bytes] = []
        while True:
            part = sock.recv(65_536)
            if not part:
                break
            chunks.append(part)
            if b"\n" in part:
                break
        raw = b"".join(chunks).decode("utf-8", errors="replace").strip()
        if not raw:
            raise AndroidCommandError("Empty response from Android bridge IPC", code="EMPTY_RESPONSE")
        return json.loads(raw)
    except OSError as exc:
        raise AndroidCommandError(f"Failed to connect to Android bridge IPC ({socket_path}): {exc}", code="IPC_ERROR") from exc
    finally:
        sock.close()
