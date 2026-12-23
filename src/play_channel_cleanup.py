from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import date, datetime, timezone

import discord
from discord.ext import commands, tasks

from src.config import FREE_PLAYS_CHANNEL_ID, GUILD_ID, OFFICIAL_CHANNEL_ID
from src.datetime_utils import parse_iso_datetime
from src.discord_retry import read_discord_history, retry_discord
from src.services.play_features_service import EASTERN, SETTLED_RESULTS
from src.services.supabase_service import supabase_service

logger = logging.getLogger("official_play_bot")
PLAY_COLUMNS = "id,status,created_at,message_id,free_play_thread_id"
REQUIRED_PERMISSIONS = ("view_channel", "read_message_history", "manage_threads")


def posted_day(play: dict) -> date | None:
    if not play.get("created_at"):
        return None
    return parse_iso_datetime(play["created_at"]).astimezone(EASTERN).date()


class PlayChannelCleanupStore:
    def plays_for_threads(self, thread_ids: list[int]) -> list[dict]:
        plays: dict[int, dict] = {}
        for start in range(0, len(thread_ids), 100):
            batch = [str(value) for value in thread_ids[start:start + 100]]
            for column in ("message_id", "free_play_thread_id"):
                rows = supabase_service._execute(
                    lambda column=column: supabase_service._ensure_client().table("plays")
                    .select(PLAY_COLUMNS).in_(column, batch).execute()
                ).data or []
                for row in rows:
                    plays[int(row["id"])] = row
        return list(plays.values())

    def bang_held(self, play_ids: list[int]) -> set[int]:
        """Plays whose BANG is queued, in flight, failed or uncertain still need their original card."""
        held: set[int] = set()
        for start in range(0, len(play_ids), 100):
            batch = play_ids[start:start + 100]
            events = supabase_service._execute(
                lambda: supabase_service._ensure_client().table("play_bang_events")
                .select("play_id").in_("play_id", batch).execute()
            ).data or []
            notices = supabase_service._execute(
                lambda: supabase_service._ensure_client().table("play_bang_notifications")
                .select("play_id").in_("play_id", batch).eq("is_test", False).neq("state", "delivered").execute()
            ).data or []
            held.update(int(row["play_id"]) for row in [*events, *notices])
        return held


class PlayChannelCleanup(commands.Cog):
    """Clears each play forum's posts once their Eastern posting day is over and fully settled."""

    def __init__(
        self, bot: commands.Bot, *, resolve_channel: Callable[..., Awaitable],
        staff_alert: Callable[[str, str], Awaitable[None]], get_testing: Callable[[], bool],
        store: PlayChannelCleanupStore | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self.bot, self.resolve_channel = bot, resolve_channel
        self.staff_alert, self.get_testing = staff_alert, get_testing
        self.store = store if store is not None else PlayChannelCleanupStore()
        self.now = now if now is not None else (lambda: datetime.now(timezone.utc))
        self.alerted: dict[str, str] = {}

    async def cog_load(self) -> None:
        if self.bot.is_ready():
            await self.on_ready()

    def cog_unload(self) -> None:
        self.clear_settled_days.cancel()

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        if not self.clear_settled_days.is_running():
            self.clear_settled_days.start()

    @tasks.loop(minutes=5)
    async def clear_settled_days(self) -> None:
        if self.get_testing():
            return
        today = self.now().astimezone(EASTERN).date()
        for channel_id, setting in ((OFFICIAL_CHANNEL_ID, "OFFICIAL_CHANNEL_ID"), (FREE_PLAYS_CHANNEL_ID, "FREE_PLAYS_CHANNEL_ID")):
            key = f"play_channel_cleanup:{setting}"
            try:
                deleted = await self.clear_forum(channel_id, setting, today)
            except Exception as exc:
                logger.exception("play_channel_cleanup_failed setting=%s", setting)
                text = f"Daily {setting} clear failed: `{str(exc)[:1500]}`. Settled posts stay up until it succeeds."
                # The job runs every 5 minutes; repeat an alert only when the failure changes.
                if self.alerted.get(key) != text:
                    self.alerted[key] = text
                    await self.staff_alert(key, text)
                continue
            self.alerted.pop(key, None)
            if deleted:
                logger.info("play_channel_cleanup_complete setting=%s deleted=%s", setting, deleted)

    @clear_settled_days.before_loop
    async def before_clear_settled_days(self) -> None:
        await self.bot.wait_until_ready()

    async def clear_forum(self, channel_id: int | None, setting: str, today: date) -> int:
        forum = await retry_discord(self.resolve_channel, channel_id, setting, required=True)
        if not isinstance(forum, discord.ForumChannel):
            raise RuntimeError(f"{setting} must be a forum channel.")
        if forum.guild.id != GUILD_ID:
            raise RuntimeError(f"{setting} must belong to the configured guild.")
        permissions = forum.permissions_for(forum.guild.me)
        missing = [name for name in REQUIRED_PERMISSIONS if not getattr(permissions, name)]
        if missing:
            raise RuntimeError(f"The bot is missing {', '.join(missing)} in {setting}.")
        threads = {thread.id: thread for thread in forum.threads if thread.parent_id == forum.id}
        for thread in await read_discord_history(forum.archived_threads, limit=None):
            threads.setdefault(thread.id, thread)
        if not threads:
            return 0
        linked: dict[int, dict[int, dict]] = {}
        for play in await asyncio.to_thread(self.store.plays_for_threads, list(threads)):
            for column in ("message_id", "free_play_thread_id"):
                if play.get(column) and int(play[column]) in threads:
                    linked.setdefault(int(play[column]), {})[int(play["id"])] = play
        # Pinned tickets count toward settlement, but their threads are never deleted.
        days = {play_id: posted_day(play) for plays in linked.values() for play_id, play in plays.items()}
        blocked = {
            days[play_id] for plays in linked.values() for play_id, play in plays.items()
            if days[play_id] is None or days[play_id] >= today or play.get("status") not in SETTLED_RESULTS
        }
        ready = [thread_id for thread_id, plays in linked.items() if not any(days[play_id] in blocked for play_id in plays)]
        if not ready:
            return 0
        held = await asyncio.to_thread(self.store.bang_held, sorted({play_id for thread_id in ready for play_id in linked[thread_id]}))
        deleted = 0
        for thread_id in ready:
            if threads[thread_id].flags.pinned or held.intersection(linked[thread_id]):
                continue
            if self.get_testing():
                break
            try:
                await retry_discord(
                    threads[thread_id].delete, reason="Daily clear: every ticket from this day has settled",
                )
            except discord.NotFound:
                continue
            deleted += 1
        return deleted
