"""Secret/PII redaction, sensitive path blocking, and shell safety helpers."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import shlex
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

# Characters always disallowed outside quotes even in safe compound commands
# (expansions, subshells, brace groups/expansion, comments, unquoted newlines).
_COMPOUND_ALWAYS_UNSAFE_CHARS: frozenset[str] = frozenset("`$(){}#\r\n")
_GLOB_CHARS: frozenset[str] = frozenset("*?[]")
_ENV_NAME_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]*\Z")

# Strict value validators for benign leading env assignments (e.g. `TZ=Asia/Seoul date ...`).
# Never allow loader/PATH/interpreter/pager-altering variables (PATH, LD_*, DYLD_*, PYTHONPATH, PAGER, etc.).
_SAFE_TZ_VALUE_RE = re.compile(r"\A[A-Za-z][A-Za-z0-9_+/-]{0,63}\Z")
_SAFE_LOCALE_VALUE_RE = re.compile(r"\A[A-Za-z][A-Za-z0-9_.@-]{0,63}\Z")
_SAFE_TERM_VALUE_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_.+-]{0,63}\Z")
_SAFE_BOOL_VALUE_RE = re.compile(r"\A(?:0|1|true|false)\Z", re.IGNORECASE)
_SAFE_COLOR_VALUE_RE = re.compile(r"\A(?:0|1|2|3|true|false)\Z", re.IGNORECASE)
_SAFE_ZERO_ONE_RE = re.compile(r"\A[01]\Z")
_SAFE_DIM_VALUE_RE = re.compile(r"\A[1-9][0-9]{0,3}\Z")

_SAFE_LOCALE_ENV_VARS: frozenset[str] = frozenset(
    {
        "LANG",
        "LC_ALL",
        "LC_TIME",
        "LC_CTYPE",
        "LC_COLLATE",
        "LC_MESSAGES",
        "LC_NUMERIC",
        "LC_MONETARY",
    }
)
_SAFE_COLOR_ENV_VARS: frozenset[str] = frozenset(
    {
        "NO_COLOR",
        "CLICOLOR",
        "CLICOLOR_FORCE",
        "FORCE_COLOR",
    }
)
_SAFE_ZERO_ONE_ENV_VARS: frozenset[str] = frozenset(
    {
        "GIT_TERMINAL_PROMPT",
        "PYTHONUNBUFFERED",
        "PYTHONUTF8",
    }
)
_SAFE_DIM_ENV_VARS: frozenset[str] = frozenset({"COLUMNS", "LINES"})
_MAX_SAFE_ENV_ASSIGNMENTS = 8


def is_safe_env_assignment(name: str, value: str) -> bool:
    """Return True iff `name=value` is a strictly benign, execution-safe shell env prefix."""
    if not name or not value or "\x00" in value or "\n" in value or "\r" in value:
        return False
    if name == "TZ":
        return (
            bool(_SAFE_TZ_VALUE_RE.match(value))
            and "//" not in value
            and not value.endswith("/")
        )
    if name in _SAFE_LOCALE_ENV_VARS:
        return bool(_SAFE_LOCALE_VALUE_RE.match(value)) and ".." not in value
    if name == "TERM":
        return bool(_SAFE_TERM_VALUE_RE.match(value)) and ".." not in value
    if name in _SAFE_COLOR_ENV_VARS:
        return bool(_SAFE_COLOR_VALUE_RE.match(value))
    if name == "CI":
        return bool(_SAFE_BOOL_VALUE_RE.match(value))
    if name in _SAFE_ZERO_ONE_ENV_VARS:
        return bool(_SAFE_ZERO_ONE_RE.match(value))
    if name in _SAFE_DIM_ENV_VARS:
        return bool(_SAFE_DIM_VALUE_RE.match(value))
    return False

# Shell reserved words and state/CWD-mutating builtins disallowed as compound command heads.
_SHELL_CONTROL_AND_STATE_WORDS: frozenset[str] = frozenset(
    {
        # POSIX / bash / zsh reserved words
        "if",
        "then",
        "elif",
        "else",
        "fi",
        "for",
        "in",
        "do",
        "done",
        "while",
        "until",
        "case",
        "esac",
        "select",
        "function",
        "coproc",
        "time",
        "!",
        "[[",
        "]]",
        "{",
        "}",
        # Builtins that mutate shell state, cwd, aliases, or execute arbitrary code
        ".",
        "source",
        "eval",
        "exec",
        "command",
        "builtin",
        "alias",
        "unalias",
        "export",
        "unset",
        "set",
        "shopt",
        "setopt",
        "unsetopt",
        "trap",
        "declare",
        "typeset",
        "local",
        "readonly",
        "enable",
        "fc",
        "hash",
        "cd",
        "pushd",
        "popd",
        "autoload",
        "zmodload",
        "emulate",
        "vared",
    }
)

_MAX_COMPOUND_SEGMENTS = 16


@dataclass(frozen=True, slots=True)
class SafeShellRedirect:
    fd: int | None  # 0, 1, 2, or None
    op: str  # "<", ">", ">>", "&>", "&>>", ">&"
    target: str  # file path, or "1"/"2" for ">&"
    expand_tilde: bool = False  # True iff target began with an unquoted ~


@dataclass(frozen=True, slots=True)
class SafeShellSegment:
    argv: tuple[str, ...]
    redirects: tuple[SafeShellRedirect, ...] = ()
    env: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class SafeCompoundCommand:
    segments: tuple[SafeShellSegment, ...]
    operators: tuple[str, ...] = ()  # each in ("&&", "||", ";", "|"), len == len(segments) - 1


@dataclass(slots=True)
class _ParsedWord:
    text: str
    had_quotes_or_escapes: bool
    has_unquoted_glob: bool
    leading_unquoted_tilde: bool
    has_unquoted_equals: bool
    env_assignment: tuple[str, str] | None = None


def _extract_safe_leading_env(
    words: list[_ParsedWord],
) -> tuple[tuple[tuple[str, str], ...], list[_ParsedWord]] | None:
    """Validate and split benign leading `VAR=val` env assignments from a parsed command segment.

    Rejects unknown/unsafe env vars (e.g. PATH, LD_PRELOAD, PYTHONPATH, PAGER), unsafe values
    (e.g. path traversal in TZ/TERM/LC_*), bare assignments with no command, command heads
    containing `=` (e.g. quoted `'TZ=...'` or `PATH+=...`), and shell control/state words.
    """
    envs: list[tuple[str, str]] = []
    idx = 0
    while idx < len(words) and words[idx].env_assignment is not None:
        name, val = words[idx].env_assignment  # type: ignore[misc]
        if not is_safe_env_assignment(name, val):
            return None
        envs.append((name, val))
        if len(envs) > _MAX_SAFE_ENV_ASSIGNMENTS:
            return None
        idx += 1

    rest = words[idx:]
    if not rest:
        return None

    head = rest[0]
    if not head.text or "\n" in head.text or "\r" in head.text:
        return None
    if "=" in head.text or head.has_unquoted_equals:
        return None
    if head.text in _SHELL_CONTROL_AND_STATE_WORDS:
        return None

    return tuple(envs), rest


def parse_safe_single_command(command: str) -> list[str] | None:
    """Parse a single POSIX shell command with strict injection guards.

    Returns argv tokens (with strictly validated benign leading env prefixes such as
    `TZ=Asia/Seoul` or `LC_ALL=C` stripped) only when the command contains:
    - no carriage returns (`\\r`) or NUL bytes anywhere,
    - no unquoted shell control/comment/expansion operators (;, |, &, <, >, `, $, (, ), {, }, #, \\n),
    - no backslash-newline line continuations (`\\\\\\n`) outside or inside double quotes,
    - no command/variable expansion ($, `) inside double quotes,
    - balanced quotes,
    - no disallowed leading env assignments (e.g. PATH=, LD_PRELOAD=), bare assignments, or
      shell reserved words / state-mutating builtins.

    Literal characters like `|` or `\\n` inside quotes (e.g. Android notification keys
    `--key "0|com.kakao.talk|123|null|10001"` or multiline `--json '{...}'` payloads)
    are preserved safely.
    """
    if not command or "\r" in command or "\x00" in command:
        return None

    words: list[_ParsedWord] = []
    buf: list[str] = []
    in_token = False
    had_quotes_or_escapes = False
    has_unquoted_equals = False
    saw_equals = False
    env_assign_name: str | None = None
    state = "none"  # none | single | double

    def _finish_word() -> None:
        nonlocal buf, in_token, had_quotes_or_escapes, has_unquoted_equals, saw_equals, env_assign_name
        if not in_token:
            return
        text = "".join(buf)
        env_assignment = (
            (env_assign_name, text[len(env_assign_name) + 1 :])
            if env_assign_name is not None
            else None
        )
        words.append(
            _ParsedWord(
                text=text,
                had_quotes_or_escapes=had_quotes_or_escapes,
                has_unquoted_glob=False,
                leading_unquoted_tilde=False,
                has_unquoted_equals=has_unquoted_equals,
                env_assignment=env_assignment,
            )
        )
        buf = []
        in_token = False
        had_quotes_or_escapes = False
        has_unquoted_equals = False
        saw_equals = False
        env_assign_name = None

    i = 0
    n = len(command)

    while i < n:
        ch = command[i]
        if state == "none":
            if ch in (" ", "\t"):
                _finish_word()
            elif ch == "'":
                state = "single"
                in_token = True
                had_quotes_or_escapes = True
            elif ch == '"':
                state = "double"
                in_token = True
                had_quotes_or_escapes = True
            elif ch == "\\":
                if i + 1 >= n:
                    return None
                nxt = command[i + 1]
                if nxt in ("\n", "\r"):
                    return None
                i += 1
                buf.append(nxt)
                in_token = True
                had_quotes_or_escapes = True
            elif ch in _UNQUOTED_UNSAFE_CHARS:
                return None
            else:
                if ch == "=":
                    has_unquoted_equals = True
                    if not saw_equals:
                        saw_equals = True
                        if not had_quotes_or_escapes:
                            cand = "".join(buf)
                            if _ENV_NAME_RE.match(cand):
                                env_assign_name = cand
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
    _finish_word()
    if not words:
        return None
    extracted = _extract_safe_leading_env(words)
    if extracted is None:
        return None
    _, rest = extracted
    return [w.text for w in rest]


def parse_safe_compound_command(command: str) -> SafeCompoundCommand | None:
    """Parse a bounded, safe compound POSIX/zsh shell command into segments and redirects.

    Allows:
    - Simple chains joined by `&&`, `||`, `;`, `|` (up to 16 segments).
    - Bounded redirections per segment: `<`, `0<`, `>`, `1>`, `2>`, `>>`, `1>>`, `2>>`,
      `&>`, `&>>`, and fd duplication `2>&1` / `1>&2`.
    - Strictly validated benign leading env prefixes per segment (e.g. `TZ=Asia/Seoul`,
      `LC_ALL=C`, `NO_COLOR=1`).
    - Quoted literal characters (including multiline single/double-quoted args) with
      exact POSIX/zsh escape semantics.

    Strictly rejects (returns None):
    - Carriage returns (`\\r`), NUL bytes, unquoted newlines, or backslash-newline continuations.
    - Unquoted comments (`#`), expansions (`$`, `` ` ``), subshells/grouping (`()`, `{}`),
      or double-quoted `$` / `` ` ``.
    - Background execution (`&`), here-docs/strings (`<<`, `<<<`), read-write (`<>`),
      clobber (`>|`), non-standard fds, or ambiguous `>&` file targets.
    - Empty/dangling operators, bare redirections with no command, disallowed or bare `VAR=val`
      env assignments, or shell reserved words / CWD-mutating builtins (`cd`, `if`, `eval`, etc.).
    - Redirection targets with unquoted glob chars (`*`, `?`, `[`, `]`), newlines, or `~user`.
    """
    if not command or "\r" in command or "\x00" in command:
        return None

    segments: list[SafeShellSegment] = []
    operators: list[str] = []

    cur_words: list[_ParsedWord] = []
    cur_redirects: list[SafeShellRedirect] = []
    pending_redir: tuple[int | None, str] | None = None

    buf: list[str] = []
    in_token = False
    had_quotes_or_escapes = False
    has_unquoted_glob = False
    leading_unquoted_tilde = False
    has_unquoted_equals = False
    saw_equals = False
    env_assign_name: str | None = None
    state = "none"  # none | single | double

    def _reset_word() -> None:
        nonlocal buf, in_token, had_quotes_or_escapes, has_unquoted_glob, leading_unquoted_tilde
        nonlocal has_unquoted_equals, saw_equals, env_assign_name
        buf = []
        in_token = False
        had_quotes_or_escapes = False
        has_unquoted_glob = False
        leading_unquoted_tilde = False
        has_unquoted_equals = False
        saw_equals = False
        env_assign_name = None

    def _finish_word() -> bool:
        nonlocal pending_redir
        if not in_token:
            return True
        text = "".join(buf)
        env_assignment = (
            (env_assign_name, text[len(env_assign_name) + 1 :])
            if env_assign_name is not None
            else None
        )
        word = _ParsedWord(
            text=text,
            had_quotes_or_escapes=had_quotes_or_escapes,
            has_unquoted_glob=has_unquoted_glob,
            leading_unquoted_tilde=leading_unquoted_tilde,
            has_unquoted_equals=has_unquoted_equals,
            env_assignment=env_assignment,
        )
        _reset_word()

        if pending_redir is not None:
            fd, op = pending_redir
            pending_redir = None
            if op == ">&":
                if word.had_quotes_or_escapes or word.text not in ("1", "2"):
                    return False
                cur_redirects.append(SafeShellRedirect(fd=fd, op=op, target=word.text, expand_tilde=False))
                return True
            if not word.text or "\n" in word.text or "\r" in word.text or word.has_unquoted_glob:
                return False
            expand_tilde = False
            if word.leading_unquoted_tilde:
                if word.text != "~" and not word.text.startswith("~/"):
                    return False
                expand_tilde = True
            cur_redirects.append(
                SafeShellRedirect(fd=fd, op=op, target=word.text, expand_tilde=expand_tilde)
            )
            return True

        cur_words.append(word)
        return True

    def _finish_segment() -> bool:
        nonlocal cur_words, cur_redirects
        if pending_redir is not None or not cur_words:
            return False
        extracted = _extract_safe_leading_env(cur_words)
        if extracted is None:
            return False
        seg_env, cmd_words = extracted
        segments.append(
            SafeShellSegment(
                argv=tuple(w.text for w in cmd_words),
                redirects=tuple(cur_redirects),
                env=seg_env,
            )
        )
        if len(segments) > _MAX_COMPOUND_SEGMENTS:
            return False
        cur_words = []
        cur_redirects = []
        return True

    def _consume_io_number(allowed_fds: tuple[str, ...]) -> tuple[bool, int | None]:
        """Consume an immediately preceding unquoted digits-only token as an IO_NUMBER, if present."""
        if not in_token:
            return True, None
        raw_txt = "".join(buf)
        if not had_quotes_or_escapes and raw_txt.isdigit():
            if raw_txt not in allowed_fds:
                return False, None
            _reset_word()
            return True, int(raw_txt)
        if not _finish_word():
            return False, None
        return True, None

    i = 0
    n = len(command)
    while i < n:
        ch = command[i]
        if state == "none":
            if ch in (" ", "\t"):
                if not _finish_word():
                    return None
            elif ch == "'":
                state = "single"
                in_token = True
                had_quotes_or_escapes = True
            elif ch == '"':
                state = "double"
                in_token = True
                had_quotes_or_escapes = True
            elif ch == "\\":
                if i + 1 >= n:
                    return None
                nxt = command[i + 1]
                if nxt in ("\n", "\r"):
                    return None
                i += 1
                buf.append(nxt)
                in_token = True
                had_quotes_or_escapes = True
            elif ch in _COMPOUND_ALWAYS_UNSAFE_CHARS:
                return None
            elif ch == ";":
                if not _finish_word() or not _finish_segment():
                    return None
                operators.append(";")
            elif ch == "|":
                if not _finish_word() or not _finish_segment():
                    return None
                if i + 1 < n and command[i + 1] == "|":
                    operators.append("||")
                    i += 1
                elif i + 1 < n and command[i + 1] == "&":
                    return None
                else:
                    operators.append("|")
            elif ch == "&":
                if i + 1 < n and command[i + 1] == "&":
                    if not _finish_word() or not _finish_segment():
                        return None
                    operators.append("&&")
                    i += 1
                elif i + 1 < n and command[i + 1] == ">":
                    if pending_redir is not None:
                        return None
                    if not _finish_word():
                        return None
                    if i + 2 < n and command[i + 2] == ">":
                        pending_redir = (None, "&>>")
                        i += 2
                    else:
                        pending_redir = (None, "&>")
                        i += 1
                else:
                    return None
            elif ch == "<":
                if pending_redir is not None:
                    return None
                if i + 1 < n and command[i + 1] in ("<", ">", "&"):
                    return None
                ok, fd = _consume_io_number(("0",))
                if not ok:
                    return None
                pending_redir = (fd, "<")
            elif ch == ">":
                if pending_redir is not None:
                    return None
                if i + 1 < n and command[i + 1] == "|":
                    return None
                ok, fd = _consume_io_number(("1", "2"))
                if not ok:
                    return None
                if i + 1 < n and command[i + 1] == ">":
                    pending_redir = (fd, ">>")
                    i += 1
                elif i + 1 < n and command[i + 1] == "&":
                    if fd not in (1, 2):
                        return None
                    pending_redir = (fd, ">&")
                    i += 1
                else:
                    pending_redir = (fd, ">")
            else:
                if not in_token and ch == "~":
                    leading_unquoted_tilde = True
                if ch in _GLOB_CHARS:
                    has_unquoted_glob = True
                if ch == "=":
                    has_unquoted_equals = True
                    if not saw_equals:
                        saw_equals = True
                        if not had_quotes_or_escapes:
                            cand = "".join(buf)
                            if _ENV_NAME_RE.match(cand):
                                env_assign_name = cand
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
    if not _finish_word():
        return None
    if not _finish_segment():
        return None
    if not segments or len(operators) != len(segments) - 1:
        return None
    return SafeCompoundCommand(segments=tuple(segments), operators=tuple(operators))


def resolve_redirect_path(redir: SafeShellRedirect, cwd: Path | None = None) -> Path | None:
    """Resolve a parsed redirection target path matching shell tilde semantics."""
    s = redir.target.strip()
    if not s or "\n" in s or "\r" in s or "\x00" in s:
        return None
    try:
        p = Path(s).expanduser() if redir.expand_tilde else Path(s)
        if not p.is_absolute():
            if cwd is None:
                return None
            p = cwd / p
        return p.resolve(strict=False)
    except Exception:
        return None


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

    # Also check parsed argv & redirect tokens (catches quote concatenation like ".e""nv" or --file=.env)
    parsed_tokens: list[str] = []
    safe_argv = parse_safe_single_command(command)
    if safe_argv:
        parsed_tokens.extend(safe_argv)
    else:
        safe_compound = parse_safe_compound_command(command)
        if safe_compound is not None:
            for seg in safe_compound.segments:
                parsed_tokens.extend(f"{k}={v}" for k, v in seg.env)
                parsed_tokens.extend(seg.argv)
                for redir in seg.redirects:
                    if redir.op != ">&":
                        parsed_tokens.append(redir.target)
                        resolved_redir = resolve_redirect_path(redir, cwd=cwd)
                        if resolved_redir is not None:
                            parsed_tokens.append(str(resolved_redir))
        else:
            try:
                parsed_tokens.extend(shlex.split(command))
            except ValueError:
                pass

    for arg in parsed_tokens:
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
