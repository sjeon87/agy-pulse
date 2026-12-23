"""Secret/PII redaction, sensitive path blocking, and shell safety helpers."""

from __future__ import annotations

import os
from pathlib import Path
import re
from typing import Iterable

from agy_pulse.env import LOADED_SECRET_VALUES

_SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("PRIVATE_KEY", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----")),
    ("TELEGRAM_TOKEN", re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b")),
    ("OPENAI_KEY", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}\b")),
    ("ANTHROPIC_KEY", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}\b")),
    ("GITHUB_TOKEN", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("SLACK_TOKEN", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("GOOGLE_API_KEY", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("AWS_ACCESS_KEY", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("JWT", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
    ("BEARER", re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._~+/-]{20,}=*")),
    ("KV_SECRET", re.compile(r"(?i)((?:password|passwd|secret|api_key|apikey|token)\s*[:=]\s*['\"]?)([^\s'\"]{8,})")),
]

# Shell metacharacters that allow command chaining, substitution, or file redirection.
_SHELL_META_RE = re.compile(r"(?:[;|&`<>]|\$\(|\$\{|\r|\n)")

_DEFAULT_SENSITIVE_HOME_PARTS: tuple[str, ...] = (
    ".ssh",
    ".aws",
    ".gnupg",
    ".kube",
    ".netrc",
    ".npmrc",
    ".pypirc",
)


def redact_secrets(text: str, extra_secrets: Iterable[str] = ()) -> tuple[str, list[str]]:
    """Return (redacted_text, matched_labels)."""
    if not text:
        return text, []

    out = text
    matched: list[str] = []

    for secret in (*LOADED_SECRET_VALUES, *extra_secrets):
        if secret and len(secret) >= 8 and secret in out:
            out = out.replace(secret, "[REDACTED:ENV_SECRET]")
            if "ENV_SECRET" not in matched:
                matched.append("ENV_SECRET")

    for label, pattern in _SECRET_PATTERNS:
        if label in ("BEARER", "KV_SECRET"):
            new_out, count = pattern.subn(rf"\1[REDACTED:{label}]", out)
        else:
            new_out, count = pattern.subn(f"[REDACTED:{label}]", out)
        if count > 0:
            out = new_out
            matched.append(label)

    return out, matched


def has_shell_metacharacters(command: str) -> bool:
    return bool(_SHELL_META_RE.search(command))


_UNQUOTED_UNSAFE_CHARS: frozenset[str] = frozenset(";|&<>`$(){}#\r\n")


def parse_safe_single_command(command: str) -> list[str] | None:
    """Parse a single POSIX shell command with strict injection guards.

    Returns argv tokens only when the command contains:
    - no carriage returns (`\\r`) or NUL bytes anywhere,
    - no unquoted shell control/comment/expansion operators (;, |, &, <, >, `, $, (, ), {, }, #, \\n),
    - no backslash-newline line continuations (`\\\\\\n`) outside or inside double quotes,
    - no command/variable expansion ($, `) inside double quotes,
    - balanced quotes.

    Literal characters like `|` or `\\n` inside quotes (e.g. Android notification keys
    `--key "0|com.kakao.talk|123|null|10001"` or multiline `--json '{...}'` payloads)
    are preserved safely.
    """
    if not command or "\r" in command or "\x00" in command:
        return None

    tokens: list[str] = []
    buf: list[str] = []
    in_token = False
    state = "none"  # none | single | double
    i = 0
    n = len(command)

    while i < n:
        ch = command[i]
        if state == "none":
            if ch in (" ", "\t"):
                if in_token:
                    tokens.append("".join(buf))
                    buf = []
                    in_token = False
            elif ch == "'":
                state = "single"
                in_token = True
            elif ch == '"':
                state = "double"
                in_token = True
            elif ch == "\\":
                if i + 1 >= n:
                    return None
                nxt = command[i + 1]
                if nxt in ("\n", "\r"):
                    return None
                i += 1
                buf.append(nxt)
                in_token = True
            elif ch in _UNQUOTED_UNSAFE_CHARS:
                return None
            else:
                buf.append(ch)
                in_token = True
        elif state == "single":
            if ch == "'":
                state = "none"
            else:
                buf.append(ch)
        elif state == "double":
            if ch == '"':
                state = "none"
            elif ch in ("$", "`"):
                return None
            elif ch == "\\":
                if i + 1 >= n:
                    return None
                nxt = command[i + 1]
                if nxt in ("\n", "\r"):
                    return None
                if nxt in ('"', "\\", "$", "`"):
                    buf.append(nxt)
                    i += 1
                else:
                    buf.append("\\")
            else:
                buf.append(ch)
        i += 1

    if state != "none":
        return None
    if in_token:
        tokens.append("".join(buf))
    return tokens if tokens else None


def _resolve_path_safe(raw: str, cwd: Path | None = None) -> Path | None:
    s = raw.strip()
    if not s:
        return None
    try:
        p = Path(os.path.expandvars(s)).expanduser()
        if not p.is_absolute() and cwd is not None:
            p = cwd / p
        return p.resolve(strict=False)
    except Exception:
        return None


def sensitive_paths(home_dir: Path) -> list[Path]:
    user_home = Path.home().resolve()
    paths = [
        (home_dir / ".env").resolve(),
        (home_dir / "config.toml").resolve(),
        (home_dir / "pulse.db").resolve(),
        (home_dir / "pulse.db-wal").resolve(),
        (home_dir / "pulse.db-shm").resolve(),
        (home_dir / "pulse.lock").resolve(),
        (home_dir / "run").resolve(),
        (user_home / ".biseo" / ".env").resolve(),
    ]
    for part in _DEFAULT_SENSITIVE_HOME_PARTS:
        paths.append((user_home / part).resolve())
    return paths


def is_sensitive_path(
    raw_path: str,
    *,
    home_dir: Path,
    cwd: Path | None = None,
    extra_deny_patterns: Iterable[str] = (),
) -> tuple[bool, str]:
    resolved = _resolve_path_safe(raw_path, cwd=cwd)
    if resolved is None:
        return False, ""

    name = resolved.name
    if name == ".env" or name.startswith(".env."):
        return True, f"Sensitive dotenv file blocked: {resolved}"

    for blocked in sensitive_paths(home_dir):
        if resolved == blocked or blocked in resolved.parents:
            return True, f"Protected path blocked: {blocked}"

    resolved_str = str(resolved)
    for pat in extra_deny_patterns:
        if pat and re.search(pat, resolved_str):
            return True, f"Path matched deny pattern {pat!r}"

    return False, ""


def command_touches_sensitive_path(
    command: str,
    *,
    home_dir: Path,
    cwd: Path | None = None,
    extra_deny_patterns: Iterable[str] = (),
) -> tuple[bool, str]:
    """Conservative lexical check for protected paths inside shell command strings."""
    lower = command.lower()
    home_name = home_dir.name.lower()
    for token in (
        f"{home_name}/.env",
        f"{home_name}/config.toml",
        f"{home_name}/pulse.db",
        f"{home_name}/run",
        "/.ssh",
        "~/.ssh",
        "/.aws",
        "~/.aws",
        "/.gnupg",
        "~/.gnupg",
        "/.kube",
        "~/.kube",
        "/.netrc",
        "~/.netrc",
        ".biseo/.env",
    ):
        if token in lower:
            return True, f"Command references protected path ({token})"

    # Check whitespace tokens that look like paths
    for raw_tok in command.split():
        tok = raw_tok.strip("\"'`,;")
        if "/" in tok or tok.startswith("~") or tok == ".env" or tok.startswith(".env."):
            blocked, reason = is_sensitive_path(tok, home_dir=home_dir, cwd=cwd, extra_deny_patterns=extra_deny_patterns)
            if blocked:
                return True, reason

    # Also check parsed argv tokens (catches quote concatenation like ".e""nv" or --file=.env)
    safe_argv = parse_safe_single_command(command)
    if safe_argv:
        for arg in safe_argv:
            candidates = [arg]
            if "=" in arg:
                _, rhs = arg.split("=", 1)
                if rhs:
                    candidates.append(rhs)
            for cand in candidates:
                tok = cand.strip("\"'`,;")
                if "/" in tok or tok.startswith("~") or tok == ".env" or tok.startswith(".env."):
                    blocked, reason = is_sensitive_path(
                        tok,
                        home_dir=home_dir,
                        cwd=cwd,
                        extra_deny_patterns=extra_deny_patterns,
                    )
                    if blocked:
                        return True, reason

    return False, ""


def is_within_dir(raw_path: str, target_dir: Path, *, cwd: Path | None = None) -> bool:
    resolved = _resolve_path_safe(raw_path, cwd=cwd)
    if resolved is None:
        return False
    base = target_dir.resolve()
    return resolved == base or base in resolved.parents
