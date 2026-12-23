from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import ParamSpec, TypeVar

import discord

logger = logging.getLogger("official_play_bot")
P = ParamSpec("P")
T = TypeVar("T")
RETRY_DELAYS = (5.0, 15.0)
MAX_RETRY_DELAY = 60.0
TRANSIENT_STATUSES = {429, 500, 502, 503, 504, 524}


async def retry_discord(operation: Callable[P, Awaitable[T]], *args: P.args, **kwargs: P.kwargs) -> T:
    """Retry only reads or idempotent Discord operations, never message/thread creation."""
    for attempt in range(len(RETRY_DELAYS) + 1):
        try:
            return await operation(*args, **kwargs)
        except (discord.HTTPException, discord.RateLimited) as exc:
            if isinstance(exc, discord.HTTPException) and exc.status not in TRANSIENT_STATUSES:
                raise
            if attempt == len(RETRY_DELAYS):
                raise
            delay = RETRY_DELAYS[attempt]
            if isinstance(exc, discord.HTTPException) and exc.status == 429:
                delay = max(delay, 30.0)
            if isinstance(exc, discord.RateLimited):
                retry_after = exc.retry_after
            else:
                retry_after = exc.response.headers.get("Retry-After")
            if retry_after is not None:
                try:
                    seconds = float(retry_after)
                except (TypeError, ValueError):
                    logger.warning("discord_retry_invalid_retry_after value=%r", retry_after)
                else:
                    if not math.isfinite(seconds) or seconds < 0:
                        logger.warning("discord_retry_invalid_retry_after value=%r", retry_after)
                    else:
                        delay = max(delay, seconds)
            if delay > MAX_RETRY_DELAY:
                raise
            logger.warning("discord_transient_retry attempt=%s delay=%s error=%s", attempt + 1, delay, exc)
            await asyncio.sleep(delay)
    raise AssertionError("Discord retry attempts exhausted without a result or exception")


async def read_discord_history(
    history: Callable[P, AsyncIterator[T]], *args: P.args, **kwargs: P.kwargs,
) -> list[T]:
    """Restart failed read-only pagination before callers act on any results."""
    async def collect() -> list[T]:
        return [item async for item in history(*args, **kwargs)]

    return await retry_discord(collect)
