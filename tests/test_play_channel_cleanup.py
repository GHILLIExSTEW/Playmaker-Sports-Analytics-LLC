import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import pytest

import src.play_channel_cleanup as module
from src.play_channel_cleanup import PlayChannelCleanup

DEC_13, DEC_14, DEC_15 = "2026-12-13T17:00:00+00:00", "2026-12-15T01:00:00+00:00", "2026-12-15T18:00:00Z"


def thread(thread_id, parent_id, pinned=False):
    item = Mock(spec=discord.Thread)
    item.id, item.parent_id = thread_id, parent_id
    item.flags = SimpleNamespace(pinned=pinned)
    item.delete = AsyncMock()
    return item


def forum(channel_id, active, archived=(), manage_threads=True):
    channel = Mock(spec=discord.ForumChannel)
    channel.id = channel_id
    channel.guild = SimpleNamespace(id=123, me=object())
    channel.permissions_for.return_value = SimpleNamespace(
        view_channel=True, read_message_history=True, manage_threads=manage_threads,
    )
    channel.threads = list(active)

    async def history(**kwargs):
        assert kwargs == {"limit": None}
        for item in archived:
            yield item

    channel.archived_threads = history
    return channel


def play(play_id, status, created_at, message_id=None, free_play_thread_id=None):
    return {
        "id": play_id, "status": status, "created_at": created_at,
        "message_id": str(message_id or play_id), "free_play_thread_id": free_play_thread_id and str(free_play_thread_id),
    }


def make_cog(monkeypatch, channels, plays, held=()):
    monkeypatch.setattr(module, "GUILD_ID", 123)
    monkeypatch.setattr(module, "OFFICIAL_CHANNEL_ID", 111)
    monkeypatch.setattr(module, "FREE_PLAYS_CHANNEL_ID", 222)
    store = Mock()
    store.plays_for_threads.side_effect = lambda ids: [
        row for row in plays if {row["message_id"], row["free_play_thread_id"]} & {str(value) for value in ids}
    ]
    store.bang_held.side_effect = lambda ids: set(held) & set(ids)
    resolve = AsyncMock(side_effect=lambda channel_id, *args, **kwargs: channels[channel_id])
    return PlayChannelCleanup(
        Mock(), resolve_channel=resolve, staff_alert=AsyncMock(), get_testing=Mock(return_value=False),
        store=store,
    )


def test_clears_settled_threads_independently_in_each_forum(monkeypatch):
    official = {thread_id: thread(thread_id, 111) for thread_id in range(1, 9)}
    official[7].flags.pinned = True
    free = {thread_id: thread(thread_id, 222) for thread_id in (20, 21)}
    plays = [
        play(1, "win", DEC_14),  # Dec 14 Eastern, though Dec 15 in UTC
        play(2, "loss", DEC_14),  # archived
        play(3, "win", DEC_14),  # BANG not delivered yet
        play(4, "loss", DEC_13), play(5, "regraded", DEC_13),
        play(6, "win", datetime.now(timezone.utc).isoformat()),  # posted today
        play(7, "void", DEC_13),  # pinned
        play(20, "void", DEC_13, message_id=2001, free_play_thread_id=20),
        play(21, "loss", DEC_13),
    ]
    channels = {
        111: forum(111, [official[i] for i in (1, 3, 4, 5, 6, 7, 8)], archived=[official[2]]),
        222: forum(222, free.values()),
    }
    cog = make_cog(monkeypatch, channels, plays, held={3})

    asyncio.run(cog.clear_settled_plays.coro(cog))

    deleted = {item.id for item in [*official.values(), *free.values()] if item.delete.await_count}
    assert deleted == {1, 2, 4, 6, 20, 21}
    assert cog.store.bang_held.call_args_list[0].args[0] == [1, 2, 3, 4, 6, 7]
    cog.staff_alert.assert_not_awaited()


def test_pinned_ticket_does_not_block_other_settled_threads(monkeypatch):
    pinned, settled = thread(20, 222, pinned=True), thread(21, 222)
    ticket = play(20, "open", DEC_14, message_id=2001, free_play_thread_id=20)
    channels = {111: forum(111, []), 222: forum(222, [pinned], archived=[settled])}
    cog = make_cog(monkeypatch, channels, [ticket, play(21, "loss", DEC_14)])

    asyncio.run(cog.clear_settled_plays.coro(cog))
    settled.delete.assert_awaited_once()
    pinned.delete.assert_not_awaited()

    ticket["status"] = "void"
    channels[222] = forum(222, [pinned])
    asyncio.run(cog.clear_settled_plays.coro(cog))
    pinned.delete.assert_not_awaited()
    cog.staff_alert.assert_not_awaited()


def test_thread_waits_until_all_linked_plays_settle(monkeypatch):
    shared = thread(1, 111)
    ticket = play(2, "open", DEC_15, message_id=1)
    channels = {111: forum(111, [shared]), 222: forum(222, [])}
    cog = make_cog(monkeypatch, channels, [play(1, "win", DEC_15), ticket])

    asyncio.run(cog.clear_settled_plays.coro(cog))
    shared.delete.assert_not_awaited()

    ticket["status"] = "loss"
    asyncio.run(cog.clear_settled_plays.coro(cog))
    shared.delete.assert_awaited_once()


def test_testing_mode_never_clears_play_forums(monkeypatch):
    cog = make_cog(monkeypatch, {}, [])
    cog.get_testing.return_value = True
    asyncio.run(cog.clear_settled_plays.coro(cog))
    cog.resolve_channel.assert_not_awaited()


def test_forum_failure_alerts_once_and_does_not_stop_the_other_forum(monkeypatch):
    blocked, free = thread(1, 111), thread(20, 222)
    channels = {111: forum(111, [blocked], manage_threads=False), 222: forum(222, [free])}
    cog = make_cog(monkeypatch, channels, [play(1, "win", DEC_14), play(20, "loss", DEC_14)])

    asyncio.run(cog.clear_settled_plays.coro(cog))
    asyncio.run(cog.clear_settled_plays.coro(cog))

    blocked.delete.assert_not_awaited()
    free.delete.assert_awaited()
    cog.staff_alert.assert_awaited_once()
    assert cog.staff_alert.call_args.args[0] == "play_channel_cleanup:OFFICIAL_CHANNEL_ID"
    assert "manage_threads" in cog.staff_alert.call_args.args[1]


@pytest.mark.parametrize("failure", ["resolve", "history", "delete", "deleted-after-timeout"])
def test_transient_discord_failures_recover_without_staff_alert(monkeypatch, failure):
    monkeypatch.setattr("src.discord_retry.asyncio.sleep", AsyncMock())
    settled = thread(1, 111)
    channels = {111: forum(111, [settled]), 222: forum(222, [])}
    cog = make_cog(monkeypatch, channels, [play(1, "win", DEC_14)])
    error = discord.DiscordServerError(
        SimpleNamespace(status=503, reason="Service Unavailable", headers={}), "upstream timeout",
    )
    if failure == "resolve":
        cog.resolve_channel.side_effect = [error, channels[111], channels[222]]
    elif failure == "history":
        attempts = 0

        async def history(**kwargs):
            nonlocal attempts
            attempts += 1
            yield settled
            if attempts == 1:
                raise error

        channels[111].archived_threads = history
    elif failure == "delete":
        settled.delete.side_effect = [error, None]
    else:
        missing = discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown Channel")
        settled.delete.side_effect = [error, missing]

    asyncio.run(cog.clear_settled_plays.coro(cog))

    assert settled.delete.await_count == (2 if failure in {"delete", "deleted-after-timeout"} else 1)
    cog.staff_alert.assert_not_awaited()
