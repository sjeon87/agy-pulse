"""Base interface for all agy-pulse sensors."""

from __future__ import annotations

from abc import ABC, abstractmethod
import asyncio
from collections.abc import Awaitable, Callable

from agy_pulse.types import Event

EmitFn = Callable[[Event], Awaitable[None]]


class Sensor(ABC):
    name: str = "sensor"

    @abstractmethod
    async def run(self, emit: EmitFn, stop_event: asyncio.Event) -> None:
        """Long-running coroutine emitting normalized Events until stop_event is set."""
