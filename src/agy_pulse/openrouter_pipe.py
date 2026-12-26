"""OpenRouter backend: runs the Codex app-server harness against OpenRouter's API."""

from __future__ import annotations

import logging
import os

from agy_pulse.codex_pipe import CodexPipeWorker
from agy_pulse.config import DEFAULT_OPENROUTER_API_KEY_ENV, DEFAULT_OPENROUTER_BASE_URL

log = logging.getLogger(__name__)

OPENROUTER_PROVIDER_ID = "openrouter"


class OpenRouterPipeWorker(CodexPipeWorker):
    """Codex app-server worker pointed at OpenRouter via a custom model provider.

    OpenRouter has no dedicated agent CLI, so this backend reuses the Codex
    app-server harness (tools, approvals, thread resume) with `-c` provider
    overrides that route model calls to OpenRouter's OpenAI-compatible API.
    """

    backend: str = "openrouter"

    def provider_config_args(self) -> list[str]:
        base_url = (self.pipe_cfg.openrouter_base_url or "").strip() or DEFAULT_OPENROUTER_BASE_URL
        env_key = (self.pipe_cfg.openrouter_api_key_env or "").strip() or DEFAULT_OPENROUTER_API_KEY_ENV
        pid = OPENROUTER_PROVIDER_ID
        return [
            "-c",
            f'model_provider="{pid}"',
            "-c",
            f'model_providers.{pid}.name="OpenRouter"',
            "-c",
            f'model_providers.{pid}.base_url="{base_url}"',
            "-c",
            f'model_providers.{pid}.env_key="{env_key}"',
        ]

    def build_env(self) -> dict[str, str]:
        env = super().build_env()
        key_name = (self.pipe_cfg.openrouter_api_key_env or "").strip() or DEFAULT_OPENROUTER_API_KEY_ENV
        # scrub_env_for_agy strips dotenv-loaded secrets, but the Codex harness
        # needs this single key to authenticate against OpenRouter.
        api_key = os.environ.get(key_name, "").strip()
        if api_key:
            env[key_name] = api_key
        else:
            log.warning(
                "[openrouter/%s] %s is not set; OpenRouter requests will fail until it is configured",
                self.lane,
                key_name,
            )
        return env
