"""Hybrid PreToolUse policy engine for agy-pulse."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
from typing import Any

from agy_pulse.config import PolicyConfig
from agy_pulse.security import (
    command_touches_sensitive_path,
    has_shell_metacharacters,
    is_sensitive_path,
    is_within_dir,
)
from agy_pulse.types import ActiveTurnContext, TrustLevel

READ_ONLY_TOOLS: frozenset[str] = frozenset(
    {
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
    }
)

FILE_WRITE_TOOLS: frozenset[str] = frozenset(
    {
        "write_file",
        "edit_file",
        "write_to_file",
        "replace_file_content",
        "multi_replace_file_content",
        "sed_file",
        "notebook_edit",
    }
)

SUBAGENT_TOOLS: frozenset[str] = frozenset(
    {
        "invoke_subagent",
        "define_subagent",
        "send_message",
    }
)

_PATH_ARG_KEYS: tuple[str, ...] = (
    "Path",
    "path",
    "AbsolutePath",
    "TargetFile",
    "file_path",
    "directory_path",
    "DirectoryPath",
    "SearchPath",
    "ScriptPath",
    "output_path",
)


@dataclass(slots=True)
class PolicyDecision:
    action: str  # auto_approve | deny | ask
    reason: str
    summary: str


def extract_paths(args: dict[str, Any]) -> list[str]:
    paths: list[str] = []
    for key in _PATH_ARG_KEYS:
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            paths.append(val.strip())
    return paths


def summarize_tool_call(tool_name: str, args: dict[str, Any]) -> str:
    if tool_name == "run_command":
        cmd = str(args.get("CommandLine") or args.get("command") or "").strip()
        return f"run_command: {cmd[:240]}"
    if tool_name == "call_mcp_tool":
        srv = args.get("ServerName", "?")
        fn = args.get("ToolName", "?")
        a = json.dumps(args.get("Arguments", {}), ensure_ascii=False)[:180]
        return f"mcp({srv}/{fn}): {a}"
    if tool_name in FILE_WRITE_TOOLS or tool_name in ("read_file", "view_file"):
        ps = extract_paths(args)
        target = ps[0] if ps else "?"
        return f"{tool_name}: {target}"
    compact = json.dumps(args, ensure_ascii=False)
    if len(compact) > 220:
        compact = compact[:220] + "…"
    return f"{tool_name}: {compact}"


class PolicyEngine:
    """Evaluates PreToolUse tool calls under hybrid/strict/autonomous rules."""

    def __init__(self, cfg: PolicyConfig, *, home_dir: Path, workspace_dir: Path) -> None:
        self.cfg = cfg
        self.home_dir = home_dir.resolve()
        self.workspace_dir = workspace_dir.resolve()
        self.memory_dir = (self.workspace_dir / "memory").resolve()
        self._read_cmd_res = [re.compile(p) for p in cfg.allow_read_commands]
        self._trusted_cmd_res = [re.compile(p) for p in cfg.allow_trusted_commands]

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

        if tool_name == "run_command":
            cmd = str(tool_args.get("CommandLine") or tool_args.get("command") or "").strip()
            blocked, reason = command_touches_sensitive_path(
                cmd,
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
        if tool_name == "run_command":
            cmd = str(tool_args.get("CommandLine") or tool_args.get("command") or "").strip()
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

            if mode == "autonomous" and trust == TrustLevel.TRUSTED:
                return PolicyDecision("auto_approve", "Autonomous trusted shell command", summary)

            why = (
                "Untrusted event triggered shell command"
                if trust == TrustLevel.UNTRUSTED
                else "Shell command outside read-only allowlist"
            )
            return PolicyDecision("ask", why, summary)

        # 7. MCP tool calls.
        if tool_name == "call_mcp_tool" or tool_name.startswith("mcp_"):
            if tool_name == "call_mcp_tool":
                canonical = f"{tool_args.get('ServerName', '')}/{tool_args.get('ToolName', '')}"
            else:
                canonical = tool_name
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
