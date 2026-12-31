from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

import discord
import httpx
from discord.ext import commands
from postgrest.exceptions import APIError

from src.config import (
    FREE_PLAY_ROLE_ID, FREE_PLAYS_CHANNEL_ID, HIGHROLLER_ROLE_ID, LOSS_REACTION, OFFICIAL_CHANNEL_ID,
    PARTIAL_REACTION, ROOKIE_ROLE_ID, UNABATED_API_KEY, UNABATED_API_KEY_2, VOID_REACTION, WIN_REACTION,
)
from src.play_channels import find_free_play_reply, find_play_message, prepare_play_edit
from src.play_settlement import SETTLEABLE_STATUSES
from src.services.official_play_service import OfficialPlayService
from src.services.play_features_service import PlayFeaturesService
from src.services.play_service import PlayService
from src.services.sportsbook_share import SportsbookShare
from src.services.unabated import find_sportsbooks
from src.share_source import shared_entry
from src.services.play_card_service import (
    CARD_PREFIX, FORUM_PREVIEW_SIZE, MATCHUP_PREFIX, download_artwork, play_card_service,
)

logger = logging.getLogger("official_play_bot")
BOOK_FOOTER = "Gambly partner links"


def unabated_keys() -> tuple[str, ...]:
    return tuple(key for key in (UNABATED_API_KEY, UNABATED_API_KEY_2) if key)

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


def has_forum_preview(message: discord.Message) -> bool:
    if not message.attachments:
        return False
    first = message.attachments[0]
    return first.filename.startswith(MATCHUP_PREFIX) and (first.width, first.height) == FORUM_PREVIEW_SIZE


@asynccontextmanager
async def rendered_play_files(
    play: dict, guild: discord.Guild, embed: discord.Embed, *, forum: bool,
    legs: list[dict] | None = None, slip: bytes | None = None, source: discord.Message | None = None,
) -> AsyncIterator[list[discord.File]]:
    if forum:
        files = await play_card_service.forum_files(play, guild, legs=legs or [], slip=slip, source=source)
    else:
        files = [await play_card_service.file(play, guild, legs=legs, slip=slip, source=source)]
    try:
        embed.clear_fields()
        if forum:
            # Discord uses the first standalone attachment for the forum row, not the embed thumbnail.
            embed.set_thumbnail(url=None)
        embed.set_image(url=f"attachment://{files[-1].filename}")
        yield files
    finally:
        for file in files:
            file.close()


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


def build_engagement_view(play_id: int, tails: int, *, share: SportsbookShare | None = None) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(discord.ui.Button(label=f"Tail ({tails})", emoji="🎯", style=discord.ButtonStyle.success, custom_id=f"pm:tail:{play_id}"))
    if share:
        view.add_item(discord.ui.Button(label=f"Open in {share.book}", style=discord.ButtonStyle.link, url=share.url))
    view.stop()
    return view


def request_sportsbooks(
    bot: commands.Bot, card: discord.Message, play: dict, starts_at: str | None = None,
) -> None:
    if not unabated_keys() or not play.get("leg_records"):
        return
    if len(play["leg_records"]) != play.get("legs") or any(leg.get("odds") is None for leg in play["leg_records"]):
        return
    # A lookup must never delay publication or turn a successfully recorded pick into a failed review.
    args = (card, int(play["play_id"]), play["leg_records"], starts_at)
    share = play.get("sportsbook_share")
    if share:
        bot.dispatch("sportsbook_lookup", *args, share.url)
    else:
        bot.dispatch("sportsbook_lookup", *args)


def shared_slip_title(payload: dict) -> str:
    legs = payload["leg_records"]
    line = " ".join(legs[0]["selection"].split()) if len(legs) == 1 else f"{len(legs)}-Leg Parlay"
    odds = f" ({int(payload['odds']):+d})"
    return line[:100 - len(odds)] + odds


async def send_play_card(channel, payload: dict, *, files: list[discord.File] | None = None, **kwargs) -> discord.Message:
    if files:
        if len(files) == 1:
            kwargs["file"] = files[0]
        else:
            kwargs["files"] = files
    if isinstance(channel, discord.ForumChannel):
        if channel.flags.require_tag:
            name = "Free Plays" if channel.id == FREE_PLAYS_CHANNEL_ID else "Official Picks"
            raise RuntimeError(f"Disable required tags in the {name} forum before publishing.")
        title = shared_slip_title(payload) if payload.get("sportsbook_share") else OfficialPlayService.open_play_label(
            {**payload, "id": payload["play_id"], "user_name": None},
        )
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
            # Recheck the live forum webhook before deleting an upload, even after a previous success.
            if channel.id in self._capper_webhooks and not isinstance(channel, discord.ForumChannel):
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

    @commands.Cog.listener()
    async def on_sportsbook_lookup(
        self, card: discord.Message, play_id: int, legs: list[dict], starts_at: str | None,
        share_url: str | None = None,
    ) -> None:
        if not unabated_keys() or self.get_testing():
            return
        try:
            # For undated screenshots use only a unique match from the existing schedule cache.
            if not starts_at or len(legs) > 1:
                event_cache = {}
                legs = [leg.copy() for leg in legs]
                for leg in legs:
                    details = leg.get("details")
                    if details and not details.get("event_date"):
                        match = await asyncio.to_thread(
                            self.features.find_event, details, card.created_at.isoformat(), event_cache,
                        )
                        if match:
                            event, _ = match
                            leg["event_start"] = event["start_at"]
            options = await find_sportsbooks(unabated_keys(), legs, starts_at)
            if not options:
                logger.info("sportsbook_no_verified_match play=%s", play_id)
                return
            saved = await asyncio.to_thread(self.official._fetch_play, play_id)
            if self.get_testing() or saved["status"] != "open" or saved.get("message_id") != str(card.id):
                return
            current = await asyncio.to_thread(self.official.get_play_legs, play_id)
            if [(leg.get("selection"), leg.get("odds"), leg.get("details")) for leg in current] != [
                (leg.get("selection"), leg.get("odds"), leg.get("details")) for leg in legs
            ]:
                return
            # Discord returns only a PartialMessageable when a webhook creates a new forum post.
            channel = await self.resolve_channel(card.channel.id, "sportsbook card", required=True)
            message = await channel.fetch_message(card.id)
            if not has_play_card_image(message, play_id) or not message.embeds:
                return
            view = discord.ui.View.from_message(message, timeout=None)
            links = [item for item in view.children if isinstance(item, discord.ui.Button) and item.url]
            if not any(isinstance(item, discord.ui.Button) and item.custom_id == f"pm:tail:{play_id}" for item in view.children):
                return
            if share_url:
                if (len(links) != 1 or links[0].url != share_url or len(options) != 1
                        or options[0].label != "Choose sportsbook"):
                    return
                view.remove_item(links[0])
            elif links:
                return
            for option in options[:25 - len(view.children)]:
                view.add_item(discord.ui.Button(label=option.label, style=discord.ButtonStyle.link, url=option.url))
            view.stop()
            embed = message.embeds[0].copy()
            embed.set_footer(text=(
                f"{BOOK_FOOTER} | {len(legs)}/{len(legs)} legs matched. "
                "Odds may differ from the posted pick. Verify every selection and price at the book."
            ))
            await self.edit_play_message(message, embed=embed, view=view)
        except (httpx.HTTPError, asyncio.TimeoutError, ValueError, discord.HTTPException, APIError, RuntimeError) as exc:
            error = f"HTTP {exc.response.status_code}" if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__
            # ValueErrors carry our own vendor-response reasons; other messages may contain request URLs.
            if isinstance(exc, ValueError):
                error = f"{error}: {str(exc)[:200]}"
            logger.warning("sportsbook_lookup_failed play=%s error=%s", play_id, error)
            await self.staff_alert(
                "sportsbook_lookup", f"Sportsbook lookup failed for Play #{play_id} ({error}). "
                "The pick is still posted. Check Unabated access and Discord card permissions.",
            )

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
            slip = payload.get("shared_slip_image")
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
            embed.description = None
            async with rendered_play_files(
                card_play, interaction.guild, embed, forum=isinstance(channel, discord.ForumChannel),
                slip=await asyncio.to_thread(download_artwork, payload["image_url"]) if payload.get("image_url") else None,
                legs=payload.get("leg_records"),
            ) as files:
                return await send_play_card(channel, payload, embed=embed, files=files)
        return await send_play_card(channel, payload, embed=embed)

    async def publish_capper_free_play(
        self, guild: discord.Guild, author: discord.abc.User, payload: dict, *, slip: bytes | None,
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
        if card_play.get("play_text"):
            card_play["play_text"] = card_play["play_text"].replace(role_mention, "").strip()
        if slip is None and payload.get("image_url"):
            slip = await asyncio.to_thread(download_artwork, payload["image_url"])
        if isinstance(channel, discord.Thread):
            if channel.guild.id != guild.id or str(channel.id) != payload.get("free_play_thread_id"):
                raise ValueError("Free Play submission does not match the original post.")
            return await self.replace_free_play_post(channel, author, card_play, embed, slip=slip)
        forum = isinstance(channel, discord.ForumChannel)
        if forum and channel.id != FREE_PLAYS_CHANNEL_ID:
            raise ValueError("Capper forum cards must be posted in Free Plays.")
        embed.description = None
        async with rendered_play_files(
            card_play, guild, embed, forum=forum, slip=slip, legs=payload.get("leg_records"),
        ) as files:
            if forum:
                return await send_play_card(
                    channel, payload, **capper_play_mentions(free_play=True), embed=embed, files=files,
                    view=build_engagement_view(int(payload["play_id"]), 0, share=payload.get("sportsbook_share")),
                )
            embed.remove_author()
            hook = await self.capper_webhook(channel)
            return await hook.send(
                username=author.display_name, avatar_url=author.display_avatar.url, wait=True,
                **capper_play_mentions(free_play=channel.id == FREE_PLAYS_CHANNEL_ID), embed=embed, file=files[0],
            )

    async def replace_free_play_post(
        self, thread: discord.Thread, author: discord.abc.User, play: dict, embed: discord.Embed,
        *, slip: bytes | None = None, starter: discord.Message | None = None, old: discord.Message | None = None,
    ) -> discord.Message:
        forum = thread.parent
        owner_matches = thread.owner_id == author.id
        if not owner_matches and self.bot.user is not None and thread.owner_id == self.bot.user.id:
            entry = await asyncio.to_thread(shared_entry, thread.id)
            owner_matches = bool(entry and entry["kind"] == "free" and entry["author_id"] == str(author.id))
        if (
            not isinstance(forum, discord.ForumChannel) or forum.id != FREE_PLAYS_CHANNEL_ID
            or not owner_matches or author.bot or play["tracking_scope"] != "capper"
            or play["free_play_thread_id"] != str(thread.id) or thread.archived or thread.locked or self.get_testing()
        ):
            raise ValueError("Only the original capper's active Free Plays post can be replaced.")
        if forum.guild.me is None:
            raise RuntimeError("Cannot verify the bot's Free Plays permissions.")
        permissions = forum.permissions_for(forum.guild.me)
        if not (permissions.manage_threads and permissions.manage_webhooks and permissions.send_messages
                and permissions.attach_files and permissions.embed_links):
            raise RuntimeError("Check Manage Threads, Manage Webhooks, Send Messages, Attach Files and Embed Links in Free Plays.")
        share = play.get("sportsbook_share")
        title = shared_slip_title(play) if share else thread.name
        if not share and re.fullmatch(r"\s*(?:\d+(?:\.\d+)?|\.\d+)u\s+shared slip\s*", title, re.IGNORECASE):
            count = int(play["legs"])
            title = f"{'Straight Bet' if count == 1 else f'{count}-Leg Parlay'} ({int(play['odds']):+d})"
        tags = thread.applied_tags
        if forum.flags.require_tag and not tags:
            raise ValueError("Free Plays requires a tag on the new post.")
        username, avatar_url = author.display_name, author.display_avatar.url
        if any(reserved in username.casefold() for reserved in ("discord", "clyde")):
            raise ValueError("Discord reserves this display name. The original Free Play was not deleted.")
        hook = await self.capper_webhook(forum)
        if hook.channel_id != forum.id:
            raise ValueError("The capper webhook is not attached to the Free Plays forum.")
        if old and old.webhook_id and old.webhook_id != hook.id:
            raise ValueError("The tracked card belongs to an unrelated webhook.")
        play_id = int(play["id"])
        legs = await asyncio.to_thread(self.official.get_play_legs, play_id) if old else play["leg_records"]
        tails = await asyncio.to_thread(self.features.tail_count, play_id) if old else 0
        mentions = (
            {"silent": True, "allowed_mentions": discord.AllowedMentions.none()}
            if old else capper_play_mentions(free_play=True)
        )
        embed.remove_author()
        embed.description = None
        async with rendered_play_files(
            play, thread.guild, embed, forum=True, legs=legs, slip=slip, source=starter,
        ) as files:
            view = build_engagement_view(play_id, tails, share=share)
            if old:
                current = await thread.fetch_message(old.id)
                if current.edited_at != old.edited_at or current.reactions != old.reactions:
                    raise RuntimeError("The tracked card changed while preparing its replacement.")
            saved = await asyncio.to_thread(self.official._fetch_play, play_id)
            if self.get_testing() or thread.archived or thread.locked or any(
                saved.get(key) != play.get(key)
                for key in ("user_id", "tracking_scope", "free_play_thread_id", "message_id", "status")
            ):
                raise RuntimeError("Free Play changed while preparing its replacement.")
            # The original channel, review controls and attachment URLs disappear together.
            await thread.delete(reason=f"Replace confirmed Free Play #{play_id} with its generated card")
            logger.info("free_play_source_deleted play=%s thread=%s", play_id, thread.id)
            card = await hook.send(
                thread_name=title, applied_tags=tags, username=username, avatar_url=avatar_url,
                wait=True, **mentions, embed=embed, files=files, view=view,
            )
        if card.channel.id in {thread.id, forum.id} or card.webhook_id != hook.id:
            raise RuntimeError(f"Discord did not return a new webhook thread for Free Play #{play_id}.")
        logger.info("free_play_post_created play=%s source=%s thread=%s card=%s", play_id, thread.id, card.channel.id, card.id)
        await asyncio.to_thread(self.official.move_free_play_card, play, card.channel.id, card.id)
        if not old:
            request_sportsbooks(self.bot, card, play)
        has_tail = any(
            getattr(item, "custom_id", None) == f"pm:tail:{play_id}" for row in card.components for item in row.children
        )
        if not has_play_card_image(card, play_id) or not has_forum_preview(card) or not has_tail:
            link = f"https://discord.com/channels/{thread.guild.id}/{card.channel.id}/{card.id}"
            await self.staff_alert(
                f"free_play_incomplete:{play_id}", f"Check Play #{play_id} at {link}: card image, thumbnail or Tail button missing.",
            )
        return card

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        if self._checked_free_plays or self.get_testing() or self.bot.user is None or not FREE_PLAYS_CHANNEL_ID:
            return
        forum = self.bot.get_channel(FREE_PLAYS_CHANNEL_ID)
        if not isinstance(forum, discord.ForumChannel):
            return
        self._checked_free_plays = True
        threads = {t.id: t for t in forum.threads if not t.archived and not t.locked}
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
                await self.backfill_free_play_post(threads[thread_id], message_id)
            except (discord.HTTPException, APIError, httpx.HTTPError, OSError, RuntimeError, ValueError) as exc:
                logger.exception("free_play_backfill_failed thread=%s message=%s", thread_id, message_id)
                await self.staff_alert(
                    f"free_play_backfill:{thread_id}",
                    f"Free Plays replacement failed for original thread {thread_id}, card {message_id}. "
                    "Check the saved play, forum and bot logs before retrying.",
                )
                # A broken webhook or database must not cost the rest of the forum its posts.
                if not isinstance(exc, ValueError) and not (isinstance(exc, discord.NotFound) and exc.code == 10008):
                    return

    async def backfill_free_play_post(self, thread: discord.Thread, message_id: int) -> None:
        if thread.parent_id != FREE_PLAYS_CHANNEL_ID or thread.archived or thread.locked:
            return
        old = await thread.fetch_message(message_id)
        if self.bot.user is None or (not old.webhook_id and old.author.id != self.bot.user.id):
            return
        if thread.id == message_id and (not old.webhook_id or has_forum_preview(old)):
            return
        play = await asyncio.to_thread(self.official.get_play_for_message, message_id)
        if not play or play.get("tracking_scope") != "capper" or play.get("free_play_thread_id") != str(thread.id):
            return
        play_id = int(play["id"])
        if not has_play_card_image(old, play_id):
            raise ValueError("Tracked message is not the expected generated Free Play card.")
        if thread.id == message_id:
            # Upgrade earlier webhook starters in place, without reposting or pinging roles.
            hook = await self.capper_webhook(thread)
            if old.webhook_id == hook.id:
                await self.edit_rendered_card(old, play, build_play_card_embed(old, play))
            return
        if str(thread.owner_id) != str(play["discord_user_id"]):
            raise ValueError("Free Play thread owner does not match the recorded capper.")
        try:
            starter = await thread.fetch_message(thread.id)
        except discord.NotFound as exc:
            # Some legacy threads contain only the tracked webhook reply. Use the saved slip, never the reply image.
            if exc.code != 10008 or not old.webhook_id:
                raise
            starter = None
            author = thread.owner or await thread.guild.fetch_member(thread.owner_id)
        else:
            author = starter.author
            if author.bot or author.id != thread.owner_id:
                raise ValueError("Free Play starter does not match the recorded capper.")
            if not any((item.content_type or "").startswith("image/") for item in starter.attachments):
                raise ValueError("Free Play starter no longer has a slip image.")
        if play["status"] in SETTLEABLE_STATUSES and any(
            str(r.emoji) in {WIN_REACTION, LOSS_REACTION, VOID_REACTION, PARTIAL_REACTION} for r in old.reactions
        ):
            logger.info("free_play_backfill_pending_grade play=%s", play_id)
            return
        if starter is None:
            # The gateway can report zero messages even when the tracked reply remains.
            if [message.id async for message in thread.history(limit=2)] != [message_id]:
                raise ValueError("Cannot recover a missing starter unless only the tracked webhook card remains.")
        else:
            async for reply in thread.history(after=old, limit=None):
                if reply.webhook_id and has_play_card_image(reply, play_id):
                    raise RuntimeError("A matching webhook reply already exists. Check tracking before reposting.")
        await self.replace_free_play_post(
            thread, author, play, build_play_card_embed(old, play), starter=starter, old=old,
        )

    async def edit_rendered_card(self, message: discord.Message, play: dict, embed: discord.Embed) -> None:
        legs = await asyncio.to_thread(self.official.get_play_legs, int(play["id"]))
        channel = getattr(message, "channel", None)
        forum = str(message.id) == play.get("free_play_thread_id") or (
            isinstance(channel, discord.Thread) and channel.id == message.id
            and channel.parent_id in {FREE_PLAYS_CHANNEL_ID, OFFICIAL_CHANNEL_ID}
        )
        embed.description = None
        async with rendered_play_files(
            play, message.guild, embed, forum=forum, source=message, legs=legs,
        ) as files:
            if (embed.footer.text or "").startswith(BOOK_FOOTER):
                # Edits, regrades and settlement invalidate the earlier matched slip.
                embed.remove_footer()
                view = discord.ui.View.from_message(message, timeout=None)
                for item in list(view.children):
                    if isinstance(item, discord.ui.Button) and item.url:
                        view.remove_item(item)
                view.stop()
                await self.edit_play_message(message, embed=embed, attachments=files, view=view)
            else:
                await self.edit_play_message(message, embed=embed, attachments=files)

    async def update_play_message(self, message: discord.Message | None, play_id: int, result: str) -> None:
        if message is None:
            return
        try:
            play = await asyncio.to_thread(self.official._fetch_play, play_id)
            embed = build_settled_play_embed(message, play_id, result)
            if play.get("tracking_scope") in {"official", "capper"}:
                await self.edit_rendered_card(message, play, embed)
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
                await self.edit_rendered_card(message, play, embed)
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
