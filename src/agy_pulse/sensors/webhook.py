"""Zero-dependency async HTTP/1.1 webhook receiver with HMAC-SHA256 / Bearer auth."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
from typing import Any
from urllib.parse import urlparse

from agy_pulse.config import WebhookRouteConfig, WebhookSensorConfig
from agy_pulse.sensors.base import EmitFn, Sensor
from agy_pulse.types import Event, Priority, TrustLevel

log = logging.getLogger(__name__)

_PRIORITY_MAP = {
    "low": Priority.LOW,
    "normal": Priority.NORMAL,
    "high": Priority.HIGH,
    "critical": Priority.CRITICAL,
}


def verify_webhook_auth(
    *,
    headers: dict[str, str],
    body: bytes,
    secret: str,
    signature_header: str = "X-Hub-Signature-256",
    token_header: str = "Authorization",
) -> bool:
    if not secret:
        return False

    # 1. HMAC-SHA256 signature header (supports "sha256=<hex>" or raw "<hex>")
    sig_val = headers.get(signature_header.lower(), "").strip()
    if sig_val:
        provided = sig_val.split("=", 1)[1].strip() if sig_val.lower().startswith("sha256=") else sig_val
        expected = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
        if hmac.compare_digest(provided.lower(), expected.lower()):
            return True

    # 2. Bearer token or direct token header
    tok_val = headers.get(token_header.lower(), "").strip()
    if tok_val:
        if tok_val.lower().startswith("bearer "):
            tok_val = tok_val[7:].strip()
        if hmac.compare_digest(tok_val, secret):
            return True

    alt_tok = headers.get("x-webhook-token", "").strip()
    if alt_tok and hmac.compare_digest(alt_tok, secret):
        return True

    return False


class WebhookSensor(Sensor):
    name = "webhook"

    def __init__(self, cfg: WebhookSensorConfig) -> None:
        self.cfg = cfg
        self._server: asyncio.AbstractServer | None = None
        self._emit: EmitFn | None = None
        self.bound_port: int = cfg.port

    async def start(self, emit: EmitFn) -> None:
        self._emit = emit
        self._server = await asyncio.start_server(
            self._handle_connection,
            host=self.cfg.host,
            port=self.cfg.port,
        )
        if self._server.sockets:
            self.bound_port = int(self._server.sockets[0].getsockname()[1])
        log.info("WebhookSensor listening on http://%s:%d/hooks/<route>", self.cfg.host, self.bound_port)

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def run(self, emit: EmitFn, stop_event: asyncio.Event) -> None:
        if not self.cfg.enabled:
            return
        await self.start(emit)
        try:
            await stop_event.wait()
        finally:
            await self.stop()

    async def _send_json(self, writer: asyncio.StreamWriter, status: int, reason: str, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        resp = (
            f"HTTP/1.1 {status} {reason}\r\n"
            f"Content-Type: application/json; charset=utf-8\r\n"
            f"Content-Length: {len(body)}\r\n"
            f"Connection: close\r\n\r\n"
        ).encode("ascii") + body
        writer.write(resp)
        await writer.drain()

    async def _handle_connection(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw_head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=10.0)
        except Exception:
            writer.close()
            await writer.wait_closed()
            return

        try:
            head_lines = raw_head.decode("iso-8859-1").split("\r\n")
            req_line = head_lines[0].split(" ")
            if len(req_line) < 2:
                await self._send_json(writer, 400, "Bad Request", {"error": "Malformed HTTP request"})
                return
            method, raw_target = req_line[0].upper(), req_line[1]
            parsed = urlparse(raw_target)
            path = parsed.path.rstrip("/") or "/"

            headers: dict[str, str] = {}
            for hline in head_lines[1:]:
                if ":" in hline:
                    k, v = hline.split(":", 1)
                    headers[k.strip().lower()] = v.strip()

            if method == "GET" and path == "/healthz":
                await self._send_json(writer, 200, "OK", {"ok": True, "service": "agy-pulse"})
                return

            if method != "POST":
                await self._send_json(writer, 405, "Method Not Allowed", {"error": "Only POST /hooks/<route> supported"})
                return

            if path.startswith("/hooks/"):
                route_name = path[len("/hooks/") :].strip("/")
            else:
                await self._send_json(writer, 404, "Not Found", {"error": "Use POST /hooks/<route>"})
                return

            if not route_name or "/" in route_name:
                await self._send_json(writer, 404, "Not Found", {"error": "Invalid route name"})
                return

            content_len = int(headers.get("content-length", "0") or "0")
            if content_len < 0 or content_len > self.cfg.max_body_bytes:
                await self._send_json(writer, 413, "Payload Too Large", {"error": "Body exceeds limit"})
                return

            body = await asyncio.wait_for(reader.readexactly(content_len), timeout=15.0) if content_len > 0 else b""

            route_cfg = self.cfg.routes.get(route_name) or WebhookRouteConfig(name=route_name)
            secret = route_cfg.secret() or self.cfg.default_secret()
            if self.cfg.require_auth:
                if not verify_webhook_auth(
                    headers=headers,
                    body=body,
                    secret=secret,
                    signature_header=route_cfg.signature_header,
                    token_header=route_cfg.token_header,
                ):
                    await self._send_json(writer, 401, "Unauthorized", {"error": "Invalid webhook signature or token"})
                    return

            text_body = body.decode("utf-8", errors="replace")
            try:
                parsed_payload: Any = json.loads(text_body) if text_body.strip() else {}
            except json.JSONDecodeError:
                parsed_payload = {"raw": text_body[:4000]}

            if isinstance(parsed_payload, dict):
                pretty = json.dumps(parsed_payload, ensure_ascii=False, indent=2)[:3500]
                title_hint = (
                    parsed_payload.get("title")
                    or parsed_payload.get("event")
                    or parsed_payload.get("action")
                    or headers.get("x-github-event")
                    or route_name
                )
            else:
                pretty = str(parsed_payload)[:3500]
                title_hint = route_name

            delivery_id = (
                headers.get("x-github-delivery")
                or headers.get("x-webhook-id")
                or headers.get("x-request-id")
                or ""
            )
            trust = TrustLevel.TRUSTED if route_cfg.trust.lower() == "trusted" else TrustLevel.UNTRUSTED
            priority = _PRIORITY_MAP.get(route_cfg.priority.lower(), Priority.NORMAL)

            ev = Event(
                source="webhook",
                kind=f"webhook.{route_name}",
                title=f"웹훅 [{route_name}]: {title_hint}",
                body=pretty,
                trust=trust,
                priority=priority,
                payload={"route": route_name, "headers": {k: headers[k] for k in ("x-github-event", "x-github-delivery") if k in headers}, "data": parsed_payload},
                dedupe_key=f"wh:{route_name}:{delivery_id}" if delivery_id else None,
                bypass_triage=route_cfg.bypass_triage,
            )
            if self._emit is not None:
                await self._emit(ev)
            await self._send_json(writer, 202, "Accepted", {"accepted": True, "event_id": ev.id, "route": route_name})
        except Exception as exc:
            log.exception("Webhook request error: %s", exc)
            try:
                await self._send_json(writer, 500, "Internal Server Error", {"error": "Internal error"})
            except Exception:
                pass
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass
