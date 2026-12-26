"""Environment and readiness diagnostics (`agy-pulse doctor`)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys

from agy_pulse.config import PulseConfig
from agy_pulse.store import PulseStore
from agy_pulse.telegram import TelegramClient


@dataclass(slots=True)
class CheckResult:
    name: str
    ok: bool
    detail: str
    warn: bool = False


def _mode_ok(path: Path, expected: int) -> bool:
    try:
        return stat.S_IMODE(path.stat().st_mode) == expected
    except OSError:
        return False


def _check_backend(cfg: PulseConfig, backend: str, lane: str) -> CheckResult:
    raw_bin = cfg.agy.resolved_binary(lane, backend_override=backend)
    resolved = shutil.which(raw_bin)
    name = f"{backend}-cli" if backend != "openrouter" else "openrouter"
    if not resolved:
        return CheckResult(name, False, f"Binary {raw_bin!r} not found in PATH")

    ver = subprocess.run([resolved, "--version"], text=True, capture_output=True, check=False)
    ver_str = (ver.stdout or ver.stderr).strip().splitlines()[0] if (ver.stdout or ver.stderr).strip() else "?"

    if backend == "openrouter":
        has_key = bool(cfg.agy.openrouter_api_key())
        status = "OK" if has_key else f"MISSING ({cfg.agy.openrouter_api_key_env})"
        return CheckResult(name, has_key, f"{resolved} {ver_str} | provider=openrouter key={status}")

    if backend == "agy":
        auth = subprocess.run([resolved, "login", "--status"], text=True, capture_output=True, check=False)
        ok = auth.returncode == 0
        return CheckResult(name, ok, f"{resolved} {ver_str} | auth={'OK' if ok else 'NOT SIGNED IN'}")

    if backend == "claude":
        auth = subprocess.run([resolved, "auth", "status"], text=True, capture_output=True, check=False)
        logged_in = False
        try:
            data = json.loads(auth.stdout or "{}")
            logged_in = bool(data.get("loggedIn"))
        except json.JSONDecodeError:
            logged_in = auth.returncode == 0
        has_key = bool(os.environ.get("ANTHROPIC_API_KEY"))
        ok = logged_in or has_key
        status = "OK" if logged_in else ("API_KEY" if has_key else "NOT SIGNED IN (`claude auth login`)")
        return CheckResult(name, ok, f"{resolved} {ver_str} | auth={status}")

    if backend == "codex":
        auth = subprocess.run([resolved, "login", "status"], text=True, capture_output=True, check=False)
        logged_in = auth.returncode == 0
        has_key = bool(os.environ.get("OPENAI_API_KEY"))
        ok = logged_in or has_key
        status = (auth.stdout.strip() or "OK") if logged_in else ("API_KEY" if has_key else "NOT SIGNED IN (`codex login`)")
        return CheckResult(name, ok, f"{resolved} {ver_str} | auth={status}")

    return CheckResult(name, False, f"Unknown backend {backend!r}")


def run_doctor(cfg: PulseConfig, *, live: bool = False) -> list[CheckResult]:
    results: list[CheckResult] = []

    # 1. Python
    py_ok = sys.version_info >= (3, 11)
    results.append(CheckResult("python", py_ok, f"{sys.version.split()[0]} (>=3.11 required)"))

    # 2. Configured agent backend CLI(s) & auth
    main_be = cfg.agy.resolved_backend("main")
    checked_backends: list[tuple[str, str]] = [(main_be, "main")]
    if cfg.agy.triage_enabled:
        triage_be = cfg.agy.resolved_backend("triage")
        if triage_be != main_be:
            checked_backends.append((triage_be, "triage"))
    for be, lane in checked_backends:
        results.append(_check_backend(cfg, be, lane))

    # 3. Home & permissions
    env_file = cfg.home_dir / ".env"
    if env_file.exists():
        ok_perm = _mode_ok(env_file, 0o600)
        results.append(
            CheckResult(
                "dotenv-perms",
                ok_perm,
                f"{env_file} mode={oct(stat.S_IMODE(env_file.stat().st_mode))} (expect 0o600)",
                warn=not ok_perm,
            )
        )
    else:
        results.append(CheckResult("dotenv-perms", True, f"{env_file} not created yet", warn=True))

    # 4. Workspace hooks
    ws = cfg.resolved_workspace
    git_dir = ws / ".git"
    active_backends = {b for b, _ in checked_backends}
    hook_parts: list[str] = []
    ws_ok = git_dir.exists()
    if "agy" in active_backends:
        agy_ok = (ws / ".agents" / "hooks.json").is_file()
        ws_ok = ws_ok and agy_ok
        hook_parts.append(f"agy={'ok' if agy_ok else 'missing'}")
    if "claude" in active_backends:
        cl_ok = (ws / "CLAUDE.md").is_file() and cfg.claude_settings_path("main").is_file()
        ws_ok = ws_ok and cl_ok
        hook_parts.append(f"claude={'ok' if cl_ok else 'missing'}")
    if "codex" in active_backends or "openrouter" in active_backends:
        cx_ok = (ws / "AGENTS.md").is_file() and (ws / ".codex" / "hooks.json").is_file()
        ws_ok = ws_ok and cx_ok
        label = "codex/openrouter" if active_backends & {"codex", "openrouter"} == {"codex", "openrouter"} else ("openrouter" if "openrouter" in active_backends else "codex")
        hook_parts.append(f"{label}={'ok' if cx_ok else 'missing'}")
    results.append(
        CheckResult(
            "workspace",
            ws_ok,
            f"{ws} ({', '.join(hook_parts)}, git={'ok' if git_dir.exists() else 'missing'})",
        )
    )

    # 5. Telegram config
    if cfg.telegram.enabled:
        has_tok = bool(cfg.telegram.bot_token())
        has_users = bool(cfg.telegram.allowed_users)
        detail = f"token={'set' if has_tok else 'MISSING'} | allowed_users={len(cfg.telegram.allowed_users)} | chat_id={cfg.telegram.chat_id or '(auto)'}"
        tg_ok = has_tok and has_users
        if live and has_tok:
            store = PulseStore(cfg.db_path)
            try:
                client = TelegramClient(cfg.telegram, store=store, attachments_dir=cfg.resolved_workspace / "inbox" / "attachments")
                me = asyncio.run(client.get_me())
                detail += f" | bot=@{me.get('username', '?')}"
            except Exception as exc:
                tg_ok = False
                detail += f" | getMe FAILED: {exc}"
            finally:
                store.close()
        results.append(CheckResult("telegram", tg_ok, detail))
    else:
        results.append(CheckResult("telegram", True, "disabled", warn=True))

    # 6. Optional sensors summary
    results.append(
        CheckResult(
            "email-sensor",
            (not cfg.email.enabled) or bool(cfg.email.host and cfg.email.username and cfg.email.password()),
            f"enabled={cfg.email.enabled} host={cfg.email.host or '-'} idle={cfg.email.use_idle}",
        )
    )
    results.append(
        CheckResult(
            "calendar-sensor",
            (not cfg.calendar.enabled) or bool(cfg.calendar.sources),
            f"enabled={cfg.calendar.enabled} sources={len(cfg.calendar.sources)}",
        )
    )
    results.append(
        CheckResult(
            "webhook-sensor",
            (not cfg.webhook.enabled) or (not cfg.webhook.require_auth) or bool(cfg.webhook.default_secret() or any(r.secret() for r in cfg.webhook.routes.values())),
            f"enabled={cfg.webhook.enabled} bind={cfg.webhook.host}:{cfg.webhook.port} auth={cfg.webhook.require_auth}",
        )
    )
    results.append(
        CheckResult(
            "android-sensor",
            (not cfg.android.enabled) or (not cfg.android.require_auth) or bool(cfg.android.token()),
            f"enabled={cfg.android.enabled} bind={cfg.android.host}:{cfg.android.port} auth={cfg.android.require_auth} token={'set' if cfg.android.token() else 'MISSING'}",
        )
    )

    # 7. Companion CLI skills (himalaya, git)
    him = shutil.which("himalaya")
    results.append(CheckResult("himalaya", True, him or "not found (optional)", warn=him is None))

    return results
