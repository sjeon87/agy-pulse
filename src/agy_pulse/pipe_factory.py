"""Backend factory creating agy, claude, codex, or openrouter persistent pipe workers."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from agy_pulse.agy_pipe import AgyPipeWorker, ApprovalHandler, BasePipeWorker
from agy_pulse.claude_pipe import ClaudePipeWorker
from agy_pulse.codex_pipe import CodexPipeWorker
from agy_pulse.config import PulseConfig
from agy_pulse.openrouter_pipe import OpenRouterPipeWorker


def create_pipe_worker(
    cfg: PulseConfig,
    *,
    lane: str,
    workspace_dir: Path,
    backend_override: str | None = None,
    model_override: str | None = None,
    socket_path: Path | None = None,
    on_conversation_id: Callable[[str], None] | None = None,
    approval_handler: ApprovalHandler | None = None,
) -> BasePipeWorker:
    """Instantiate the configured backend worker (`agy`, `claude`, `codex`, or `openrouter`) for a lane."""
    backend = (backend_override or cfg.agy.resolved_backend(lane)).strip().lower()
    model = (
        model_override
        if model_override is not None
        else cfg.agy.resolved_model(lane, backend_override=backend)
    )
    is_triage = lane == "triage"
    settings_path = cfg.claude_settings_path(lane) if backend == "claude" else cfg.runtime_settings_path
    common = dict(
        lane=lane,
        model=model,
        workspace_dir=workspace_dir,
        settings_path=settings_path,
        socket_path=socket_path or cfg.socket_path,
        home_dir=cfg.home_dir,
        pipe_cfg=cfg.agy,
        hook_timeout_seconds=15 if is_triage else cfg.policy.hook_timeout_seconds,
        sandbox=True if is_triage else cfg.agy.sandbox,
        mode="plan" if is_triage else cfg.agy.mode,
        extra_dirs=[] if is_triage else cfg.agy.extra_dirs,
        on_conversation_id=on_conversation_id,
        approval_handler=approval_handler,
    )
    if backend == "agy":
        return AgyPipeWorker(**common)
    if backend == "claude":
        return ClaudePipeWorker(**common)
    if backend == "codex":
        return CodexPipeWorker(**common)
    if backend == "openrouter":
        return OpenRouterPipeWorker(**common)
    raise ValueError(f"Unsupported backend {backend!r}; expected 'agy', 'claude', 'codex', or 'openrouter'")
