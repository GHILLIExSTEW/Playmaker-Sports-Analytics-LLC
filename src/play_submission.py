from __future__ import annotations

import asyncio
import base64
import logging
import math
import uuid
from collections import deque
from collections.abc import Awaitable, Callable
from typing import TypeGuard

import discord
from discord import app_commands
from discord.ext import commands

from src.administration import TestFlowView, build_image_test_embed
from src.config import (
    CAPPER_BALLOT_CHANNEL_ID, CAPPER_CHANNEL_ID, FREE_PLAYS_CHANNEL_ID, OFFICIAL_ROLE_IDS, PLAY_POSTER_USER_IDS,
    TEST_CHANNEL_ID,
)
from src.services.image_play_service import BallotUnreadable, ImagePlayService, VisionBudgetDenied, image_play_service
from src.services.official_play_service import OfficialPlayService
from src.services.play_service import MAX_FREE_PLAY_UNITS, PlayService
from src.services.sportsbook_share import SportsbookShare, extract_shared_play, slip_image, sportsbook_share
from src.share_source import SharedSource, bind_shared_free_play, cancel_shared_slip

logger = logging.getLogger("official_play_bot")

# Discord can announce a new forum post before its attached starter message is readable.
FREE_PLAY_STARTER_DELAYS = (1.0, 2.0, 4.0, 8.0)
UNKNOWN_MESSAGE = 10008


def is_free_play_thread(channel: object) -> TypeGuard[discord.Thread]:
    return isinstance(channel, discord.Thread) and channel.parent_id == FREE_PLAYS_CHANNEL_ID


def is_free_play(interaction: discord.Interaction) -> bool:
    return interaction.channel_id == FREE_PLAYS_CHANNEL_ID or is_free_play_thread(interaction.channel)


def can_post_plays(user: discord.abc.User, is_tracked_operator: Callable[[discord.abc.User], bool]) -> bool:
    if user.id in PLAY_POSTER_USER_IDS:
        return True
    return is_tracked_operator(user) and any(
        role.id in OFFICIAL_ROLE_IDS for role in getattr(user, "roles", [])
    )


def can_submit_play_image(
    user: discord.abc.User, is_tracked_operator: Callable[[discord.abc.User], bool],
) -> bool:
    return user.id in PLAY_POSTER_USER_IDS or is_tracked_operator(user)


def require_leg_odds(parsed: dict) -> dict:
    """Direct image plays price every leg; whole-entry (DFS) payouts only work through slip reviews."""
    if all(leg.get("odds") is not None for leg in parsed["legs"]):
        return parsed
    payout = parsed.get("entry_payout") or {}
    shown = f" ({payout['multiplier']}x)" if payout.get("type") == "fixed" else ""
    raise BallotUnreadable(
        f"this slip prices the whole entry{shown} instead of each leg. Post it in <#{CAPPER_BALLOT_CHANNEL_ID}> "
        "and opt in to Free Play there"
    )


def build_image_review_embed(parsed: dict) -> discord.Embed:
    legs = parsed["legs"]
    odds = PlayService.combine_american_odds([int(leg["odds"]) for leg in legs])
    embed = discord.Embed(title="Image play detected", color=discord.Color.orange())
    embed.add_field(name="Units", value=str(parsed.get("units") or "Not visible"), inline=True)
    embed.add_field(name="Legs", value=str(len(legs)), inline=True)
    embed.add_field(name="Combined odds", value=f"{odds:+d}", inline=True)
    embed.description = "\n".join(
        f"{index}. {leg['selection']} ({int(leg['odds']):+d})"
        for index, leg in enumerate(legs, start=1)
    )[:4096]
    return embed


class PlaySubmission(commands.Cog):
    def __init__(
        self,
        *,
        official: OfficialPlayService,
        get_testing: Callable[[], bool],
        is_tracked_operator: Callable[[discord.abc.User], bool],
        publish_play: Callable[..., Awaitable[discord.Message]],
        official_post_target: Callable[[], tuple[str, int | None]],
        confirm_recorded: Callable[[discord.Interaction, dict], Awaitable[None]],
        repost_play: Callable[..., Awaitable[discord.Message | None]],
        announce_play: Callable[..., Awaitable[None]],
        staff_alert: Callable[[str, str], Awaitable[None]],
        images: ImagePlayService | None = None,
    ) -> None:
        self.official = official
        self.get_testing = get_testing
        self.is_tracked_operator = is_tracked_operator
        self.publish_play = publish_play
        self.official_post_target = official_post_target
        self.confirm_recorded = confirm_recorded
        self.repost_play = repost_play
        self.announce_play = announce_play
        self.staff_alert = staff_alert
        self.images = images if images is not None else image_play_service
        self._recent_free_posts: deque[int] = deque(maxlen=256)

    def submission_target(self, interaction: discord.Interaction) -> tuple[str, int | None]:
        if self.get_testing():
            return "TEST_CHANNEL_ID", TEST_CHANNEL_ID
        if is_free_play_thread(interaction.channel):
            return "FREE_PLAYS_CHANNEL_ID", interaction.channel_id
        if interaction.channel_id == CAPPER_CHANNEL_ID:
            return "CAPPER_CHANNEL_ID", CAPPER_CHANNEL_ID
        raise ValueError(f"Submit personal plays in <#{CAPPER_CHANNEL_ID}>. Official plays are generated from finalized slip reviews.")

    def record_identity(self, interaction: discord.Interaction) -> dict:
        scope = "test" if self.get_testing() else "capper"
        self.submission_target(interaction)
        user = interaction.user
        identity = {
            "discord_user_id": str(user.id),
            "username": user.display_name,
            "tracking_scope": scope,
        }
        if scope == "capper" and is_free_play_thread(interaction.channel):
            identity["free_play_thread_id"] = str(interaction.channel_id)
        return identity

    def free_play_form(self, review_message: discord.Message) -> bool:
        return not self.get_testing() and (
            CAPPER_CHANNEL_ID == FREE_PLAYS_CHANNEL_ID or is_free_play_thread(getattr(review_message, "channel", None))
        )

    @commands.Cog.listener()
    async def on_thread_create(self, thread: discord.Thread) -> None:
        if not is_free_play_thread(thread) or self.get_testing():
            return
        # Fallback for a starter message event that arrived before Discord cached the new thread.
        # on_message normally handles the starter first and records it in _recent_free_posts.
        for delay in FREE_PLAY_STARTER_DELAYS:
            await asyncio.sleep(delay)
            if thread.id in self._recent_free_posts:
                return
            try:
                starter = await thread.fetch_message(thread.id)
            except discord.NotFound as exc:
                if exc.code == UNKNOWN_MESSAGE:
                    continue
                logger.info("free_play_thread_gone thread=%s code=%s", thread.id, exc.code)
                return
            except discord.HTTPException as exc:
                await self.staff_alert("free_play_intake", f"Could not read Free Plays starter {thread.id}: {exc}")
                return
            await self.handle_message(starter)
            return
        await self.staff_alert(
            "free_play_intake",
            f"Free Plays post {thread.jump_url} still had no readable opening message after "
            f"{sum(FREE_PLAY_STARTER_DELAYS):g}s. If the capper got no review prompt, ask them to make a new post.",
        )

    async def handle_message(
        self, message: discord.Message, *, shared_author: discord.Member | None = None,
        review_channel: discord.Thread | None = None,
    ) -> bool:
        """Return whether this message consumes routing; prefix commands stay in the bot."""
        if shared_author is not None:
            message = SharedSource(message, shared_author)
        if message.author.bot or getattr(message, "webhook_id", None) or not message.guild:
            return True
        if self.get_testing() and TEST_CHANNEL_ID and message.channel.id == TEST_CHANNEL_ID:
            image = next((item for item in message.attachments if (item.content_type or "").startswith("image/")), None)
            if image is None:
                return True
            try:
                parsed = await asyncio.to_thread(self.images.extract_play, image.url, message.content)
                await message.channel.send(
                    f"{message.author.mention}, test image parsed. Nothing will be recorded.",
                    embed=build_image_test_embed(parsed), view=TestFlowView(parsed),
                )
            except Exception as exc:
                logger.exception("testing_image_extract_failed message=%s", message.id)
                await message.channel.send(f"{message.author.mention}, test image failed: {exc}", delete_after=30)
            return True
        if is_free_play_thread(message.channel):
            free_post = True
            if self.get_testing() or message.id != message.channel.id or message.id in self._recent_free_posts:
                return False
            text = f"{message.channel.name}\n{message.content}".strip()
        elif message.channel.id != CAPPER_CHANNEL_ID:
            return False
        else:
            free_post = False
            text = message.content
        prompt_channel = review_channel or message.channel
        if not can_submit_play_image(message.author, self.is_tracked_operator):
            return False
        if free_post:
            self._recent_free_posts.append(message.id)
        images = [item for item in message.attachments if (item.content_type or "").startswith("image/")]
        try:
            share = sportsbook_share(
                message.content, (embed.url for embed in getattr(message, "embeds", [])),
            ) if free_post else None
        except ValueError as exc:
            await prompt_channel.send(f"{exc} Create a new post to retry.")
            return False
        if not images and not share:
            if free_post:
                await prompt_channel.send("Create a new post with the slip image attached to the opening message.")
            return False
        try:
            if share:
                units = ImagePlayService.extract_units_from_text(message.channel.name)
                error = PlayService.validate_free_play_units(units)
                if error:
                    await prompt_channel.send(f"{error} Create a new post with the stake in the title (e.g. `1u`).")
                    return False
                try:
                    slip = await slip_image(message, images, share)
                except ValueError as exc:
                    await prompt_channel.send(f"{exc} Create a new post to retry.")
                    return False
                image_url = (
                    "data:image/png;base64," + base64.b64encode(slip).decode("ascii")
                    if slip is not None else ""
                )
                parsed = await asyncio.to_thread(extract_shared_play, self.images, image_url, share, allow_missing_odds=False)
                parsed.update(units=units, sportsbook_share=share, shared_slip_image=slip, image_url=None)
            else:
                parsed = require_leg_odds(await asyncio.to_thread(self.images.extract_play, images[0].url, text))
                parsed["image_url"] = images[0].url
                if shared_author is not None:
                    parsed["units"] = ImagePlayService.extract_units_from_text(message.channel.name)
            if shared_author is not None:
                parsed["shared_intake"] = True
                if review_channel is not None:
                    parsed["shared_free_thread_id"] = message.channel.id
                    parsed["shared_review_channel_id"] = review_channel.id
        except Exception as exc:
            logger.exception("automatic_image_extract_failed message=%s", message.id)
            # Keep provider details out of the user-facing message.
            reason = str(exc) if isinstance(exc, (BallotUnreadable, VisionBudgetDenied)) else (
                "the image reader is unavailable right now. Staff have been notified"
            )
            await self.staff_alert(
                "image_extract",
                f"Image reading failed for {message.author.mention}'s post {message.jump_url}\n`{str(exc)[:1500]}`",
            )
            advice = "Start a new post with a clear slip image." if free_post else "You can still record it with /play."
            await prompt_channel.send(
                f"{message.author.mention}, I could not read that betting image: {reason}. {advice}", delete_after=30,
            )
            return False
        try:
            link_notice = f" Members can open the shared {share.book} link." if share else ""
            await prompt_channel.send(
                (f"{message.author.mention}, review your Free Play. Confirming replaces the Free Plays post and its replies "
                 f"with a new generated card.{link_notice}") if free_post else "User Reviewing Bet",
                view=AutoImageView(self, message.author.id, parsed, message.id),
            )
        except discord.HTTPException as exc:
            await self.staff_alert("image_prompt", f"Could not send the review prompt for {message.jump_url}: {exc}")
        return False

    async def record_modal_play(
        self, interaction: discord.Interaction, units: float, legs: int,
        odds_values: list[int], team_name: str, play_text: str, leg_records: list[dict],
    ) -> None:
        logger.info("play_modal_deferred interaction=%s", interaction.id)
        if not self.get_testing() and interaction.channel_id == FREE_PLAYS_CHANNEL_ID:
            if error := PlayService.validate_free_play_units(units):
                await interaction.followup.send(error, ephemeral=True)
                return
        try:
            logger.info("play_db_start interaction=%s", interaction.id)
            payload = await asyncio.to_thread(
                self.official.create_play_record,
                **self.record_identity(interaction),
                units=units, legs=legs, odds=PlayService.combine_american_odds(odds_values),
                team_name=team_name, play_text=play_text, leg_records=leg_records,
            )
            logger.info("play_db_complete interaction=%s play_id=%s error=%s", interaction.id, payload.get("play_id"), bool(payload.get("error")))
        except Exception as exc:
            logger.exception("play_db_failed interaction=%s", interaction.id)
            await interaction.followup.send(f"Could not record the play: {exc}", ephemeral=True)
            return
        if payload.get("error"):
            logger.warning("play_validation_failed interaction=%s error=%s", interaction.id, payload["error"])
            await interaction.followup.send(payload["error"], ephemeral=True)
            return
        try:
            message = await self.publish_play(interaction, payload, self.submission_target(interaction))
        except Exception as exc:
            logger.exception("play_publish_failed interaction=%s", interaction.id)
            await interaction.followup.send(f"Could not publish the play: {exc}", ephemeral=True)
            return
        await asyncio.to_thread(self.official.attach_message_id, payload["play_id"], message.id)
        await self.confirm_recorded(interaction, payload)
        await self.announce_play(payload, interaction.user.display_name, message, message)
        logger.info("play_complete interaction=%s play_id=%s", interaction.id, payload["play_id"])

    @app_commands.command(name="play", description="Record a play manually without an image")
    async def play_command(self, interaction: discord.Interaction) -> None:
        logger.info("play_command_received interaction=%s user=%s channel=%s", interaction.id, interaction.user.id, interaction.channel_id)
        if not interaction.guild:
            await interaction.response.send_message("This command can only be used in a guild.", ephemeral=True)
            return
        if not can_post_plays(interaction.user, self.is_tracked_operator):
            await interaction.response.send_message("You do not have permission to post plays.", ephemeral=True)
            return
        if interaction.channel_id != CAPPER_CHANNEL_ID and not (self.get_testing() and interaction.channel_id == TEST_CHANNEL_ID):
            await interaction.response.send_message(f"Submit personal plays in <#{CAPPER_CHANNEL_ID}>. Official plays come from finalized slip reviews.", ephemeral=True)
            return
        await interaction.response.send_modal(PlayModal(self))


class LegModal(discord.ui.Modal):
    leg_details = discord.ui.TextInput(
        label="Leg details", placeholder="Enter the pick or selection for this leg",
        style=discord.TextStyle.paragraph, required=True, max_length=1000,
    )
    leg_odds = discord.ui.TextInput(label="Leg odds", placeholder="Example: -110 or +150", required=True, max_length=20)

    def __init__(
        self, submission: PlaySubmission, draft_id: str, units: float, legs: int,
        odds_values: list[int], team_name: str, leg_number: int, collected: list[str], progress_message=None,
    ):
        super().__init__(title=f"Enter Leg {leg_number} of {legs}")
        self.submission = submission
        self.draft_id, self.units, self.legs = draft_id, units, legs
        self.odds_values, self.team_name = odds_values, team_name
        self.leg_number, self.collected, self.progress_message = leg_number, collected, progress_message

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            leg_odds = PlayService.normalize_odds(self.leg_odds.value)
        except ValueError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        self.collected.append(f"Leg {self.leg_number}: {self.leg_details.value.strip()} ({leg_odds:+d})")
        self.odds_values.append(leg_odds)
        await interaction.response.defer()
        await asyncio.to_thread(
            self.submission.official.save_draft_leg, self.draft_id, str(interaction.user.id),
            self.units, self.legs, self.leg_number, self.leg_details.value.strip(), leg_odds, self.team_name,
        )
        if self.leg_number < self.legs:
            next_view = LegEntryView(
                self.submission, self.draft_id, self.units, self.legs, self.odds_values,
                self.team_name, self.leg_number + 1, self.collected,
            )
            content = f"Leg {self.leg_number} saved. Continue with leg {self.leg_number + 1}."
            if self.progress_message is not None:
                next_view.message = self.progress_message
                await self.progress_message.edit(content=content, view=next_view)
            else:
                await interaction.followup.send(content, ephemeral=True, view=next_view)
            return
        draft_legs = await asyncio.to_thread(self.submission.official.get_draft_legs, self.draft_id, str(interaction.user.id))
        combined = "\n".join(f"Leg {leg['leg_number']}: {leg['selection']} ({int(leg['odds']):+d})" for leg in draft_legs)
        await self.submission.record_modal_play(
            interaction, self.units, self.legs, [int(leg["odds"]) for leg in draft_legs], self.team_name, combined, draft_legs,
        )
        await asyncio.to_thread(self.submission.official.clear_draft_legs, self.draft_id, str(interaction.user.id))


class LegEntryView(discord.ui.View):
    def __init__(
        self, submission: PlaySubmission, draft_id: str, units: float, legs: int,
        odds_values: list[int], team_name: str, leg_number: int, collected: list[str],
    ):
        super().__init__(timeout=900)
        self.submission = submission
        self.draft_id, self.units, self.legs = draft_id, units, legs
        self.odds_values, self.team_name = odds_values, team_name
        self.leg_number, self.collected = leg_number, collected
        self.message = None

    @discord.ui.button(label="Enter next leg", style=discord.ButtonStyle.primary)
    async def enter_next_leg(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.message = interaction.message
        await interaction.response.send_modal(LegModal(
            self.submission, self.draft_id, self.units, self.legs, self.odds_values,
            self.team_name, self.leg_number, self.collected, self.message,
        ))


class PlayModal(discord.ui.Modal, title="Record Capper Play"):
    units = discord.ui.TextInput(label="Units risked (max 3)", placeholder="Example: 2", required=True, max_length=20)
    legs = discord.ui.TextInput(label="Number of legs", placeholder="Example: 3", required=True, max_length=10)
    leg_one = discord.ui.TextInput(label="Leg 1 selection", placeholder="Enter the first pick or selection", required=True, max_length=1000)
    leg_one_odds = discord.ui.TextInput(label="Leg 1 odds", placeholder="Example: -110 or +150", required=True, max_length=20)
    team_name = discord.ui.TextInput(label="Team (optional)", placeholder="Enter a team, including an untracked team", required=False, max_length=100)

    def __init__(self, submission: PlaySubmission):
        super().__init__()
        self.submission = submission
        if not submission.get_testing() and CAPPER_CHANNEL_ID == FREE_PLAYS_CHANNEL_ID:
            self.units.label = f"Units risked (0.5-{MAX_FREE_PLAY_UNITS}, 0.25 steps)"
            self.units.placeholder = "Example: 1"

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            units, legs = float(self.units.value), int(self.legs.value)
        except ValueError:
            await interaction.response.send_message("Units must be a number and legs must be a whole number.", ephemeral=True)
            return
        units_error = (
            PlayService.validate_free_play_units(units)
            if not self.submission.get_testing() and interaction.channel_id == FREE_PLAYS_CHANNEL_ID
            else PlayService.validate_capper_units(units)
        )
        if units_error:
            await interaction.response.send_message(units_error, ephemeral=True)
            return
        if legs < 1 or legs > 10:
            await interaction.response.send_message("Legs must be between 1 and 10.", ephemeral=True)
            return
        try:
            first_odds = PlayService.normalize_odds(self.leg_one_odds.value)
        except ValueError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        collected = [f"Leg 1: {self.leg_one.value.strip()}"]
        draft_id = str(uuid.uuid4())
        await interaction.response.defer()
        await asyncio.to_thread(
            self.submission.official.save_draft_leg, draft_id, str(interaction.user.id), units,
            legs, 1, self.leg_one.value.strip(), first_odds, self.team_name.value,
        )
        if legs > 1:
            await interaction.followup.send(
                "Start entering the legs one at a time.", ephemeral=True,
                view=LegEntryView(self.submission, draft_id, units, legs, [first_odds], self.team_name.value, 2, collected),
            )
            return
        draft_legs = await asyncio.to_thread(self.submission.official.get_draft_legs, draft_id, str(interaction.user.id))
        await self.submission.record_modal_play(
            interaction, units, legs, [first_odds], self.team_name.value, "\n".join(collected), draft_legs,
        )
        await asyncio.to_thread(self.submission.official.clear_draft_legs, draft_id, str(interaction.user.id))


class ConfirmImageView(discord.ui.View):
    def __init__(self, submission: PlaySubmission, owner_id: int, parsed: dict, source_message_id: int | None = None):
        super().__init__(timeout=900)
        self.submission, self.owner_id = submission, owner_id
        self.parsed, self.source_message_id = parsed, source_message_id
        self.recording = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.owner_id:
            return True
        await interaction.response.send_message("Only the original uploader can confirm or cancel this image.", ephemeral=True)
        return False

    @discord.ui.button(label="Edit bet", style=discord.ButtonStyle.primary)
    async def edit_bet(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(EditImageBetModal(
            self.submission, self.owner_id, self.parsed, self.source_message_id, interaction.message,
        ))

    @discord.ui.button(label="Confirm and record", style=discord.ButtonStyle.success)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer(ephemeral=True)
        if self.recording or self.is_finished():
            await interaction.followup.send("This image is already being recorded or its review has finished.", ephemeral=True)
            return
        self.recording = True
        shared_thread_id = self.parsed.get("shared_free_thread_id")
        free_post = is_free_play_thread(interaction.channel) or shared_thread_id is not None
        free_thread_id = shared_thread_id or interaction.channel_id
        try:
            official = self.submission.official
            if free_post and (
                self.submission.get_testing() or self.source_message_id != free_thread_id
                or (shared_thread_id is not None and interaction.channel_id != self.parsed.get("shared_review_channel_id"))
            ):
                await interaction.followup.send("This Free Play cannot be confirmed here or in testing mode.", ephemeral=True)
                return
            if not free_post and self.source_message_id and await asyncio.to_thread(official.get_play_for_message, self.source_message_id):
                await interaction.followup.send("This image has already been recorded.", ephemeral=True)
                return
            if not self.submission.get_testing() and (free_post or is_free_play(interaction)):
                if error := PlayService.validate_free_play_units(self.parsed["units"]):
                    await interaction.followup.send(error, ephemeral=True)
                    return
            legs = self.parsed["legs"]
            identity = (
                {"discord_user_id": str(interaction.user.id), "username": interaction.user.display_name,
                 "tracking_scope": "capper", "free_play_thread_id": str(free_thread_id)}
                if shared_thread_id is not None else self.submission.record_identity(interaction)
            )
            payload = await asyncio.to_thread(
                official.create_play_record,
                **identity,
                units=float(self.parsed["units"]), legs=len(legs),
                odds=PlayService.combine_american_odds([int(leg["odds"]) for leg in legs]),
                team_name=self.parsed.get("team_name") or "",
                play_text="\n".join(f"Leg {index}: {leg['selection']} ({int(leg['odds']):+d})" for index, leg in enumerate(legs, start=1)),
                leg_records=legs,
            )
            if payload.get("error"):
                await interaction.followup.send(payload["error"], ephemeral=True)
                return
            if free_post:
                # Once saved, a failed send needs reconciliation, not another confirmation.
                self.stop()
                if self.parsed.get("shared_intake") and not await asyncio.to_thread(
                    bind_shared_free_play, free_thread_id, interaction.user.id, int(payload["play_id"]),
                ):
                    raise RuntimeError("The shared Free Play could not be linked to its intake message.")
                payload["free_play_thread_id"] = str(free_thread_id)
                if isinstance(self.parsed.get("sportsbook_share"), SportsbookShare):
                    payload["sportsbook_share"] = self.parsed["sportsbook_share"]
                    payload["shared_slip_image"] = self.parsed["shared_slip_image"]
                    payload["link_only"] = self.parsed["shared_slip_image"] is None
            payload["image_url"] = self.parsed.get("image_url")
            repost = None
            if not free_post and self.source_message_id and interaction.channel is not None:
                repost = await self.submission.repost_play(interaction.channel, self.source_message_id, payload, interaction.user)
            target = (
                ("FREE_PLAYS_CHANNEL_ID", free_thread_id)
                if shared_thread_id is not None else self.submission.submission_target(interaction)
            )
            message = repost or await self.submission.publish_play(interaction, payload, target)
            if free_post:
                payload["free_play_thread_id"] = str(message.channel.id)
                payload["free_play_url"] = f"https://discord.com/channels/{interaction.guild_id}/{message.channel.id}/{message.id}"
                await self.submission.confirm_recorded(interaction, payload)
                if shared_thread_id is not None:
                    if interaction.message is not None:
                        await interaction.message.edit(
                            content=f"Free Play recorded: {payload['free_play_url']}", embed=None, view=None,
                        )
                    await interaction.followup.send(
                        f"Free Play recorded: {payload['free_play_url']}", ephemeral=True,
                    )
                return
            if repost is None and self.source_message_id and interaction.channel is not None:
                try:
                    source = await interaction.channel.fetch_message(int(self.source_message_id))
                    await source.delete()
                except discord.NotFound:
                    pass
                except discord.HTTPException:
                    logger.warning(
                        "image_source_delete_failed play=%s source=%s",
                        payload["play_id"], self.source_message_id, exc_info=True,
                    )
                    await self.submission.staff_alert(
                        f"image_source_delete:{payload['play_id']}",
                        f"Play #{payload['play_id']} was published with its image, but the original image post "
                        "could not be removed. Check the channel for a duplicate image.",
                    )
            await asyncio.to_thread(official.attach_message_id, payload["play_id"], message.id)
            await self.submission.confirm_recorded(interaction, payload)
            if interaction.message is not None:
                await interaction.message.delete()
            self.stop()
            if repost is None:
                tracked = message
                await self.submission.announce_play(payload, interaction.user.display_name, message, tracked)
        except Exception as exc:
            logger.exception("image_play_confirm_failed interaction=%s", interaction.id)
            if free_post:
                await self.submission.staff_alert(
                    f"free_play_confirm:{free_thread_id}",
                    f"Check the saved play and card for Free Plays thread {free_thread_id}: {str(exc)[:1000]}",
                )
                notice = "Free Play confirmation could not finish. Staff have been notified. Please don't repost."
                try:
                    await interaction.followup.send(notice, ephemeral=True)
                except discord.NotFound:
                    try:
                        await interaction.user.send(notice)
                    except discord.HTTPException:
                        logger.warning("free_play_failure_dm_failed user=%s", interaction.user.id, exc_info=True)
                return
            await interaction.followup.send(f"Could not record the play: {exc}", ephemeral=True)
        finally:
            self.recording = False

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if self.recording:
            await interaction.response.send_message("This play is already being recorded.", ephemeral=True)
            return
        if self.parsed.get("shared_intake"):
            await interaction.response.defer(ephemeral=True)
            try:
                cancelled = await asyncio.to_thread(
                    cancel_shared_slip, self.parsed.get("shared_free_thread_id") or interaction.channel_id,
                    interaction.user.id,
                )
                if not cancelled:
                    raise RuntimeError("The shared intake cancellation could not be verified.")
                await interaction.message.edit(content="Image import cancelled.", embed=None, view=None)
            except Exception as exc:
                logger.exception("shared_free_play_cancel_failed thread=%s", interaction.channel_id)
                await self.submission.staff_alert(
                    f"shared_slip_cancel:{interaction.channel_id}",
                    f"Shared Free Play cancellation needs reconciliation: {str(exc)[:800]}",
                )
                await interaction.followup.send(
                    "The shared submission could not be cancelled. Staff have been alerted.", ephemeral=True,
                )
                return
            await interaction.followup.send("Shared submission cancelled.", ephemeral=True)
            self.stop()
            return
        await interaction.response.edit_message(content="Image import cancelled.", embed=None, view=None)
        self.stop()


class EditImageBetModal(discord.ui.Modal, title="Edit Detected Bet"):
    def __init__(
        self, submission: PlaySubmission, owner_id: int, parsed: dict,
        source_message_id: int | None, review_message: discord.Message,
    ):
        super().__init__()
        self.submission, self.owner_id, self.parsed = submission, owner_id, parsed
        self.source_message_id = source_message_id
        legs = parsed["legs"]
        self.units = discord.ui.TextInput(
            label=f"Units (0.25-{MAX_FREE_PLAY_UNITS}, 0.25 steps)" if (
                parsed.get("shared_free_thread_id") is not None or submission.free_play_form(review_message)
            ) else "Units (max 3)",
            default=str(parsed.get("units") or ""), required=True, max_length=20,
        )
        self.team = discord.ui.TextInput(
            label="Team", default=parsed.get("team_name") or "", required=False, max_length=100,
        )
        self.selections = discord.ui.TextInput(
            label="Selections, one per line", default="\n".join(leg["selection"] for leg in legs),
            style=discord.TextStyle.paragraph, required=True, max_length=2000,
        )
        self.odds = discord.ui.TextInput(
            label="Odds, one per line", default="\n".join(str(leg["odds"]) for leg in legs),
            style=discord.TextStyle.paragraph, required=True, max_length=500,
        )
        for item in (self.units, self.team, self.selections, self.odds):
            self.add_item(item)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("Only the original uploader can edit this image.", ephemeral=True)
            return
        selections = [line.strip() for line in self.selections.value.splitlines() if line.strip()]
        odds_lines = [line.strip() for line in self.odds.value.splitlines() if line.strip()]
        if not 1 <= len(selections) <= 10:
            await interaction.response.send_message("Enter between 1 and 10 selections.", ephemeral=True)
            return
        if len(odds_lines) != len(selections):
            await interaction.response.send_message("Enter exactly one odds value for each selection.", ephemeral=True)
            return
        try:
            units = float(self.units.value)
            if not math.isfinite(units) or units <= 0:
                raise ValueError("Units must be greater than zero.")
            units_error = (
                PlayService.validate_free_play_units(units)
                if not self.submission.get_testing() and (
                    self.parsed.get("shared_free_thread_id") is not None or is_free_play(interaction)
                )
                else PlayService.validate_capper_units(units)
            )
            if units_error:
                raise ValueError(units_error)
            odds = [PlayService.normalize_odds(value) for value in odds_lines]
            validation_error = PlayService.validate_play(
                units, len(selections), PlayService.combine_american_odds(odds),
            )
            if validation_error:
                raise ValueError(validation_error["message"])
        except (TypeError, ValueError) as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return

        remaining = list(self.parsed["legs"])
        edited_legs = []
        for selection, leg_odds in zip(selections, odds):
            previous = next(
                (index for index, leg in enumerate(remaining) if leg["selection"] == selection),
                None,
            )
            if previous is None:
                edited_legs.append({"selection": selection, "odds": leg_odds})
            else:
                leg = remaining.pop(previous).copy()
                leg.update(selection=selection, odds=leg_odds)
                edited_legs.append(leg)
        self.parsed.update(
            units=units, team_name=self.team.value.strip(), legs=edited_legs,
        )
        await interaction.response.edit_message(
            content="User Reviewing Bet", embed=build_image_review_embed(self.parsed),
            view=ConfirmImageView(
                self.submission, self.owner_id, self.parsed, self.source_message_id,
            ),
        )


class AutoUnitsModal(discord.ui.Modal, title="Enter Units"):
    units = discord.ui.TextInput(label="Units risked (max 3)", placeholder="Example: 2", required=True, max_length=20)

    def __init__(
        self, submission: PlaySubmission, owner_id: int, parsed: dict,
        source_message_id: int, review_message: discord.Message,
    ):
        super().__init__()
        self.submission, self.owner_id, self.parsed = submission, owner_id, parsed
        self.source_message_id = source_message_id
        if parsed.get("shared_free_thread_id") is not None or submission.free_play_form(review_message):
            self.units.label = f"Units risked (0.25-{MAX_FREE_PLAY_UNITS}, 0.25 steps)"
            self.units.placeholder = "Example: 1"

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("Only the original uploader can continue.", ephemeral=True)
            return
        try:
            units = float(self.units.value)
            if units <= 0:
                raise ValueError
        except ValueError:
            await interaction.response.send_message("Units must be greater than zero.", ephemeral=True)
            return
        units_error = (
            PlayService.validate_free_play_units(units)
            if not self.submission.get_testing() and (
                self.parsed.get("shared_free_thread_id") is not None or is_free_play(interaction)
            )
            else PlayService.validate_capper_units(units)
        )
        if units_error:
            await interaction.response.send_message(units_error, ephemeral=True)
            return
        self.parsed["units"] = units
        await interaction.response.edit_message(
            content="User Reviewing Bet", embed=build_image_review_embed(self.parsed),
            view=ConfirmImageView(self.submission, self.owner_id, self.parsed, self.source_message_id),
        )


class AutoImageView(discord.ui.View):
    def __init__(self, submission: PlaySubmission, owner_id: int, parsed: dict, source_message_id: int):
        super().__init__(timeout=900)
        self.submission, self.owner_id, self.parsed = submission, owner_id, parsed
        self.source_message_id = source_message_id

    @discord.ui.button(label="Review image", style=discord.ButtonStyle.primary)
    async def review_image(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("Only the original uploader can review this image.", ephemeral=True)
            return
        if self.parsed.get("units") is None:
            await interaction.response.send_modal(AutoUnitsModal(
                self.submission, self.owner_id, self.parsed, self.source_message_id, interaction.message,
            ))
        else:
            await interaction.response.edit_message(
                content="User Reviewing Bet", embed=build_image_review_embed(self.parsed),
                view=ConfirmImageView(self.submission, self.owner_id, self.parsed, self.source_message_id),
            )
