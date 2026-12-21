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
    command_touches_sensitive_path,
    has_shell_metacharacters,
    is_sensitive_path,
    is_within_dir,
    parse_safe_single_command,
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
    rule_type: str  # android_action | mcp_tool | shell_prefix | file_dir | tool
    pattern: str
    trust_scope: str  # trusted | any
    label: str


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

_SUBCMD_TOKEN_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9:_-]{0,31}$")


def _derive_shell_prefix(argv: list[str]) -> list[str] | None:
    if not argv:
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
        if len(argv) < 2 or not argv[1].strip() or argv[1].startswith("-"):
            return None
        return [argv[0], argv[1]]
    prefix = [argv[0]]
    max_sub = 2 if prog in _MULTI_SUBCMD_BINS else 1
    for tok in argv[1 : 1 + max_sub]:
        if _SUBCMD_TOKEN_RE.match(tok):
            prefix.append(tok)
        else:
            break
    return prefix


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
    sub = argv[idx + 2].strip().lower()
    if sub in _ANDROID_SUBCMD_TO_CANON:
        return _ANDROID_SUBCMD_TO_CANON[sub]
    if sub == "call" and len(argv) >= idx + 4 and not argv[idx + 3].startswith("-"):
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
            cmd = normalize_shell_command(tool_args.get("CommandLine") or tool_args.get("command") or "")
            safe_argv = parse_safe_single_command(cmd)
            if safe_argv is None:
                return None

            android_action = _extract_android_action(safe_argv)
            if android_action:
                out_path = _extract_cli_out_path(safe_argv)
                if out_path is not None:
                    if not out_path.strip() or not is_within_dir(out_path, self.workspace_dir, cwd=effective_cwd):
                        return None
                return AllowlistRuleSpec(
                    rule_type="android_action",
                    pattern=android_action,
                    trust_scope=trust_scope,
                    label=f"안드로이드 {android_action}",
                )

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

    def _match_dynamic_shell_prefix(self, safe_argv: list[str], *, trust: TrustLevel) -> AllowlistRule | None:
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

            # Quote-aware safe single-command check for configured & dynamically allowlisted commands
            # (Android notification keys legitimately contain `|`, e.g. --key "0|com.pkg|1|null|100",
            # and `android call ... --params '{...}'` passes JSON safely inside quotes).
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
                    matched_sh = self._match_dynamic_shell_prefix(safe_argv, trust=trust)
                    if matched_sh is not None:
                        return PolicyDecision(
                            "auto_approve",
                            f"Saved allowlist rule [{matched_sh.id}]: {matched_sh.label}",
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
            matched_mcp = self._match_dynamic_simple("mcp_tool", canonical, trust=trust)
            if matched_mcp is not None:
                return PolicyDecision(
                    "auto_approve",
                    f"Saved allowlist rule [{matched_mcp.id}]: {matched_mcp.label}",
                    summary,
                )
            if mode == "autonomous" and trust == TrustLevel.TRUSTED:
                return PolicyDecision("auto_approve", f"Autonomous trusted MCP call ({canonical})", summary)
            return PolicyDecision("ask", f"MCP tool call ({canonical}) requires approval", summary)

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
            return PolicyDecision("ask", "Subagent delegation from untrusted/strict context requires approval", summary)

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
        return PolicyDecision("ask", f"Tool {tool_name} requires user approval", summary)
