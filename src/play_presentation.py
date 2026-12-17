from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

import discord
import httpx
from discord.ext import commands
from postgrest.exceptions import APIError

from src.config import (
    FREE_PLAY_ROLE_ID, FREE_PLAYS_CHANNEL_ID, HIGHROLLER_ROLE_ID, LOSS_REACTION, OFFICIAL_CHANNEL_ID,
    PARTIAL_REACTION, ROOKIE_ROLE_ID, VOID_REACTION, WIN_REACTION,
)
from src.play_channels import find_free_play_reply, find_play_message, prepare_play_edit
from src.play_settlement import SETTLEABLE_STATUSES
from src.services.official_play_service import OfficialPlayService
from src.services.play_features_service import PlayFeaturesService
from src.services.play_service import PlayService
from src.services.play_card_service import CARD_PREFIX, download_artwork, play_card_service

logger = logging.getLogger("official_play_bot")


def build_play_embed(payload: dict) -> discord.Embed:
    embed = discord.Embed(title=f"Play #{payload['play_id']} • Open", description=payload["summary"], color=discord.Color.blurple())
    embed.add_field(name="Units", value=f"{float(payload['units']):g}u", inline=True)
    embed.add_field(name="Odds", value=f"{int(payload['odds']):+d}", inline=True)
    embed.add_field(name="To win", value=f"{float(payload['to_win']):g}u", inline=True)
    if payload.get("stars"):
        embed.add_field(name="Team rating", value="⭐" * int(payload["stars"]), inline=False)
    if payload.get("play_text"):
        embed.add_field(name="Selections", value=payload["play_text"][:1024], inline=False)
    return embed


def play_image_url(message: discord.Message) -> str | None:
    image_url = next((embed.image.url for embed in message.embeds if embed.image and embed.image.url), None)
    if image_url:
        return image_url
    image = next(
        (item for item in getattr(message, "attachments", []) if (item.content_type or "").startswith("image/")),
        None,
    )
    return f"attachment://{image.filename}" if image is not None else None


def has_play_card_image(message: discord.Message, play_id: int) -> bool:
    filename = f"{CARD_PREFIX}{play_id}.png"
    url = play_image_url(message)
    return any(item.filename == filename for item in message.attachments) or (
        url is not None and url.partition("?")[0].endswith(f"/{filename}")
    )


def build_settled_play_embed(message: discord.Message, play_id: int, result: str) -> discord.Embed:
    embed = discord.Embed.from_dict(message.embeds[0].to_dict()) if message.embeds else discord.Embed(description=f"Bet result: **{result.upper()}**")
    for index in reversed(range(len(embed.fields))):
        field = embed.fields[index]
        if field.name.casefold() == "team":
            embed.remove_field(index)
        elif field.name.casefold() == "notes":
            embed.set_field_at(index, name="Selections", value=field.value, inline=field.inline)
    colors = {
        "win": discord.Color.green(), "loss": discord.Color.red(), "void": discord.Color.dark_grey(),
        "partial": discord.Color.orange(), "regraded": discord.Color.blurple(),
    }
    embed.title = f"Play #{play_id} • {result.title()}"
    embed.color = colors.get(result, discord.Color.blurple())
    if image_url := play_image_url(message):
        embed.set_image(url=image_url)
    return embed


def build_play_card_embed(message: discord.Message, play: dict) -> discord.Embed:
    embed = build_settled_play_embed(message, int(play["id"]), play["status"])
    units, odds = float(play["units"]), int(play["odds"])
    values = {
        "units": f"{units:g}u", "odds": f"{odds:+d}",
        "to win": f"{float(PlayService.calculate_to_win(units, odds)):g}u",
    }
    if play.get("play_text"):
        values["selections"] = str(play["play_text"])[:1024]
    for index, field in enumerate(embed.fields):
        key = field.name.casefold()
        if key in values:
            embed.set_field_at(index, name=field.name, value=values[key], inline=field.inline)
    return embed


def build_engagement_view(play_id: int, tails: int) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(discord.ui.Button(label=f"Tail ({tails})", emoji="🎯", style=discord.ButtonStyle.success, custom_id=f"pm:tail:{play_id}"))
    view.stop()
    return view


async def send_play_card(channel, payload: dict, **kwargs) -> discord.Message:
    if isinstance(channel, discord.ForumChannel):
        if channel.flags.require_tag:
            name = "Free Plays" if channel.id == FREE_PLAYS_CHANNEL_ID else "Official Picks"
            raise RuntimeError(f"Disable required tags in the {name} forum before publishing.")
        title = OfficialPlayService.open_play_label({**payload, "id": payload["play_id"], "user_name": None})
        post = await channel.create_thread(name=title, **kwargs)
        return post.message
    return await channel.send(**kwargs)


def capper_play_mentions(*, free_play: bool = False) -> dict:
    """Ping the Rookie role on capper plays and the Free Plays role on free-channel posts."""
    role_ids = [ROOKIE_ROLE_ID]
    if free_play and FREE_PLAY_ROLE_ID not in role_ids:
        role_ids.append(FREE_PLAY_ROLE_ID)
    return {
        "content": " ".join(f"<@&{role_id}>" for role_id in role_ids),
        "allowed_mentions": discord.AllowedMentions(
            everyone=False, users=False,
            roles=[discord.Object(id=role_id) for role_id in role_ids], replied_user=False,
        ),
    }


class PlayPresentation(commands.Cog):
    def __init__(
        self, bot: commands.Bot, *, official: OfficialPlayService, features: PlayFeaturesService,
        get_testing: Callable[[], bool], play_post_target: Callable[[], tuple[str, int | None]],
        resolve_channel: Callable[..., Awaitable], staff_alert: Callable[[str, str], Awaitable[None]],
    ) -> None:
        self.bot, self.official, self.features = bot, official, features
        self.get_testing, self.play_post_target = get_testing, play_post_target
        self.resolve_channel, self.staff_alert = resolve_channel, staff_alert
        self._capper_webhooks: dict[int, discord.Webhook] = {}
        self._webhook_lock = asyncio.Lock()
        self._checked_free_plays = False

    async def capper_webhook(self, channel) -> discord.Webhook:
        if isinstance(channel, discord.Thread):
            # Thread and forum-post messages belong to their parent channel's webhook.
            channel = channel.parent or await self.resolve_channel(channel.parent_id, "webhook parent channel", required=True)
        async with self._webhook_lock:
            if channel.id in self._capper_webhooks:
                return self._capper_webhooks[channel.id]
            if self.bot.user is None:
                raise RuntimeError("Bot identity is unavailable.")
            hooks = await channel.webhooks()
            hook = next((item for item in hooks if item.name == "Playmaker Capper Plays"
                         and item.user is not None and item.user.id == self.bot.user.id
                         and item.token), None)
            if hook is None:
                hook = await channel.create_webhook(name="Playmaker Capper Plays", reason="Capper play name/avatar attribution")
            self._capper_webhooks[channel.id] = hook
            return hook

    async def edit_play_message(self, message, **kwargs) -> None:
        if getattr(message, "webhook_id", None):
            hook = await self.capper_webhook(message.channel)
            if message.webhook_id != hook.id:
                raise ValueError("Refusing to edit a message from an unrelated webhook.")
            if kwargs.get("embed") is not None:
                kwargs["embed"].remove_author()
                if "attachments" not in kwargs:
                    image_url = kwargs["embed"].image.url
                    attachment = next((item for item in message.attachments if item.url == image_url), None)
                    if attachment is not None:
                        kwargs["embed"].set_image(url=f"attachment://{attachment.filename}")
            if isinstance(message.channel, discord.Thread):
                await prepare_play_edit(message)
                kwargs["thread"] = message.channel
            await hook.edit_message(message.id, **kwargs)
        else:
            await prepare_play_edit(message)
            await message.edit(**kwargs)

    async def publish_play_message(
        self, interaction: discord.Interaction, payload: dict,
        target: tuple[str, int | None] | None = None,
    ) -> discord.Message:
        setting_name, channel_id = target or self.play_post_target()
        channel = await self.resolve_channel(channel_id, setting_name, required=True)
        if channel is None:
            raise RuntimeError(f"{setting_name} is unavailable.")
        author = self.bot.user if payload.get("tracking_scope") == "official" else interaction.user
        if author is None:
            raise RuntimeError("Bot identity is unavailable.")
        if payload.get("tracking_scope") == "capper":
            slip = await asyncio.to_thread(download_artwork, payload["image_url"]) if payload.get("image_url") else None
            return await self.publish_capper_card(channel, interaction.guild, author, payload, slip=slip)

        embed = build_play_embed(payload)
        embed.set_author(
            name=author.display_name,
            icon_url=author.display_avatar.url,
        )
        if payload.get("image_url"):
            embed.set_image(url=payload["image_url"])
        if payload.get("tracking_scope") == "official":
            card_play = {**payload, "id": payload["play_id"], "status": "open"}
            file = await play_card_service.file(
                card_play, interaction.guild,
                slip=await asyncio.to_thread(download_artwork, payload["image_url"]) if payload.get("image_url") else None,
                legs=payload.get("leg_records"),
            )
            try:
                embed.clear_fields()
                embed.description = None
                embed.set_image(url=f"attachment://{file.filename}")
                return await send_play_card(channel, payload, embed=embed, file=file)
            finally:
                file.close()
        return await send_play_card(channel, payload, embed=embed)

    async def publish_capper_free_play(
        self, guild: discord.Guild, author: discord.abc.User, payload: dict, *, slip: bytes,
    ) -> discord.Message:
        channel = await self.resolve_channel(FREE_PLAYS_CHANNEL_ID, "FREE_PLAYS_CHANNEL_ID", required=True)
        if channel is None or channel.guild.id != guild.id:
            raise RuntimeError("The configured Free Plays channel is unavailable in the slip's guild.")
        return await self.publish_capper_card(channel, guild, author, payload, slip=slip)

    async def publish_capper_card(
        self, channel, guild: discord.Guild, author: discord.abc.User, payload: dict,
        *, slip: bytes | None = None,
    ) -> discord.Message:
        embed = build_play_embed(payload)
        embed.set_author(name=author.display_name, icon_url=author.display_avatar.url)
        role_mention = f"<@&{HIGHROLLER_ROLE_ID}>"
        description = (embed.description or "").replace(role_mention, "").strip()
        embed.description = description or (
            f"{float(payload['units']):g}u • {int(payload['legs'])}-leg • {int(payload['odds']):+d}"
        )
        for index, field in enumerate(embed.fields):
            value = field.value.replace(role_mention, "").strip()
            if value != field.value:
                embed.set_field_at(index, name=field.name, value=value, inline=field.inline)
        card_play = {**payload, "id": payload["play_id"], "status": "open"}
        if isinstance(channel, discord.Thread) and channel.parent_id == FREE_PLAYS_CHANNEL_ID:
            card_play["free_play_thread_id"] = str(channel.id)
        if card_play.get("play_text"):
            card_play["play_text"] = card_play["play_text"].replace(role_mention, "").strip()
        if slip is None and payload.get("image_url"):
            slip = await asyncio.to_thread(download_artwork, payload["image_url"])
        file = await play_card_service.file(
            card_play, guild, slip=slip, legs=payload.get("leg_records"),
        )
        try:
            embed.clear_fields()
            embed.description = None
            embed.set_image(url=f"attachment://{file.filename}")
            if isinstance(channel, (discord.ForumChannel, discord.Thread)):
                parent_id = channel.parent_id if isinstance(channel, discord.Thread) else channel.id
                if parent_id != FREE_PLAYS_CHANNEL_ID:
                    raise ValueError("Capper forum cards must be posted in Free Plays.")
                play_id = int(payload["play_id"])
                if isinstance(channel, discord.Thread):
                    try:
                        return await self.send_free_play_reply(channel, author, play_id, embed, file)
                    except discord.HTTPException as exc:
                        if exc.status >= 500:
                            raise
                        logger.warning("free_play_webhook_failed play=%s thread=%s", play_id, channel.id, exc_info=True)
                        await self.staff_alert(
                            f"free_play_webhook:{play_id}",
                            f"Discord rejected the webhook for Play #{play_id} in <#{channel.id}>. "
                            "Posting as the bot instead. Check Manage Webhooks in Free Plays.",
                        )
                        file.reset()
                return await send_play_card(
                    channel, payload, **capper_play_mentions(free_play=True), embed=embed, file=file,
                    view=build_engagement_view(play_id, 0),
                )
            embed.remove_author()
            hook = await self.capper_webhook(channel)
            return await hook.send(
                username=author.display_name, avatar_url=author.display_avatar.url, wait=True,
                **capper_play_mentions(free_play=channel.id == FREE_PLAYS_CHANNEL_ID), embed=embed, file=file,
            )
        finally:
            file.close()

    async def send_free_play_reply(
        self, thread: discord.Thread, author: discord.abc.User, play_id: int,
        embed: discord.Embed, file: discord.File, *, backfill: bool = False,
    ) -> discord.Message:
        hook = await self.capper_webhook(thread)
        tails = await asyncio.to_thread(self.features.tail_count, play_id) if backfill else 0
        mentions = (
            {"silent": True, "allowed_mentions": discord.AllowedMentions.none()}
            if backfill else capper_play_mentions(free_play=True)
        )
        return await hook.send(
            thread=thread, username=author.display_name, avatar_url=author.display_avatar.url, wait=True,
            **mentions, embed=embed.copy().remove_author(), file=file, view=build_engagement_view(play_id, tails),
        )

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        if self._checked_free_plays or self.get_testing() or self.bot.user is None or not FREE_PLAYS_CHANNEL_ID:
            return
        forum = self.bot.get_channel(FREE_PLAYS_CHANNEL_ID)
        if not isinstance(forum, discord.ForumChannel):
            return
        self._checked_free_plays = True
        threads = {t.id: t for t in forum.threads if not t.archived and not t.locked and t.owner_id != self.bot.user.id}
        if not threads:
            return
        try:
            cards = await asyncio.to_thread(self.official.free_play_card_ids, list(threads))
        except (APIError, httpx.HTTPError, RuntimeError, ValueError):
            logger.exception("free_play_backfill_lookup_failed")
            await self.staff_alert("free_play_backfill", "Could not look up existing Free Plays cards. Check the database.")
            return
        for thread_id, message_id in cards.items():
            if self.get_testing():
                return
            try:
                await self.backfill_free_play_reply(threads[thread_id], message_id)
            except (discord.HTTPException, APIError, httpx.HTTPError, OSError, RuntimeError, ValueError):
                logger.exception("free_play_backfill_failed thread=%s message=%s", thread_id, message_id)
                await self.staff_alert(
                    f"free_play_backfill:{thread_id}",
                    f"Check the tracked card in <#{thread_id}>. Webhook conversion could not finish. "
                    "Check Manage Webhooks and the bot logs before retrying.",
                )

    async def backfill_free_play_reply(self, thread: discord.Thread, message_id: int) -> None:
        if thread.parent_id != FREE_PLAYS_CHANNEL_ID or thread.id == message_id or thread.archived or thread.locked:
            return
        old = await thread.fetch_message(message_id)
        if old.webhook_id or self.bot.user is None or old.author.id != self.bot.user.id:
            return
        play = await asyncio.to_thread(self.official.get_play_for_message, message_id)
        if not play or play.get("tracking_scope") != "capper" or play.get("free_play_thread_id") != str(thread.id):
            return
        play_id = int(play["id"])
        starter = await thread.fetch_message(thread.id)
        if starter.author.bot or str(starter.author.id) != str(play["discord_user_id"]):
            raise ValueError("Free Play starter does not match the recorded capper.")
        if not any((item.content_type or "").startswith("image/") for item in starter.attachments):
            raise ValueError("Free Play starter no longer has a slip image.")
        if not has_play_card_image(old, play_id):
            raise ValueError("Tracked message is not the expected generated Free Play card.")
        if play["status"] in SETTLEABLE_STATUSES and any(
            str(r.emoji) in {WIN_REACTION, LOSS_REACTION, VOID_REACTION, PARTIAL_REACTION} for r in old.reactions
        ):
            logger.info("free_play_backfill_pending_grade play=%s", play_id)
            return
        referenced = False
        async for reply in thread.history(after=old, limit=None):
            if reply.reference and reply.reference.message_id == old.id:
                referenced = True
            # A previous send may have succeeded just before a disconnect or failed database write.
            if reply.webhook_id and has_play_card_image(reply, play_id):
                raise RuntimeError("A matching webhook reply already exists. Check tracking before reposting.")
        file = await play_card_service.file(play, thread.guild, source=starter)
        try:
            embed = build_play_card_embed(old, play)
            embed.set_image(url=f"attachment://{file.filename}")
            card = await self.send_free_play_reply(thread, starter.author, play_id, embed, file, backfill=True)
        finally:
            file.close()
        if card.channel.id != thread.id or not has_play_card_image(card, play_id) or not any(
            getattr(item, "custom_id", None) == f"pm:tail:{play_id}" for row in card.components for item in row.children
        ):
            await card.delete()
            raise RuntimeError("Discord did not return a complete webhook card in the original thread.")
        current = await thread.fetch_message(message_id)
        if current.edited_at != old.edited_at or current.reactions != old.reactions or self.get_testing():
            await card.delete()
            raise RuntimeError("The old card or bot mode changed during conversion.")
        if not await asyncio.to_thread(self.official.replace_free_play_card_id, play, card.id):
            await card.delete()
            raise RuntimeError("Free Play changed during conversion; kept the existing card.")
        if referenced or current.pinned or current.reactions:
            await old.edit(
                content=f"Play #{play_id}: <{card.jump_url}>", embed=None, attachments=[], view=None,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        else:
            await old.delete()
        logger.info("free_play_backfilled play=%s thread=%s message=%s", play_id, thread.id, card.id)

    async def update_play_message(self, message: discord.Message | None, play_id: int, result: str) -> None:
        if message is None:
            return
        try:
            play = await asyncio.to_thread(self.official._fetch_play, play_id)
            embed = build_settled_play_embed(message, play_id, result)
            if play.get("tracking_scope") in {"official", "capper"}:
                file = await play_card_service.file(
                    play, message.guild, source=message,
                    legs=await asyncio.to_thread(self.official.get_play_legs, play_id),
                )
                try:
                    embed.clear_fields()
                    embed.description = None
                    embed.set_image(url=f"attachment://{file.filename}")
                    await self.edit_play_message(message, embed=embed, attachments=[file])
                finally:
                    file.close()
            else:
                await self.edit_play_message(message, embed=embed)
        except Exception:
            logger.warning("play_card_edit_failed play=%s message=%s", play_id, message.id, exc_info=True)
            await self.staff_alert(f"play_card:{play_id}", f"Play #{play_id} is recorded as {result}, but its card could not be updated.")

    async def fetch_guild_message(self, guild: discord.Guild | None, message_id: int) -> discord.Message | None:
        if guild is None:
            return None
        channels: list[discord.TextChannel | discord.ForumChannel] = list(guild.text_channels)
        for channel_id in (FREE_PLAYS_CHANNEL_ID, OFFICIAL_CHANNEL_ID):
            forum = guild.get_channel(channel_id)
            if isinstance(forum, discord.ForumChannel):
                channels.insert(0, forum)
        return await find_play_message(channels, message_id)

    async def refresh_play_card(self, guild: discord.Guild | None, play_id: int) -> None:
        try:
            play = await asyncio.to_thread(self.official._fetch_play, int(play_id))
            if not play.get("message_id"):
                return
            if play.get("free_play_thread_id"):
                message = await find_free_play_reply(guild, play)
            else:
                message = await self.fetch_guild_message(guild, int(play["message_id"]))
            if message is None or self.bot.user is None:
                return
            if message.author.id != self.bot.user.id:
                if play.get("tracking_scope") != "capper" or not getattr(message, "webhook_id", None):
                    return
                hook = await self.capper_webhook(message.channel)
                if message.webhook_id != hook.id:
                    raise ValueError("Tracked capper message belongs to an unrelated webhook.")
            embed = build_play_card_embed(message, play)
            if play.get("tracking_scope") in {"official", "capper"}:
                file = await play_card_service.file(
                    play, message.guild, source=message,
                    legs=await asyncio.to_thread(self.official.get_play_legs, play_id),
                )
                try:
                    embed.clear_fields()
                    embed.description = None
                    embed.set_image(url=f"attachment://{file.filename}")
                    await self.edit_play_message(message, embed=embed, attachments=[file])
                finally:
                    file.close()
            else:
                await self.edit_play_message(message, embed=embed)
        except Exception:
            logger.warning("play_card_refresh_failed play=%s", play_id, exc_info=True)
            await self.staff_alert(f"play_card:{play_id}", f"Could not refresh the card for Play #{play_id}. Check bot logs; its saved record may already be updated.")

    async def repost_official_play(self, channel, source_message_id: int, payload: dict, operator) -> discord.Message | None:
        file = None
        try:
            source = await channel.fetch_message(int(source_message_id))
            image = next((item for item in source.attachments if (item.content_type or "").startswith("image/")), None)
            embed = build_play_embed(payload)
            if source.content.strip():
                embed.description = source.content.strip()[:4000]
            author = self.bot.user if payload.get("tracking_scope") == "official" else operator
            if author is None:
                raise RuntimeError("Bot identity is unavailable.")
            embed.set_author(
                name=author.display_name,
                icon_url=author.display_avatar.url,
            )
            kwargs = {}
            if payload.get("tracking_scope") in {"official", "capper"}:
                file = await play_card_service.file(
                    {**payload, "id": payload["play_id"], "status": "open"}, channel.guild,
                    slip=await image.read() if image is not None else None, legs=payload.get("leg_records"), source=source,
                )
                embed.clear_fields()
                embed.description = None
                embed.set_image(url=f"attachment://{file.filename}")
                kwargs["file"] = file
            elif image is not None:
                # Re-upload before deleting the source attachment.
                file = await image.to_file()
                embed.set_image(url=f"attachment://{file.filename}")
                kwargs["file"] = file
            if payload.get("tracking_scope") == "capper":
                embed.remove_author()
                hook = await self.capper_webhook(channel)
                repost = await hook.send(
                    username=author.display_name, avatar_url=author.display_avatar.url, wait=True,
                    **capper_play_mentions(free_play=channel.id == FREE_PLAYS_CHANNEL_ID),
                    embed=embed, view=build_engagement_view(int(payload["play_id"]), 0), **kwargs,
                )
            else:
                repost = await channel.send(embed=embed, view=build_engagement_view(int(payload["play_id"]), 0), **kwargs)
        except Exception:
            logger.warning("official_repost_failed play=%s source=%s", payload.get("play_id"), source_message_id, exc_info=True)
            await self.staff_alert(
                f"official_repost:{payload.get('play_id')}",
                f"Could not repost Play #{payload.get('play_id')}. The original slip was not deleted; check bot logs.",
            )
            return None
        finally:
            if file is not None:
                file.close()
        try:
            await source.delete()
        except discord.HTTPException:
            logger.warning("official_source_delete_failed play=%s source=%s", payload.get("play_id"), source_message_id, exc_info=True)
            await self.staff_alert(
                f"official_delete:{payload.get('play_id')}",
                f"Play #{payload.get('play_id')} was reposted, but the original slip could not be deleted.",
            )
        return repost

    async def announce_new_play(self, payload: dict, capper_name: str, card: discord.Message, tracked: discord.Message | None) -> None:
        play_id = int(payload["play_id"])
        view = build_engagement_view(play_id, 0)
        tracked = tracked or card
        try:
            if tracked.id == card.id:
                await self.edit_play_message(card, view=view)
            else:
                await tracked.reply("Tailing this play? Tap below.", view=view, mention_author=False)
        except discord.HTTPException:
            logger.warning("engagement_bar_failed play=%s", play_id, exc_info=True)
            await self.staff_alert(f"engagement:{play_id}", f"Play #{play_id} was recorded, but its Tail button could not be attached.")

    async def handle_tail_click(self, interaction: discord.Interaction, play_id: int) -> None:
        await interaction.response.defer()
        play = await asyncio.to_thread(self.official._fetch_play, play_id)
        if play.get("status") not in SETTLEABLE_STATUSES:
            await interaction.followup.send(f"Play #{play_id} is already settled — tails are closed.", ephemeral=True)
            return
        tailing, count = await asyncio.to_thread(self.features.toggle_tail, play_id, interaction.user.id)
        if interaction.message is not None:
            view = discord.ui.View.from_message(interaction.message, timeout=None)
            for item in view.children:
                if isinstance(item, discord.ui.Button) and item.custom_id == f"pm:tail:{play_id}":
                    item.label = f"Tail ({count})"
            view.stop()
            await interaction.edit_original_response(view=view)
        message = (
            f"🎯 You're tailing Play #{play_id}. It counts toward your /mystats once settled."
            if tailing else f"Removed your tail on Play #{play_id}."
        )
        await interaction.followup.send(message, ephemeral=True)

    @commands.Cog.listener("on_interaction")
    async def on_play_feature_interaction(self, interaction: discord.Interaction) -> None:
        if interaction.type != discord.InteractionType.component:
            return
        custom_id = str((interaction.data or {}).get("custom_id") or "")
        if not custom_id.startswith(("pm:tail:", "pm:follow:")):
            return
        try:
            parts = custom_id.split(":")
            if parts[1] == "follow":
                await interaction.response.send_message("Follow alerts have been retired.", ephemeral=True)
            else:
                if len(parts) != 3 or not parts[2].isdecimal() or int(parts[2]) <= 0:
                    raise ValueError("Invalid Tail button.")
                await self.handle_tail_click(interaction, int(parts[2]))
        except Exception:
            logger.exception("play_feature_interaction_failed custom_id=%s user=%s", custom_id, interaction.user.id)
            try:
                if interaction.response.is_done():
                    await interaction.followup.send("Something went wrong. Please try again.", ephemeral=True)
                else:
                    await interaction.response.send_message("Something went wrong. Please try again.", ephemeral=True)
            except discord.HTTPException:
                logger.warning("play_feature_error_response_failed user=%s", interaction.user.id, exc_info=True)
