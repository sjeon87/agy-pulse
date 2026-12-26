"""macOS launchd LaunchAgent service management for agy-pulse."""

from __future__ import annotations

import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys

from agy_pulse.config import SUPPORTED_BACKENDS, PulseConfig

SERVICE_LABEL = "com.agy-pulse.daemon"


def plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{SERVICE_LABEL}.plist"


def build_plist(cfg: PulseConfig) -> dict[str, object]:
    home = str(Path.home())
    venv_bin = str(Path(sys.executable).parent)
    path_parts = [
        venv_bin,
        f"{home}/.local/bin",
        "/opt/homebrew/bin",
        "/usr/local/bin",
        "/usr/bin",
        "/bin",
        "/usr/sbin",
        "/sbin",
    ]
    # Capture non-standard CLI dirs (e.g. nvm/volta/mise for codex) so launchd can find them.
    candidates = [
        *SUPPORTED_BACKENDS,
        cfg.agy.binary,
        cfg.agy.main_binary,
        cfg.agy.triage_binary,
    ]
    for name in candidates:
        if not name:
            continue
        found = shutil.which(name)
        if found:
            # PATH must contain the directory holding the command name itself (unresolved),
            # plus the resolved target directory for wrappers that expect their real path.
            for parent in (str(Path(found).parent), str(Path(found).resolve().parent)):
                if parent not in path_parts:
                    path_parts.insert(1, parent)
    env_path = ":".join(path_parts)
    cfg.logs_dir.mkdir(parents=True, exist_ok=True)
    return {
        "Label": SERVICE_LABEL,
        "ProgramArguments": [sys.executable, "-m", "agy_pulse", "run"],
        "EnvironmentVariables": {
            "PATH": env_path,
            "AGY_PULSE_HOME": str(cfg.home_dir),
            "PYTHONUNBUFFERED": "1",
        },
        "WorkingDirectory": str(cfg.home_dir),
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 10,
        "StandardOutPath": str(cfg.logs_dir / "daemon.out.log"),
        "StandardErrorPath": str(cfg.logs_dir / "daemon.err.log"),
    }


def _launchctl(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["launchctl", *args], text=True, capture_output=True, check=False)


def _domain_target() -> str:
    return f"gui/{os.getuid()}"


def install_service(cfg: PulseConfig) -> Path:
    dest = plist_path()
    dest.parent.mkdir(parents=True, exist_ok=True)
    data = build_plist(cfg)
    with dest.open("wb") as fp:
        plistlib.dump(data, fp)
    _launchctl("bootout", f"{_domain_target()}/{SERVICE_LABEL}")
    res = _launchctl("bootstrap", _domain_target(), str(dest))
    if res.returncode != 0:
        # Fallback for older launchctl behavior
        _launchctl("load", "-w", str(dest))
    return dest


def uninstall_service() -> bool:
    dest = plist_path()
    _launchctl("bootout", f"{_domain_target()}/{SERVICE_LABEL}")
    if dest.exists():
        dest.unlink()
        return True
    return False


def start_service() -> subprocess.CompletedProcess[str]:
    return _launchctl("kickstart", "-k", f"{_domain_target()}/{SERVICE_LABEL}")


def stop_service() -> subprocess.CompletedProcess[str]:
    return _launchctl("bootout", f"{_domain_target()}/{SERVICE_LABEL}")


def restart_service(cfg: PulseConfig) -> subprocess.CompletedProcess[str]:
    dest = plist_path()
    if not dest.exists():
        install_service(cfg)
    return _launchctl("kickstart", "-k", f"{_domain_target()}/{SERVICE_LABEL}")


def service_status() -> str:
    dest = plist_path()
    res = _launchctl("print", f"{_domain_target()}/{SERVICE_LABEL}")
    loaded = res.returncode == 0
    pid = "-"
    state = "stopped"
    if loaded:
        for line in res.stdout.splitlines():
            s = line.strip()
            if s.startswith("pid ="):
                pid = s.split("=", 1)[1].strip()
            elif s.startswith("state ="):
                state = s.split("=", 1)[1].strip()
    return f"plist: {dest} ({'installed' if dest.exists() else 'not installed'})\nloaded: {loaded}\nstate: {state}\npid: {pid}"
