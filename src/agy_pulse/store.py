"""SQLite persistence for cursors, schedules, sessions, digest buffer, and audit log."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import threading
from typing import Any
import uuid

from agy_pulse.types import AllowlistRule


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(slots=True)
class ScheduleJob:
    id: str
    name: str
    kind: str  # once | cron
    expr: str  # ISO timestamp (once) or 5-field cron (cron)
    tz: str
    target: str  # main | notify | digest
    prompt: str
    next_run_at: str
    enabled: bool = True
    max_runs: int | None = None
    run_count: int = 0
    last_run_at: str | None = None
    created_by: str = "user"
    created_at: str = ""


@dataclass(slots=True)
class DigestItem:
    id: int
    source: str
    kind: str
    title: str
    summary: str
    urgency: str
    created_at: str


@dataclass(slots=True)
class AndroidChatRecord:
    seq: int
    message_id: str
    role: str  # user | assistant | proactive | system
    source: str
    kind: str
    title: str
    text: str
    device_id: str | None = None
    client_msg_id: str | None = None
    reply_to_client_msg_id: str | None = None
    is_proactive: bool = False
    silent: bool = False
    created_at_ms: int = 0


class PulseStore:
    """Thread-safe SQLite store (WAL mode) for lightweight daemon state."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        try:
            os.chmod(db_path, 0o600)
        except OSError:
            pass
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock, self._conn:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS kv (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS schedules (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    expr TEXT NOT NULL,
                    tz TEXT NOT NULL,
                    target TEXT NOT NULL,
                    prompt TEXT NOT NULL,
                    next_run_at TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    max_runs INTEGER,
                    run_count INTEGER NOT NULL DEFAULT 0,
                    last_run_at TEXT,
                    created_by TEXT NOT NULL DEFAULT 'user',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_schedules_due
                    ON schedules(enabled, next_run_at);

                CREATE TABLE IF NOT EXISTS digest_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    title TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    urgency TEXT NOT NULL DEFAULT 'low',
                    flushed INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_digest_unflushed
                    ON digest_items(flushed, id);

                CREATE TABLE IF NOT EXISTS seen_keys (
                    namespace TEXT NOT NULL,
                    item_key TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (namespace, item_key)
                );

                CREATE TABLE IF NOT EXISTS audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts TEXT NOT NULL,
                    category TEXT NOT NULL,
                    source TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    details_json TEXT NOT NULL DEFAULT '{}'
                );
                CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_log(ts);

                CREATE TABLE IF NOT EXISTS android_chat_messages (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    message_id TEXT NOT NULL UNIQUE,
                    client_msg_id TEXT,
                    device_id TEXT,
                    role TEXT NOT NULL,
                    source TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    text TEXT NOT NULL,
                    reply_to_client_msg_id TEXT,
                    is_proactive INTEGER NOT NULL DEFAULT 0,
                    silent INTEGER NOT NULL DEFAULT 0,
                    created_at_ms INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_android_chat_seq ON android_chat_messages(seq);

                CREATE TABLE IF NOT EXISTS tool_allowlist (
                    id TEXT PRIMARY KEY,
                    rule_type TEXT NOT NULL,
                    pattern TEXT NOT NULL,
                    trust_scope TEXT NOT NULL DEFAULT 'trusted',
                    label TEXT NOT NULL DEFAULT '',
                    created_by TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    UNIQUE(rule_type, pattern)
                );
                CREATE INDEX IF NOT EXISTS idx_tool_allowlist_lookup
                    ON tool_allowlist(rule_type, pattern);
                """
            )
            # Safe schema migration for existing DBs created before `silent` column existed
            cols = {
                str(row["name"])
                for row in self._conn.execute("PRAGMA table_info(android_chat_messages)").fetchall()
            }
            if "silent" not in cols:
                self._conn.execute(
                    "ALTER TABLE android_chat_messages ADD COLUMN silent INTEGER NOT NULL DEFAULT 0"
                )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # --- KV ---
    def get_kv(self, key: str, default: str | None = None) -> str | None:
        with self._lock:
            row = self._conn.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
            return str(row["value"]) if row else default

    def set_kv(self, key: str, value: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO kv(key, value, updated_at) VALUES(?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                """,
                (key, value, _now_iso()),
            )

    def delete_kv(self, key: str) -> None:
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM kv WHERE key = ?", (key,))

    # --- Seen Keys (Calendar reminders, webhook IDs, etc.) ---
    def is_seen(self, namespace: str, item_key: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM seen_keys WHERE namespace = ? AND item_key = ?",
                (namespace, item_key),
            ).fetchone()
            return row is not None

    def mark_seen(self, namespace: str, item_key: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR IGNORE INTO seen_keys(namespace, item_key, created_at) VALUES(?, ?, ?)",
                (namespace, item_key, _now_iso()),
            )

    # --- Digest buffer ---
    def add_digest_item(self, source: str, kind: str, title: str, summary: str, urgency: str = "low") -> int:
        with self._lock, self._conn:
            cur = self._conn.execute(
                """
                INSERT INTO digest_items(source, kind, title, summary, urgency, flushed, created_at)
                VALUES(?, ?, ?, ?, ?, 0, ?)
                """,
                (source, kind, title, summary, urgency, _now_iso()),
            )
            return int(cur.lastrowid or 0)

    def pop_digest_items(self, limit: int = 50) -> list[DigestItem]:
        with self._lock, self._conn:
            rows = self._conn.execute(
                """
                SELECT id, source, kind, title, summary, urgency, created_at
                FROM digest_items
                WHERE flushed = 0
                ORDER BY id ASC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            items = [
                DigestItem(
                    id=int(r["id"]),
                    source=str(r["source"]),
                    kind=str(r["kind"]),
                    title=str(r["title"]),
                    summary=str(r["summary"]),
                    urgency=str(r["urgency"]),
                    created_at=str(r["created_at"]),
                )
                for r in rows
            ]
            if items:
                ids = [item.id for item in items]
                placeholders = ",".join("?" for _ in ids)
                self._conn.execute(f"UPDATE digest_items SET flushed = 1 WHERE id IN ({placeholders})", ids)
            return items

    def count_unflushed_digest(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS c FROM digest_items WHERE flushed = 0").fetchone()
            return int(row["c"]) if row else 0

    # --- Schedules ---
    def add_schedule(
        self,
        *,
        name: str,
        kind: str,
        expr: str,
        tz: str,
        target: str,
        prompt: str,
        next_run_at: str,
        max_runs: int | None = None,
        created_by: str = "user",
    ) -> ScheduleJob:
        job_id = f"sch_{uuid.uuid4().hex[:8]}"
        now = _now_iso()
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO schedules(
                    id, name, kind, expr, tz, target, prompt, next_run_at,
                    enabled, max_runs, run_count, last_run_at, created_by, created_at
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, 1, ?, 0, NULL, ?, ?)
                """,
                (job_id, name, kind, expr, tz, target, prompt, next_run_at, max_runs, created_by, now),
            )
        return ScheduleJob(
            id=job_id,
            name=name,
            kind=kind,
            expr=expr,
            tz=tz,
            target=target,
            prompt=prompt,
            next_run_at=next_run_at,
            enabled=True,
            max_runs=max_runs,
            run_count=0,
            last_run_at=None,
            created_by=created_by,
            created_at=now,
        )

    def _row_to_job(self, r: sqlite3.Row) -> ScheduleJob:
        return ScheduleJob(
            id=str(r["id"]),
            name=str(r["name"]),
            kind=str(r["kind"]),
            expr=str(r["expr"]),
            tz=str(r["tz"]),
            target=str(r["target"]),
            prompt=str(r["prompt"]),
            next_run_at=str(r["next_run_at"]),
            enabled=bool(r["enabled"]),
            max_runs=int(r["max_runs"]) if r["max_runs"] is not None else None,
            run_count=int(r["run_count"]),
            last_run_at=str(r["last_run_at"]) if r["last_run_at"] else None,
            created_by=str(r["created_by"]),
            created_at=str(r["created_at"]),
        )

    def list_schedules(self, include_disabled: bool = True) -> list[ScheduleJob]:
        with self._lock:
            sql = "SELECT * FROM schedules"
            if not include_disabled:
                sql += " WHERE enabled = 1"
            sql += " ORDER BY next_run_at ASC"
            return [self._row_to_job(r) for r in self._conn.execute(sql).fetchall()]

    def find_schedule(self, id_prefix: str) -> ScheduleJob | None:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM schedules WHERE id LIKE ? ORDER BY created_at DESC LIMIT 2",
                (f"{id_prefix}%",),
            ).fetchall()
            if len(rows) == 1:
                return self._row_to_job(rows[0])
            return None

    def set_schedule_enabled(self, id_prefix: str, enabled: bool) -> ScheduleJob | None:
        job = self.find_schedule(id_prefix)
        if not job:
            return None
        with self._lock, self._conn:
            self._conn.execute("UPDATE schedules SET enabled = ? WHERE id = ?", (1 if enabled else 0, job.id))
        job.enabled = enabled
        return job

    def delete_schedule(self, id_prefix: str) -> ScheduleJob | None:
        job = self.find_schedule(id_prefix)
        if not job:
            return None
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM schedules WHERE id = ?", (job.id,))
        return job

    def get_due_schedules(self, now_iso: str) -> list[ScheduleJob]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM schedules
                WHERE enabled = 1 AND next_run_at <= ?
                ORDER BY next_run_at ASC
                """,
                (now_iso,),
            ).fetchall()
            return [self._row_to_job(r) for r in rows]

    def advance_schedule(
        self,
        job_id: str,
        *,
        run_count: int,
        last_run_at: str,
        next_run_at: str,
        enabled: bool,
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """
                UPDATE schedules
                SET run_count = ?, last_run_at = ?, next_run_at = ?, enabled = ?
                WHERE id = ?
                """,
                (run_count, last_run_at, next_run_at, 1 if enabled else 0, job_id),
            )

    # --- Android Chat Log (for reconnect sync) ---
    def add_chat_message(
        self,
        *,
        role: str,
        source: str,
        kind: str,
        text: str,
        title: str = "",
        device_id: str | None = None,
        client_msg_id: str | None = None,
        reply_to_client_msg_id: str | None = None,
        is_proactive: bool = False,
        silent: bool = False,
        message_id: str | None = None,
        created_at_ms: int | None = None,
    ) -> AndroidChatRecord:
        mid = message_id or f"smsg_{uuid.uuid4().hex[:12]}"
        ts_ms = int(created_at_ms if created_at_ms is not None else datetime.now(timezone.utc).timestamp() * 1000)
        with self._lock, self._conn:
            cur = self._conn.execute(
                """
                INSERT INTO android_chat_messages(
                    message_id, client_msg_id, device_id, role, source, kind,
                    title, text, reply_to_client_msg_id, is_proactive, silent, created_at_ms
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    mid,
                    client_msg_id,
                    device_id,
                    role,
                    source,
                    kind,
                    title,
                    text,
                    reply_to_client_msg_id,
                    1 if is_proactive else 0,
                    1 if silent else 0,
                    ts_ms,
                ),
            )
            seq = int(cur.lastrowid or 0)
            # Keep history bounded cleanly (latest 2000 rows)
            self._conn.execute(
                """
                DELETE FROM android_chat_messages
                WHERE seq NOT IN (SELECT seq FROM android_chat_messages ORDER BY seq DESC LIMIT 2000)
                """
            )
        return AndroidChatRecord(
            seq=seq,
            message_id=mid,
            role=role,
            source=source,
            kind=kind,
            title=title,
            text=text,
            device_id=device_id,
            client_msg_id=client_msg_id,
            reply_to_client_msg_id=reply_to_client_msg_id,
            is_proactive=is_proactive,
            silent=silent,
            created_at_ms=ts_ms,
        )

    def list_chat_messages_after(
        self,
        after_seq: int,
        *,
        include_proactive: bool = True,
        limit: int = 100,
    ) -> list[AndroidChatRecord]:
        with self._lock:
            if include_proactive:
                rows = self._conn.execute(
                    """
                    SELECT * FROM android_chat_messages
                    WHERE seq > ?
                    ORDER BY seq ASC
                    LIMIT ?
                    """,
                    (after_seq, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT * FROM android_chat_messages
                    WHERE seq > ? AND is_proactive = 0
                    ORDER BY seq ASC
                    LIMIT ?
                    """,
                    (after_seq, limit),
                ).fetchall()
            return [
                AndroidChatRecord(
                    seq=int(r["seq"]),
                    message_id=str(r["message_id"]),
                    role=str(r["role"]),
                    source=str(r["source"]),
                    kind=str(r["kind"]),
                    title=str(r["title"]),
                    text=str(r["text"]),
                    device_id=str(r["device_id"]) if r["device_id"] else None,
                    client_msg_id=str(r["client_msg_id"]) if r["client_msg_id"] else None,
                    reply_to_client_msg_id=str(r["reply_to_client_msg_id"]) if r["reply_to_client_msg_id"] else None,
                    is_proactive=bool(r["is_proactive"]),
                    silent=bool(r["silent"]),
                    created_at_ms=int(r["created_at_ms"]),
                )
                for r in rows
            ]

    def latest_chat_seq(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COALESCE(MAX(seq), 0) AS m FROM android_chat_messages").fetchone()
            return int(row["m"]) if row else 0

    # --- Dynamic Tool Allowlist ("Approve & Don't Ask Again") ---
    def _row_to_allowlist_rule(self, r: sqlite3.Row) -> AllowlistRule:
        return AllowlistRule(
            id=str(r["id"]),
            rule_type=str(r["rule_type"]),
            pattern=str(r["pattern"]),
            trust_scope=str(r["trust_scope"]),
            label=str(r["label"]),
            created_by=str(r["created_by"]),
            created_at=str(r["created_at"]),
        )

    def add_allowlist_rule(
        self,
        *,
        rule_type: str,
        pattern: str,
        trust_scope: str,
        label: str,
        created_by: str = "",
    ) -> AllowlistRule:
        scope = "any" if trust_scope == "any" else "trusted"
        now = _now_iso()
        with self._lock, self._conn:
            existing = self._conn.execute(
                "SELECT * FROM tool_allowlist WHERE rule_type = ? AND pattern = ?",
                (rule_type, pattern),
            ).fetchone()
            if existing is not None:
                merged_scope = "any" if (str(existing["trust_scope"]) == "any" or scope == "any") else "trusted"
                merged_label = label or str(existing["label"])
                self._conn.execute(
                    """
                    UPDATE tool_allowlist
                    SET trust_scope = ?, label = ?, created_by = ?, created_at = ?
                    WHERE id = ?
                    """,
                    (merged_scope, merged_label, created_by or str(existing["created_by"]), now, str(existing["id"])),
                )
                return AllowlistRule(
                    id=str(existing["id"]),
                    rule_type=rule_type,
                    pattern=pattern,
                    trust_scope=merged_scope,
                    label=merged_label,
                    created_by=created_by or str(existing["created_by"]),
                    created_at=now,
                )

            rule_id = f"alw_{uuid.uuid4().hex[:8]}"
            self._conn.execute(
                """
                INSERT INTO tool_allowlist(id, rule_type, pattern, trust_scope, label, created_by, created_at)
                VALUES(?, ?, ?, ?, ?, ?, ?)
                """,
                (rule_id, rule_type, pattern, scope, label, created_by, now),
            )
            return AllowlistRule(
                id=rule_id,
                rule_type=rule_type,
                pattern=pattern,
                trust_scope=scope,
                label=label,
                created_by=created_by,
                created_at=now,
            )

    def list_allowlist_rules(self) -> list[AllowlistRule]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM tool_allowlist ORDER BY created_at DESC, id ASC"
            ).fetchall()
            return [self._row_to_allowlist_rule(r) for r in rows]

    def find_allowlist_rule(self, id_prefix: str) -> AllowlistRule | None:
        prefix = id_prefix.strip()
        if not prefix:
            return None
        with self._lock:
            exact = self._conn.execute(
                "SELECT * FROM tool_allowlist WHERE id = ?",
                (prefix,),
            ).fetchone()
            if exact is not None:
                return self._row_to_allowlist_rule(exact)
            rows = self._conn.execute(
                "SELECT * FROM tool_allowlist WHERE id LIKE ? ORDER BY created_at DESC LIMIT 2",
                (f"{prefix}%",),
            ).fetchall()
            if len(rows) == 1:
                return self._row_to_allowlist_rule(rows[0])
            return None

    def delete_allowlist_rule(self, id_prefix: str) -> AllowlistRule | None:
        rule = self.find_allowlist_rule(id_prefix)
        if rule is None:
            return None
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM tool_allowlist WHERE id = ?", (rule.id,))
        return rule

    def clear_allowlist_rules(self) -> int:
        with self._lock, self._conn:
            cur = self._conn.execute("DELETE FROM tool_allowlist")
            return int(cur.rowcount or 0)

    # --- Audit ---
    def audit(self, category: str, source: str, summary: str, details: dict[str, Any] | None = None) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO audit_log(ts, category, source, summary, details_json)
                VALUES(?, ?, ?, ?, ?)
                """,
                (_now_iso(), category, source, summary, json.dumps(details or {}, ensure_ascii=False)),
            )

    def recent_audits(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT ts, category, source, summary, details_json FROM audit_log ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                out.append(
                    {
                        "ts": str(r["ts"]),
                        "category": str(r["category"]),
                        "source": str(r["source"]),
                        "summary": str(r["summary"]),
                        "details": json.loads(str(r["details_json"])),
                    }
                )
            return out
