"""Core domain models for agy-pulse."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any
import uuid


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_now_iso() -> str:
    return utc_now().isoformat()


class TrustLevel(str, Enum):
    TRUSTED = "trusted"
    UNTRUSTED = "untrusted"


class Priority(int, Enum):
    LOW = 10
    NORMAL = 20
    HIGH = 30
    CRITICAL = 40


class TriageAction(str, Enum):
    DROP = "drop"
    DIGEST = "digest"
    NOTIFY = "notify"
    ESCALATE = "escalate"


@dataclass(slots=True)
class Event:
    """Normalized sensor event flowing through the thin router."""

    source: str  # telegram | email | calendar | webhook | schedule | system
    kind: str  # telegram.message | email.received | calendar.upcoming | webhook.<route> | schedule.fired
    title: str
    body: str = ""
    trust: TrustLevel = TrustLevel.UNTRUSTED
    priority: Priority = Priority.NORMAL
    payload: dict[str, Any] = field(default_factory=dict)
    attachments: list[str] = field(default_factory=list)
    reply_chat_id: str | None = None
    reply_to_message_id: int | None = None
    reply_device_id: str | None = None
    reply_client_msg_id: str | None = None
    dedupe_key: str | None = None
    bypass_triage: bool = False
    id: str = field(default_factory=lambda: f"evt_{uuid.uuid4().hex[:12]}")
    created_at: datetime = field(default_factory=utc_now)


@dataclass(slots=True)
class TriageResult:
    action: TriageAction
    summary: str
    urgency: str = "low"  # low | normal | high | critical
    brief: str = ""
    reason: str = ""
    injection_suspected: bool = False


@dataclass(slots=True)
class TurnUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: int = 0
    cache_read_tokens: int = 0
    total_tokens: int = 0

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> TurnUsage:
        if not data:
            return cls()
        return cls(
            input_tokens=int(data.get("input_tokens", 0) or 0),
            output_tokens=int(data.get("output_tokens", 0) or 0),
            thinking_tokens=int(data.get("thinking_tokens", 0) or 0),
            cache_read_tokens=int(data.get("cache_read_tokens", 0) or 0),
            total_tokens=int(data.get("total_tokens", 0) or 0),
        )


@dataclass(slots=True)
class TurnResult:
    conversation_id: str
    status: str
    response: str
    error: str = ""
    duration_seconds: float = 0.0
    num_turns: int = 0
    last_step_input_tokens: int = 0
    usage: TurnUsage = field(default_factory=TurnUsage)
    tools_called: list[str] = field(default_factory=list)


@dataclass(slots=True)
class ActiveTurnContext:
    """Shared context describing the turn currently running in a pipe lane."""

    lane: str  # main | triage
    turn_id: str
    source: str
    kind: str
    trust: TrustLevel
    summary: str
    request_context: str = ""
    latest_commentary: str = ""
    reply_chat_id: str | None = None
    reply_device_id: str | None = None
    started_at: datetime = field(default_factory=utc_now)


@dataclass(slots=True)
class AllowlistRule:
    id: str
    rule_type: str  # android_action | mcp_tool | shell_prefix | shell_compound | file_dir | tool
    pattern: str
    trust_scope: str  # trusted | any
    label: str
    created_by: str = ""
    created_at: str = ""


@dataclass(slots=True)
class ApprovalRequest:
    id: str
    lane: str
    tool_name: str
    tool_args: dict[str, Any]
    summary: str
    reason: str
    turn_source: str
    turn_trust: TrustLevel
    request_reason: str = ""
    cwd: str = ""
    allow_rule_type: str = ""
    allow_rule_pattern: str = ""
    allow_rule_trust_scope: str = ""
    allow_rule_label: str = ""
    saved_rule_id: str = ""
    created_at: datetime = field(default_factory=utc_now)

    @property
    def can_always_allow(self) -> bool:
        return bool(self.allow_rule_type and self.allow_rule_pattern)
