from __future__ import annotations

import asyncio
import logging
import re
from decimal import Decimal
from io import BytesIO

import discord
from discord.ext import commands, tasks

from src.config import CAPPER_BALLOT_CHANNEL_ID, FREE_PLAYS_CHANNEL_ID, GUILD_ID
from src.discord_retry import read_discord_history, retry_discord
from src.capper_slip_reviews import SlipConfirmation
from src.interaction_views import PreparedModalView
from src.play_submission import FREE_PLAY_STARTER_DELAYS, UNKNOWN_MESSAGE, PlaySubmission
from src.services.photo_service import MAX_PHOTO_BYTES, MAX_SHARED_PHOTO_BYTES, accepted_photo, sanitize_shared_photo
from src.services.play_service import PlayService
from src.services.sportsbook_share import sportsbook_share, validate_share_image
from src.services.supabase_service import supabase_service

logger = logging.getLogger("official_play_bot")
INBOX_TITLE = "SHARE SLIPS HERE"
INBOX_TEXT = (
    "Share one sportsbook link or slip image per message in this thread. "
    "Enter your stake: 0.25–1.5u routes to Free Plays; above 1.5u through 3u routes to Official review. "
    "Stakes use 0.25u increments, so the first valid Official stake is 1.75u. "
    "Review and confirm the details here; the bot posts the resulting play in the appropriate forum. "
    "Shared images up to 50 MB are resized if needed, subject to the 16-megapixel limit. "
    "Official submissions still require the handshake on READ FIRST. "
    "Your shared message stays here until the day's Official and Free Plays settle. "
    "Crop account numbers, names, balances and barcodes before sharing."
)


def claim(table: str, values: dict, key: str) -> bool:
    result = supabase_service._execute(
        lambda: supabase_service._ensure_client().table(table).upsert(
            values, on_conflict=key, ignore_duplicates=True,
        ).execute()
    )
    return bool(result.data)


def get_entry(message_id: int) -> dict | None:
    rows = supabase_service.select("capper_share_entries", "*", {"message_id": str(message_id)}).data or []
    return rows[0] if rows else None


def update_entry(message_id: int, values: dict, expected: dict) -> bool:
    result = supabase_service.update(
        "capper_share_entries", values, {"message_id": str(message_id), **expected},
    )
    return bool(result.data)


def choice_view(message_id: int) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    for action, label, style in (
        ("stake", "Enter stake", discord.ButtonStyle.primary),
        ("cancel", "Cancel", discord.ButtonStyle.secondary),
    ):
        view.add_item(discord.ui.Button(label=label, style=style, custom_id=f"pm:share:{message_id}:{action}"))
    return view


def shared_confirm_view(message_id: int, thread_id: int) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(discord.ui.Button(
        label="Confirm play details",
        style=discord.ButtonStyle.primary,
        custom_id=f"pm:share-confirm:{message_id}:{thread_id}",
    ))
    view.stop()
    return view


def normalize_shared_units(units_text: str) -> str:
    text = units_text.strip().lower()
    if text.endswith("u"):
        text = text[:-1].strip()
    return text


def shared_content(message) -> tuple[str, list]:
    snapshots = list(message.message_snapshots)
    if len(snapshots) > 1:
        raise ValueError("Share one slip per message.")
    parts = [message.content]
    attachments = list(message.attachments)
    embeds = list(message.embeds)
    if snapshots:
        snapshot = snapshots[0]
        parts.append(snapshot.content)
        attachments.extend(snapshot.attachments)
        embeds.extend(snapshot.embeds)
    text = "\n".join(part for part in parts if part).strip()
    images = [item for item in attachments if (item.content_type or "").startswith("image/")]
    if len(images) > 1 or len(attachments) != len(images):
        raise ValueError("Share one slip image or sportsbook link per message.")
    if images and not accepted_photo(images[0], max_bytes=MAX_SHARED_PHOTO_BYTES):
        raise ValueError("Share one static JPEG, PNG or WebP of at most 50 MB.")
    share = sportsbook_share(text, (embed.url for embed in embeds))
    if not images and not share:
        raise ValueError("Share a supported sportsbook link or attach one slip image.")
    validate_share_image(share, bool(images))
    if share and share.url not in text:
        text = f"{text}\n{share.url}".strip()
    if len(text) > 2000:
        raise ValueError("The shared message is too long. Share a shorter message.")
    return text, images


async def shared_files(images: list, upload_limit: int) -> list[discord.File]:
    files = []
    try:
        for image in images:
            data = await image.read()
            normalized = await asyncio.to_thread(
                sanitize_shared_photo, data, min(MAX_PHOTO_BYTES, upload_limit) * 4 // 5,
            )
            files.append(discord.File(BytesIO(normalized), filename="slip.png"))
        return files
    except Exception:
        close_shared_files(files)
        raise


def close_shared_files(files: list[discord.File]) -> None:
    for file in files:
        file.close()
        file.fp.close()


class SharedStakeModal(discord.ui.Modal, title="Choose your stake"):
    def __init__(self, cog: ShareIntake, message_id: int) -> None:
        super().__init__(timeout=300)
        self.cog, self.message_id = cog, message_id
        self.units = discord.ui.TextInput(
            label="Free: 0.25–1.5u; Official: above 1.5–3u (0.25u steps)",
            placeholder="0.25u steps, e.g. 1.5 or 1.75", min_length=1, max_length=6,
        )
        self.add_item(self.units)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        try:
            await self.cog.submit(interaction, self.message_id, str(self.units))
        except ValueError as exc:
            await interaction.followup.send(str(exc)[:700], ephemeral=True)
        except Exception as exc:
            logger.exception("shared_slip_submit_failed message=%s", self.message_id)
            await self.cog.staff_alert(
                f"shared_slip:{self.message_id}",
                f"Shared slip {self.message_id} needs reconciliation. Check both forums before retrying: {str(exc)[:800]}",
            )
            await interaction.followup.send(
                "The share could not be completed. Staff have been alerted; please do not repost.", ephemeral=True,
            )


class ShareIntake(commands.Cog):
    def __init__(self, bot: commands.Bot, *, resolve_channel, staff_alert, get_testing, is_tracked_operator):
        self.bot = bot
        self.resolve_channel = resolve_channel
        self.staff_alert = staff_alert
        self.get_testing = get_testing
        self.is_tracked_operator = is_tracked_operator
        self.thread_id: int | None = None
        self.lock = asyncio.Lock()
        self.alerted_uncertain: set[str] = set()
        self.alerted_errors: dict[str, str] = {}

    async def alert_once(self, key: str, text: str) -> None:
        if self.alerted_errors.get(key) != text:
            await self.staff_alert(key, text)
            self.alerted_errors[key] = text

    def cog_unload(self) -> None:
        self.reconcile.cancel()

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        try:
            await self.ensure_inbox()
        except Exception as exc:
            logger.exception("share_inbox_setup_failed")
            await self.alert_once("share_inbox", f"Shared slip inbox needs attention: {str(exc)[:1000]}")
        if not self.reconcile.is_running():
            self.reconcile.start()

    async def ensure_inbox(self) -> None:
        async with self.lock:
            reviews = self.bot.get_cog("CapperSlipReviews")
            if reviews is None:
                raise RuntimeError("Capper slip reviews are not loaded.")
            forum = await reviews.channel()
            if not isinstance(forum, discord.ForumChannel):
                raise RuntimeError("The capper ballot channel must be a forum.")
            key = {"forum_id": str(forum.id)}
            rows = await asyncio.to_thread(supabase_service.select, "capper_share_inboxes", "*", key)
            saved = (rows.data or [None])[0]
            if saved and saved["thread_id"] == "sending":
                raise RuntimeError("Shared inbox creation is uncertain; verify Discord before linking its ID.")
            if saved:
                try:
                    thread = await retry_discord(
                        self.resolve_channel, int(saved["thread_id"]), "shared slip inbox", required=True,
                    )
                except (RuntimeError, discord.HTTPException) as exc:
                    cause = exc.__cause__ if isinstance(exc, RuntimeError) else exc
                    if not isinstance(cause, discord.NotFound) or cause.code != 10003:
                        raise
                    changed = await asyncio.to_thread(
                        supabase_service.update, "capper_share_inboxes", {"thread_id": "sending"},
                        {**key, "thread_id": saved["thread_id"]},
                    )
                    if not changed.data:
                        raise RuntimeError("Shared inbox changed while attempting recovery.") from exc
                    saved = None
            if saved:
                if (not isinstance(thread, discord.Thread) or thread.guild.id != GUILD_ID
                        or thread.parent_id != forum.id or thread.owner_id != self.bot.user.id):
                    raise RuntimeError("Saved shared inbox is not the bot-owned post in the ballot forum.")
                starter = await retry_discord(thread.fetch_message, thread.id)
                if starter.author.id != self.bot.user.id or not starter.content.startswith("Share one sportsbook"):
                    raise RuntimeError("The saved shared inbox starter could not be verified.")
            else:
                if not rows.data and not await asyncio.to_thread(
                    claim, "capper_share_inboxes", {**key, "thread_id": "sending"}, "forum_id",
                ):
                    raise RuntimeError("Shared inbox creation is already claimed.")
                created = await forum.create_thread(
                    name=INBOX_TITLE, content=INBOX_TEXT, auto_archive_duration=10080,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
                thread, starter = created.thread, created.message
                result = await asyncio.to_thread(
                    supabase_service.update, "capper_share_inboxes", {"thread_id": str(thread.id)},
                    {**key, "thread_id": "sending"},
                )
                if not result.data:
                    raise RuntimeError(f"Shared inbox {thread.id} was created but could not be linked.")
            if thread.archived:
                thread = await thread.edit(archived=False, reason="Keep shared slip inbox available")
            if starter.content != INBOX_TEXT:
                await starter.edit(content=INBOX_TEXT, allowed_mentions=discord.AllowedMentions.none())
            self.thread_id = thread.id

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if (self.thread_id is None or message.guild is None or message.guild.id != GUILD_ID
                or message.channel.id != self.thread_id or message.author.bot or message.webhook_id):
            return
        if not self.is_tracked_operator(message.author):
            await message.channel.send(
                f"<@{message.author.id}>, only eligible cappers can submit slips here.",
                allowed_mentions=discord.AllowedMentions(
                    users=[discord.Object(id=message.author.id)], roles=False, everyone=False,
                ),
            )
            return
        try:
            await self.prepare(message)
        except Exception as exc:
            logger.exception("shared_slip_prompt_failed message=%s", message.id)
            await self.staff_alert("shared_slip_prompt", f"Shared message {message.id} needs attention: {str(exc)[:800]}")
            await message.channel.send(
                f"<@{message.author.id}>, the bot could not prepare this share. Staff have been alerted.",
                allowed_mentions=discord.AllowedMentions(users=[discord.Object(id=message.author.id)]),
            )

    async def prepare(self, message: discord.Message) -> None:
        if not self.is_tracked_operator(message.author):
            return
        values = {
            "message_id": str(message.id), "thread_id": str(message.channel.id),
            "author_id": str(message.author.id), "submitted_at": message.created_at.isoformat(),
            "state": "awaiting",
        }
        await asyncio.to_thread(claim, "capper_share_entries", values, "message_id")
        if not await asyncio.to_thread(update_entry, message.id, {"state": "prompting"}, {"state": "awaiting"}):
            return
        prompt = await message.channel.send(
            f"<@{message.author.id}>, enter the stake for [your shared slip]({message.jump_url}):",
            view=choice_view(message.id),
            allowed_mentions=discord.AllowedMentions(
                users=[discord.Object(id=message.author.id)], roles=False, everyone=False,
            ),
        )
        if not await asyncio.to_thread(
            update_entry, message.id, {"state": "ready", "prompt_id": str(prompt.id)}, {"state": "prompting"},
        ):
            raise RuntimeError(f"Shared slip prompt {prompt.id} was sent but not saved.")

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction) -> None:
        custom_id = str((interaction.data or {}).get("custom_id") or "")
        confirm_match = re.fullmatch(r"pm:share-confirm:(\d{1,20}):(\d{1,20})", custom_id)
        if confirm_match:
            message_id, thread_id = int(confirm_match.group(1)), int(confirm_match.group(2))
            if (interaction.guild_id != GUILD_ID or interaction.channel_id != self.thread_id
                    or interaction.user.bot or interaction.message is None):
                await interaction.response.send_message("This confirmation is not available here.", ephemeral=True)
                return
            try:
                entry = await asyncio.to_thread(get_entry, message_id)
                if (not entry or entry["state"] != "created" or entry["kind"] != "official"
                        or str(entry.get("target_thread_id")) != str(thread_id)
                        or str(entry["thread_id"]) != str(self.thread_id)
                        or str(entry["author_id"]) != str(interaction.user.id)
                        or str(interaction.message.id) != entry["prompt_id"]
                        or not self.is_tracked_operator(interaction.user)):
                    await interaction.response.send_message(
                        "Only the submitting capper can confirm this shared slip.", ephemeral=True,
                    )
                    return
                await interaction.response.defer(ephemeral=True)
                reviews = self.bot.get_cog("CapperSlipReviews")
                if reviews is None:
                    await interaction.followup.send(
                        "The slip review is unavailable. Try again in a moment.", ephemeral=True,
                    )
                    return
                row = None
                for _ in range(8):
                    candidate = await asyncio.to_thread(reviews.store.get, thread_id)
                    if candidate and candidate["state"] == "pending":
                        if (candidate.get("event_starts_at") is not None
                                or str(candidate["review"]["author_id"]) != str(interaction.user.id)):
                            break
                        row = candidate
                        break
                    await asyncio.sleep(1)
                if row is None:
                    await interaction.followup.send(
                        "The slip is still preparing or has already been confirmed. Press the button again shortly.",
                        ephemeral=True,
                    )
                    return
                await interaction.followup.send(
                    "Your confirmation form is ready.",
                    view=PreparedModalView(
                        interaction.user.id,
                        lambda: SlipConfirmation(
                            reviews, row, shared_inbox_channel_id=self.thread_id,
                        ),
                    ),
                    ephemeral=True,
                )
            except Exception as exc:
                logger.exception("shared_slip_confirmation_failed message=%s", message_id)
                await self.staff_alert(
                    "shared_slip_confirmation",
                    f"Shared slip {message_id} confirmation could not be opened: {str(exc)[:800]}",
                )
                await interaction.response.send_message(
                    "The confirmation could not be opened. Staff have been alerted.", ephemeral=True,
                )
            return
        match = re.fullmatch(r"pm:share:(\d{1,20}):(stake|official|free|cancel)", custom_id)
        if not match:
            return
        message_id, action = int(match.group(1)), match.group(2)
        if (interaction.guild_id != GUILD_ID or interaction.channel_id != self.thread_id
                or interaction.user.bot or interaction.message is None):
            await interaction.response.send_message("This share prompt is not available here.", ephemeral=True)
            return
        if action != "cancel":
            await interaction.response.send_modal(SharedStakeModal(self, message_id))
            return
        await interaction.response.defer(ephemeral=True)
        try:
            entry = await asyncio.to_thread(get_entry, message_id)
            if (not entry or entry["state"] != "ready" or interaction.guild_id != GUILD_ID
                    or str(interaction.channel_id) != entry["thread_id"]
                    or str(interaction.user.id) != entry["author_id"]
                    or str(interaction.message.id) != entry["prompt_id"]
                    or not self.is_tracked_operator(interaction.user)):
                await interaction.followup.send("Only the submitting capper can use this prompt.", ephemeral=True)
                return
            changed = await asyncio.to_thread(update_entry, message_id, {"state": "cancelled"}, {"state": "ready"})
            if not changed:
                raise ValueError("This share has already been processed.")
            await interaction.message.edit(content="Shared submission cancelled.", view=None)
            await interaction.followup.send("Shared submission cancelled.", ephemeral=True)
        except Exception as exc:
            logger.exception("shared_slip_interaction_failed message=%s", message_id)
            await self.staff_alert("shared_slip_interaction", f"Shared slip {message_id} failed: {str(exc)[:800]}")
            await interaction.followup.send("The bot could not process this share; staff were alerted.", ephemeral=True)

    async def submit(self, interaction: discord.Interaction, message_id: int, units_text: str) -> None:
        units_text = normalize_shared_units(units_text)
        if PlayService.validate_free_play_units(units_text) is None:
            kind = "free"
        elif PlayService.validate_official_units(units_text) is None:
            kind = "official"
        else:
            raise ValueError("Free Play stakes are 0.25u to 1.5u; Official stakes are 1.75u to 3u, in 0.25u increments.")
        entry = await asyncio.to_thread(get_entry, message_id)
        if (not entry or entry["state"] != "ready" or interaction.guild_id != GUILD_ID
                or str(interaction.channel_id) != entry["thread_id"]
                or str(interaction.user.id) != entry["author_id"]
                or not self.is_tracked_operator(interaction.user) or self.get_testing()):
            raise ValueError("This share is unavailable or has already been processed.")
        inbox = await self.resolve_channel(int(entry["thread_id"]), "shared slip inbox", required=True)
        if not isinstance(inbox, discord.Thread) or inbox.id != self.thread_id:
            raise ValueError("The shared slip inbox is unavailable.")
        original = await inbox.fetch_message(message_id)
        if original.author.id != interaction.user.id or original.author.bot:
            raise ValueError("The original shared message could not be verified.")
        text, images = shared_content(original)
        reviews = self.bot.get_cog("CapperSlipReviews")
        if reviews is None or not reviews.submission_notice_ready:
            raise ValueError("Slip review is unavailable. Please try again after staff restore it.")
        if kind == "official":
            if not await reviews.has_submission_acknowledgement(interaction.user.id):
                raise ValueError("React with the handshake on READ FIRST before submitting an Official play.")
            forum = await reviews.channel()
        else:
            forum = await self.resolve_channel(FREE_PLAYS_CHANNEL_ID, "FREE_PLAYS_CHANNEL_ID", required=True)
        if not isinstance(forum, discord.ForumChannel) or forum.guild.id != GUILD_ID:
            raise ValueError("The destination forum is unavailable.")
        files = await shared_files(images, forum.guild.filesize_limit) if images else []
        try:
            if not await asyncio.to_thread(
                update_entry, message_id, {"state": "sending", "kind": kind}, {"state": "ready"},
            ):
                raise ValueError("This share has already been processed.")
            try:
                created = await forum.create_thread(
                    name=f"{Decimal(units_text):g}u Shared slip", content=text or None, files=files,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
                if not await asyncio.to_thread(
                    update_entry, message_id, {"state": "created", "target_thread_id": str(created.thread.id)},
                    {"state": "sending", "kind": kind},
                ):
                    raise RuntimeError(f"Created thread {created.thread.id} could not be linked to the shared submission.")
                await self.dispatch(entry["message_id"], created.thread.id, kind, interaction.user)
                prompt = await inbox.fetch_message(int(entry["prompt_id"]))
                view = shared_confirm_view(message_id, created.thread.id) if kind == "official" else None
                await prompt.edit(
                    content=f"Your {kind} submission: {created.thread.jump_url}",
                    view=view,
                )
                if kind == "official":
                    await interaction.followup.send(
                        f"Created your Official post. Use **Confirm play details** in the shared prompt to finish here.",
                        ephemeral=True,
                    )
                else:
                    await interaction.followup.send(
                        "Review and confirm your Free Play using the review prompt here.", ephemeral=True,
                    )
            except Exception as exc:
                raise RuntimeError("The shared submission may have been created; staff must verify it before retrying.") from exc
        finally:
            close_shared_files(files)

    async def route_ballot_free_play(self, message: discord.Message, author: discord.Member, units: float) -> None:
        if self.get_testing():
            raise ValueError("Slip intake is paused while testing mode is on.")
        if PlayService.validate_free_play_units(units):
            raise ValueError("The ballot stake is not a valid Free Play stake.")
        text, images = shared_content(message)
        forum = await self.resolve_channel(FREE_PLAYS_CHANNEL_ID, "FREE_PLAYS_CHANNEL_ID", required=True)
        if not isinstance(forum, discord.ForumChannel) or forum.guild.id != GUILD_ID:
            raise ValueError("The Free Plays forum is unavailable.")
        files = await shared_files(images, forum.guild.filesize_limit) if images else []
        try:
            values = {
                "message_id": str(message.id), "thread_id": str(message.channel.id),
                "author_id": str(author.id), "submitted_at": message.created_at.isoformat(),
                "state": "sending", "kind": "free", "source_kind": "ballot",
            }
            if not await asyncio.to_thread(claim, "capper_share_entries", values, "message_id"):
                return
            try:
                created = await forum.create_thread(
                    name=f"{Decimal(str(units)):g}u Shared slip", content=text or None, files=files,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
                if not await asyncio.to_thread(
                    update_entry, message.id, {"state": "created", "target_thread_id": str(created.thread.id)},
                    {"state": "sending", "kind": "free", "source_kind": "ballot"},
                ):
                    raise RuntimeError(f"Created Free Play thread {created.thread.id} could not be linked.")
                await self.dispatch(str(message.id), created.thread.id, "free", author)
                await message.channel.send(
                    f"<@{author.id}>, your stake routes to Free Plays. Use the review prompt in this ballot "
                    "to confirm your play.",
                    allowed_mentions=discord.AllowedMentions(users=[discord.Object(id=author.id)]),
                )
            except Exception as exc:
                raise RuntimeError(
                    "The Free Play may have been created; staff must verify it before retrying."
                ) from exc
        finally:
            close_shared_files(files)

    async def dispatch(self, message_id: str, thread_id: int, kind: str, author: discord.Member) -> None:
        if not self.is_tracked_operator(author):
            raise RuntimeError(f"Shared slip author {author.id} is no longer an eligible capper.")
        if not await asyncio.to_thread(
            update_entry, int(message_id), {"dispatch_state": "sending"},
            {"state": "created", "dispatch_state": "pending"},
        ):
            return
        thread = await self.resolve_channel(thread_id, "shared slip post", required=True)
        if kind == "official":
            reviews = self.bot.get_cog("CapperSlipReviews")
            if reviews is None:
                raise RuntimeError("Capper slip reviews are not loaded.")
            await reviews.queue_intake(thread_id)
        else:
            submission = self.bot.get_cog("PlaySubmission")
            if not isinstance(submission, PlaySubmission):
                raise RuntimeError("Free Play submission is not loaded.")
            entry = await asyncio.to_thread(get_entry, int(message_id))
            if (not entry or entry["state"] != "created" or entry["kind"] != "free"
                    or str(entry["target_thread_id"]) != str(thread_id)
                    or str(entry["author_id"]) != str(author.id)):
                raise RuntimeError("The shared Free Play source could not be verified.")
            review_channel = await self.resolve_channel(
                int(entry["thread_id"]), "shared slip review", required=True,
            )
            if (not isinstance(review_channel, discord.Thread) or review_channel.guild.id != GUILD_ID
                    or review_channel.parent_id != CAPPER_BALLOT_CHANNEL_ID):
                raise RuntimeError("The shared Free Play review is outside the ballot forum.")
            starter = None
            for delay in (0, *FREE_PLAY_STARTER_DELAYS):
                if delay:
                    await asyncio.sleep(delay)
                try:
                    starter = await thread.fetch_message(thread_id)
                    break
                except discord.NotFound as exc:
                    if exc.code != UNKNOWN_MESSAGE:
                        raise
            if starter is None:
                raise RuntimeError(f"Shared Free Play starter {thread_id} was not readable after retries.")
            if self.bot.user is None or starter.author.id != self.bot.user.id:
                raise RuntimeError("Shared Free Play starter is not bot-owned.")
            await submission.handle_message(starter, shared_author=author, review_channel=review_channel)
        if not await asyncio.to_thread(
            update_entry, int(message_id), {"dispatch_state": "done"},
            {"state": "created", "dispatch_state": "sending"},
        ):
            raise RuntimeError("Shared slip dispatch could not be saved.")

    @tasks.loop(minutes=5)
    async def reconcile(self) -> None:
        if not self.bot.is_ready() or self.get_testing():
            return
        try:
            await self.ensure_inbox()
            inbox = await retry_discord(self.resolve_channel, self.thread_id, "shared slip inbox", required=True)
            messages = await read_discord_history(
                inbox.history, limit=None, after=discord.Object(id=inbox.id), oldest_first=True,
            )
            for message in messages:
                if not message.author.bot and not message.webhook_id:
                    await self.prepare(message)
            rows = await asyncio.to_thread(
                supabase_service.select, "capper_share_entries", "*", {"state": "created", "dispatch_state": "pending"},
            )
            for entry in rows.data or []:
                guild = self.bot.get_guild(GUILD_ID)
                if guild is None:
                    raise RuntimeError("Configured guild is unavailable.")
                author = guild.get_member(int(entry["author_id"])) or await guild.fetch_member(int(entry["author_id"]))
                await self.dispatch(entry["message_id"], int(entry["target_thread_id"]), entry["kind"], author)
            uncertain = []
            for filters in (
                {"state": "prompting"}, {"state": "sending"},
                {"state": "created", "dispatch_state": "sending"},
            ):
                result = await asyncio.to_thread(supabase_service.select, "capper_share_entries", "*", filters)
                uncertain.extend(result.data or [])
            current = {row["message_id"] for row in uncertain}
            for row in uncertain:
                if row["message_id"] not in self.alerted_uncertain:
                    await self.staff_alert(
                        f"shared_slip:{row['message_id']}",
                        f"Shared slip {row['message_id']} has an interrupted {row['state']} operation. "
                        "Inspect Discord and its saved entry before retrying; do not blindly resend.",
                    )
            self.alerted_uncertain = current
            from src.share_intake_cleanup import cleanup_ready_days
            await cleanup_ready_days(self.bot, self.alert_once)
            self.alerted_errors.pop("share_intake_cleanup", None)
            self.alerted_errors.pop("share_inbox", None)
            self.alerted_errors.pop("shared_slip_reconciliation", None)
        except Exception as exc:
            logger.exception("shared_slip_reconciliation_failed")
            await self.alert_once(
                "shared_slip_reconciliation",
                f"Shared slip reconciliation failed: {type(exc).__name__}: {str(exc)[:1000]}",
            )

    @reconcile.before_loop
    async def before_reconcile(self) -> None:
        await self.bot.wait_until_ready()
