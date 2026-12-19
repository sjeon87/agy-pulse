"""Hybrid PreToolUse policy engine for agy-pulse."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
import shlex
from typing import Any

from agy_pulse.config import PolicyConfig
from agy_pulse.security import (
    command_touches_sensitive_path,
    has_shell_metacharacters,
    is_sensitive_path,
    is_within_dir,
    parse_safe_single_command,
)
from agy_pulse.types import ActiveTurnContext, TrustLevel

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


def summarize_tool_call(tool_name: str, args: dict[str, Any]) -> str:
    if tool_name in SHELL_TOOLS:
        cmd = normalize_shell_command(args.get("CommandLine") or args.get("command") or "")
        return f"{tool_name}: {cmd[:240]}"
    if tool_name in ("call_mcp_tool", "mcpToolCall") or tool_name.startswith("mcp_"):
        canon = _canonical_mcp_name(tool_name, args)
        payload = args.get("Arguments") or args.get("arguments") or args
        a = json.dumps(payload, ensure_ascii=False)[:180]
        return f"mcp({canon}): {a}"
    if tool_name in FILE_WRITE_TOOLS or tool_name in ("read_file", "view_file", "Read"):
        ps = extract_paths(args)
        target = ", ".join(ps[:3]) if ps else "?"
        if len(ps) > 3:
            target += f" (+{len(ps) - 3})"
        return f"{tool_name}: {target}"
    compact = json.dumps(args, ensure_ascii=False)
    if len(compact) > 220:
        compact = compact[:220] + "…"
    return f"{tool_name}: {compact}"


_ANDROID_SUBCMD_TO_CANON: dict[str, str] = {
    "reply": "notification.reply",
    "dismiss": "notification.dismiss",
    "open": "notification.open",
}

_TRUSTED_READ_ANDROID_ACTIONS: frozenset[str] = frozenset(
    {
        "screen.capture",
        "ui.tree",
    }
)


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
    sub = argv[idx + 2].strip().lower()
    if sub in _ANDROID_SUBCMD_TO_CANON:
        return _ANDROID_SUBCMD_TO_CANON[sub]
    if sub == "call" and len(argv) >= idx + 4 and not argv[idx + 3].startswith("-"):
        return _normalize_android_action_name(argv[idx + 3])
    return None


class PolicyEngine:
    """Evaluates PreToolUse tool calls under hybrid/strict/autonomous rules."""

    def __init__(self, cfg: PolicyConfig, *, home_dir: Path, workspace_dir: Path) -> None:
        self.cfg = cfg
        self.home_dir = home_dir.resolve()
        self.workspace_dir = workspace_dir.resolve()
        self.memory_dir = (self.workspace_dir / "memory").resolve()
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
            in_memory = bool(paths) and all(is_within_dir(p, self.memory_dir, cwd=effective_cwd) for p in paths)
            in_workspace = bool(paths) and all(is_within_dir(p, self.workspace_dir, cwd=effective_cwd) for p in paths)

            if in_memory and trust == TrustLevel.TRUSTED and mode in ("hybrid", "autonomous"):
                return PolicyDecision("auto_approve", "Trusted turn writing to workspace memory/", summary)
            if in_workspace and trust == TrustLevel.TRUSTED and mode == "autonomous":
                return PolicyDecision("auto_approve", "Autonomous trusted write inside workspace", summary)

            why = (
                "Untrusted event triggered file write"
                if trust == TrustLevel.UNTRUSTED
                else f"File write requires approval ({mode} mode)"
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

            # Quote-aware safe single-command check for configured Android actions
            # (Android notification keys legitimately contain `|`, e.g. --key "0|com.pkg|1|null|100",
            # and `android call ... --params '{...}'` passes JSON safely inside quotes).
            if mode in ("hybrid", "autonomous") and self._allow_android_trusted:
                safe_argv = parse_safe_single_command(cmd)
                if safe_argv is not None:
                    android_action = _extract_android_action(safe_argv)
                    if android_action:
                        out_path = _extract_cli_out_path(safe_argv)
                        if out_path is not None:
                            if not out_path.strip():
                                return PolicyDecision("ask", "Android --out path is empty", summary)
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
                                    f"Android output path outside workspace requires approval ({out_path})",
                                    summary,
                                )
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

            if mode == "autonomous" and trust == TrustLevel.TRUSTED:
                return PolicyDecision("auto_approve", "Autonomous trusted shell command", summary)

            why = (
                "Untrusted event triggered shell command"
                if trust == TrustLevel.UNTRUSTED
                else "Shell command outside read-only allowlist"
            )
            return PolicyDecision("ask", why, summary)

        # 7. MCP tool calls.
        if tool_name in ("call_mcp_tool", "mcpToolCall", "mcpElicitation") or tool_name.startswith("mcp_"):
            canonical = _canonical_mcp_name(tool_name, tool_args)
            if canonical in self.cfg.allow_read_mcp_tools:
                return PolicyDecision("auto_approve", f"Allowlisted read-only MCP tool ({canonical})", summary)
            if mode == "autonomous" and trust == TrustLevel.TRUSTED:
                return PolicyDecision("auto_approve", f"Autonomous trusted MCP call ({canonical})", summary)
            return PolicyDecision("ask", f"MCP tool call ({canonical}) requires approval", summary)

        # 8. Subagent orchestration (subagent tools still hit PreToolUse individually).
        if tool_name in SUBAGENT_TOOLS:
            if trust == TrustLevel.TRUSTED and mode in ("hybrid", "autonomous"):
                return PolicyDecision("auto_approve", "Trusted subagent delegation", summary)
            return PolicyDecision("ask", "Subagent delegation from untrusted/strict context requires approval", summary)

        # 9. Everything else (browser mutations, workflows, image gen, etc.).
        if mode == "autonomous" and trust == TrustLevel.TRUSTED:
            return PolicyDecision("auto_approve", "Autonomous trusted tool call", summary)
        return PolicyDecision("ask", f"Tool {tool_name} requires user approval", summary)
