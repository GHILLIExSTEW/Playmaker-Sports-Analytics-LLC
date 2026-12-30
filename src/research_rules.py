"""Markdown rulesets for the research desk: the /rules commands and Owner approval of shared proposals.

Personal rulesets are added explicitly, belong to one research thread and apply only there. Shared rulesets
apply in every thread: an Owner publishes directly, a capper proposes and an Owner approves or rejects.
Uploads are added alongside existing rulesets; nothing is learned from ordinary conversation.
"""
from __future__ import annotations

import asyncio
import io
import logging
import re

import discord
from discord import app_commands
from discord.ext import commands

from src.config import GUILD_ID
from src.research_chat import has_role
from src.services.research_rules_service import ResearchRulesService
from src.services.website_capper_service import WEBSITE_OWNER_ROLE_ID

logger = logging.getLogger("official_play_bot")

MAX_FILE_CHARS = 4000
SHARED_LIMIT = 4000    # all active shared rulesets together
PERSONAL_LIMIT = 4000  # all of one thread's rulesets together; shared + personal fits the desk's 8000
NO_MENTIONS = discord.AllowedMentions.none()


class RuleError(Exception):
    """A request that cannot be done, with a message for the member."""


def is_owner(interaction: discord.Interaction) -> bool:
    return ((GUILD_ID is None or interaction.guild_id == GUILD_ID)
            and has_role(interaction.user, WEBSITE_OWNER_ROLE_ID))


def rule_file(rule: dict) -> discord.File:
    filename = re.sub(r"[^A-Za-z0-9_-]+", "-", rule["name"]).strip("-") or "ruleset"
    return discord.File(io.BytesIO(rule["content"].encode("utf-8")), filename=f"{filename}.md")


async def read_markdown(attachment: discord.Attachment) -> tuple[str, str]:
    if not attachment.filename.lower().endswith(".md"):
        raise RuleError("Rulesets must be Markdown files ending in `.md`.")
    too_long = f"That ruleset is too long. The limit is {MAX_FILE_CHARS:,} characters."
    if attachment.size > MAX_FILE_CHARS * 4:
        raise RuleError(too_long)
    try:
        content = (await attachment.read()).decode("utf-8-sig")
    except UnicodeDecodeError:
        raise RuleError("That file is not UTF-8 text.") from None
    content = content.replace("\r\n", "\n").strip()
    if not content or "\x00" in content:
        raise RuleError("That file has no readable rules.")
    if len(content) > MAX_FILE_CHARS:
        raise RuleError(too_long)
    return attachment.filename[:-3].strip()[:100] or "ruleset", content


class ResearchRules(commands.GroupCog, group_name="rules", group_description="Research desk rulesets"):
    def __init__(self, chat, service: ResearchRulesService | None = None):
        self.chat = chat
        self.service = service or ResearchRulesService()
        self.lock = asyncio.Lock()  # one size check and write at a time

    async def cog_load(self) -> None:
        self.chat.bot.add_dynamic_items(RuleDecision)

    async def rules_for(self, thread_id: int) -> list[dict]:
        """What the desk applies in a thread: shared rulesets first, then the thread's own."""
        def load():
            return self.service.shared() + self.service.personal(thread_id)

        return [{"name": row["name"], "content": row["content"]} for row in await asyncio.to_thread(load)]

    async def check_room(self, content: str, thread_id: int | None) -> None:
        if thread_id is None:
            rows, limit, what = await asyncio.to_thread(self.service.shared), SHARED_LIMIT, "Shared rulesets"
        else:
            rows, limit, what = (await asyncio.to_thread(self.service.personal, thread_id), PERSONAL_LIMIT,
                                 "This thread's rulesets")
        used = sum(len(row["content"]) for row in rows)
        if used + len(content) > limit:
            raise RuleError(f"{what} can hold {limit:,} characters and {max(limit - used, 0):,} are free. "
                            "Remove a ruleset or shorten this one.")

    async def thread_capper(self, interaction: discord.Interaction) -> int | None:
        """The capper whose research thread this is, or None outside a research thread."""
        channel = interaction.channel
        if not self.chat.channel_id or getattr(channel, "parent_id", None) != self.chat.channel_id:
            return None
        return await self.chat.capper_for(channel)

    async def require_access(self, interaction: discord.Interaction) -> int | None:
        if GUILD_ID is not None and interaction.guild_id != GUILD_ID:
            raise RuleError("Rulesets are not available here.")
        capper_id = await self.thread_capper(interaction)
        if not is_owner(interaction) and (capper_id is None or interaction.user.id != capper_id):
            raise RuleError("Use `/rules` in your own research thread.")
        return capper_id

    def can_see(self, interaction: discord.Interaction, rule: dict, capper_id: int | None) -> bool:
        if is_owner(interaction):
            return True
        if not rule["shared"]:
            return rule["thread_id"] == interaction.channel_id and interaction.user.id == capper_id
        return rule["status"] == "active" or rule["author_id"] == interaction.user.id

    async def run(self, interaction: discord.Interaction, action) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            await action()
        except RuleError as exc:
            await interaction.followup.send(str(exc), ephemeral=True)
        except Exception as exc:
            logger.exception("research_rules_command_failed")
            await interaction.followup.send("Rulesets are unavailable right now. Nothing may have changed; check "
                                            "`/rules list` before trying again.", ephemeral=True)
            await self.chat.alert_staff("research_rules", f"A /rules request failed ({type(exc).__name__}).")

    @app_commands.command(name="add", description="Upload a Markdown ruleset for the research desk")
    @app_commands.describe(file="A .md file with your rules",
                           share="Apply to every research thread (Owners publish, cappers propose)")
    async def add(self, interaction: discord.Interaction, file: discord.Attachment, share: bool = False) -> None:
        async def action():
            capper_id = await self.require_access(interaction)
            if capper_id is None:
                raise RuleError("Add rulesets from inside a research thread.")
            name, content = await read_markdown(file)
            owner = is_owner(interaction)
            async with self.lock:
                thread_id = None if share else interaction.channel_id
                await self.check_room(content, thread_id)
                rule = await asyncio.to_thread(
                    self.service.add, thread_id=thread_id, author_id=interaction.user.id, name=name,
                    content=content, status="pending" if share and not owner else "active",
                )
            logger.info("research_rule_added id=%s shared=%s status=%s by=%s", rule["id"], share,
                        rule["status"], interaction.user.id)
            if not share:
                text = f"Added ruleset #{rule['id']}. It applies to questions in this thread from now on."
            elif owner:
                text = f"Published shared ruleset #{rule['id']}. It applies in every research thread."
            else:
                view = discord.ui.View(timeout=None)
                view.add_item(RuleDecision("approve", rule["id"]))
                view.add_item(RuleDecision("reject", rule["id"]))
                await interaction.channel.send(
                    f"<@&{WEBSITE_OWNER_ROLE_ID}> <@{interaction.user.id}> proposes shared ruleset "
                    f"#{rule['id']}. It is not active until an Owner approves it.",
                    file=rule_file(rule), view=view,
                    allowed_mentions=discord.AllowedMentions(roles=[discord.Object(id=WEBSITE_OWNER_ROLE_ID)],
                                                             users=False, everyone=False),
                )
                text = f"Sent ruleset #{rule['id']} for Owner approval."
            await interaction.followup.send(text, ephemeral=True)

        await self.run(interaction, action)

    @app_commands.command(name="list", description="List the rulesets that apply here and pending proposals")
    async def list_rules(self, interaction: discord.Interaction) -> None:
        async def action():
            capper_id = await self.require_access(interaction)
            rows = await asyncio.to_thread(self.service.shared)
            if capper_id is not None:
                rows += await asyncio.to_thread(self.service.personal, interaction.channel_id)
            rows += [row for row in await asyncio.to_thread(self.service.shared, "pending")
                     if self.can_see(interaction, row, capper_id)]
            lines = []
            for row in rows:
                kind = "shared" if row["shared"] else "this thread"
                if row["status"] == "pending":
                    kind = "shared, awaiting approval"
                lines.append(f"**#{row['id']}** {discord.utils.escape_markdown(row['name'][:60])} · {kind}")
            text = "\n".join(lines) or "No rulesets yet. Upload one with `/rules add`."
            if len(text) > 1900:
                text = text[:1900].rsplit("\n", 1)[0] + "\n…"
            await interaction.followup.send(text, ephemeral=True, allowed_mentions=NO_MENTIONS)

        await self.run(interaction, action)

    async def visible_rule(self, interaction: discord.Interaction, rule_id: int) -> tuple[dict, int | None]:
        capper_id = await self.require_access(interaction)
        rule = await asyncio.to_thread(self.service.get, rule_id)
        if rule is None or rule["status"] not in ("active", "pending") or not self.can_see(interaction, rule,
                                                                                         capper_id):
            raise RuleError(f"There is no ruleset #{rule_id} you can open here.")
        return rule, capper_id

    @app_commands.command(name="show", description="Download a ruleset")
    @app_commands.describe(number="The ruleset number from /rules list")
    async def show(self, interaction: discord.Interaction, number: int) -> None:
        async def action():
            rule, _ = await self.visible_rule(interaction, number)
            extra = {}
            if rule["status"] == "pending" and is_owner(interaction):
                view = discord.ui.View(timeout=None)
                view.add_item(RuleDecision("approve", rule["id"]))
                view.add_item(RuleDecision("reject", rule["id"]))
                extra["view"] = view
            await interaction.followup.send(f"Ruleset #{rule['id']} ({rule['status']})", file=rule_file(rule),
                                            ephemeral=True, **extra)

        await self.run(interaction, action)

    @app_commands.command(name="remove", description="Stop applying a ruleset or withdraw a proposal")
    @app_commands.describe(number="The ruleset number from /rules list")
    async def remove(self, interaction: discord.Interaction, number: int) -> None:
        async def action():
            async with self.lock:
                rule, _ = await self.visible_rule(interaction, number)
                if rule["shared"] and rule["status"] == "active" and not is_owner(interaction):
                    raise RuleError("Only an Owner can remove a shared ruleset.")
                if not await asyncio.to_thread(self.service.set_status, number, "removed", interaction.user.id,
                                               rule["status"]):
                    raise RuleError("That ruleset just changed. Check `/rules list`.")
            logger.info("research_rule_removed id=%s by=%s", number, interaction.user.id)
            await interaction.followup.send(f"Removed ruleset #{number}.", ephemeral=True)

        await self.run(interaction, action)

    async def decide(self, interaction: discord.Interaction, decision: str, rule_id: int) -> None:
        async def action():
            if not is_owner(interaction):
                raise RuleError("Only an Owner can approve or reject shared rulesets.")
            async with self.lock:
                rule = await asyncio.to_thread(self.service.get, rule_id)
                if rule is None or not rule["shared"] or rule["status"] != "pending":
                    raise RuleError(f"Ruleset #{rule_id} is no longer awaiting approval.")
                if decision == "approve":
                    await self.check_room(rule["content"], None)
                status = "active" if decision == "approve" else "rejected"
                if not await asyncio.to_thread(self.service.set_status, rule_id, status, interaction.user.id,
                                               "pending"):
                    raise RuleError(f"Ruleset #{rule_id} is no longer awaiting approval.")
            logger.info("research_rule_decided id=%s status=%s by=%s", rule_id, status, interaction.user.id)
            outcome = "approved; it now applies in every research thread" if decision == "approve" else "rejected"
            await interaction.followup.send(f"Ruleset #{rule_id} {outcome}.", ephemeral=True)
            try:
                await interaction.message.edit(content=f"Shared ruleset #{rule_id} {outcome}. "
                                                       f"Decided by <@{interaction.user.id}>.",
                                               view=None, allowed_mentions=NO_MENTIONS)
            except discord.HTTPException:
                logger.warning("research_rule_message_not_updated id=%s", rule_id)

        await self.run(interaction, action)


class RuleDecision(discord.ui.DynamicItem[discord.ui.Button],
                   template=r"research_rule:(?P<decision>approve|reject):(?P<id>\d+)"):
    """Approve/Reject button that keeps working after a restart."""

    def __init__(self, decision: str, rule_id: int):
        super().__init__(discord.ui.Button(
            label=decision.title(), custom_id=f"research_rule:{decision}:{rule_id}",
            style=discord.ButtonStyle.success if decision == "approve" else discord.ButtonStyle.danger,
        ))
        self.decision, self.rule_id = decision, rule_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["decision"], int(match["id"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        cog = interaction.client.get_cog("ResearchRules")
        if cog is not None:
            await cog.decide(interaction, self.decision, self.rule_id)
