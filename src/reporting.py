from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import date, datetime, time, timedelta, timezone
from io import BytesIO
from zoneinfo import ZoneInfo

import discord
from discord import app_commands
from discord.ext import commands, tasks

from src.config import FREE_CHAT_CHANNEL_ID, GUILD_ID, RESULT_CHANNEL_ID, TEAM_STATS_CHANNEL_ID
from src.results import ResultsView, filter_results, parse_results_dates
from src.datetime_utils import parse_iso_datetime
from src.services.settlement_service import SettlementService
from src.services.supabase_service import supabase_service
from src.services.tracker_image_service import render_tracker_image
from src.services.play_features_service import (
    SETTLED_RESULTS,
    PlayFeaturesService,
    build_recap,
    format_record,
    previous_month,
    previous_week,
    SPORT_NAMES,
    individual_capper_plays,
    settled_time,
    unique_published,
)
from src.services.capper_tracking_settings_service import (
    CapperTrackingSettingsService,
    capper_tracking_settings,
)
from src.services.team_ranking_service import TeamRankingService

logger = logging.getLogger("official_play_bot")
TRACKER_TIMEZONE = ZoneInfo("America/New_York")
TRACKER_UPDATE_TIMES = [time(hour=hour, tzinfo=TRACKER_TIMEZONE) for hour in range(24)]
RECAP_TIME = time(hour=10, tzinfo=TRACKER_TIMEZONE)
WEEKLY_RECAP_DAYS = {0, 2, 4}
MEDALS = ["🥇", "🥈", "🥉"]


def apply_capper_tracking_starts(
    plays: list[dict], users: list[dict], starts: dict[str, date],
) -> list[dict]:
    user_discord_ids = {
        str(user["id"]): str(user["discord_user_id"])
        for user in users
        if user.get("id") is not None and user.get("discord_user_id") is not None
    }
    filtered = []
    for play in plays:
        discord_user_id = str(
            play.get("_capper_discord_user_id")
            or user_discord_ids.get(str(play.get("user_id")), "")
        )
        cutoff = starts.get(discord_user_id)
        if cutoff is None or parse_tracker_time(play["created_at"], TRACKER_TIMEZONE.key).date() >= cutoff:
            filtered.append(play)
    return filtered


class TrackerMessageStore:
    def get_message_id(self) -> int | None:
        rows = supabase_service.select(
            "tracker_message_settings", "message_id", {"singleton": True},
        ).data
        if not rows:
            raise RuntimeError("Apply the tracker message migration before refreshing the tracker.")
        message_id = rows[0].get("message_id")
        return int(message_id) if message_id else None

    def set_message_id(self, message_id: int | None) -> None:
        result = supabase_service.update(
            "tracker_message_settings",
            {"message_id": str(message_id) if message_id is not None else None},
            {"singleton": True},
        )
        if not result.data:
            raise RuntimeError("The tracker message ID was not saved.")


def fetch_official_tracker_rows() -> tuple[list[dict], list[dict]]:
    client = supabase_service._ensure_client()

    def fetch(table: str, columns: str) -> list[dict]:
        rows = []
        offset = 0
        while True:
            batch = client.table(table).select(columns).range(offset, offset + 999).execute().data or []
            rows.extend(batch)
            if len(batch) < 1000:
                return rows
            offset += 1000

    return (
        fetch("display_plays", "id,user_id,units,odds,status,message_id,free_play_thread_id,created_at,settled_at,tracking_scope,stars,team_approval"),
        fetch("users", "id,discord_user_id,display_name,username"),
    )


def parse_tracker_time(value: str, timezone_name: str) -> datetime:
    parsed = parse_iso_datetime(str(value))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(ZoneInfo(timezone_name))


def build_official_tracker_embed(
    plays: list[dict], users: list[dict], now: datetime | None = None, cutoff: date | None = None,
) -> tuple[discord.Embed, list[str], str]:
    timezone_name = TRACKER_TIMEZONE.key
    now = now or datetime.now(TRACKER_TIMEZONE)
    now = now.replace(tzinfo=TRACKER_TIMEZONE) if now.tzinfo is None else now.astimezone(TRACKER_TIMEZONE)
    today = now.date()
    linked_plays = {}
    for play in sorted(plays, key=lambda row: int(row["id"])):
        if play.get("message_id"):
            message_id = str(play["message_id"])
            key = (message_id, str(play.get("user_id"))) if play.get("_capper_record") else message_id
            linked_plays.setdefault(key, play)
    plays = list(linked_plays.values())
    settled_statuses = {"win", "loss", "void", "partial"}
    settled = [play for play in plays if play.get("status") in settled_statuses]
    pending = [play for play in plays if play.get("status") not in settled_statuses]

    def signed(play: dict) -> float:
        return SettlementService.tally_for_result(play["status"], float(play["units"]), play.get("odds"))

    def settled_time(play: dict) -> datetime:
        return parse_tracker_time(play.get("settled_at") or play["created_at"], timezone_name)

    def in_period(play: dict, start: datetime) -> bool:
        return start <= settled_time(play) <= now

    if cutoff is not None:
        cutoff_start = datetime.combine(cutoff, time.min, tzinfo=TRACKER_TIMEZONE)
        settled = [play for play in settled if settled_time(play) >= cutoff_start]
        pending = [play for play in pending if settled_time(play) >= cutoff_start]

    capper_settled = (
        [play for play in settled if play.get("_capper_record")]
        if any(play.get("_capper_record") for play in plays)
        else individual_capper_plays(settled, users)
    )
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    year_start = now.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)

    def net(rows: list[dict]) -> float:
        return sum(signed(play) for play in rows)

    by_user = {}
    names = {str(user["id"]): user.get("display_name") or user.get("username") for user in users}
    for play in capper_settled:
        if not in_period(play, month_start):
            continue
        user_id = str(play["user_id"])
        bucket = by_user.setdefault(user_id, {"wins": 0.0, "losses": 0.0, "win_count": 0, "loss_count": 0, "risked": 0.0})
        units = float(play["units"])
        if play.get("status") == "win":
            bucket["wins"] += signed(play)
            bucket["win_count"] += 1
            bucket["risked"] += units
        elif play.get("status") == "loss":
            bucket["losses"] += units
            bucket["loss_count"] += 1
            bucket["risked"] += units
    ranked = sorted(
        (item for item in by_user.items() if item[1]["win_count"] + item[1]["loss_count"]),
        key=lambda item: item[1]["wins"] - item[1]["losses"], reverse=True,
    )
    top_lines, breakdown = [], []
    for index, (user_id, data) in enumerate(ranked):
        total = data["win_count"] + data["loss_count"]
        name = names.get(user_id, user_id)
        rate = data["win_count"] / total * 100 if total else 0
        net_units = data["wins"] - data["losses"]
        breakdown.append(f"**{name}** · {data['win_count']}-{data['loss_count']} · {net_units:+.2f}u")
        if index < 3:
            top_lines.append(f"{MEDALS[index]} **{name}** — **{net_units:+g} units**\n{data['win_count']}-{data['loss_count']} record | {rate:.0f}% win rate")

    report_date = f"{today.strftime('%B')} {today.day}, {today.year}"
    embed = discord.Embed(title="Playmaker Picks | Unit Summary", description=f"Results for **{report_date}**", color=discord.Color.green())
    embed.add_field(name="⏳ Pending Bets", value=f"{len(pending)} {'bet' if len(pending) == 1 else 'bets'}", inline=True)
    embed.add_field(name="📅 Monthly Units", value=f"{net([play for play in settled if in_period(play, month_start)]):+g}u", inline=True)
    embed.add_field(name="🗓️ Yearly Units", value=f"{net([play for play in settled if in_period(play, year_start)]):+g}u", inline=True)
    embed.add_field(
        name="📊 Record • ROI • Performance • Star Rating",
        value=tracker_metric_lines([play for play in settled if settled_time(play) <= now]),
        inline=False,
    )
    embed.set_footer(text="Auto-updates hourly • Eastern Time")
    return embed, top_lines, "\n\n".join(breakdown)


def operator_plays(plays: list[dict], users: list[dict], operator_ids: set[int] | None) -> list[dict]:
    if operator_ids is None:
        return plays
    allowed_discord_ids = {str(operator_id) for operator_id in operator_ids}
    allowed = {
        str(user["id"]) for user in users
        if str(user.get("discord_user_id") or "") in allowed_discord_ids
    }
    return [
        play for play in plays
        if str(play.get("user_id")) in allowed
        or str(play.get("_capper_discord_user_id")) in allowed_discord_ids
    ]


def scoped_plays(plays: list[dict], scope: str) -> list[dict]:
    return [play for play in plays if play.get("tracking_scope", "official") == scope]


def record_line(summary: dict) -> str:
    return f"{format_record(summary)} · **{summary['net']:+.2f}u** · {summary['roi']:+.1f}% ROI"


def tracker_metric_lines(plays: list[dict]) -> str:
    settled = [play for play in plays if play.get("status") in {"win", "loss", "void", "partial"}]
    wins = sum(play["status"] == "win" for play in settled)
    losses = sum(play["status"] == "loss" for play in settled)
    voids = sum(play["status"] == "void" for play in settled)
    partials = sum(play["status"] == "partial" for play in settled)
    net_units = sum(SettlementService.tally_for_result(play["status"], float(play["units"]), play.get("odds")) for play in settled)
    units_risked = sum(float(play["units"]) for play in settled if play["status"] != "void")
    decisions = wins + losses
    win_rate = wins / decisions * 100 if decisions else 0.0
    record = f"{wins}-{losses}-{voids}"
    if partials:
        record += f" · {partials} partial"
    roi = f"{net_units / units_risked * 100:+.1f}%" if units_risked else "—"

    lines = [
        f"**Record** — {record}",
        f"**ROI** — {roi} ({net_units:+.2f}u net / {units_risked:.2f}u risked)",
        f"**Performance** — {net_units:+.2f}u net · {win_rate:.1f}% win rate · {len(settled)} settled",
    ]
    rated = [play for play in settled if play.get("stars") in {3, 4, 5}]
    if rated:
        star_lines = []
        for stars in (3, 4, 5):
            group = [play for play in rated if play["stars"] == stars]
            if not group:
                continue
            group_wins = sum(play["status"] == "win" for play in group)
            group_losses = sum(play["status"] == "loss" for play in group)
            group_voids = sum(play["status"] == "void" for play in group)
            group_partials = sum(play["status"] == "partial" for play in group)
            group_net = sum(
                SettlementService.tally_for_result(play["status"], float(play["units"]), play.get("odds"))
                for play in group
            )
            group_record = f"{group_wins}-{group_losses}-{group_voids}"
            if group_partials:
                group_record += f" · {group_partials} partial"
            star_lines.append(f"{stars}⭐ {group_record} · {group_net:+.2f}u")
        star_rating = " | ".join(star_lines)
    elif any(play.get("tracking_scope") == "capper" for play in plays):
        star_rating = "Not rated for individual capper plays"
    else:
        star_rating = "No rated plays yet"
    lines.append(f"**Star Rating** — {star_rating}")
    return "\n".join(lines)


def clip_lines(lines: list[str], limit: int = 1024) -> str:
    text = ""
    for line in lines:
        if len(text) + len(line) + 1 > limit:
            break
        text += line + "\n"
    return text.strip() or "—"


def build_recap_embed(
    service: PlayFeaturesService,
    period: str,
    now: datetime | None = None,
    operator_ids: set[int] | None = None,
) -> discord.Embed:
    """Build the last completed period's recap; database access is blocking."""
    now = now or datetime.now(TRACKER_TIMEZONE)
    start, end = previous_week(now) if period == "weekly" else previous_month(now)
    plays, users, sports = service.history()
    period_ids = [
        int(play["id"]) for play in unique_published(plays)
        if play.get("tracking_scope", "official") == "official"
        and play.get("status") in SETTLED_RESULTS and start <= settled_time(play) < end
    ]
    leg_details = service.play_leg_details(period_ids) if period_ids else {}
    plays = [
        {**play, "leg_records": leg_details.get(int(play["id"]), [])}
        for play in plays
    ]
    recap = build_recap(scoped_plays(plays, "official"), users, sports, start, end)
    last_day = end - timedelta(days=1)
    label = (
        f"{start.strftime('%b')} {start.day} – {last_day.strftime('%b')} {last_day.day}, {last_day.year}"
        if period == "weekly" else f"{start.strftime('%B')} {start.year}"
    )
    embed = discord.Embed(title=f"📊 {period.title()} Recap", color=discord.Color.green())
    if not recap["count"]:
        embed.description = f"**{label}**\nNo settled plays this period."
    else:
        embed.description = f"**{label}**\n{recap['count']} settled plays · {record_line(recap['total'])}"
        embed.add_field(name="🏟️ By Sport", value=clip_lines([
            f"**{row['sport']}** — {record_line(row)}" for row in recap["sports"]
        ]), inline=False)
        best = recap["best_play"]
        if best:
            embed.add_field(
                name="⭐ Best Play",
                value=f"Team Play #{best['id']} — {best['units']:+.2f}u at {int(best['odds']):+d}",
                inline=False,
            )
    embed.set_footer(text="Eastern Time • Official plays count once per tracked post")
    return embed


class Reporting(commands.Cog):
    def __init__(
        self,
        bot: commands.Bot,
        *,
        features: PlayFeaturesService,
        rankings: TeamRankingService,
        get_tracker_start: Callable[[], date | None],
        settlement_channels: Callable[[], list[tuple[str, int | None]]],
        reconcile_reactions: Callable[[list[dict], list[dict], list], Awaitable[int]],
        tracked_operators: Callable[[], Awaitable[set[int] | None]],
        resolve_channel: Callable[..., Awaitable],
        can_manage_plays: Callable[[discord.abc.User, discord.Guild | None], bool],
        staff_alert: Callable[[str, str], Awaitable[None]],
        tracker_message_store: TrackerMessageStore | None = None,
        capper_tracking: CapperTrackingSettingsService | None = None,
    ) -> None:
        self.bot = bot
        self.features = features
        self.rankings = rankings
        self.get_tracker_start = get_tracker_start
        self.settlement_channels = settlement_channels
        self.reconcile_reactions = reconcile_reactions
        self.tracked_operators = tracked_operators
        self.resolve_channel = resolve_channel
        self.can_manage_plays = can_manage_plays
        self.staff_alert = staff_alert
        self.tracker_message_store = tracker_message_store or TrackerMessageStore()
        self.capper_tracking = capper_tracking or capper_tracking_settings
        self._tracker_update_lock = asyncio.Lock()

    def tracker_rows(self) -> tuple[list[dict], list[dict]]:
        return fetch_official_tracker_rows()

    def tracker_embed(self, plays: list[dict], users: list[dict]) -> tuple[discord.Embed, list[str], str]:
        return build_official_tracker_embed(plays, users, cutoff=self.get_tracker_start())

    async def update_or_post_tracker_embed(self, channel, embed: discord.Embed, image: BytesIO | None = None) -> None:
        """Edit the persisted tracker message, discovering it once when its ID is unset."""
        async with self._tracker_update_lock:
            image_embed = embed
            image_file = None
            try:
                if image is not None:
                    image_file = discord.File(image, filename="unit-summary.png")
                    image_embed = discord.Embed(color=embed.color)
                    image_embed.set_image(url="attachment://unit-summary.png")

                message_id = await asyncio.to_thread(self.tracker_message_store.get_message_id)
                message = None
                if message_id is not None:
                    try:
                        message = await channel.fetch_message(message_id)
                    except discord.NotFound:
                        await asyncio.to_thread(self.tracker_message_store.set_message_id, None)

                if message is None:
                    bot_user_id = getattr(self.bot.user, "id", None)
                    if bot_user_id is None:
                        raise RuntimeError("Bot identity is unavailable while locating the tracker message.")
                    async for candidate in channel.history(limit=None, oldest_first=True):
                        if getattr(getattr(candidate, "author", None), "id", None) != bot_user_id:
                            continue
                        has_tracker_image = any(
                            attachment.filename == "unit-summary.png"
                            for attachment in getattr(candidate, "attachments", ())
                        )
                        has_tracker_title = any(
                            item.title == embed.title for item in getattr(candidate, "embeds", ())
                        )
                        if has_tracker_title or has_tracker_image:
                            message = candidate
                            break

                if message is not None:
                    await message.edit(
                        embed=image_embed,
                        **({"attachments": [image_file]} if image_file else {}),
                    )
                    await asyncio.to_thread(self.tracker_message_store.set_message_id, message.id)
                    return

                if image_file:
                    message = await channel.send(embed=image_embed, file=image_file)
                else:
                    message = await channel.send(embed=embed)
                await asyncio.to_thread(self.tracker_message_store.set_message_id, message.id)
            finally:
                if image_file is not None:
                    image_file.close()

    async def refresh_tracker(self) -> int:
        if not RESULT_CHANNEL_ID:
            raise RuntimeError("RESULT_CHANNEL_ID is not configured.")
        plays, users = await asyncio.to_thread(self.tracker_rows)
        reaction_channels = []
        for setting_name, channel_id in dict.fromkeys(self.settlement_channels()):
            channel = await self.resolve_channel(channel_id, setting_name)
            if channel is not None:
                reaction_channels.append(channel)
        reconciled = await self.reconcile_reactions(plays, users, reaction_channels)
        if reconciled:
            plays, users = await asyncio.to_thread(self.tracker_rows)
        tracker_embed, top_lines, breakdown = self.tracker_embed(
            scoped_plays(plays, "official"), users,
        )
        tracker_channel = await self.resolve_channel(RESULT_CHANNEL_ID, "RESULT_CHANNEL_ID", required=True)
        tracker_image = await asyncio.to_thread(
            render_tracker_image, tracker_embed.description or "",
            [(field.name, field.value) for field in tracker_embed.fields],
            tracker_embed.footer.text or "",
        )
        await self.update_or_post_tracker_embed(tracker_channel, tracker_embed, tracker_image)
        return reconciled

    async def cog_load(self) -> None:
        if self.bot.is_ready():
            self.start_jobs()

    def cog_unload(self) -> None:
        self.hourly_tracker_update.cancel()
        self.scheduled_recaps.cancel()

    def start_jobs(self) -> None:
        for job in (self.hourly_tracker_update, self.scheduled_recaps):
            if not job.is_running():
                job.start()

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        self.start_jobs()

    @tasks.loop(time=TRACKER_UPDATE_TIMES)
    async def hourly_tracker_update(self) -> None:
        try:
            reconciled = await self.refresh_tracker()
            logger.info("hourly_tracker_update_complete reconciled=%s", reconciled)
        except Exception as exc:
            logger.exception("hourly_tracker_update_failed")
            await self.staff_alert("tracker_update", f"Hourly tracker update failed: `{str(exc)[:1500]}`")

    @hourly_tracker_update.before_loop
    async def before_hourly_tracker_update(self) -> None:
        await self.bot.wait_until_ready()

    async def post_recap(self, period: str) -> None:
        if period == "weekly":
            channel_id, setting_name = FREE_CHAT_CHANNEL_ID, "FREE_CHAT_CHANNEL_ID"
        else:
            channel_id, setting_name = RESULT_CHANNEL_ID, "RESULT_CHANNEL_ID"
        channel = await self.resolve_channel(channel_id, setting_name, required=True)
        embed = await asyncio.to_thread(
            build_recap_embed, self.features, period,
        )
        await channel.send(embed=embed)
        logger.info("recap_posted period=%s channel=%s", period, channel_id)

    @tasks.loop(time=RECAP_TIME)
    async def scheduled_recaps(self) -> None:
        now = datetime.now(TRACKER_TIMEZONE)
        for period, due in (("weekly", now.weekday() in WEEKLY_RECAP_DAYS), ("monthly", now.day == 1)):
            if not due:
                continue
            try:
                await self.post_recap(period)
            except Exception as exc:
                logger.exception("recap_failed period=%s", period)
                await self.staff_alert(f"recap_{period}", f"The {period} recap failed: `{str(exc)[:1500]}`")

    @scheduled_recaps.before_loop
    async def before_scheduled_recaps(self) -> None:
        await self.bot.wait_until_ready()

    @app_commands.command(name="recap", description="Preview or post the last weekly/monthly recap")
    @app_commands.describe(period="Which recap to build", post="Post the recap to its channel")
    @app_commands.choices(period=[
        app_commands.Choice(name="Weekly (last Mon–Sun)", value="weekly"),
        app_commands.Choice(name="Monthly (last month)", value="monthly"),
    ])
    async def recap_command(
        self, interaction: discord.Interaction, period: app_commands.Choice[str], post: bool = False,
    ) -> None:
        if not self.can_manage_plays(interaction.user, interaction.guild):
            await interaction.response.send_message("Only officials or moderators can run recaps.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        try:
            if post:
                await self.post_recap(period.value)
                target_channel_id = FREE_CHAT_CHANNEL_ID if period.value == "weekly" else RESULT_CHANNEL_ID
                await interaction.followup.send(f"{period.value.title()} recap posted in <#{target_channel_id}>.", ephemeral=True)
            else:
                embed = await asyncio.to_thread(
                    build_recap_embed, self.features, period.value,
                )
                await interaction.followup.send(embed=embed, ephemeral=True)
        except Exception as exc:
            logger.exception("recap_command_failed period=%s", period.value)
            await interaction.followup.send(f"Could not build the recap: {exc}", ephemeral=True)

    @app_commands.command(name="rankings", description="Show the current team ranking summary")
    async def rankings_command(self, interaction: discord.Interaction) -> None:
        if TEAM_STATS_CHANNEL_ID and interaction.channel_id != TEAM_STATS_CHANNEL_ID:
            await interaction.response.send_message(f"Use this command in <#{TEAM_STATS_CHANNEL_ID}>", ephemeral=True)
            return
        await interaction.response.defer()
        try:
            rankings = await asyncio.to_thread(self.rankings.fetch_rankings_from_supabase)
        except Exception as exc:
            logger.exception("rankings_failed")
            await interaction.followup.send(f"Could not load team rankings: {exc}", ephemeral=True)
            return
        embed = discord.Embed(title="Team Rankings", color=discord.Color.gold())
        if not rankings or all(
            item.get("net_units") == 0 and item.get("wins") == 0 and item.get("losses") == 0
            and item.get("voids") == 0 and item.get("partials") == 0 for item in rankings
        ):
            embed.description = "No settled results yet."
        else:
            lines = []
            for index, item in enumerate(rankings[:10], start=1):
                label = item.get("team_name") or f"Team {item['team_id']}"
                lines.append(f"{index}. {label} — {item['net_units']:+.2f}u | W{item['wins']} L{item['losses']} V{item['voids']} P{item['partials']}")
            embed.description = "\n".join(lines)
        await interaction.followup.send(embed=embed, ephemeral=False)

    @app_commands.command(name="summary", description="Build the current daily team summary")
    async def summary_command(self, interaction: discord.Interaction) -> None:
        if TEAM_STATS_CHANNEL_ID and interaction.channel_id != TEAM_STATS_CHANNEL_ID:
            await interaction.response.send_message(f"Use this command in <#{TEAM_STATS_CHANNEL_ID}>", ephemeral=True)
            return
        await interaction.response.defer()
        try:
            plays, users = await asyncio.to_thread(self.tracker_rows)
            embed, top_lines, breakdown = await asyncio.to_thread(
                self.tracker_embed, scoped_plays(plays, "official"), users,
            )
            embed.set_footer(text="Updated on request • Eastern Time")
            await interaction.followup.send(embed=embed, ephemeral=False)
        except Exception as exc:
            logger.exception("summary_failed")
            await interaction.followup.send(f"Could not build the summary: {exc}", ephemeral=True)

    @app_commands.command(name="play_results", description="Search settled official plays by date, sport, capper and result")
    @app_commands.guild_only()
    @app_commands.describe(
        start="First settlement date, YYYY-MM-DD (Eastern)",
        end="Last settlement date, YYYY-MM-DD (Eastern, inclusive)",
        sport="Recorded sport; older plays may be Unspecified",
        capper="Filter by an official play author",
        result="Filter by settled result",
    )
    @app_commands.choices(
        sport=[app_commands.Choice(name=name, value=slug) for slug, name in SPORT_NAMES.items()],
        result=[app_commands.Choice(name=name.title(), value=name) for name in ("win", "loss", "void", "partial")],
    )
    async def results_command(
        self, interaction: discord.Interaction, start: str | None = None, end: str | None = None,
        sport: app_commands.Choice[str] | None = None, capper: discord.Member | None = None,
        result: app_commands.Choice[str] | None = None,
    ) -> None:
        if interaction.guild is None or not GUILD_ID or interaction.guild.id != GUILD_ID:
            await interaction.response.send_message("Use /play_results in the configured Playmaker server.", ephemeral=True)
            return
        try:
            first, last = parse_results_dates(start, end)
        except ValueError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        try:
            plays, users, sports = await asyncio.to_thread(self.features.history)
            rows = await asyncio.to_thread(
                filter_results, scoped_plays(plays, "official"), users, sports, operator_ids=None, start=first, end=last,
                sport=sport.value if sport else None, capper_id=capper.id if capper else None,
                result=result.value if result else None,
            )
            labels = [f"{first.isoformat() if first else 'Beginning'} – {last.isoformat() if last else 'Now'}"]
            if sport:
                labels.append(sport.name)
            if capper:
                labels.append(discord.utils.escape_markdown(capper.display_name)[:70])
            if result:
                labels.append(result.name)
            channels = []
            for name, channel_id in dict.fromkeys(self.settlement_channels()):
                channel = await self.resolve_channel(channel_id, name)
                if isinstance(channel, (discord.TextChannel, discord.ForumChannel)) and channel.guild.id == interaction.guild.id:
                    channels.append(channel)
            view = ResultsView(interaction.user.id, rows, users, sports, " · ".join(labels), channels)
            await interaction.followup.send(embed=await view.embed(interaction), view=view if rows else None, ephemeral=True)
        except Exception:
            logger.exception("results_failed user=%s", interaction.user.id)
            await interaction.followup.send("Could not load official results. Check bot logs or retry shortly.", ephemeral=True)

    @app_commands.command(name="capper_tracker", description="Request individual capper stats; never posted automatically")
    @app_commands.guild_only()
    async def capper_tracker_command(self, interaction: discord.Interaction, capper: discord.Member | None = None) -> None:
        if not interaction.guild or interaction.guild.id != GUILD_ID:
            await interaction.response.send_message("Use this command in the Playmaker server.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        try:
            operators = await self.tracked_operators()
            if operators is None:
                raise RuntimeError("The capper roster is unavailable. Please retry.")
            plays, users = await asyncio.to_thread(self.tracker_rows)
            plays = operator_plays(
                individual_capper_plays(unique_published(plays), users), users, operators,
            )
            starts = await asyncio.to_thread(self.capper_tracking.get_all_starts)
            plays = apply_capper_tracking_starts(plays, users, starts)
            if capper:
                author_ids = {str(user["id"]) for user in users if str(user.get("discord_user_id")) == str(capper.id)}
                plays = [
                    play for play in plays
                    if str(play["user_id"]) in author_ids
                    or str(play.get("_capper_discord_user_id")) == str(capper.id)
                ]
            embed, _, _ = self.tracker_embed(plays, users)
            embed.title = "Individual Capper | Unit Summary"
            embed.set_footer(text="Requested only • Individual capper plays • Eastern Time")
            await interaction.followup.send(embed=embed, ephemeral=True)
        except Exception as exc:
            logger.exception("capper_tracker_failed")
            await interaction.followup.send(f"Could not load capper stats: {exc}", ephemeral=True)

    @app_commands.command(name="update_tracker", description="Refresh the official team Unit Summary")
    async def update_tracker_command(self, interaction: discord.Interaction) -> None:
        if not self.can_manage_plays(interaction.user, interaction.guild):
            await interaction.response.send_message("Only officials or moderators can refresh the tracker.", ephemeral=True)
            return
        try:
            await interaction.response.defer(ephemeral=True)
            if not RESULT_CHANNEL_ID:
                await interaction.followup.send("RESULT_CHANNEL_ID is not configured.", ephemeral=True)
                return
            reconciled = await self.refresh_tracker()
            await interaction.followup.send(f"Tracker updated. Reconciled {reconciled} result(s).", ephemeral=True)
        except Exception as exc:
            logger.exception("official_tracker_update_failed")
            if interaction.response.is_done():
                await interaction.followup.send(f"Tracker update failed: {exc}", ephemeral=True)
            else:
                await interaction.response.send_message(f"Tracker update failed: {exc}", ephemeral=True)
