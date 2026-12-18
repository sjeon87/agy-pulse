"""Environment and readiness diagnostics (`agy-pulse doctor`)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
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


def run_doctor(cfg: PulseConfig, *, live: bool = False) -> list[CheckResult]:
    results: list[CheckResult] = []

    # 1. Python
    py_ok = sys.version_info >= (3, 11)
    results.append(CheckResult("python", py_ok, f"{sys.version.split()[0]} (>=3.11 required)"))

    # 2. agy binary & login
    agy_bin = shutil.which(cfg.agy.binary)
    if not agy_bin:
        results.append(CheckResult("agy-cli", False, f"Binary {cfg.agy.binary!r} not found in PATH"))
    else:
        ver = subprocess.run([agy_bin, "--version"], text=True, capture_output=True, check=False)
        auth = subprocess.run([agy_bin, "login", "--status"], text=True, capture_output=True, check=False)
        results.append(
            CheckResult(
                "agy-cli",
                auth.returncode == 0,
                f"{agy_bin} v{ver.stdout.strip() or '?'} | auth={'OK' if auth.returncode == 0 else 'NOT SIGNED IN'}",
            )
        )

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
    hooks_json = cfg.resolved_workspace / ".agents" / "hooks.json"
    git_dir = cfg.resolved_workspace / ".git"
    results.append(
        CheckResult(
            "workspace",
            hooks_json.is_file() and git_dir.exists(),
            f"{cfg.resolved_workspace} (hooks={'ok' if hooks_json.is_file() else 'missing'}, git={'ok' if git_dir.exists() else 'missing'})",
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

    # 7. Companion CLI skills (himalaya, git)
    him = shutil.which("himalaya")
    results.append(CheckResult("himalaya", True, him or "not found (optional)", warn=him is None))

    return results
