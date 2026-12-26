"""TOML configuration loader and defaults for agy-pulse."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import os
from pathlib import Path
import tempfile
import tomllib
from typing import Any


def default_home_dir() -> Path:
    raw = os.environ.get("AGY_PULSE_HOME")
    if raw:
        return Path(raw).expanduser().resolve()
    return (Path.home() / ".agy-pulse").resolve()


SUPPORTED_BACKENDS: tuple[str, ...] = ("agy", "claude", "codex", "openrouter")
_STOCK_BINARIES: frozenset[str] = frozenset(SUPPORTED_BACKENDS)
DEFAULT_AGY_MAIN_MODEL = "gemini-4-hydrogen-medium"
DEFAULT_AGY_TRIAGE_MODEL = "gemini-4-hydrogen-low"
DEFAULT_CLAUDE_MAIN_MODEL = "sonnet"
DEFAULT_CLAUDE_TRIAGE_MODEL = "haiku"
DEFAULT_OPENROUTER_MODEL = "deepseek/deepseek-v4.1-flash-1214"
DEFAULT_OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_OPENROUTER_API_KEY_ENV = "OPENROUTER_API_KEY"


@dataclass
class AgyPipeConfig:
    backend: str = "agy"  # agy | claude | codex | openrouter
    main_backend: str = ""  # optional per-lane override
    triage_backend: str = ""  # optional per-lane override
    binary: str = "agy"
    main_binary: str = ""
    triage_binary: str = ""
    main_model: str = DEFAULT_AGY_MAIN_MODEL
    triage_model: str = DEFAULT_AGY_TRIAGE_MODEL
    triage_enabled: bool = True
    mode: str = "auto"  # accept-edits | auto | plan
    sandbox: bool = False  # False by default so skills (himalaya, calendar) can reach network; PreToolUse/approval gates safety
    use_shared_server: bool = False  # True -> pass --server; False -> pass --no-server for isolated stability (agy only)
    claude_effort: str = ""  # optional: low | medium | high | xhigh | max
    codex_effort: str = ""  # optional: low | medium | high
    openrouter_base_url: str = DEFAULT_OPENROUTER_BASE_URL
    openrouter_api_key_env: str = DEFAULT_OPENROUTER_API_KEY_ENV
    turn_timeout_seconds: float = 600.0
    triage_timeout_seconds: float = 60.0
    rollover_input_tokens: int = 120_000
    rollover_max_turns: int = 60
    triage_max_turns: int = 30
    extra_dirs: list[str] = field(default_factory=list)
    extra_args: list[str] = field(default_factory=list)

    def resolved_backend(self, lane: str = "main") -> str:
        raw = (self.triage_backend if lane == "triage" else self.main_backend) or self.backend or "agy"
        norm = raw.strip().lower()
        if norm not in SUPPORTED_BACKENDS:
            raise ValueError(f"Unsupported backend {raw!r}; expected one of {SUPPORTED_BACKENDS}")
        return norm

    def resolved_binary(self, lane: str = "main", backend_override: str | None = None) -> str:
        backend = (backend_override or self.resolved_backend(lane)).strip().lower()
        lane_bin = (self.triage_binary if lane == "triage" else self.main_binary).strip()
        if lane_bin:
            return lane_bin
        base_bin = (self.binary or "").strip()
        if base_bin and (base_bin not in _STOCK_BINARIES or base_bin == backend):
            return base_bin
        if backend == "openrouter":
            # OpenRouter has no CLI of its own: it runs on the Codex app-server harness.
            return "codex"
        return backend

    def openrouter_api_key(self) -> str:
        return os.environ.get(self.openrouter_api_key_env, "").strip()

    def resolved_model(self, lane: str = "main", backend_override: str | None = None) -> str:
        backend = (backend_override or self.resolved_backend(lane)).strip().lower()
        raw = (self.triage_model if lane == "triage" else self.main_model).strip()
        if backend == "agy":
            return raw or (DEFAULT_AGY_TRIAGE_MODEL if lane == "triage" else DEFAULT_AGY_MAIN_MODEL)
        # If the user switched backend without changing the stock agy default models, fall back cleanly.
        if backend == "claude":
            if not raw or raw in (DEFAULT_AGY_MAIN_MODEL, DEFAULT_AGY_TRIAGE_MODEL):
                return DEFAULT_CLAUDE_TRIAGE_MODEL if lane == "triage" else DEFAULT_CLAUDE_MAIN_MODEL
            return raw
        if backend == "codex":
            if not raw or raw in (DEFAULT_AGY_MAIN_MODEL, DEFAULT_AGY_TRIAGE_MODEL):
                return ""
            return raw
        if backend == "openrouter":
            if not raw or raw in (
                DEFAULT_AGY_MAIN_MODEL,
                DEFAULT_AGY_TRIAGE_MODEL,
                DEFAULT_CLAUDE_MAIN_MODEL,
                DEFAULT_CLAUDE_TRIAGE_MODEL,
            ):
                return DEFAULT_OPENROUTER_MODEL
            return raw
        return raw


@dataclass
class PolicyConfig:
    mode: str = "hybrid"  # hybrid | strict | autonomous
    approval_timeout_seconds: float = 240.0
    hook_timeout_seconds: int = 300
    allow_read_commands: list[str] = field(
        default_factory=lambda: [
            r"^himalaya\s+(account\s+list|folder\s+list|envelope\s+(list|get)|message\s+read)\b",
            r"^agy-pulse\s+(status|schedule\s+list)\b",
            r"^agy-pulse\s+android\s+(devices|status|notifications|capabilities)\b",
            r"^git\s+(status|diff|log|branch|show)\b",
            r"^(ls|pwd|date|whoami|wc|head|tail|stat)\b",
        ]
    )
    allow_trusted_commands: list[str] = field(
        default_factory=lambda: [
            r"^agy-pulse\s+schedule\s+(add|list|pause|resume|delete)\b",
        ]
    )
    allow_android_actions: list[str] = field(default_factory=list)
    allow_untrusted_android_actions: list[str] = field(default_factory=list)
    allow_trusted_android_reads: bool = True
    allow_read_mcp_tools: list[str] = field(default_factory=list)
    allow_write_dirs: list[str] = field(default_factory=list)
    deny_path_patterns: list[str] = field(default_factory=list)


VALID_QUIET_HOURS_MODES = ("digest", "silent")


def normalize_quiet_hours_time(value: str) -> str:
    """Validate and normalize an HH:MM 24-hour clock string."""
    raw = str(value or "").strip()
    parts = raw.split(":")
    if len(parts) != 2 or not parts[0].isdigit() or not parts[1].isdigit():
        raise ValueError(f"Invalid HH:MM time: {value!r}")
    hour = int(parts[0])
    minute = int(parts[1])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"Time out of range (00:00-23:59): {value!r}")
    return f"{hour:02d}:{minute:02d}"


def normalize_quiet_hours_mode(value: str) -> str:
    """Validate and normalize quiet hours delivery mode ('digest' or 'silent')."""
    mode = str(value or "").strip().lower()
    if mode not in VALID_QUIET_HOURS_MODES:
        raise ValueError(f"Unsupported quiet_hours_mode: {value!r} (expected one of {', '.join(VALID_QUIET_HOURS_MODES)})")
    return mode


@dataclass
class RouterConfig:
    timezone: str = "Asia/Seoul"
    batch_window_seconds: float = 3.0
    dedupe_ttl_seconds: float = 300.0
    cooldown_seconds: float = 30.0
    quiet_hours_start: str = "23:00"  # HH:MM, empty to disable
    quiet_hours_end: str = "07:30"
    quiet_hours_enabled: bool = False
    quiet_hours_mode: str = "digest"  # digest | silent
    send_typing_action: bool = True


@dataclass
class TelegramConfig:
    enabled: bool = True
    token_env: str = "TELEGRAM_BOT_TOKEN"
    chat_id: str = ""
    allowed_users: list[str] = field(default_factory=list)
    poll_timeout_seconds: int = 30
    max_attachment_mb: int = 20

    def bot_token(self) -> str:
        return os.environ.get(self.token_env, "").strip()


@dataclass
class EmailSensorConfig:
    enabled: bool = False
    host: str = ""
    port: int = 993
    username: str = ""
    password_env: str = "PULSE_EMAIL_PASSWORD"
    folder: str = "INBOX"
    use_idle: bool = True
    poll_interval_seconds: float = 60.0
    idle_refresh_seconds: float = 900.0
    vip_senders: list[str] = field(default_factory=list)
    ignore_senders: list[str] = field(default_factory=lambda: ["*noreply*", "*no-reply*", "*mailer-daemon*"])
    max_body_chars: int = 2500

    def password(self) -> str:
        return os.environ.get(self.password_env, "").strip()


@dataclass
class CalendarSourceConfig:
    name: str
    kind: str = "caldav"  # caldav | ics_url | ics_file
    url: str = ""
    path: str = ""
    username: str = ""
    password_env: str = "PULSE_CALDAV_PASSWORD"

    def password(self) -> str:
        return os.environ.get(self.password_env, "").strip()


@dataclass
class CalendarSensorConfig:
    enabled: bool = False
    poll_interval_seconds: float = 180.0
    lookahead_hours: int = 24
    remind_minutes: list[int] = field(default_factory=lambda: [60, 15])
    notify_changes: bool = True
    sources: list[CalendarSourceConfig] = field(default_factory=list)


@dataclass
class WebhookRouteConfig:
    name: str
    secret_env: str = ""
    signature_header: str = "X-Hub-Signature-256"
    token_header: str = "Authorization"
    trust: str = "untrusted"  # trusted | untrusted
    bypass_triage: bool = False
    priority: str = "normal"  # low | normal | high | critical

    def secret(self) -> str:
        if not self.secret_env:
            return ""
        return os.environ.get(self.secret_env, "").strip()


@dataclass
class WebhookSensorConfig:
    enabled: bool = False
    host: str = "127.0.0.1"
    port: int = 8765
    max_body_bytes: int = 262_144  # 256 KB
    default_secret_env: str = "PULSE_WEBHOOK_SECRET"
    require_auth: bool = True
    routes: dict[str, WebhookRouteConfig] = field(default_factory=dict)

    def default_secret(self) -> str:
        return os.environ.get(self.default_secret_env, "").strip()


@dataclass
class ScheduleSensorConfig:
    enabled: bool = True
    poll_interval_seconds: float = 5.0


@dataclass
class AndroidSensorConfig:
    enabled: bool = False
    host: str = "127.0.0.1"
    port: int = 8766
    token_env: str = "PULSE_ANDROID_TOKEN"
    require_auth: bool = True
    max_frame_bytes: int = 12_582_912  # 12 MB (supports base64 attachments up to ~8 MB)
    max_attachment_mb: int = 8
    chat_enabled: bool = True
    push_proactive_to_android: bool = True
    mirror_chat_to_telegram: bool = False
    heartbeat_interval_seconds: float = 30.0
    command_timeout_seconds: float = 20.0
    default_device: str = ""
    trust: str = "untrusted"  # untrusted | trusted
    bypass_triage: bool = False
    allow_packages: list[str] = field(default_factory=list)
    ignore_packages: list[str] = field(
        default_factory=lambda: [
            "android",
            "com.android.systemui",
            "com.samsung.android.incallui",
            "com.google.android.gms",
        ]
    )
    vip_packages: list[str] = field(default_factory=list)
    ignore_ongoing: bool = True
    ignore_group_summary: bool = True
    notify_removed: bool = False

    def token(self) -> str:
        return os.environ.get(self.token_env, "").strip()


@dataclass
class PulseConfig:
    home_dir: Path = field(default_factory=default_home_dir)
    workspace_dir: Path | None = None
    agy: AgyPipeConfig = field(default_factory=AgyPipeConfig)
    policy: PolicyConfig = field(default_factory=PolicyConfig)
    router: RouterConfig = field(default_factory=RouterConfig)
    telegram: TelegramConfig = field(default_factory=TelegramConfig)
    email: EmailSensorConfig = field(default_factory=EmailSensorConfig)
    calendar: CalendarSensorConfig = field(default_factory=CalendarSensorConfig)
    webhook: WebhookSensorConfig = field(default_factory=WebhookSensorConfig)
    schedule: ScheduleSensorConfig = field(default_factory=ScheduleSensorConfig)
    android: AndroidSensorConfig = field(default_factory=AndroidSensorConfig)

    @property
    def resolved_workspace(self) -> Path:
        if self.workspace_dir is not None:
            return self.workspace_dir.expanduser().resolve()
        return (self.home_dir / "workspace").resolve()

    @property
    def db_path(self) -> Path:
        return (self.home_dir / "pulse.db").resolve()

    @property
    def socket_path(self) -> Path:
        preferred = (self.home_dir / "run" / "hook.sock").resolve()
        # macOS AF_UNIX sun_path max is 104 bytes; fall back to a short user-scoped socket path when needed.
        if len(str(preferred).encode("utf-8")) <= 96:
            return preferred
        digest = hashlib.sha256(str(self.home_dir).encode("utf-8")).hexdigest()[:10]
        uid = os.getuid() if hasattr(os, "getuid") else 0
        return Path(tempfile.gettempdir()) / f"agyp-{uid}-{digest}.sock"

    @property
    def android_socket_path(self) -> Path:
        preferred = (self.home_dir / "run" / "android.sock").resolve()
        if len(str(preferred).encode("utf-8")) <= 96:
            return preferred
        digest = hashlib.sha256(str(self.home_dir).encode("utf-8")).hexdigest()[:10]
        uid = os.getuid() if hasattr(os, "getuid") else 0
        return Path(tempfile.gettempdir()) / f"agyp-and-{uid}-{digest}.sock"

    @property
    def lock_path(self) -> Path:
        return (self.home_dir / "pulse.lock").resolve()

    @property
    def logs_dir(self) -> Path:
        return (self.home_dir / "logs").resolve()

    @property
    def runtime_settings_path(self) -> Path:
        return (self.home_dir / "run" / "agy_settings.json").resolve()

    def claude_settings_path(self, lane: str = "main") -> Path:
        safe = "triage" if lane == "triage" else "main"
        return (self.home_dir / "run" / f"claude_{safe}_settings.json").resolve()

    def conv_kv_key(self, backend: str | None = None, lane: str = "main") -> str:
        be = (backend or self.agy.resolved_backend(lane)).strip().lower()
        return f"{be}:{lane}:conversation_id"


def _merge_dataclass(obj: Any, data: dict[str, Any]) -> None:
    for key, value in data.items():
        if hasattr(obj, key):
            setattr(obj, key, value)


def load_config(config_path: Path | None = None, home_dir: Path | None = None) -> PulseConfig:
    home = (home_dir or default_home_dir()).expanduser().resolve()
    cfg = PulseConfig(home_dir=home)
    path = config_path or (home / "config.toml")
    if not path.is_file():
        return cfg

    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    if "workspace_dir" in raw and raw["workspace_dir"]:
        cfg.workspace_dir = Path(str(raw["workspace_dir"])).expanduser().resolve()

    if isinstance(raw.get("agent"), dict):
        _merge_dataclass(cfg.agy, raw["agent"])
    if isinstance(raw.get("agy"), dict):
        _merge_dataclass(cfg.agy, raw["agy"])
    if isinstance(raw.get("policy"), dict):
        _merge_dataclass(cfg.policy, raw["policy"])
    if isinstance(raw.get("router"), dict):
        _merge_dataclass(cfg.router, raw["router"])
    if isinstance(raw.get("telegram"), dict):
        tg = dict(raw["telegram"])
        if "chat_id" in tg:
            tg["chat_id"] = str(tg["chat_id"])
        if "allowed_users" in tg:
            tg["allowed_users"] = [str(x) for x in tg["allowed_users"]]
        _merge_dataclass(cfg.telegram, tg)
    if isinstance(raw.get("email"), dict):
        _merge_dataclass(cfg.email, raw["email"])
    if isinstance(raw.get("calendar"), dict):
        cal_raw = dict(raw["calendar"])
        sources_raw = cal_raw.pop("sources", {})
        _merge_dataclass(cfg.calendar, cal_raw)
        if isinstance(sources_raw, dict):
            for name, src in sources_raw.items():
                if isinstance(src, dict):
                    s = CalendarSourceConfig(name=str(name))
                    _merge_dataclass(s, src)
                    cfg.calendar.sources.append(s)
    if isinstance(raw.get("webhook"), dict):
        wh_raw = dict(raw["webhook"])
        routes_raw = wh_raw.pop("routes", {})
        _merge_dataclass(cfg.webhook, wh_raw)
        if isinstance(routes_raw, dict):
            for name, rdata in routes_raw.items():
                if isinstance(rdata, dict):
                    r = WebhookRouteConfig(name=str(name))
                    _merge_dataclass(r, rdata)
                    cfg.webhook.routes[str(name)] = r
    if isinstance(raw.get("schedule"), dict):
        _merge_dataclass(cfg.schedule, raw["schedule"])
    if isinstance(raw.get("android"), dict):
        _merge_dataclass(cfg.android, raw["android"])

    return cfg


EXAMPLE_CONFIG_TOML = """# agy-pulse 설정 파일 (~/.agy-pulse/config.toml)
# 시크릿(토큰/비밀번호)은 이 파일에 적지 말고 ~/.agy-pulse/.env (chmod 600)에 두세요.

# workspace_dir = "~/.agy-pulse/workspace"

[agy]
backend = "agy"                 # agy | claude | codex | openrouter (또는 [agent] 섹션도 동일 지원)
# main_backend = "claude"       # 메인 파이프만 별도 백엔드 지정 가능 (혼합 운영)
# triage_backend = "agy"        # 트리아지 파이프만 별도 백엔드 지정 가능
binary = "agy"                  # 커스텀 바이너리 경로가 필요할 때만 수정
main_model = "gemini-4-hydrogen-medium"   # claude 예: "sonnet" / codex 예: "" (계정 기본) 또는 "gpt-5.4" / openrouter 예: "deepseek/deepseek-v4.1-flash-1214"
triage_model = "gemini-4-hydrogen-low"    # claude 예: "haiku"  / codex 예: "" / openrouter 예: "deepseek/deepseek-v4.1-flash-1214"
triage_enabled = true
mode = "auto"                   # auto | accept-edits | plan
sandbox = false                 # true 시 네트워크 CLI(himalaya/calendar 등)가 차단될 수 있음
use_shared_server = false       # true 시 `agy server start` 공유 서버에 붙음 (agy 전용)
# claude_effort = ""            # claude 전용: low | medium | high | xhigh | max
# codex_effort = ""             # codex 전용: low | medium | high
# openrouter_base_url = "https://openrouter.ai/api/v1"   # openrouter 전용 (Codex app-server 하네스 사용)
# openrouter_api_key_env = "OPENROUTER_API_KEY"          # openrouter 전용: 키는 ~/.agy-pulse/.env에 저장
turn_timeout_seconds = 600.0
triage_timeout_seconds = 60.0
rollover_input_tokens = 120000  # 이 토큰을 넘으면 memory 정리 후 새 세션으로 롤오버
rollover_max_turns = 60
triage_max_turns = 30
extra_dirs = []                 # 예: ["~/vault"]

[policy]
mode = "hybrid"                 # hybrid | strict | autonomous
approval_timeout_seconds = 240.0
hook_timeout_seconds = 300
allow_read_mcp_tools = []       # 예: ["paseo/list_agents", "paseo/get_agent_status"]
allow_write_dirs = []           # 신뢰 턴에서 승인 없이 파일 쓰기를 허용할 디렉토리 (예: ["~", "~/vault"]; 민감 경로·훅 파일은 항상 차단)
allow_android_actions = []      # 신뢰 턴에서 승인 없이 실행할 안드로이드 행동 (예: ["dismiss", "ui.tap"])
allow_untrusted_android_actions = []  # 비신뢰 알림 턴에서도 승인 없이 실행할 행동 (예: ["dismiss"])
allow_trusted_android_reads = true    # 신뢰 턴에서 screen.capture / ui.tree 자동 허용 (폰 측 스위치로 2차 제어)

[router]
timezone = "Asia/Seoul"
batch_window_seconds = 3.0
dedupe_ttl_seconds = 300.0
cooldown_seconds = 30.0
quiet_hours_enabled = false
quiet_hours_start = "23:00"
quiet_hours_end = "07:30"
quiet_hours_mode = "digest"     # digest (버퍼 보류) | silent (채팅 무음 기록)
send_typing_action = true

[telegram]
enabled = true
token_env = "TELEGRAM_BOT_TOKEN"
chat_id = ""                    # 예: "123456789"
allowed_users = []              # 비어 있으면 모든 수신 메시지 무시! 예: ["123456789"]
poll_timeout_seconds = 30
max_attachment_mb = 20

[email]
enabled = false
host = "imap.gmail.com"
port = 993
username = ""
password_env = "PULSE_EMAIL_PASSWORD"
folder = "INBOX"
use_idle = true                 # IMAP IDLE 실시간 푸시 (미지원 서버는 자동 폴링 폴백)
poll_interval_seconds = 60.0
vip_senders = []
ignore_senders = ["*noreply*", "*no-reply*", "*mailer-daemon*"]

[calendar]
enabled = false
poll_interval_seconds = 180.0
lookahead_hours = 24
remind_minutes = [60, 15]
notify_changes = true

# [calendar.sources.personal]
# kind = "caldav"               # caldav | ics_url | ics_file
# url = "https://caldav.example.com/user/calendar/"
# username = ""
# password_env = "PULSE_CALDAV_PASSWORD"

[webhook]
enabled = false
host = "127.0.0.1"
port = 8765
require_auth = true
default_secret_env = "PULSE_WEBHOOK_SECRET"

# [webhook.routes.github]
# secret_env = "GITHUB_WEBHOOK_SECRET"
# signature_header = "X-Hub-Signature-256"
# trust = "untrusted"
# bypass_triage = false
# priority = "normal"

[schedule]
enabled = true
poll_interval_seconds = 5.0

[android]
enabled = false
host = "127.0.0.1"              # Tailscale/LAN 직결 시 "0.0.0.0" 또는 Tailscale IP(예: "100.x.x.x") 지정
port = 8766
token_env = "PULSE_ANDROID_TOKEN"
require_auth = true
chat_enabled = true
push_proactive_to_android = true
mirror_chat_to_telegram = false
max_attachment_mb = 8
heartbeat_interval_seconds = 30.0
command_timeout_seconds = 20.0
# default_device = ""           # 다중 기기 연결 시 기본 대상 device_id
trust = "untrusted"             # 외부 알림은 프롬프트 인젝션 방어를 위해 untrusted 권장
bypass_triage = false
allow_packages = []             # 비어 있으면 ignore_packages 외 모든 앱 허용
ignore_packages = ["android", "com.android.systemui", "com.samsung.android.incallui", "com.google.android.gms"]
vip_packages = []               # 예: ["com.kakao.talk", "com.Slack"] (높은 우선순위 지정)
ignore_ongoing = true
ignore_group_summary = true
notify_removed = false
"""

EXAMPLE_ENV = """# chmod 600 ~/.agy-pulse/.env
TELEGRAM_BOT_TOKEN=
# PULSE_EMAIL_PASSWORD=
# PULSE_CALDAV_PASSWORD=
# PULSE_WEBHOOK_SECRET=
# PULSE_ANDROID_TOKEN=
# OPENROUTER_API_KEY=
"""
