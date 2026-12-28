"""Research chat: members ask questions in the research channel and the local research desk answers them.

The research desk (CT 116, RESEARCH_DESK_URL) searches the web, reads the pages, and has the local LLM write
an answer that cites them. Replying to an answer asks a follow-up with that answer as context. Messages that
are not research questions (thanks, chatter) get no reply.
"""
from __future__ import annotations

import asyncio
import logging
import time

import discord
import httpx
from discord.ext import commands

from src.config import GUILD_ID, RESEARCH_CHANNEL_ID, RESEARCH_DESK_URL

logger = logging.getLogger("official_play_bot")

DESK_TIMEOUT = 300           # seconds; a question takes ~20-60 s, longer when others are queued
MAX_WAITING = 4              # questions waiting for the desk before new ones are turned away
ALERT_EVERY = 3600           # at most one staff alert an hour while the desk is down
WORKING_REACTION = "🔎"
EMBED_COLOR = 0x9146BF
FOOTER = ("Local AI research from {pages} web pages in {seconds}s. It can be wrong: check the sources. "
          "Reply to this message to ask a follow-up.")


def in_research_channel(channel) -> bool:
    if RESEARCH_CHANNEL_ID is None:
        return False
    return channel.id == RESEARCH_CHANNEL_ID or getattr(channel, "parent_id", None) == RESEARCH_CHANNEL_ID


def link_label(text: str, limit: int) -> str:
    text = " ".join(text.replace("[", "(").replace("]", ")").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def link_url(url: str) -> str:
    return url.replace("(", "%28").replace(")", "%29").replace(" ", "%20")


def sources_text(sources: list[dict], cited: list[int]) -> str:
    """Numbered links to the cited pages (all pages read when the answer cites none), within Discord's 1024."""
    shown = [s for s in sources if s["n"] in set(cited)] or sources
    lines, size = [], 0
    for s in shown:
        when = f" · {s['published']}" if s.get("published") else ""
        line = f"[{s['n']}] [{link_label(s['title'], 70)}]({link_url(s['url'])}) · {s['site']}{when}"
        if size + len(line) + 1 > 1024:
            break
        lines.append(line)
        size += len(line) + 1
    return "\n".join(lines)


def answer_embed(result: dict) -> discord.Embed:
    text = result["answer"].strip()
    if len(text) > 4000:
        text = text[:3999].rstrip() + "…"
    embed = discord.Embed(description=text, color=EMBED_COLOR)
    links = sources_text(result.get("sources") or [], result.get("cited") or [])
    if links:
        embed.add_field(name="Sources", value=links, inline=False)
    embed.set_footer(text=FOOTER.format(pages=result.get("pages_read", len(result.get("sources") or [])),
                                        seconds=round(result.get("seconds") or 0)))
    return embed


class ResearchChat(commands.Cog):
    def __init__(self, bot, *, staff_alert, desk_url: str | None = None, http=None):
        self.bot = bot
        self.staff_alert = staff_alert
        self.desk_url = (desk_url if desk_url is not None else RESEARCH_DESK_URL or "").rstrip("/")
        self.http = http
        self.desk_lock = asyncio.Lock()
        self.waiting = 0
        self.busy_users: set[int] = set()
        self.last_alert = 0.0

    async def ask_desk(self, question: str, history: list[dict]) -> dict:
        payload = {"question": question, "history": history}
        if self.http is not None:
            response = await self.http.post(f"{self.desk_url}/ask", json=payload, timeout=DESK_TIMEOUT)
        else:
            async with httpx.AsyncClient() as client:
                response = await client.post(f"{self.desk_url}/ask", json=payload, timeout=DESK_TIMEOUT)
        response.raise_for_status()
        return response.json()

    async def history_for(self, message: discord.Message) -> list[dict]:
        """The earlier question and answer when the member replies to one of the bot's answers."""
        ref = message.reference
        if ref is None or ref.message_id is None or self.bot.user is None:
            return []
        try:
            previous = ref.resolved if isinstance(ref.resolved, discord.Message) else \
                await message.channel.fetch_message(ref.message_id)
            if previous.author.id != self.bot.user.id or not previous.embeds or not previous.embeds[0].description:
                return []
            question = ""
            if previous.reference and previous.reference.message_id:
                earlier = previous.reference.resolved if isinstance(previous.reference.resolved, discord.Message) \
                    else await message.channel.fetch_message(previous.reference.message_id)
                question = earlier.content
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            return []
        return [{"question": question, "answer": previous.embeds[0].description}]

    async def reply(self, message: discord.Message, content: str | None = None, embed: discord.Embed | None = None):
        await message.reply(content=content, embed=embed, mention_author=False,
                            allowed_mentions=discord.AllowedMentions.none())

    async def alert_staff(self, text: str) -> None:
        if time.monotonic() - self.last_alert >= ALERT_EVERY or not self.last_alert:
            self.last_alert = time.monotonic()
            await self.staff_alert("research_desk", text)

    async def react(self, message: discord.Message, add: bool) -> None:
        try:
            if add:
                await message.add_reaction(WORKING_REACTION)
            elif self.bot.user is not None:
                await message.remove_reaction(WORKING_REACTION, self.bot.user)
        except discord.HTTPException:
            pass

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if (not self.desk_url or message.guild is None or (GUILD_ID is not None and message.guild.id != GUILD_ID)
                or message.author.bot or message.webhook_id or not in_research_channel(message.channel)):
            return
        question = " ".join(message.content.split())
        if not question or question.startswith(("!", "/")):
            return
        if message.author.id in self.busy_users:
            await self.reply(message, "I'm still working on your last question. Ask this one when that answer is up.")
            return
        if self.waiting >= MAX_WAITING:
            await self.reply(message, "The research desk is busy with other questions. Try again in a minute.")
            return
        self.busy_users.add(message.author.id)
        self.waiting += 1
        await self.react(message, True)
        started = False
        try:
            history = await self.history_for(message)
            async with self.desk_lock:
                started = True
                self.waiting -= 1
                async with message.channel.typing():
                    result = await self.ask_desk(question, history)
        except Exception as exc:
            logger.warning("research_desk_unavailable message=%s error=%s", message.id, type(exc).__name__)
            await self.reply(message, "Research is unavailable right now. Staff have been alerted; try again later.")
            await self.alert_staff(f"The research desk did not answer ({type(exc).__name__}). "
                                   f"Check research-desk on CT 116 ({self.desk_url}).")
            return
        finally:
            if not started:
                self.waiting -= 1
            self.busy_users.discard(message.author.id)
            await self.react(message, False)
        if not result.get("is_research_question"):
            return
        if not result.get("answer"):
            await self.reply(message, "I couldn't find web pages that answer that. "
                                      "Try naming the team, player, league or date.")
            return
        await self.reply(message, embed=answer_embed(result))
        logger.info("research_answered message=%s pages=%s seconds=%s", message.id,
                    result.get("pages_read"), result.get("seconds"))
