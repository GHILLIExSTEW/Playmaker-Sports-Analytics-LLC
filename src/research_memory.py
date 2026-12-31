"""Private, opt-in research memory commands."""
from __future__ import annotations

import asyncio
import io
import logging

import discord
from discord import app_commands
from discord.ext import commands

from src.config import GUILD_ID
from src.services.research_memory_service import MAX_CONTENT, MAX_MEMORIES, ResearchMemoryService

logger = logging.getLogger("official_play_bot")


class ResearchMemory(commands.GroupCog, group_name="memory", group_description="Manage research assistant memory"):
    def __init__(self, chat, service: ResearchMemoryService | None = None):
        self.chat = chat
        self.service = service or ResearchMemoryService()

    async def require_owner(self, interaction):
        channel = interaction.channel
        if (GUILD_ID is not None and interaction.guild_id != GUILD_ID) or (
            not self.chat.channel_id or getattr(channel, "parent_id", None) != self.chat.channel_id
        ):
            raise ValueError("Use /memory in your own research thread.")
        if await self.chat.capper_for(channel) != interaction.user.id:
            raise ValueError("Only the thread owner can manage their research memories.")
        return interaction.channel_id, interaction.user.id

    async def run(self, interaction, action):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            thread_id, user_id = await self.require_owner(interaction)
            await action(thread_id, user_id)
        except ValueError as exc:
            await interaction.followup.send(str(exc), ephemeral=True)
        except Exception as exc:
            logger.exception("research_memory_command_failed")
            await interaction.followup.send(
                "Memory could not be updated or loaded. Check /memory list before retrying.", ephemeral=True,
            )
            await self.chat.alert_staff("research_memory", f"A memory command failed ({type(exc).__name__}).")

    async def get_enabled(self, thread_id, user_id):
        row = await asyncio.to_thread(self.service.get, thread_id, user_id)
        if row is None or not row["enabled"]:
            raise ValueError("Memory is off. Use /memory enable first.")
        return row

    @app_commands.command(name="enable", description="Opt in to private memory suggestions")
    async def enable(self, interaction: discord.Interaction):
        async def action(thread_id, user_id):
            await asyncio.to_thread(self.service.enable, thread_id, user_id)
            await interaction.followup.send(
                "Memory is on. The assistant may suggest sports research preferences from your messages. "
                "Suggestions are stored privately for review; they are not used until you approve them with "
                "/memory approve. Use /memory list, edit, remove, clear or disable to manage them.",
                ephemeral=True,
            )
        await self.run(interaction, action)

    @app_commands.command(name="disable", description="Stop using memory and proposing new memories")
    async def disable(self, interaction: discord.Interaction):
        async def action(thread_id, user_id):
            row = await asyncio.to_thread(self.service.get, thread_id, user_id)
            if row and row["enabled"]:
                await asyncio.to_thread(self.service.change, row, enabled=False, suggestions=[])
            await interaction.followup.send(
                "Memory is off and pending suggestions were deleted. Saved memories remain but are not used; "
                "use /memory clear to delete them.", ephemeral=True,
            )
        await self.run(interaction, action)

    @app_commands.command(name="list", description="Privately review your saved and suggested memories")
    async def list_memories(self, interaction: discord.Interaction):
        async def action(thread_id, user_id):
            row = await asyncio.to_thread(self.service.get, thread_id, user_id)
            lines = [f"Memory is {'on' if row and row['enabled'] else 'off'}."]
            for key, title in (("memories", "Saved"), ("suggestions", "Awaiting approval")):
                lines.append(f"\n{title}:")
                entries = row[key] if row else []
                lines.extend(f"{item['id']}: {item['content']}" for item in entries)
                if not entries:
                    lines.append("(none)")
            text = "\n".join(lines)
            if len(text) > 1800:
                await interaction.followup.send("Your research memories:", file=discord.File(
                    io.BytesIO(text.encode("utf-8")), filename="research-memory.txt"), ephemeral=True)
            else:
                await interaction.followup.send(text, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
        await self.run(interaction, action)

    @app_commands.command(name="approve", description="Approve a suggested memory by ID")
    async def approve(self, interaction: discord.Interaction, identifier: str):
        async def action(thread_id, user_id):
            row = await self.get_enabled(thread_id, user_id)
            item = next((entry for entry in row["suggestions"] if entry["id"] == identifier), None)
            if item is None:
                raise ValueError("Suggestion not found. Use /memory list.")
            if len(row["memories"]) >= MAX_MEMORIES:
                raise ValueError("Memory is full. Remove a saved memory first.")
            await asyncio.to_thread(self.service.change, row, memories=[*row["memories"], item],
                                    suggestions=[entry for entry in row["suggestions"] if entry["id"] != identifier])
            await interaction.followup.send("Memory approved and saved.", ephemeral=True)
        await self.run(interaction, action)

    @app_commands.command(name="edit", description="Correct a saved memory or suggestion")
    async def edit(self, interaction: discord.Interaction, identifier: str, content: str):
        async def action(thread_id, user_id):
            row = await asyncio.to_thread(self.service.get, thread_id, user_id)
            text = " ".join(content.split())
            if not text or len(text) > MAX_CONTENT:
                raise ValueError(f"Enter between 1 and {MAX_CONTENT} characters.")
            if row is None:
                raise ValueError("Memory not found. Use /memory list.")
            for key in ("memories", "suggestions"):
                if any(entry["id"] == identifier for entry in row[key]):
                    updated = [{**entry, "content": text} if entry["id"] == identifier else entry
                               for entry in row[key]]
                    await asyncio.to_thread(self.service.change, row, **{key: updated})
                    await interaction.followup.send("Memory updated.", ephemeral=True)
                    return
            raise ValueError("Memory not found. Use /memory list.")
        await self.run(interaction, action)

    @app_commands.command(name="remove", description="Delete a saved memory or suggestion")
    async def remove(self, interaction: discord.Interaction, identifier: str):
        async def action(thread_id, user_id):
            row = await asyncio.to_thread(self.service.get, thread_id, user_id)
            if row:
                for key in ("memories", "suggestions"):
                    kept = [entry for entry in row[key] if entry["id"] != identifier]
                    if len(kept) != len(row[key]):
                        await asyncio.to_thread(self.service.change, row, **{key: kept})
                        await interaction.followup.send("Memory deleted.", ephemeral=True)
                        return
            raise ValueError("Memory not found. Use /memory list.")
        await self.run(interaction, action)

    @app_commands.command(name="clear", description="Delete all saved memories and pending suggestions")
    async def clear(self, interaction: discord.Interaction):
        async def action(thread_id, user_id):
            row = await asyncio.to_thread(self.service.get, thread_id, user_id)
            if row:
                await asyncio.to_thread(self.service.change, row, memories=[], suggestions=[])
            await interaction.followup.send("All saved memories and pending suggestions were deleted. "
                                            "Your opt-in setting is unchanged.", ephemeral=True)
        await self.run(interaction, action)
