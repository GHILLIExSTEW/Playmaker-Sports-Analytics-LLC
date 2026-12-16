from __future__ import annotations

from collections.abc import Iterable

import discord

from src.config import FREE_PLAYS_CHANNEL_ID


async def play_thread(forum: discord.ForumChannel, message_id: int) -> discord.Thread | None:
    # Forum starters share their thread ID. Archived threads may not be cached.
    if message_id < forum.id:
        return None
    try:
        thread = forum.guild.get_thread(message_id) or await forum.guild.fetch_channel(message_id)
    except discord.NotFound:
        return None
    if isinstance(thread, discord.Thread) and thread.parent_id == forum.id:
        return thread
    return None


async def find_free_play_reply(guild: discord.Guild | None, play: dict) -> discord.Message | None:
    forum = guild.get_channel(FREE_PLAYS_CHANNEL_ID) if guild is not None else None
    if not isinstance(forum, discord.ForumChannel):
        return None
    return await find_play_message([forum], int(play["message_id"]), free_play_thread_id=play["free_play_thread_id"])


async def find_play_message(
    channels: Iterable[discord.TextChannel | discord.ForumChannel], message_id: int,
    *, viewer: discord.Member | None = None, free_play_thread_id: str | None = None,
) -> discord.Message | None:
    for channel in channels:
        if free_play_thread_id and (not isinstance(channel, discord.ForumChannel) or channel.id != FREE_PLAYS_CHANNEL_ID):
            continue
        if viewer is not None:
            permissions = channel.permissions_for(viewer)
            if not permissions.view_channel or not permissions.read_message_history:
                continue
        try:
            if isinstance(channel, discord.ForumChannel):
                thread = await play_thread(channel, int(free_play_thread_id or message_id))
                if thread is None:
                    continue
                return await thread.fetch_message(message_id)
            return await channel.fetch_message(message_id)
        except (discord.NotFound, discord.Forbidden):
            continue
    return None


async def prepare_play_edit(message: discord.Message) -> None:
    channel = getattr(message, "channel", None)
    if isinstance(channel, discord.Thread) and channel.archived:
        if channel.locked:
            raise RuntimeError(f"Play thread {channel.id} is locked; staff must unlock it before updating the card.")
        await channel.edit(archived=False, reason="Update official play card")
