"""Read-only IMAP IDLE + polling email sensor."""

from __future__ import annotations

import asyncio
from email import message_from_bytes, policy as email_policy
from email.header import decode_header
from email.utils import parseaddr
import fnmatch
import html
import imaplib
import logging
import re
import select
from typing import Any

from agy_pulse.config import EmailSensorConfig
from agy_pulse.sensors.base import EmitFn, Sensor
from agy_pulse.store import PulseStore
from agy_pulse.types import Event, Priority, TrustLevel

log = logging.getLogger(__name__)

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_UIDVALIDITY_RE = re.compile(r"UIDVALIDITY\s+(\d+)", re.IGNORECASE)


def _decode_mime_header(raw: str | None) -> str:
    if not raw:
        return ""
    parts: list[str] = []
    for chunk, charset in decode_header(raw):
        if isinstance(chunk, bytes):
            try:
                parts.append(chunk.decode(charset or "utf-8", errors="replace"))
            except LookupError:
                parts.append(chunk.decode("utf-8", errors="replace"))
        else:
            parts.append(str(chunk))
    return "".join(parts).strip()


def _extract_preview(raw_bytes: bytes, max_chars: int = 2500) -> tuple[str, str, str, str, str]:
    """Return (sender_name, sender_addr, subject, message_id, body_preview)."""
    msg = message_from_bytes(raw_bytes, policy=email_policy.default)
    from_raw = _decode_mime_header(str(msg.get("From", "")))
    name, addr = parseaddr(from_raw)
    subject = _decode_mime_header(str(msg.get("Subject", "(제목 없음)")))
    message_id = str(msg.get("Message-ID", "")).strip()

    plain_parts: list[str] = []
    html_parts: list[str] = []

    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            disp = str(part.get("Content-Disposition") or "")
            if "attachment" in disp.lower():
                continue
            try:
                content = part.get_content()
            except Exception:
                continue
            if not isinstance(content, str):
                continue
            if ctype == "text/plain":
                plain_parts.append(content)
            elif ctype == "text/html":
                html_parts.append(content)
    else:
        try:
            content = msg.get_content()
            if isinstance(content, str):
                if msg.get_content_type() == "text/html":
                    html_parts.append(content)
                else:
                    plain_parts.append(content)
        except Exception:
            pass

    if plain_parts:
        body = "\n".join(plain_parts).strip()
    elif html_parts:
        stripped = _TAG_RE.sub(" ", "\n".join(html_parts))
        body = _WS_RE.sub(" ", html.unescape(stripped)).strip()
    else:
        body = ""

    if len(body) > max_chars:
        body = body[:max_chars] + "…"
    return name or from_raw, addr.lower(), subject, message_id, body


def _matches_any(value: str, patterns: list[str]) -> bool:
    low = value.lower()
    return any(fnmatch.fnmatch(low, p.lower()) for p in patterns)


class EmailSensor(Sensor):
    name = "email"

    def __init__(self, cfg: EmailSensorConfig, store: PulseStore) -> None:
        self.cfg = cfg
        self.store = store

    def _connect_and_select(self) -> tuple[imaplib.IMAP4_SSL, str]:
        password = self.cfg.password()
        if not self.cfg.host or not self.cfg.username or not password:
            raise RuntimeError("Email sensor missing host, username, or password env var")
        conn = imaplib.IMAP4_SSL(self.cfg.host, self.cfg.port, timeout=20.0)
        conn.login(self.cfg.username, password)
        typ, data = conn.select(self.cfg.folder, readonly=True)
        if typ != "OK":
            conn.logout()
            raise RuntimeError(f"IMAP SELECT READONLY {self.cfg.folder} failed: {data}")
        uidvalidity = ""
        resp_uv = conn.response("UIDVALIDITY")
        if resp_uv and resp_uv[1] and resp_uv[1][0]:
            val = resp_uv[1][0]
            uidvalidity = val.decode("ascii", errors="ignore") if isinstance(val, bytes) else str(val)
        return conn, uidvalidity

    def _fetch_new_events_sync(self, conn: imaplib.IMAP4_SSL, uidvalidity: str) -> list[Event]:
        saved_uv = self.store.get_kv("email:uidvalidity")
        saved_uid_raw = self.store.get_kv("email:last_uid")
        saved_uid = int(saved_uid_raw) if saved_uid_raw and saved_uid_raw.isdigit() else None

        if saved_uv and uidvalidity and saved_uv != uidvalidity:
            saved_uid = None

        typ, data = conn.uid("SEARCH", None, "ALL")
        if typ != "OK" or not data or not data[0]:
            if uidvalidity:
                self.store.set_kv("email:uidvalidity", uidvalidity)
            return []

        all_uids = [int(tok) for tok in data[0].split() if tok.isdigit()]
        if not all_uids:
            return []

        # First run: seed cursor to current latest UID so historical inbox is not replayed.
        if saved_uid is None:
            latest = max(all_uids)
            if uidvalidity:
                self.store.set_kv("email:uidvalidity", uidvalidity)
            self.store.set_kv("email:last_uid", str(latest))
            log.info("EmailSensor seeded cursor at UID %d (folder=%s)", latest, self.cfg.folder)
            return []

        new_uids = [u for u in all_uids if u > saved_uid]
        if not new_uids:
            return []

        events: list[Event] = []
        max_seen = saved_uid
        for uid in new_uids[:25]:
            typ, fetched = conn.uid("FETCH", str(uid), "(BODY.PEEK[])")
            max_seen = max(max_seen, uid)
            if typ != "OK" or not fetched:
                continue
            raw_bytes = b""
            for item in fetched:
                if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], (bytes, bytearray)):
                    raw_bytes = bytes(item[1])
                    break
            if not raw_bytes:
                continue

            sender_display, sender_addr, subject, message_id, preview = _extract_preview(
                raw_bytes, max_chars=self.cfg.max_body_chars
            )
            if _matches_any(sender_addr or sender_display, self.cfg.ignore_senders):
                continue

            is_vip = _matches_any(sender_addr or sender_display, self.cfg.vip_senders)
            events.append(
                Event(
                    source="email",
                    kind="email.received",
                    title=f"새 이메일: {subject}",
                    body=f"발신자: {sender_display} <{sender_addr}>\n제목: {subject}\nIMAP UID: {uid} (폴더: {self.cfg.folder})\n\n{preview}",
                    trust=TrustLevel.UNTRUSTED,
                    priority=Priority.HIGH if is_vip else Priority.NORMAL,
                    payload={
                        "uid": uid,
                        "folder": self.cfg.folder,
                        "from": sender_addr,
                        "from_display": sender_display,
                        "subject": subject,
                        "message_id": message_id,
                        "vip": is_vip,
                    },
                    dedupe_key=f"email:{uidvalidity}:{uid}",
                    bypass_triage=is_vip,
                )
            )

        if uidvalidity:
            self.store.set_kv("email:uidvalidity", uidvalidity)
        self.store.set_kv("email:last_uid", str(max_seen))
        return events

    def _wait_idle_sync(self, conn: imaplib.IMAP4_SSL, max_wait: float, stop_flag: list[bool]) -> bool:
        """Enter IMAP IDLE until EXISTS arrives, max_wait elapses, or stop_flag[0] becomes True."""
        caps = tuple(c.upper() for c in getattr(conn, "capabilities", ()))
        if "IDLE" not in caps:
            return False

        tag = conn._new_tag()  # type: ignore[attr-defined]
        conn.send(tag + b" IDLE\r\n")
        resp = conn.readline()
        if not resp.startswith(b"+"):
            return False

        sock = conn.socket()
        elapsed = 0.0
        step = 1.0
        try:
            while elapsed < max_wait and not stop_flag[0]:
                ready, _, _ = select.select([sock], [], [], step)
                elapsed += step
                if ready:
                    line = conn.readline()
                    if not line:
                        raise ConnectionResetError("IMAP connection closed during IDLE")
                    upper = line.upper()
                    if b"EXISTS" in upper or b"RECENT" in upper:
                        break
        finally:
            try:
                conn.send(b"DONE\r\n")
                while True:
                    line = conn.readline()
                    if not line or line.startswith(tag):
                        break
            except Exception:
                pass
        return True

    async def run(self, emit: EmitFn, stop_event: asyncio.Event) -> None:
        if not self.cfg.enabled:
            return
        log.info("EmailSensor started (host=%s folder=%s idle=%s)", self.cfg.host, self.cfg.folder, self.cfg.use_idle)
        backoff = 5.0
        stop_flag = [False]

        async def _watch_stop() -> None:
            await stop_event.wait()
            stop_flag[0] = True

        watcher = asyncio.create_task(_watch_stop(), name="email-stop-watcher")
        try:
            while not stop_event.is_set():
                conn: imaplib.IMAP4_SSL | None = None
                try:
                    conn, uidvalidity = await asyncio.to_thread(self._connect_and_select)
                    backoff = 5.0
                    while not stop_event.is_set():
                        events = await asyncio.to_thread(self._fetch_new_events_sync, conn, uidvalidity)
                        for ev in events:
                            await emit(ev)

                        if self.cfg.use_idle:
                            used_idle = await asyncio.to_thread(
                                self._wait_idle_sync,
                                conn,
                                self.cfg.idle_refresh_seconds,
                                stop_flag,
                            )
                            if used_idle:
                                continue

                        # Polling fallback (or IDLE not supported)
                        try:
                            await asyncio.wait_for(stop_event.wait(), timeout=self.cfg.poll_interval_seconds)
                        except asyncio.TimeoutError:
                            await asyncio.to_thread(conn.noop)
                except Exception as exc:
                    log.warning("EmailSensor reconnect in %.0fs: %s", backoff, exc)
                    try:
                        await asyncio.wait_for(stop_event.wait(), timeout=backoff)
                    except asyncio.TimeoutError:
                        pass
                    backoff = min(backoff * 2.0, 120.0)
                finally:
                    if conn is not None:
                        try:
                            conn.logout()
                        except Exception:
                            pass
        finally:
            watcher.cancel()
            try:
                await watcher
            except asyncio.CancelledError:
                pass
