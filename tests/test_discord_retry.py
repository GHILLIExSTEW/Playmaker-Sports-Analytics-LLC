import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, call

import discord
import pytest

import src.discord_retry as module


def http_error(status, headers=None):
    return discord.HTTPException(
        SimpleNamespace(status=status, reason="Discord unavailable", headers=headers or {}), "Try later",
    )


@pytest.mark.parametrize(("error", "delay"), [
    (http_error(503), 5),
    (http_error(429), 30),
    (http_error(429, {"Retry-After": "45.5"}), 45.5),
    (discord.RateLimited(40), 40),
])
def test_safe_operation_recovers_with_backoff(monkeypatch, error, delay):
    sleep = AsyncMock()
    monkeypatch.setattr(module.asyncio, "sleep", sleep)
    operation = AsyncMock(side_effect=[error, "result"])

    assert asyncio.run(module.retry_discord(operation, 123, required=True)) == "result"
    assert operation.await_args_list == [call(123, required=True)] * 2
    sleep.assert_awaited_once_with(delay)


def test_persistent_failure_exhausts_retries_and_raises_original_error(monkeypatch):
    sleep = AsyncMock()
    monkeypatch.setattr(module.asyncio, "sleep", sleep)
    error = http_error(503)
    operation = AsyncMock(side_effect=error)

    with pytest.raises(discord.HTTPException) as raised:
        asyncio.run(module.retry_discord(operation))

    assert raised.value is error
    assert operation.await_count == 3
    assert sleep.await_args_list == [call(5), call(15)]


@pytest.mark.parametrize("error", [
    http_error(400), http_error(403), http_error(404),
    http_error(429, {"Retry-After": "120"}), discord.RateLimited(120),
    RuntimeError("configuration error"),
])
def test_permanent_errors_and_long_rate_limits_are_not_retried(monkeypatch, error):
    sleep = AsyncMock()
    monkeypatch.setattr(module.asyncio, "sleep", sleep)
    operation = AsyncMock(side_effect=error)

    with pytest.raises(type(error)) as raised:
        asyncio.run(module.retry_discord(operation))

    assert raised.value is error
    operation.assert_awaited_once()
    sleep.assert_not_awaited()


def test_history_restarts_failed_pagination_without_duplicate_results(monkeypatch):
    monkeypatch.setattr(module.asyncio, "sleep", AsyncMock())
    attempts = 0

    async def history(*, limit):
        nonlocal attempts
        assert limit is None
        attempts += 1
        yield 1
        if attempts == 1:
            raise http_error(503)
        yield 2

    assert asyncio.run(module.read_discord_history(history, limit=None)) == [1, 2]
    assert attempts == 2
