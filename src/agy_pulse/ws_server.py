"""Zero-dependency asyncio RFC 6455 WebSocket + HTTP/1.1 connection primitives."""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass
import hashlib
import json
import os
import struct
from typing import Any
from urllib.parse import urlparse

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

OP_CONT = 0x0
OP_TEXT = 0x1
OP_BINARY = 0x2
OP_CLOSE = 0x8
OP_PING = 0x9
OP_PONG = 0xA


class WebSocketError(RuntimeError):
    """Protocol or transport error on a WebSocket connection."""


class WebSocketClosed(WebSocketError):
    """Raised when the peer closes the WebSocket connection cleanly or drops EOF."""

    def __init__(self, code: int = 1000, reason: str = "") -> None:
        self.code = code
        self.reason = reason
        super().__init__(f"WebSocket closed ({code}): {reason}")


@dataclass(slots=True)
class HttpRequestHead:
    method: str
    raw_target: str
    path: str
    query: str
    headers: dict[str, str]


async def read_http_head(
    reader: asyncio.StreamReader,
    *,
    timeout: float = 10.0,
    max_header_bytes: int = 65_536,
) -> HttpRequestHead | None:
    """Read and parse an HTTP/1.1 request head ending with CRLFCRLF."""
    try:
        raw_head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=timeout)
    except asyncio.LimitOverrunError as exc:
        raise WebSocketError("HTTP header section exceeds limit") from exc
    except (asyncio.IncompleteReadError, asyncio.TimeoutError, ConnectionError):
        return None
    if len(raw_head) > max_header_bytes:
        raise WebSocketError("HTTP header section exceeds limit")

    lines = raw_head.decode("iso-8859-1").split("\r\n")
    req_parts = lines[0].split(" ")
    if len(req_parts) < 2:
        raise WebSocketError("Malformed HTTP request line")
    method = req_parts[0].upper()
    raw_target = req_parts[1]
    parsed = urlparse(raw_target)
    path = parsed.path.rstrip("/") or "/"

    headers: dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            key = k.strip().lower()
            val = v.strip()
            if key in headers:
                headers[key] = f"{headers[key]}, {val}"
            else:
                headers[key] = val
    return HttpRequestHead(method=method, raw_target=raw_target, path=path, query=parsed.query, headers=headers)


async def send_http_json(
    writer: asyncio.StreamWriter,
    status: int,
    reason: str,
    payload: dict[str, Any],
    *,
    extra_headers: dict[str, str] | None = None,
) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    extra = "".join(f"{k}: {v}\r\n" for k, v in (extra_headers or {}).items())
    resp = (
        f"HTTP/1.1 {status} {reason}\r\n"
        f"Content-Type: application/json; charset=utf-8\r\n"
        f"Content-Length: {len(body)}\r\n"
        f"{extra}"
        f"Connection: close\r\n\r\n"
    ).encode("ascii") + body
    writer.write(resp)
    await writer.drain()


def compute_ws_accept(sec_websocket_key: str) -> str:
    digest = hashlib.sha1((sec_websocket_key.strip() + _WS_GUID).encode("ascii")).digest()
    return base64.b64encode(digest).decode("ascii")


def is_websocket_upgrade(head: HttpRequestHead) -> bool:
    if head.method != "GET":
        return False
    upgrade = head.headers.get("upgrade", "").lower()
    connection = head.headers.get("connection", "").lower()
    ws_key = head.headers.get("sec-websocket-key", "").strip()
    return upgrade == "websocket" and "upgrade" in connection and bool(ws_key)


def _apply_mask(data: bytes, mask: bytes) -> bytes:
    out = bytearray(len(data))
    m0, m1, m2, m3 = mask[0], mask[1], mask[2], mask[3]
    for i, b in enumerate(data):
        rem = i & 3
        if rem == 0:
            out[i] = b ^ m0
        elif rem == 1:
            out[i] = b ^ m1
        elif rem == 2:
            out[i] = b ^ m2
        else:
            out[i] = b ^ m3
    return bytes(out)


def encode_ws_frame(opcode: int, payload: bytes = b"", *, masked: bool = False) -> bytes:
    """Encode a single FIN=1 RFC 6455 frame."""
    header = bytearray()
    header.append(0x80 | (opcode & 0x0F))
    length = len(payload)
    mask_bit = 0x80 if masked else 0x00
    if length < 126:
        header.append(mask_bit | length)
    elif length < 65_536:
        header.append(mask_bit | 126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(mask_bit | 127)
        header.extend(struct.pack("!Q", length))

    if masked:
        mask = os.urandom(4)
        header.extend(mask)
        return bytes(header) + _apply_mask(payload, mask)
    return bytes(header) + payload


class WebSocketConnection:
    """RFC 6455 WebSocket wrapper over an asyncio StreamReader/StreamWriter pair."""

    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        *,
        is_server: bool = True,
        max_frame_bytes: int = 1_048_576,
    ) -> None:
        self.reader = reader
        self.writer = writer
        self.is_server = is_server
        self.max_frame_bytes = max_frame_bytes
        self._write_lock = asyncio.Lock()
        self._closed = False
        self.last_pong_at: float = 0.0

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def peer_address(self) -> str:
        peer = self.writer.get_extra_info("peername")
        if isinstance(peer, tuple) and len(peer) >= 2:
            return f"{peer[0]}:{peer[1]}"
        return str(peer or "unknown")

    async def accept_handshake(self, head: HttpRequestHead) -> None:
        ws_key = head.headers.get("sec-websocket-key", "").strip()
        if not ws_key:
            raise WebSocketError("Missing Sec-WebSocket-Key")
        accept_val = compute_ws_accept(ws_key)
        resp = (
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept_val}\r\n\r\n"
        ).encode("ascii")
        async with self._write_lock:
            self.writer.write(resp)
            await self.writer.drain()

    async def _send_frame(self, opcode: int, payload: bytes = b"") -> None:
        if self._closed:
            raise WebSocketClosed(1006, "Connection already closed")
        frame = encode_ws_frame(opcode, payload, masked=not self.is_server)
        async with self._write_lock:
            if self._closed:
                raise WebSocketClosed(1006, "Connection already closed")
            self.writer.write(frame)
            await self.writer.drain()

    async def send_text(self, text: str) -> None:
        await self._send_frame(OP_TEXT, text.encode("utf-8"))

    async def send_json(self, obj: dict[str, Any]) -> None:
        await self.send_text(json.dumps(obj, ensure_ascii=False))

    async def send_ping(self, payload: bytes = b"") -> None:
        await self._send_frame(OP_PING, payload[:125])

    async def send_pong(self, payload: bytes = b"") -> None:
        await self._send_frame(OP_PONG, payload[:125])

    async def close(self, code: int = 1000, reason: str = "") -> None:
        if self._closed:
            return
        payload = struct.pack("!H", code) + reason.encode("utf-8")[:123]
        try:
            await self._send_frame(OP_CLOSE, payload)
        except Exception:
            pass
        self._closed = True
        try:
            self.writer.close()
            await self.writer.wait_closed()
        except Exception:
            pass

    async def _read_single_frame(self) -> tuple[bool, int, bytes]:
        try:
            hdr = await self.reader.readexactly(2)
        except (asyncio.IncompleteReadError, ConnectionError) as exc:
            self._closed = True
            raise WebSocketClosed(1006, "EOF") from exc

        b1, b2 = hdr[0], hdr[1]
        fin = bool(b1 & 0x80)
        opcode = b1 & 0x0F
        masked = bool(b2 & 0x80)
        length = b2 & 0x7F

        if self.is_server and not masked:
            await self.close(1002, "Client frames must be masked")
            raise WebSocketError("Unmasked frame received from client")
        if not self.is_server and masked:
            await self.close(1002, "Server frames must not be masked")
            raise WebSocketError("Masked frame received from server")

        try:
            if length == 126:
                length = struct.unpack("!H", await self.reader.readexactly(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", await self.reader.readexactly(8))[0]
        except (asyncio.IncompleteReadError, ConnectionError) as exc:
            self._closed = True
            raise WebSocketClosed(1006, "EOF reading length") from exc

        if length > self.max_frame_bytes:
            await self.close(1009, "Message too big")
            raise WebSocketError(f"Frame payload {length} exceeds max_frame_bytes={self.max_frame_bytes}")

        mask_key = b""
        if masked:
            try:
                mask_key = await self.reader.readexactly(4)
            except (asyncio.IncompleteReadError, ConnectionError) as exc:
                self._closed = True
                raise WebSocketClosed(1006, "EOF reading mask") from exc

        try:
            payload = await self.reader.readexactly(length) if length > 0 else b""
        except (asyncio.IncompleteReadError, ConnectionError) as exc:
            self._closed = True
            raise WebSocketClosed(1006, "EOF reading payload") from exc

        if masked and payload:
            payload = _apply_mask(payload, mask_key)
        return fin, opcode, payload

    async def recv_text(self, *, timeout: float | None = None) -> str:
        """Read the next complete text message, transparently handling control frames & fragmentation."""
        coro = self._recv_text_inner()
        if timeout is not None:
            return await asyncio.wait_for(coro, timeout=timeout)
        return await coro

    async def _recv_text_inner(self) -> str:
        chunks: list[bytes] = []
        total_len = 0
        expecting_cont = False

        while True:
            fin, opcode, payload = await self._read_single_frame()

            # Control frames may be interleaved between fragmented data frames.
            if opcode == OP_PING:
                await self.send_pong(payload)
                continue
            if opcode == OP_PONG:
                self.last_pong_at = asyncio.get_running_loop().time()
                continue
            if opcode == OP_CLOSE:
                code = 1000
                reason = ""
                if len(payload) >= 2:
                    code = struct.unpack("!H", payload[:2])[0]
                    reason = payload[2:].decode("utf-8", errors="replace")
                await self.close(code, reason)
                raise WebSocketClosed(code, reason)

            if opcode == OP_TEXT:
                if expecting_cont:
                    await self.close(1002, "Unexpected text frame during continuation")
                    raise WebSocketError("Unexpected text frame during continuation")
                chunks = [payload]
                total_len = len(payload)
                if fin:
                    return payload.decode("utf-8", errors="replace")
                expecting_cont = True
                continue

            if opcode == OP_CONT:
                if not expecting_cont:
                    await self.close(1002, "Unexpected continuation frame")
                    raise WebSocketError("Unexpected continuation frame")
                total_len += len(payload)
                if total_len > self.max_frame_bytes:
                    await self.close(1009, "Fragmented message too big")
                    raise WebSocketError("Fragmented message exceeds max_frame_bytes")
                chunks.append(payload)
                if fin:
                    return b"".join(chunks).decode("utf-8", errors="replace")
                continue

            if opcode == OP_BINARY:
                await self.close(1003, "Binary frames not supported")
                raise WebSocketError("Binary frames not supported")

            await self.close(1002, f"Unsupported opcode {opcode}")
            raise WebSocketError(f"Unsupported opcode {opcode}")

    async def recv_json(self, *, timeout: float | None = None) -> dict[str, Any]:
        raw = await self.recv_text(timeout=timeout)
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            raise WebSocketError("Expected JSON object frame")
        return parsed


async def connect_websocket(
    host: str,
    port: int,
    path: str = "/ws",
    *,
    headers: dict[str, str] | None = None,
    timeout: float = 10.0,
) -> WebSocketConnection:
    """Lightweight stdlib RFC 6455 client helper (used by CLI diagnostics & integration tests)."""
    reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=timeout)
    ws_key = base64.b64encode(os.urandom(16)).decode("ascii")
    req_headers = {
        "Host": f"{host}:{port}",
        "Upgrade": "websocket",
        "Connection": "Upgrade",
        "Sec-WebSocket-Key": ws_key,
        "Sec-WebSocket-Version": "13",
    }
    if headers:
        req_headers.update(headers)
    req_lines = [f"GET {path} HTTP/1.1"] + [f"{k}: {v}" for k, v in req_headers.items()]
    writer.write(("\r\n".join(req_lines) + "\r\n\r\n").encode("ascii"))
    await writer.drain()

    try:
        raw_resp = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=timeout)
    except Exception as exc:
        writer.close()
        await writer.wait_closed()
        raise WebSocketError(f"Handshake failed: {exc}") from exc

    lines = raw_resp.decode("iso-8859-1").split("\r\n")
    status_line = lines[0]
    if " 101 " not in status_line:
        writer.close()
        await writer.wait_closed()
        raise WebSocketError(f"WebSocket upgrade rejected: {status_line}")

    resp_headers: dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            resp_headers[k.strip().lower()] = v.strip()

    expected_accept = compute_ws_accept(ws_key)
    if resp_headers.get("sec-websocket-accept", "") != expected_accept:
        writer.close()
        await writer.wait_closed()
        raise WebSocketError("Invalid Sec-WebSocket-Accept from server")

    return WebSocketConnection(reader, writer, is_server=False)
