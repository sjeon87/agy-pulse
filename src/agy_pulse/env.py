"""Environment (.env) loading and single-instance file locking."""

from __future__ import annotations

import fcntl
import os
from pathlib import Path
from typing import TextIO

LOADED_DOTENV_KEYS: set[str] = set()
LOADED_SECRET_VALUES: set[str] = set()

_SECRET_KEY_HINTS = (
    "TOKEN",
    "SECRET",
    "PASSWORD",
    "PASSWD",
    "API_KEY",
    "APIKEY",
    "AUTH",
    "PRIVATE_KEY",
    "CREDENTIAL",
)


def parse_dotenv(text: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if not key:
            continue
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        result[key] = val
    return result


def load_dotenv_files(*paths: Path) -> list[Path]:
    """Load .env files in order without overwriting existing environment variables."""
    loaded: list[Path] = []
    for path in paths:
        try:
            resolved = path.expanduser()
            if not resolved.is_file():
                continue
            entries = parse_dotenv(resolved.read_text(encoding="utf-8"))
        except OSError:
            continue
        for key, val in entries.items():
            if key not in os.environ:
                os.environ[key] = val
                LOADED_DOTENV_KEYS.add(key)
            if val and len(val) >= 8 and any(h in key.upper() for h in _SECRET_KEY_HINTS):
                LOADED_SECRET_VALUES.add(val)
        loaded.append(resolved)
    return loaded


def scrub_env_for_agy(base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Remove daemon secrets so the agy subprocess cannot read or leak them."""
    env = dict(base_env if base_env is not None else os.environ)
    for key in list(env.keys()):
        upper = key.upper()
        if key in LOADED_DOTENV_KEYS:
            env.pop(key, None)
            continue
        if upper.startswith(("TELEGRAM_", "AGY_PULSE_SECRET", "PULSE_EMAIL_", "PULSE_WEBHOOK_", "PULSE_CALDAV_")):
            env.pop(key, None)
    return env


class ProcessLock:
    """Advisory OS kernel lock (fcntl.flock) preventing duplicate daemon instances."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._fp: TextIO | None = None

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fp = self.path.open("a+", encoding="utf-8")
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass
        try:
            fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            fp.close()
            raise RuntimeError(f"Another agy-pulse daemon is already running (lock: {self.path})") from exc
        fp.seek(0)
        fp.truncate()
        fp.write(f"{os.getpid()}\n")
        fp.flush()
        self._fp = fp

    def release(self) -> None:
        if self._fp is None:
            return
        try:
            fcntl.flock(self._fp.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            self._fp.close()
        finally:
            self._fp = None

    def __enter__(self) -> ProcessLock:
        self.acquire()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()
