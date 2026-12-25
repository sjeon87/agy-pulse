"""Hybrid PreToolUse policy engine for agy-pulse."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shlex
from typing import TYPE_CHECKING, Any

from agy_pulse.config import PolicyConfig
from agy_pulse.security import (
    SafeCompoundCommand,
    command_touches_sensitive_path,
    has_shell_metacharacters,
    is_sensitive_path,
    is_within_dir,
    parse_safe_compound_command,
    parse_safe_single_command,
    redact_secrets,
    resolve_redirect_path,
)
from agy_pulse.types import ActiveTurnContext, AllowlistRule, TrustLevel

if TYPE_CHECKING:
    from agy_pulse.store import PulseStore

READ_ONLY_TOOLS: frozenset[str] = frozenset(
    {
        # Antigravity (agy)
        "read_file",
        "view_file",
        "list_dir",
        "grep_search",
        "find_by_name",
        "search_web",
        "read_url_content",
        "list_resources",
        "read_resource",
        "manage_task",
        "manage_subagents",
        "command_status",
        "wait",
        "wait_5_seconds",
        "finish",
        "list_permissions",
        "list_plugin_accounts",
        "list_browser_pages",
        "read_browser_page",
        "browser_get_dom",
        "browser_list_network_requests",
        "browser_get_network_request",
        "capture_browser_console_logs",
        # Claude Code
        "Read",
        "Glob",
        "Grep",
        "LS",
        "WebSearch",
        "WebFetch",
        "ToolSearch",
        "TaskList",
        "TaskGet",
        "ListMcpResourcesTool",
        "ReadMcpResourceTool",
        # Codex
        "web_search",
        "view_image",
        "imageView",
    }
)

FILE_WRITE_TOOLS: frozenset[str] = frozenset(
    {
        # Antigravity (agy)
        "write_file",
        "edit_file",
        "write_to_file",
        "replace_file_content",
        "multi_replace_file_content",
        "sed_file",
        "notebook_edit",
        # Claude Code
        "Write",
        "Edit",
        "MultiEdit",
        "NotebookEdit",
        # Codex
        "fileChange",
        "apply_patch",
    }
)

SHELL_TOOLS: frozenset[str] = frozenset(
    {
        "run_command",       # agy
        "Bash",              # claude / codex hooks
        "commandExecution",  # codex app-server
        "shell",             # codex legacy
        "exec_command",      # codex unified exec
    }
)

SUBAGENT_TOOLS: frozenset[str] = frozenset(
    {
        # Antigravity (agy)
        "invoke_subagent",
        "define_subagent",
        "send_message",
        # Claude Code
        "Agent",
        "Task",
        "SendMessage",
        # Codex
        "collabAgentToolCall",
    }
)

_PATH_ARG_KEYS: tuple[str, ...] = (
    "Path",
    "path",
    "AbsolutePath",
    "TargetFile",
    "file_path",
    "notebook_path",
    "directory_path",
    "DirectoryPath",
    "SearchPath",
    "ScriptPath",
    "output_path",
    "grantRoot",
)

_PATH_LIST_KEYS: tuple[str, ...] = (
    "paths",
    "files",
)

_SHELL_WRAPPERS: frozenset[str] = frozenset(
    {"/bin/sh", "/bin/bash", "/bin/zsh", "/usr/bin/env", "sh", "bash", "zsh"}
)


@dataclass(slots=True)
class PolicyDecision:
    action: str  # auto_approve | deny | ask
    reason: str
    summary: str


@dataclass(slots=True)
class AllowlistRuleSpec:
    rule_type: str  # android_action | mcp_tool | shell_prefix | shell_compound | file_dir | tool
    pattern: str
    trust_scope: str  # trusted | any
    label: str


@dataclass(slots=True)
class _RedirectCheckResult:
    status: str  # ok | disallowed | deny
    reason: str = ""
    has_tmp_write: bool = False


def normalize_shell_command(raw: Any) -> str:
    """Unwrap a single non-nested shell wrapper like `/bin/zsh -lc 'cmd'` safely."""
    if isinstance(raw, list):
        parts = [str(x) for x in raw]
        if len(parts) == 3 and parts[0] in _SHELL_WRAPPERS and parts[1] in ("-c", "-lc", "-cl"):
            return parts[2].strip()
        return shlex.join(parts).strip()
    text = str(raw or "").strip()
    if not text:
        return ""
    try:
        tokens = shlex.split(text)
    except ValueError:
        return text
    if len(tokens) == 3 and tokens[0] in _SHELL_WRAPPERS and tokens[1] in ("-c", "-lc", "-cl"):
        return tokens[2].strip()
    return text


def extract_paths(args: dict[str, Any]) -> list[str]:
    paths: list[str] = []
    for key in _PATH_ARG_KEYS:
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            paths.append(val.strip())
    for key in _PATH_LIST_KEYS:
        val = args.get(key)
        if isinstance(val, list):
            for item in val:
                if isinstance(item, str) and item.strip():
                    paths.append(item.strip())
    return paths


def _canonical_mcp_name(tool_name: str, args: dict[str, Any]) -> str:
    if tool_name == "call_mcp_tool":
        return f"{args.get('ServerName', '')}/{args.get('ToolName', '')}"
    if tool_name == "mcpToolCall":
        return f"{args.get('server', '')}/{args.get('tool', '')}"
    if tool_name.startswith("mcp__"):
        parts = tool_name[5:].split("__", 1)
        if len(parts) == 2:
            return f"{parts[0]}/{parts[1]}"
    return tool_name


def _truncate_summary(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "…"


def summarize_tool_call(tool_name: str, args: dict[str, Any]) -> str:
    if tool_name in SHELL_TOOLS:
        cmd = normalize_shell_command(args.get("CommandLine") or args.get("command") or "")
        return f"{tool_name}: {_truncate_summary(cmd, 240)}"
    if tool_name in ("call_mcp_tool", "mcpToolCall") or tool_name.startswith("mcp_"):
        canon = _canonical_mcp_name(tool_name, args)
        payload = args.get("Arguments") or args.get("arguments") or args
        a = _truncate_summary(json.dumps(payload, ensure_ascii=False), 180)
        return f"mcp({canon}): {a}"
    if tool_name in FILE_WRITE_TOOLS or tool_name in ("read_file", "view_file", "Read"):
        ps = extract_paths(args)
        target = ", ".join(ps[:3]) if ps else "?"
        if len(ps) > 3:
            target += f" (+{len(ps) - 3})"
        return f"{tool_name}: {target}"
    compact = _truncate_summary(json.dumps(args, ensure_ascii=False), 220)
    return f"{tool_name}: {compact}"


_GENERIC_TOOL_INTENTS: frozenset[str] = frozenset(
    {
        "run command",
        "run shell command",
        "execute command",
        "execute shell command",
        "shell command",
        "bash",
        "shell",
        "command",
        "tool",
        "run tool",
        "명령 실행",
        "셸 명령 실행",
        "도구 실행",
    }
)

_GENERIC_TURN_SUMMARIES: frozenset[str] = frozenset(
    {
        "telegram 사용자 메시지",
        "안드로이드 채팅",
        "msg",
        "test",
    }
)

_ANDROID_ACTION_HINTS: dict[str, str] = {
    "notification.reply": "안드로이드 알림에 답장 전송",
    "notification.action": "안드로이드 알림 빠른 액션 실행",
    "notification.dismiss": "안드로이드 알림 닫기",
    "notification.open": "안드로이드 알림 열기",
    "screen.capture": "안드로이드 화면 캡쳐",
    "ui.tree": "안드로이드 화면 요소 조회",
    "ui.tap": "안드로이드 화면 탭 조작",
    "ui.swipe": "안드로이드 화면 스와이프 조작",
    "ui.input_text": "안드로이드 입력창 텍스트 입력",
    "device.key": "안드로이드 시스템 키 입력",
    "app.launch": "안드로이드 앱 실행",
}

_COMPARE_STRIP_RE = re.compile(r"[\s`'\".,:;!?()\[\]{}·—\-_/]+")


def _clean_reason_text(raw: Any, limit: int) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    redacted, _ = redact_secrets(text)
    collapsed = re.sub(r"\s+", " ", redacted).strip()
    return _truncate_summary(collapsed, limit)


def _norm_compare(text: str) -> str:
    return _COMPARE_STRIP_RE.sub("", text).lower()


def _clean_commentary_line(raw: str, limit: int = 110) -> str:
    """Extract the most relevant single short sentence from pre-tool agent commentary."""
    text = str(raw or "").strip()
    if not text:
        return ""
    lines: list[str] = []
    in_fence = False
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence or not s:
            continue
        if s.lower() in ("[silent]", "silent", "no_reply", "[no_reply]"):
            continue
        # Strip leading markdown list/quote/heading markers
        s = re.sub(r"^(?:[>#*\-]+|\d+[.)])\s*", "", s).strip()
        if s:
            lines.append(s)
    if not lines:
        return ""
    # Prefer the final line right before the tool call; keep it brief
    candidate = lines[-1]
    return _clean_reason_text(candidate, limit)


def _is_generic_intent(text: str, raw_cmd: str = "") -> bool:
    low = text.strip().lower()
    if not low or len(low) < 2:
        return True
    if low in _GENERIC_TOOL_INTENTS:
        return True
    if raw_cmd and _norm_compare(text) == _norm_compare(raw_cmd):
        return True
    return False


def _extract_explicit_tool_intent(tool_name: str, tool_args: dict[str, Any]) -> str:
    raw_cmd = ""
    if tool_name in SHELL_TOOLS:
        raw_cmd = normalize_shell_command(tool_args.get("CommandLine") or tool_args.get("command") or "")
        keys: tuple[str, ...] = ("toolSummary", "description", "reason", "Description")
    elif tool_name in FILE_WRITE_TOOLS:
        keys = ("reason", "toolSummary", "description", "Description")
    elif tool_name in SUBAGENT_TOOLS:
        keys = ("description", "Description", "Role", "reason")
    elif tool_name == "run_workflow":
        keys = ("Description", "description", "reason")
    else:
        keys = ("reason", "toolSummary", "description", "Description", "message")

    for key in keys:
        val = tool_args.get(key)
        if isinstance(val, str) and val.strip():
            cleaned = _clean_reason_text(val, 110)
            if cleaned and not _is_generic_intent(cleaned, raw_cmd):
                return cleaned
    return ""


def _infer_tool_action_hint(tool_name: str, tool_args: dict[str, Any]) -> str:
    if tool_name in SHELL_TOOLS:
        cmd = normalize_shell_command(tool_args.get("CommandLine") or tool_args.get("command") or "")
        argv = parse_safe_single_command(cmd)
        if argv:
            android_action = _extract_android_action(argv)
            if android_action:
                return _ANDROID_ACTION_HINTS.get(android_action, f"안드로이드 {android_action} 실행")
            idx = 2 if len(argv) >= 3 and Path(argv[0]).name == "uv" and argv[1] == "run" else 0
            prog = Path(argv[idx]).name.lower() if idx < len(argv) else ""
            sub1 = argv[idx + 1].lower() if idx + 1 < len(argv) else ""
            sub2 = argv[idx + 2].lower() if idx + 2 < len(argv) else ""
            if prog == "himalaya" and sub1 == "message":
                if sub2 == "delete":
                    return "이메일 삭제"
                if sub2 == "move":
                    return "이메일 이동"
                if sub2 in ("send", "write", "reply", "forward"):
                    return "이메일 발송/답장"
            if prog == "agy-pulse" and sub1 == "schedule":
                if sub2 == "add":
                    return "예약 작업 등록"
                if sub2 == "delete":
                    return "예약 작업 삭제"
            if prog == "git":
                if sub1 == "commit":
                    return "Git 커밋"
                if sub1 == "push":
                    return "Git 푸시"
        return ""

    if tool_name in FILE_WRITE_TOOLS:
        paths = extract_paths(tool_args)
        verb = "파일 저장" if tool_name in ("write_file", "write_to_file", "Write") else "파일 수정"
        if paths:
            name = Path(paths[0]).name or paths[0]
            extra = f" 외 {len(paths) - 1}개" if len(paths) > 1 else ""
            return _clean_reason_text(f"{name}{extra} {verb}", 80)
        return verb

    if tool_name in ("call_mcp_tool", "mcpToolCall", "mcpElicitation") or tool_name.startswith("mcp_"):
        canon = _canonical_mcp_name(tool_name, tool_args).strip()
        if canon and canon != "/":
            return _clean_reason_text(f"MCP 도구({canon}) 호출", 80)
        return "MCP 도구 호출"

    if tool_name in SUBAGENT_TOOLS:
        return "서브에이전트 작업 위임"

    return ""


def _extract_turn_trigger_context(turn: ActiveTurnContext | None, *, brief: bool) -> str:
    if turn is None:
        return ""
    src = (turn.source or "").strip().lower()
    summary = _clean_reason_text(turn.summary, 80)
    req_ctx = _clean_reason_text(turn.request_context, 100)

    if src in ("telegram", "android_chat"):
        if req_ctx:
            return f"요청: {_truncate_summary(req_ctx, 75)}"
        low_sum = summary.lower()
        if summary and low_sum not in _GENERIC_TURN_SUMMARIES and not low_sum.startswith("안드로이드 채팅 ("):
            return f"요청: {_truncate_summary(summary, 75)}"
        return ""

    if src == "schedule":
        if brief:
            label = summary or req_ctx
            return f"예약: {_truncate_summary(label, 60)}" if label else ""
        if summary and req_ctx and _norm_compare(summary) != _norm_compare(req_ctx):
            return _truncate_summary(f"예약 '{_truncate_summary(summary, 35)}' — {req_ctx}", 120)
        label = summary or req_ctx
        return f"예약: {_truncate_summary(label, 90)}" if label else ""

    if req_ctx:
        if not brief and summary and _norm_compare(summary) not in _norm_compare(req_ctx) and _norm_compare(req_ctx) not in _norm_compare(summary):
            return _truncate_summary(f"{req_ctx} ({_truncate_summary(summary, 40)})", 120)
        return _truncate_summary(req_ctx, 100)

    if summary and summary.lower() not in _GENERIC_TURN_SUMMARIES:
        return _truncate_summary(summary, 90)
    return ""


def build_approval_request_reason(
    *,
    tool_name: str,
    tool_args: dict[str, Any],
    turn: ActiveTurnContext | None = None,
    commentary: str = "",
) -> str:
    """Build a brief, secret-redacted explanation of why the agent is requesting this tool call."""
    tool_intent = _extract_explicit_tool_intent(tool_name, tool_args)
    if not tool_intent:
        tool_intent = _clean_commentary_line(commentary, limit=110)

    action_hint = _infer_tool_action_hint(tool_name, tool_args)
    src = (turn.source if turn else "").strip().lower()
    is_direct_chat = src in ("telegram", "android_chat")

    if tool_intent:
        if is_direct_chat:
            return _clean_reason_text(tool_intent, 180)
        bg = _extract_turn_trigger_context(turn, brief=True)
        if bg:
            ni = _norm_compare(tool_intent)
            nb = _norm_compare(bg)
            if nb and nb in ni:
                return _clean_reason_text(tool_intent, 180)
            if ni and ni in nb:
                return _clean_reason_text(bg, 180)
            return _clean_reason_text(f"{tool_intent} ({bg})", 180)
        return _clean_reason_text(tool_intent, 180)

    trigger = _extract_turn_trigger_context(turn, brief=False)
    if trigger:
        if action_hint:
            na = _norm_compare(action_hint)
            nt = _norm_compare(trigger)
            if na and na not in nt:
                return _clean_reason_text(f"{action_hint} ({trigger})", 180)
        return _clean_reason_text(trigger, 180)

    if action_hint:
        return _clean_reason_text(action_hint, 180)

    return ""


_ANDROID_SUBCMD_TO_CANON: dict[str, str] = {
    "reply": "notification.reply",
    "action": "notification.action",
    "dismiss": "notification.dismiss",
    "open": "notification.open",
}

_TRUSTED_READ_ANDROID_ACTIONS: frozenset[str] = frozenset(
    {
        "screen.capture",
        "ui.tree",
    }
)

_DISALLOWED_SHELL_PREFIX_BINS: frozenset[str] = frozenset(
    {
        "sh",
        "bash",
        "zsh",
        "fish",
        "dash",
        "csh",
        "tcsh",
        "ksh",
        "sudo",
        "su",
        "doas",
        "env",
        "xargs",
        "eval",
        "exec",
        "source",
        ".",
        "command",
        "builtin",
        "nohup",
        "timeout",
        "nice",
        "script",
        "expect",
        "awk",
        "gawk",
        "mawk",
        "nawk",
        "cd",
        "pushd",
        "popd",
        "alias",
        "export",
        "set",
        "unset",
        "trap",
        "declare",
        "typeset",
        "rm",
        "rmdir",
        "dd",
        "mkfs",
        "fdisk",
        "diskutil",
        "chmod",
        "chown",
        "chflags",
        "kill",
        "killall",
        "pkill",
        "curl",
        "wget",
        "nc",
        "ncat",
        "ssh",
        "scp",
        "sftp",
        "rsync",
        "osascript",
        "launchctl",
        "defaults",
        "security",
    }
)

_SCRIPT_RUNNER_BINS: frozenset[str] = frozenset(
    {
        "python",
        "python3",
        "node",
        "deno",
        "bun",
        "ruby",
        "perl",
        "php",
        "swift",
    }
)

_MULTI_SUBCMD_BINS: frozenset[str] = frozenset(
    {
        "himalaya",
        "gh",
        "docker",
        "kubectl",
        "gcloud",
        "aws",
        "az",
        "npm",
        "pnpm",
        "yarn",
        "cargo",
        "agy-pulse",
        "adb",
        "tailscale",
    }
)

_SUBCMD_TOKEN_RE = re.compile(r"\A[a-zA-Z][a-zA-Z0-9:_-]{0,31}\Z")

_FIND_FORBIDDEN_PREDICATES: frozenset[str] = frozenset(
    {
        "-exec",
        "-execdir",
        "-ok",
        "-okdir",
        "-fprint",
        "-fprint0",
        "-fprintf",
        "-fls",
    }
)
_FIND_SAFE_LEADING_OPTS: frozenset[str] = frozenset({"-P", "-E", "-X", "-d", "-s", "-x"})
_GLOB_CHARS: frozenset[str] = frozenset("*?[]")


def _tmp_root() -> Path:
    return Path("/tmp").resolve(strict=False)


def _is_within_tmp_dir(resolved: Path) -> bool:
    """Return True iff resolved is strictly inside /tmp (never /tmp itself)."""
    return _tmp_root() in resolved.parents


def _is_dev_null(resolved: Path) -> bool:
    return resolved == Path("/dev/null").resolve(strict=False)


def _is_safe_find_argv(
    argv: list[str],
    *,
    cwd: Path,
    home_dir: Path,
    extra_deny_patterns: list[str] | tuple[str, ...] = (),
) -> bool:
    """Guard `find` against arbitrary execution/write predicates and unsafe `-delete`."""
    args = argv[1:]
    for tok in args:
        if tok in _FIND_FORBIDDEN_PREDICATES:
            return False

    if "-delete" not in args:
        return True

    # `-delete` is allowed only when symlinks are NOT followed and every explicit
    # search root resolves strictly inside /tmp (e.g. /tmp/digest, never /tmp or ~).
    for tok in args:
        if tok in ("-L", "-H", "-follow", "-f"):
            return False

    idx = 0
    while idx < len(args) and args[idx] in _FIND_SAFE_LEADING_OPTS:
        idx += 1

    roots: list[str] = []
    while idx < len(args):
        tok = args[idx]
        if tok.startswith("-") or tok in ("!", "(", ")", ","):
            break
        roots.append(tok)
        idx += 1

    if not roots:
        return False

    for root in roots:
        if not root.strip() or "\n" in root or "\r" in root or "\x00" in root:
            return False
        if any(ch in _GLOB_CHARS for ch in root):
            return False
        resolved = _resolve_file_path(root, cwd)
        if resolved is None or not _is_within_tmp_dir(resolved):
            return False
        blocked, _ = is_sensitive_path(
            str(resolved),
            home_dir=home_dir,
            cwd=cwd,
            extra_deny_patterns=extra_deny_patterns,
        )
        if blocked:
            return False
    return True


def _is_safe_sed_argv(argv: list[str]) -> bool:
    """Reject in-place file editing flags (`-i`, `--in-place`) for sed/gsed."""
    for tok in argv[1:]:
        if tok == "--":
            break
        if not tok.startswith("-") or tok == "-":
            continue
        if tok == "--in-place" or tok.startswith("--in-place="):
            return False
        if tok.startswith("-i"):
            return False
        if not tok.startswith("--") and "i" in tok[1:]:
            return False
    return True


def _is_safe_segment_argv(
    argv: list[str],
    *,
    cwd: Path,
    home_dir: Path,
    extra_deny_patterns: list[str] | tuple[str, ...] = (),
) -> bool:
    """Verify a parsed command argv does not carry dangerous execution/mutation flags."""
    if not argv or not argv[0].strip() or "\n" in argv[0] or "\r" in argv[0] or "=" in argv[0]:
        return False
    prog = Path(argv[0]).name.lower()
    if prog == "uv" and len(argv) >= 3 and argv[1] == "run":
        return _is_safe_segment_argv(
            argv[2:],
            cwd=cwd,
            home_dir=home_dir,
            extra_deny_patterns=extra_deny_patterns,
        )
    if prog == "find":
        return _is_safe_find_argv(
            argv,
            cwd=cwd,
            home_dir=home_dir,
            extra_deny_patterns=extra_deny_patterns,
        )
    if prog in ("sed", "gsed"):
        return _is_safe_sed_argv(argv)
    return True


def _derive_shell_prefix(argv: list[str]) -> list[str] | None:
    if not argv or not argv[0].strip() or "\n" in argv[0] or "\r" in argv[0] or "=" in argv[0]:
        return None
    prog = Path(argv[0]).name.lower()
    if prog == "uv" and len(argv) >= 3 and argv[1] == "run":
        inner = _derive_shell_prefix(argv[2:])
        if inner is None:
            return None
        return [argv[0], argv[1], *inner]
    if prog in _DISALLOWED_SHELL_PREFIX_BINS:
        return None
    if prog in _SCRIPT_RUNNER_BINS:
        if len(argv) < 2 or not argv[1].strip() or argv[1].startswith("-") or "\n" in argv[1] or "\r" in argv[1]:
            return None
        return [argv[0], argv[1]]
    if prog == "agy-pulse" and len(argv) >= 3 and argv[1] == "android" and argv[2] == "call":
        return None
    prefix = [argv[0]]
    max_sub = 2 if prog in _MULTI_SUBCMD_BINS else 1
    for tok in argv[1 : 1 + max_sub]:
        if _SUBCMD_TOKEN_RE.match(tok):
            prefix.append(tok)
        else:
            break
    return prefix


def _format_short_prefix(prefix: list[str]) -> str:
    if not prefix:
        return ""
    head_name = Path(prefix[0]).name if "/" in prefix[0] else prefix[0]
    if head_name.lower() == "uv" and len(prefix) >= 3 and prefix[1] == "run":
        return f"uv run {_format_short_prefix(prefix[2:])}"
    if head_name.lower() in _SCRIPT_RUNNER_BINS and len(prefix) >= 2:
        script_name = Path(prefix[1]).name if "/" in prefix[1] else prefix[1]
        return f"{head_name} {script_name}"
    if len(prefix) == 1:
        return head_name
    return " ".join([head_name, *prefix[1:]])


def _format_compound_label(prefixes: list[list[str]]) -> str:
    parts = [_format_short_prefix(p) for p in prefixes if p]
    joined = " · ".join(parts)
    return f"복합 셸 ({_truncate_summary(joined, 95)})"


def _resolve_file_path(raw: str, cwd: Path) -> Path | None:
    s = raw.strip()
    if not s:
        return None
    try:
        p = Path(os.path.expandvars(s)).expanduser()
        if not p.is_absolute():
            p = cwd / p
        return p.resolve(strict=False)
    except Exception:
        return None


def _short_dir_label(target_dir: Path, workspace_dir: Path) -> str:
    resolved = target_dir.resolve(strict=False)
    ws = workspace_dir.resolve(strict=False)
    try:
        rel = resolved.relative_to(ws)
        return "workspace" if str(rel) == "." else f"workspace/{rel}"
    except ValueError:
        pass
    user_home = Path.home().resolve(strict=False)
    try:
        rel_home = resolved.relative_to(user_home)
        return "~" if str(rel_home) == "." else f"~/{rel_home}"
    except ValueError:
        return str(resolved)


def _rule_scope_matches(rule_scope: str, trust: TrustLevel) -> bool:
    if rule_scope == "any":
        return True
    return trust == TrustLevel.TRUSTED


def _normalize_android_action_name(name: str) -> str:
    low = name.strip().lower()
    return _ANDROID_SUBCMD_TO_CANON.get(low, low)


def _extract_cli_out_path(argv: list[str]) -> str | None:
    """Extract `--out <path>` / `-o <path>` from parsed CLI argv, if present."""
    for idx, tok in enumerate(argv):
        if tok in ("--out", "-o"):
            if idx + 1 < len(argv):
                return argv[idx + 1]
            return ""
        if tok.startswith("--out="):
            return tok[6:]
        if tok.startswith("-o="):
            return tok[3:]
    return None


def _extract_android_action(argv: list[str]) -> str | None:
    """Return canonical Android action name if argv is a safe `agy-pulse android <action>` invocation."""
    idx = 0
    if len(argv) >= 4 and argv[0] == "uv" and argv[1] == "run":
        idx = 2
    if len(argv) < idx + 3:
        return None
    if argv[idx] != "agy-pulse" or argv[idx + 1] != "android":
        return None
    if "\n" in argv[idx + 2] or "\r" in argv[idx + 2]:
        return None
    sub = argv[idx + 2].strip().lower()
    if sub in _ANDROID_SUBCMD_TO_CANON:
        return _ANDROID_SUBCMD_TO_CANON[sub]
    if sub == "call" and len(argv) >= idx + 4 and not argv[idx + 3].startswith("-"):
        if "\n" in argv[idx + 3] or "\r" in argv[idx + 3]:
            return None
        return _normalize_android_action_name(argv[idx + 3])
    return None


class PolicyEngine:
    """Evaluates PreToolUse tool calls under hybrid/strict/autonomous rules."""

    def __init__(
        self,
        cfg: PolicyConfig,
        *,
        home_dir: Path,
        workspace_dir: Path,
        store: PulseStore | None = None,
    ) -> None:
        self.cfg = cfg
        self.home_dir = home_dir.resolve()
        self.workspace_dir = workspace_dir.resolve()
        self.memory_dir = (self.workspace_dir / "memory").resolve()
        self.store = store
        self._read_cmd_res = [re.compile(p) for p in cfg.allow_read_commands]
        self._trusted_cmd_res = [re.compile(p) for p in cfg.allow_trusted_commands]
        self._allow_android_untrusted = {
            _normalize_android_action_name(a) for a in cfg.allow_untrusted_android_actions if str(a).strip()
        }
        self._allow_android_trusted = self._allow_android_untrusted | {
            _normalize_android_action_name(a) for a in cfg.allow_android_actions if str(a).strip()
        }
        if cfg.allow_trusted_android_reads:
            self._allow_android_trusted |= _TRUSTED_READ_ANDROID_ACTIONS
        root_dir = Path("/").resolve(strict=False)
        self._allow_write_dirs: list[Path] = []
        for raw_dir in cfg.allow_write_dirs:
            resolved_dir = _resolve_file_path(str(raw_dir), self.workspace_dir)
            if resolved_dir is not None and resolved_dir != root_dir and resolved_dir not in self._allow_write_dirs:
                self._allow_write_dirs.append(resolved_dir)
        self._protected_hook_paths: tuple[Path, ...] = (
            (self.workspace_dir / ".agents" / "hooks").resolve(strict=False),
            (self.workspace_dir / ".agents" / "hooks.json").resolve(strict=False),
            (self.workspace_dir / ".claude" / "hooks").resolve(strict=False),
            (self.workspace_dir / ".codex" / "hooks").resolve(strict=False),
            (self.workspace_dir / ".codex" / "hooks.json").resolve(strict=False),
        )

    def _dynamic_rules(self) -> list[AllowlistRule]:
        if self.store is None:
            return []
        return self.store.list_allowlist_rules()

    def derive_allowlist_rule(
        self,
        *,
        tool_name: str,
        tool_args: dict[str, Any],
        trust: TrustLevel,
        cwd: Path | None = None,
    ) -> AllowlistRuleSpec | None:
        """Derive a scoped, safe 'approve & don't ask again' rule for a tool call, or None if unsafe."""
        trust_scope = "any" if trust == TrustLevel.UNTRUSTED else "trusted"
        effective_cwd = (cwd or self.workspace_dir).resolve(strict=False)

        if tool_name in SHELL_TOOLS:
            raw_cmd = tool_args.get("CommandLine") or tool_args.get("command") or ""
            cmd = normalize_shell_command(raw_cmd)
            for candidate in (str(raw_cmd), cmd):
                if not candidate:
                    continue
                blocked, _ = command_touches_sensitive_path(
                    candidate,
                    home_dir=self.home_dir,
                    cwd=effective_cwd,
                    extra_deny_patterns=self.cfg.deny_path_patterns,
                )
                if blocked:
                    return None

            safe_argv = parse_safe_single_command(cmd)
            if safe_argv is not None:
                return self._derive_single_segment_rule(
                    safe_argv,
                    trust_scope=trust_scope,
                    cwd=effective_cwd,
                )

            compound = parse_safe_compound_command(cmd)
            if compound is None:
                return None

            redir_res = self._check_compound_redirects(
                compound,
                trust=trust,
                mode=self.cfg.mode.lower(),
                cwd=effective_cwd,
            )
            if redir_res.status != "ok":
                return None

            if len(compound.segments) == 1:
                return self._derive_single_segment_rule(
                    list(compound.segments[0].argv),
                    trust_scope=trust_scope,
                    cwd=effective_cwd,
                )

            prefixes: list[list[str]] = []
            for seg in compound.segments:
                seg_argv = list(seg.argv)
                if not _is_safe_segment_argv(
                    seg_argv,
                    cwd=effective_cwd,
                    home_dir=self.home_dir,
                    extra_deny_patterns=self.cfg.deny_path_patterns,
                ):
                    return None
                prefix = _derive_shell_prefix(seg_argv)
                if not prefix:
                    return None
                prefixes.append(prefix)

            pattern = json.dumps([shlex.join(p) for p in prefixes], ensure_ascii=False)
            return AllowlistRuleSpec(
                rule_type="shell_compound",
                pattern=pattern,
                trust_scope=trust_scope,
                label=_format_compound_label(prefixes),
            )

        if tool_name in FILE_WRITE_TOOLS:
            raw_paths = extract_paths(tool_args)
            if not raw_paths:
                return None
            resolved_paths: list[Path] = []
            for rp in raw_paths:
                res = _resolve_file_path(rp, effective_cwd)
                if res is None:
                    return None
                resolved_paths.append(res)
            try:
                common_dir = Path(os.path.commonpath([str(p.parent) for p in resolved_paths])).resolve(strict=False)
            except ValueError:
                return None

            user_home = Path.home().resolve(strict=False)
            disallowed_dirs = {
                Path("/").resolve(strict=False),
                user_home,
                user_home.parent,
                self.home_dir,
            }
            if common_dir in disallowed_dirs:
                return None
            blocked, _ = is_sensitive_path(
                str(common_dir),
                home_dir=self.home_dir,
                cwd=effective_cwd,
                extra_deny_patterns=self.cfg.deny_path_patterns,
            )
            if blocked:
                return None
            return AllowlistRuleSpec(
                rule_type="file_dir",
                pattern=str(common_dir),
                trust_scope=trust_scope,
                label=f"파일 쓰기 ({_short_dir_label(common_dir, self.workspace_dir)})",
            )

        if tool_name in ("call_mcp_tool", "mcpToolCall", "mcpElicitation") or tool_name.startswith("mcp_"):
            canonical = _canonical_mcp_name(tool_name, tool_args).strip()
            if not canonical or canonical == "/":
                return None
            return AllowlistRuleSpec(
                rule_type="mcp_tool",
                pattern=canonical,
                trust_scope=trust_scope,
                label=f"MCP {canonical}",
            )

        clean_tool = tool_name.strip()
        if not clean_tool:
            return None
        return AllowlistRuleSpec(
            rule_type="tool",
            pattern=clean_tool,
            trust_scope=trust_scope,
            label=f"도구 {clean_tool}",
        )

    def _match_dynamic_file_dir(
        self,
        paths: list[str],
        *,
        trust: TrustLevel,
        cwd: Path,
    ) -> AllowlistRule | None:
        if not paths:
            return None
        for rule in self._dynamic_rules():
            if rule.rule_type != "file_dir" or not _rule_scope_matches(rule.trust_scope, trust):
                continue
            target_dir = Path(rule.pattern)
            if all(is_within_dir(p, target_dir, cwd=cwd) for p in paths):
                return rule
        return None

    def _match_dynamic_android_action(self, android_action: str, *, trust: TrustLevel) -> AllowlistRule | None:
        for rule in self._dynamic_rules():
            if (
                rule.rule_type == "android_action"
                and rule.pattern == android_action
                and _rule_scope_matches(rule.trust_scope, trust)
            ):
                return rule
        return None

    def _derive_single_segment_rule(
        self,
        safe_argv: list[str],
        *,
        trust_scope: str,
        cwd: Path,
    ) -> AllowlistRuleSpec | None:
        android_action = _extract_android_action(safe_argv)
        if android_action:
            out_path = _extract_cli_out_path(safe_argv)
            if out_path is not None:
                if (
                    not out_path.strip()
                    or "\n" in out_path
                    or "\r" in out_path
                    or not is_within_dir(out_path, self.workspace_dir, cwd=cwd)
                ):
                    return None
            return AllowlistRuleSpec(
                rule_type="android_action",
                pattern=android_action,
                trust_scope=trust_scope,
                label=f"안드로이드 {android_action}",
            )

        if not _is_safe_segment_argv(
            safe_argv,
            cwd=cwd,
            home_dir=self.home_dir,
            extra_deny_patterns=self.cfg.deny_path_patterns,
        ):
            return None

        prefix = _derive_shell_prefix(safe_argv)
        if not prefix:
            return None
        pattern = shlex.join(prefix)
        return AllowlistRuleSpec(
            rule_type="shell_prefix",
            pattern=pattern,
            trust_scope=trust_scope,
            label=f"셸 명령 ({pattern})",
        )

    def _check_compound_redirects(
        self,
        compound: SafeCompoundCommand,
        *,
        trust: TrustLevel,
        mode: str,
        cwd: Path,
    ) -> _RedirectCheckResult:
        has_tmp_write = False
        for seg in compound.segments:
            for redir in seg.redirects:
                if redir.op == ">&":
                    continue
                resolved = resolve_redirect_path(redir, cwd=cwd)
                if resolved is None:
                    return _RedirectCheckResult("disallowed", f"리다이렉션 경로 해석 불가 ({redir.target})")

                for candidate in (redir.target, str(resolved)):
                    blocked, reason = is_sensitive_path(
                        candidate,
                        home_dir=self.home_dir,
                        cwd=cwd,
                        extra_deny_patterns=self.cfg.deny_path_patterns,
                    )
                    if blocked:
                        return _RedirectCheckResult("deny", reason)

                if redir.op == "<":
                    continue

                for protected in self._protected_hook_paths:
                    if is_within_dir(str(resolved), protected, cwd=cwd):
                        return _RedirectCheckResult("deny", f"Protected agy-pulse hook path blocked: {protected}")

                if _is_dev_null(resolved):
                    continue
                if _is_within_tmp_dir(resolved):
                    has_tmp_write = True
                    continue

                in_memory = is_within_dir(str(resolved), self.memory_dir, cwd=cwd)
                in_workspace = is_within_dir(str(resolved), self.workspace_dir, cwd=cwd)
                in_allow_write = any(is_within_dir(str(resolved), d, cwd=cwd) for d in self._allow_write_dirs)
                if trust == TrustLevel.TRUSTED and mode in ("hybrid", "autonomous") and (in_memory or in_allow_write):
                    continue
                if trust == TrustLevel.TRUSTED and mode == "autonomous" and in_workspace:
                    continue
                if self._match_dynamic_file_dir([str(resolved)], trust=trust, cwd=cwd) is not None:
                    continue

                return _RedirectCheckResult(
                    "disallowed",
                    f"허용 쓰기 경로 외 리다이렉션 ({redir.target})",
                    has_tmp_write=has_tmp_write,
                )
        return _RedirectCheckResult("ok", "", has_tmp_write=has_tmp_write)

    def _match_dynamic_shell_prefix(
        self,
        safe_argv: list[str],
        *,
        trust: TrustLevel,
        cwd: Path | None = None,
    ) -> AllowlistRule | None:
        effective_cwd = cwd or self.workspace_dir
        if not _is_safe_segment_argv(
            safe_argv,
            cwd=effective_cwd,
            home_dir=self.home_dir,
            extra_deny_patterns=self.cfg.deny_path_patterns,
        ):
            return None
        for rule in self._dynamic_rules():
            if rule.rule_type != "shell_prefix" or not _rule_scope_matches(rule.trust_scope, trust):
                continue
            try:
                rule_tokens = shlex.split(rule.pattern)
            except ValueError:
                continue
            if rule_tokens and len(safe_argv) >= len(rule_tokens) and safe_argv[: len(rule_tokens)] == rule_tokens:
                return rule
        return None

    def _match_dynamic_shell_compound(
        self,
        compound: SafeCompoundCommand,
        *,
        trust: TrustLevel,
        cwd: Path,
    ) -> AllowlistRule | None:
        if len(compound.segments) < 2:
            return None
        for seg in compound.segments:
            if not _is_safe_segment_argv(
                list(seg.argv),
                cwd=cwd,
                home_dir=self.home_dir,
                extra_deny_patterns=self.cfg.deny_path_patterns,
            ):
                return None

        for rule in self._dynamic_rules():
            if rule.rule_type != "shell_compound" or not _rule_scope_matches(rule.trust_scope, trust):
                continue
            try:
                raw_parts = json.loads(rule.pattern)
            except (ValueError, TypeError):
                continue
            if not isinstance(raw_parts, list) or len(raw_parts) != len(compound.segments):
                continue

            matched_all = True
            for seg, part in zip(compound.segments, raw_parts):
                if not isinstance(part, str) or not part.strip():
                    matched_all = False
                    break
                try:
                    rule_tokens = shlex.split(part)
                except ValueError:
                    matched_all = False
                    break
                if (
                    not rule_tokens
                    or len(seg.argv) < len(rule_tokens)
                    or list(seg.argv[: len(rule_tokens)]) != rule_tokens
                ):
                    matched_all = False
                    break
            if matched_all:
                return rule
        return None

    def _evaluate_safe_segment(
        self,
        seg_argv: list[str],
        *,
        trust: TrustLevel,
        mode: str,
        cwd: Path,
    ) -> tuple[str, str, bool]:
        """Evaluate one parsed shell segment; returns (action, reason, used_dynamic_rule)."""
        android_action = _extract_android_action(seg_argv)
        if android_action:
            out_path = _extract_cli_out_path(seg_argv)
            if out_path is not None:
                if not out_path.strip() or "\n" in out_path or "\r" in out_path:
                    return ("ask", "안드로이드 --out 경로가 유효하지 않음", False)
                blocked, reason = is_sensitive_path(
                    out_path,
                    home_dir=self.home_dir,
                    cwd=cwd,
                    extra_deny_patterns=self.cfg.deny_path_patterns,
                )
                if blocked:
                    return ("deny", reason, False)
                if not is_within_dir(out_path, self.workspace_dir, cwd=cwd):
                    return ("ask", f"워크스페이스 외부 안드로이드 출력 경로 ({out_path})", False)
            if mode in ("hybrid", "autonomous") and self._allow_android_trusted:
                if android_action in self._allow_android_untrusted:
                    return ("auto_approve", f"Allowlisted Android action ({android_action})", False)
                if trust == TrustLevel.TRUSTED and android_action in self._allow_android_trusted:
                    return ("auto_approve", f"Allowlisted trusted Android action ({android_action})", False)
            matched_and = self._match_dynamic_android_action(android_action, trust=trust)
            if matched_and is not None:
                return ("auto_approve", f"Saved allowlist rule [{matched_and.id}]: {matched_and.label}", True)
            return ("ask", "", False)

        if not _is_safe_segment_argv(
            seg_argv,
            cwd=cwd,
            home_dir=self.home_dir,
            extra_deny_patterns=self.cfg.deny_path_patterns,
        ):
            return ("ask", "", False)

        seg_cmd = shlex.join(seg_argv)
        if any(rx.search(seg_cmd) for rx in self._read_cmd_res):
            return ("auto_approve", "Allowlisted read-only shell command", False)
        if (
            trust == TrustLevel.TRUSTED
            and mode in ("hybrid", "autonomous")
            and any(rx.search(seg_cmd) for rx in self._trusted_cmd_res)
        ):
            return ("auto_approve", "Allowlisted trusted daemon command", False)

        matched_sh = self._match_dynamic_shell_prefix(seg_argv, trust=trust, cwd=cwd)
        if matched_sh is not None:
            return ("auto_approve", f"Saved allowlist rule [{matched_sh.id}]: {matched_sh.label}", True)
        return ("ask", "", False)

    def _match_dynamic_simple(self, rule_type: str, key: str, *, trust: TrustLevel) -> AllowlistRule | None:
        for rule in self._dynamic_rules():
            if rule.rule_type == rule_type and rule.pattern == key and _rule_scope_matches(rule.trust_scope, trust):
                return rule
        return None

    def evaluate(
        self,
        *,
        lane: str,
        tool_name: str,
        tool_args: dict[str, Any],
        turn: ActiveTurnContext | None,
        kill_switch: bool,
        cwd: Path | None = None,
    ) -> PolicyDecision:
        summary = summarize_tool_call(tool_name, tool_args)
        effective_cwd = cwd or self.workspace_dir

        # 1. Triage lane is strictly tool-free.
        if lane == "triage":
            return PolicyDecision("deny", "Triage lane is strictly read/classify only (no tool calls).", summary)

        # 2. Sensitive path protection (always enforced, even for read-only & trusted turns).
        for raw_path in extract_paths(tool_args):
            blocked, reason = is_sensitive_path(
                raw_path,
                home_dir=self.home_dir,
                cwd=effective_cwd,
                extra_deny_patterns=self.cfg.deny_path_patterns,
            )
            if blocked:
                return PolicyDecision("deny", reason, summary)

        if tool_name in SHELL_TOOLS:
            raw_cmd = tool_args.get("CommandLine") or tool_args.get("command") or ""
            cmd = normalize_shell_command(raw_cmd)
            for candidate in (str(raw_cmd), cmd):
                if not candidate:
                    continue
                blocked, reason = command_touches_sensitive_path(
                    candidate,
                    home_dir=self.home_dir,
                    cwd=effective_cwd,
                    extra_deny_patterns=self.cfg.deny_path_patterns,
                )
                if blocked:
                    return PolicyDecision("deny", reason, summary)

        # 3. Read-only built-in tools are always auto-approved (after path checks).
        if tool_name in READ_ONLY_TOOLS:
            return PolicyDecision("auto_approve", "Read-only built-in tool", summary)

        # 4. Kill switch blocks all side-effecting tools immediately.
        if kill_switch:
            return PolicyDecision("deny", "Kill switch (/stop) is active; side-effect tools are blocked.", summary)

        trust = turn.trust if turn is not None else TrustLevel.UNTRUSTED
        mode = self.cfg.mode.lower()

        # 5. File write/edit tools.
        if tool_name in FILE_WRITE_TOOLS:
            paths = extract_paths(tool_args)
            for raw_path in paths:
                for protected in self._protected_hook_paths:
                    if is_within_dir(raw_path, protected, cwd=effective_cwd):
                        return PolicyDecision(
                            "deny",
                            f"Protected agy-pulse hook path blocked: {protected}",
                            summary,
                        )

            in_memory = bool(paths) and all(is_within_dir(p, self.memory_dir, cwd=effective_cwd) for p in paths)
            in_workspace = bool(paths) and all(is_within_dir(p, self.workspace_dir, cwd=effective_cwd) for p in paths)

            if in_memory and trust == TrustLevel.TRUSTED and mode in ("hybrid", "autonomous"):
                return PolicyDecision("auto_approve", "Trusted turn writing to workspace memory/", summary)
            if in_workspace and trust == TrustLevel.TRUSTED and mode == "autonomous":
                return PolicyDecision("auto_approve", "Autonomous trusted write inside workspace", summary)
            if (
                paths
                and trust == TrustLevel.TRUSTED
                and mode in ("hybrid", "autonomous")
                and self._allow_write_dirs
            ):
                matched_dirs: list[Path] = []
                for p in paths:
                    hit = next(
                        (d for d in self._allow_write_dirs if is_within_dir(p, d, cwd=effective_cwd)),
                        None,
                    )
                    if hit is None:
                        matched_dirs = []
                        break
                    if hit not in matched_dirs:
                        matched_dirs.append(hit)
                if matched_dirs:
                    labels = ", ".join(_short_dir_label(d, self.workspace_dir) for d in matched_dirs)
                    return PolicyDecision(
                        "auto_approve",
                        f"Trusted turn writing inside allow_write_dirs ({labels})",
                        summary,
                    )

            matched_dir_rule = self._match_dynamic_file_dir(paths, trust=trust, cwd=effective_cwd)
            if matched_dir_rule is not None:
                return PolicyDecision(
                    "auto_approve",
                    f"Saved allowlist rule [{matched_dir_rule.id}]: {matched_dir_rule.label}",
                    summary,
                )

            why = (
                "비신뢰 이벤트의 파일 쓰기"
                if trust == TrustLevel.UNTRUSTED
                else f"파일 쓰기 승인 필요 ({mode} 모드)"
            )
            return PolicyDecision("ask", why, summary)

        # 6. Shell commands.
        if tool_name in SHELL_TOOLS:
            cmd = normalize_shell_command(tool_args.get("CommandLine") or tool_args.get("command") or "")
            has_meta = has_shell_metacharacters(cmd)
            if not has_meta:
                if any(rx.search(cmd) for rx in self._read_cmd_res):
                    return PolicyDecision("auto_approve", "Allowlisted read-only shell command", summary)
                if (
                    trust == TrustLevel.TRUSTED
                    and mode in ("hybrid", "autonomous")
                    and any(rx.search(cmd) for rx in self._trusted_cmd_res)
                ):
                    return PolicyDecision("auto_approve", "Allowlisted trusted daemon command", summary)

            # Quote-aware safe single-command check for configured & dynamically allowlisted commands
            # (Android notification keys legitimately contain `|`, e.g. --key "0|com.pkg|1|null|100",
            # and `android call ... --params '{...}'` passes JSON safely inside quotes).
            safe_argv = parse_safe_single_command(cmd)
            if safe_argv is not None:
                android_action = _extract_android_action(safe_argv)
                if android_action:
                    out_path = _extract_cli_out_path(safe_argv)
                    if out_path is not None:
                        if not out_path.strip() or "\n" in out_path or "\r" in out_path:
                            return PolicyDecision("ask", "안드로이드 --out 경로가 유효하지 않음", summary)
                        blocked, reason = is_sensitive_path(
                            out_path,
                            home_dir=self.home_dir,
                            cwd=effective_cwd,
                            extra_deny_patterns=self.cfg.deny_path_patterns,
                        )
                        if blocked:
                            return PolicyDecision("deny", reason, summary)
                        if not is_within_dir(out_path, self.workspace_dir, cwd=effective_cwd):
                            return PolicyDecision(
                                "ask",
                                f"워크스페이스 외부 안드로이드 출력 경로 ({out_path})",
                                summary,
                            )
                    if mode in ("hybrid", "autonomous") and self._allow_android_trusted:
                        if android_action in self._allow_android_untrusted:
                            return PolicyDecision(
                                "auto_approve",
                                f"Allowlisted Android action ({android_action})",
                                summary,
                            )
                        if trust == TrustLevel.TRUSTED and android_action in self._allow_android_trusted:
                            return PolicyDecision(
                                "auto_approve",
                                f"Allowlisted trusted Android action ({android_action})",
                                summary,
                            )
                    matched_and = self._match_dynamic_android_action(android_action, trust=trust)
                    if matched_and is not None:
                        return PolicyDecision(
                            "auto_approve",
                            f"Saved allowlist rule [{matched_and.id}]: {matched_and.label}",
                            summary,
                        )
                else:
                    matched_sh = self._match_dynamic_shell_prefix(safe_argv, trust=trust, cwd=effective_cwd)
                    if matched_sh is not None:
                        return PolicyDecision(
                            "auto_approve",
                            f"Saved allowlist rule [{matched_sh.id}]: {matched_sh.label}",
                            summary,
                        )
            else:
                compound = parse_safe_compound_command(cmd)
                if compound is not None:
                    redir_res = self._check_compound_redirects(
                        compound,
                        trust=trust,
                        mode=mode,
                        cwd=effective_cwd,
                    )
                    if redir_res.status == "deny":
                        return PolicyDecision("deny", redir_res.reason, summary)

                    if redir_res.status == "ok":
                        matched_compound = self._match_dynamic_shell_compound(
                            compound,
                            trust=trust,
                            cwd=effective_cwd,
                        )
                        if matched_compound is not None:
                            return PolicyDecision(
                                "auto_approve",
                                f"Saved allowlist rule [{matched_compound.id}]: {matched_compound.label}",
                                summary,
                            )

                        seg_results = [
                            self._evaluate_safe_segment(
                                list(seg.argv),
                                trust=trust,
                                mode=mode,
                                cwd=effective_cwd,
                            )
                            for seg in compound.segments
                        ]
                        for seg_action, seg_reason, _ in seg_results:
                            if seg_action == "deny":
                                return PolicyDecision("deny", seg_reason, summary)

                        if all(seg_action == "auto_approve" for seg_action, _, _ in seg_results):
                            any_dynamic = any(used_dyn for _, _, used_dyn in seg_results)
                            tmp_ok = (
                                not redir_res.has_tmp_write
                                or (trust == TrustLevel.TRUSTED and mode in ("hybrid", "autonomous"))
                                or any_dynamic
                            )
                            if tmp_ok:
                                reason = (
                                    seg_results[0][1]
                                    if len(seg_results) == 1
                                    else "Allowlisted compound shell command"
                                )
                                return PolicyDecision("auto_approve", reason, summary)

                    if mode == "autonomous" and trust == TrustLevel.TRUSTED:
                        return PolicyDecision("auto_approve", "Autonomous trusted shell command", summary)

                    if redir_res.status == "disallowed":
                        return PolicyDecision("ask", redir_res.reason, summary)

            if mode == "autonomous" and trust == TrustLevel.TRUSTED:
                return PolicyDecision("auto_approve", "Autonomous trusted shell command", summary)

            why = (
                "비신뢰 이벤트의 셸 명령 실행"
                if trust == TrustLevel.UNTRUSTED
                else "읽기 전용 허용 목록 외 셸 명령"
            )
            return PolicyDecision("ask", why, summary)

        # 7. MCP tool calls.
        if tool_name in ("call_mcp_tool", "mcpToolCall", "mcpElicitation") or tool_name.startswith("mcp_"):
            canonical = _canonical_mcp_name(tool_name, tool_args)
            if canonical in self.cfg.allow_read_mcp_tools:
                return PolicyDecision("auto_approve", f"Allowlisted read-only MCP tool ({canonical})", summary)
            matched_mcp = self._match_dynamic_simple("mcp_tool", canonical, trust=trust)
            if matched_mcp is not None:
                return PolicyDecision(
                    "auto_approve",
                    f"Saved allowlist rule [{matched_mcp.id}]: {matched_mcp.label}",
                    summary,
                )
            if mode == "autonomous" and trust == TrustLevel.TRUSTED:
                return PolicyDecision("auto_approve", f"Autonomous trusted MCP call ({canonical})", summary)
            return PolicyDecision("ask", f"MCP 도구 호출 승인 필요 ({canonical})", summary)

        # 8. Subagent orchestration (subagent tools still hit PreToolUse individually).
        if tool_name in SUBAGENT_TOOLS:
            if trust == TrustLevel.TRUSTED and mode in ("hybrid", "autonomous"):
                return PolicyDecision("auto_approve", "Trusted subagent delegation", summary)
            matched_sub = self._match_dynamic_simple("tool", tool_name, trust=trust)
            if matched_sub is not None:
                return PolicyDecision(
                    "auto_approve",
                    f"Saved allowlist rule [{matched_sub.id}]: {matched_sub.label}",
                    summary,
                )
            return PolicyDecision("ask", "비신뢰/엄격 컨텍스트의 서브에이전트 위임", summary)

        # 9. Everything else (browser mutations, workflows, image gen, etc.).
        matched_tool = self._match_dynamic_simple("tool", tool_name, trust=trust)
        if matched_tool is not None:
            return PolicyDecision(
                "auto_approve",
                f"Saved allowlist rule [{matched_tool.id}]: {matched_tool.label}",
                summary,
            )
        if mode == "autonomous" and trust == TrustLevel.TRUSTED:
            return PolicyDecision("auto_approve", "Autonomous trusted tool call", summary)
        return PolicyDecision("ask", f"도구 실행 승인 필요 ({tool_name})", summary)
