"""Research desk threads: every capper has a thread where the local research desk answers them.

- The research desk (CT 116, RESEARCH_DESK_URL) searches the web, reads the pages, and has the local LLM write
  an answer that cites them. Replying to an answer asks a follow-up with that answer as context. Messages that
  are not research questions get a short how-to reply.
- RESEARCH_CHANNEL_ID may be a forum or a text channel; the bot works out which:
  - Forum: a pinned, locked instructions post and one post per capper. Everyone who can open the forum sees
    every post (Discord has no private forum posts).
  - Text channel: a pinned instructions message and one private thread per capper. Only that capper is added
    (plus the bot; Owners and admins see every private thread); anyone else who gets added is removed.
- Threads are created for members with TRACKER_ROLE_ID when the role is added, deleted when it is removed or the
  capper leaves, and renamed with the capper. A reconcile every 30 minutes repairs anything missed.
- Messages are retained while the thread exists.

Thread ownership lives in each thread's first message ("Research thread for <@id>"), so nothing is stored elsewhere.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time

import discord
import httpx
from discord.ext import commands, tasks

from src.config import GUILD_ID, RESEARCH_CHANNEL_ID, RESEARCH_DESK_URL, TRACKER_ROLE_ID
from src.services.research_memory_service import ResearchMemoryService
from src.services.website_capper_service import WEBSITE_OWNER_ROLE_ID

logger = logging.getLogger("official_play_bot")

DESK_TIMEOUT = 300           # seconds; a question takes ~20-60 s, longer when others are queued
MAX_WAITING = 4              # questions waiting for the desk before new ones are turned away
HISTORY_MESSAGES = 60
HISTORY_EXCHANGES = 3
ALERT_EVERY = 3600           # at most one staff alert an hour per problem
WORKING_REACTION = "🔎"
RULES_NOT_LOADED = "⚠️ Your rulesets could not be loaded, so this answer does not apply them."
RULES_NOT_APPLIED = "⚠️ The research desk did not apply your rulesets to this answer."
EMBED_COLOR = 0x9146BF
FOOTER = ("Local AI research from {pages} web pages in {seconds}s. It can be wrong: check the sources. "
          "Reply to this message to ask a follow-up.")

INSTRUCTIONS_TITLE = "📌 How to use the research desk"
INSTRUCTIONS_MARK = "-# Research desk instructions"
PRIVATE_THREAD_LINE = ("**Your thread:** every capper has a private thread with their name, under this channel. "
                       "Only you and the Owners can see yours.")
FORUM_THREAD_LINE = ("**Your thread:** every capper has a post with their name in this forum. Ask in yours; the bot "
                     "answers that post's capper.")
INSTRUCTIONS_TEMPLATE = f"""{INSTRUCTIONS_TITLE.replace("📌 ", "📌 **")}**
**Ask the research desk anything sports.** Post a question in your thread and the bot searches the web, reads the pages, and answers with links to its sources.

{{thread_line}}
**Examples** (any sport or league)
• NBA: Celtics record against the spread on the road this season
• NHL: Who is starting in goal for the Oilers tonight?
• College basketball: Duke injury report for tonight's game
• Soccer: Arsenal's last five Premier League results and goals scored
• NFL: Which teams have covered most as underdogs this season?
• MLB: Biggest free agent signings so far this offseason
• Any article: paste a link and ask "summarize this"
**Follow-ups:** recent questions and answers in this thread provide context; you can also reply to an earlier answer.
**Timing:** 🔎 means it is working; answers take about 15 to 60 seconds. One question at a time.
**Accuracy:** answers and suggestions come from a local AI and can be wrong; check the linked sources.
**History:** messages stay in your thread while it exists. Only a few recent exchanges are sent as context.
**Rulesets:** upload your own rules as a `.md` file with `/rules add`; use `/rules list` and `/rules remove`.
**Memory:** `/memory enable` opts in to suggestions; `/memory list` reviews them privately and `/memory approve` saves one.
Use `/memory edit`, `/memory remove`, `/memory clear`, or `/memory disable` to manage them. Memory can influence answers visible to others with access to this thread.

{INSTRUCTIONS_MARK}"""
INSTRUCTIONS_PRIVATE = INSTRUCTIONS_TEMPLATE.format(thread_line=PRIVATE_THREAD_LINE)
INSTRUCTIONS_FORUM = INSTRUCTIONS_TEMPLATE.format(thread_line=FORUM_THREAD_LINE)
THREAD_OWNER = re.compile(r"Research thread for <@!?(\d+)>")
NOT_A_QUESTION = ("I answer sports research questions for any league. Try something like \"Celtics record against "
                  "the spread on the road this season\", \"Who is starting in goal for the Oilers tonight?\", "
                  "\"Arsenal's last five Premier League results\", or paste a link and ask me to summarize it.")


def thread_intro(member, private: bool = True) -> str:
    seen = "Only you and the Owners can see this thread. " if private else ""
    where = "pinned in the channel" if private else f"in **{INSTRUCTIONS_TITLE}**"
    return (f"**{member.display_name}'s research thread**\n"
            f"{seen}Ask research questions here and the bot answers with sourced links. Reply to an answer for a "
            f"follow-up. Examples are {where}. Messages are retained while this thread exists.\n"
            f"-# Research thread for <@{member.id}>")


def thread_name(member) -> str:
    return (member.display_name or str(member.id))[:100]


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


def has_role(member, role_id) -> bool:
    return bool(role_id) and any(role.id == role_id for role in getattr(member, "roles", []))


class ResearchChat(commands.Cog):
    def __init__(self, bot, *, staff_alert, roster=None, desk_url: str | None = None, http=None,
                 channel_id: int | None = None):
        self.bot = bot
        self.staff_alert = staff_alert
        self.roster = roster  # async () -> set of capper Discord IDs, or None when the role can't be read
        self.desk_url = (desk_url if desk_url is not None else RESEARCH_DESK_URL or "").rstrip("/")
        self.channel_id = channel_id if channel_id is not None else RESEARCH_CHANNEL_ID
        self.http = http
        self.desk_lock = asyncio.Lock()
        self.sync_lock = asyncio.Lock()
        self.waiting = 0
        self.busy_users: set[int] = set()
        self.last_alerts: dict[str, float] = {}
        self.thread_cappers: dict[int, int] = {}  # thread id -> capper id
        self.instructions_id: int | None = None
        self.pending: set[asyncio.Task] = set()
        self.rules_for = None  # async (thread id) -> rulesets, set when /rules is loaded
        self.memory = ResearchMemoryService()

    # ---------- jobs ----------

    async def cog_load(self) -> None:
        if self.bot.is_ready():
            self.start_jobs()

    def cog_unload(self) -> None:
        self.reconcile_loop.cancel()

    def start_jobs(self) -> None:
        if not self.channel_id:
            return
        if not self.reconcile_loop.is_running():
            self.reconcile_loop.start()

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        self.start_jobs()

    @tasks.loop(minutes=30)
    async def reconcile_loop(self) -> None:
        await self.reconcile()

    @reconcile_loop.before_loop
    async def before_reconcile(self) -> None:
        await self.bot.wait_until_ready()

    def schedule_reconcile(self) -> None:
        task = asyncio.create_task(self.reconcile())
        self.pending.add(task)
        task.add_done_callback(self.pending.discard)

    @commands.Cog.listener()
    async def on_member_update(self, before, after) -> None:
        if GUILD_ID is not None and after.guild.id != GUILD_ID:
            return
        was, now = has_role(before, TRACKER_ROLE_ID), has_role(after, TRACKER_ROLE_ID)
        if was != now or (now and before.display_name != after.display_name):
            self.schedule_reconcile()

    @commands.Cog.listener()
    async def on_member_remove(self, member) -> None:
        if member.id in self.thread_cappers.values():
            self.schedule_reconcile()

    async def alert_staff(self, key: str, text: str) -> None:
        last = self.last_alerts.get(key)
        if last is None or time.monotonic() - last >= ALERT_EVERY:
            self.last_alerts[key] = time.monotonic()
            await self.staff_alert(key, text)

    # ---------- capper threads (forum posts or private threads) ----------

    async def get_channel(self):
        if not self.channel_id:
            return None
        channel = self.bot.get_channel(self.channel_id)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(self.channel_id)
            except discord.HTTPException:
                channel = None
        if not isinstance(channel, (discord.ForumChannel, discord.TextChannel)):
            logger.warning("research_channel_unavailable channel=%s", self.channel_id)
            await self.alert_staff("research_channel", f"The research channel {self.channel_id} is missing or not a "
                                                       "forum or text channel. Set RESEARCH_CHANNEL_ID to its ID.")
            return None
        return channel

    @staticmethod
    def is_forum(channel) -> bool:
        return isinstance(channel, discord.ForumChannel)

    def instructions_for(self, channel) -> str:
        return INSTRUCTIONS_FORUM if self.is_forum(channel) else INSTRUCTIONS_PRIVATE

    async def bot_threads(self, channel) -> list:
        forum = self.is_forum(channel)
        threads = {t.id: t for t in channel.threads}
        archived = channel.archived_threads(limit=None) if forum else \
            channel.archived_threads(private=True, limit=None)
        async for t in archived:
            threads.setdefault(t.id, t)
        me = self.bot.user.id if self.bot.user else None
        return [t for t in threads.values()
                if t.owner_id == me and (forum or t.type == discord.ChannelType.private_thread)]

    async def first_message(self, thread):
        try:
            async for message in thread.history(limit=1, oldest_first=True):
                return message
        except discord.HTTPException:
            return None
        return None

    async def scan(self, channel):
        """The forum's instructions post (if any) and each capper's thread(s) with its opening message."""
        instructions, owned = None, {}
        for thread in sorted(await self.bot_threads(channel), key=lambda t: t.id):
            intro = await self.first_message(thread)
            text = (intro.content or "") if intro is not None else ""
            if INSTRUCTIONS_MARK in text and instructions is None:
                instructions = (thread, intro)
                continue
            match = THREAD_OWNER.search(text)
            if match:
                owned.setdefault(int(match.group(1)), []).append((thread, intro))
        return instructions, owned

    async def ensure_instructions(self, channel, found) -> None:
        text = self.instructions_for(channel)
        if self.is_forum(channel):
            if found is None:
                created = await channel.create_thread(name=INSTRUCTIONS_TITLE, content=text,
                                                      allowed_mentions=discord.AllowedMentions.none(),
                                                      reason="Research desk instructions")
                await created.thread.edit(pinned=True, locked=True)
                self.instructions_id = created.thread.id
                logger.info("research_instructions_posted thread=%s", created.thread.id)
                return
            thread, intro = found
            if intro.content != text:
                await intro.edit(content=text, allowed_mentions=discord.AllowedMentions.none())
            if thread.archived or not thread.locked or not thread.flags.pinned:
                await thread.edit(archived=False, pinned=True, locked=True)
            self.instructions_id = thread.id
            return
        me = self.bot.user.id if self.bot.user else None
        pins = await channel.pins()
        pinned = next((m for m in pins if m.author.id == me and INSTRUCTIONS_MARK in (m.content or "")), None)
        if pinned is None:
            pinned = await channel.send(text, allowed_mentions=discord.AllowedMentions.none())
            await pinned.pin(reason="Research desk instructions")
            async for message in channel.history(limit=5):
                if message.type == discord.MessageType.pins_add:
                    await message.delete()
            logger.info("research_instructions_posted message=%s", pinned.id)
        elif pinned.content != text:
            await pinned.edit(content=text, allowed_mentions=discord.AllowedMentions.none())
        self.instructions_id = pinned.id

    async def reconcile(self) -> None:
        async with self.sync_lock:
            try:
                await self._reconcile()
            except Exception as exc:
                logger.exception("research_threads_sync_failed")
                await self.alert_staff("research_threads", f"Research thread sync failed: `{str(exc)[:1500]}`")

    async def create_capper_thread(self, channel, member):
        private = not self.is_forum(channel)
        if not private:
            created = await channel.create_thread(name=thread_name(member), content=thread_intro(member, False),
                                                  allowed_mentions=discord.AllowedMentions.none(),
                                                  auto_archive_duration=10080, reason="New capper research thread")
            return created.thread, created.message
        thread = await channel.create_thread(name=thread_name(member), type=discord.ChannelType.private_thread,
                                             invitable=False, auto_archive_duration=10080,
                                             reason="New capper research thread")
        intro = await thread.send(thread_intro(member), allowed_mentions=discord.AllowedMentions.none())
        await thread.add_user(member)
        return thread, intro

    async def _reconcile(self) -> None:
        channel = await self.get_channel()
        if channel is None:
            return
        private = not self.is_forum(channel)
        instructions, owned = await self.scan(channel)
        await self.ensure_instructions(channel, instructions)
        threads = {}
        for capper_id, found in owned.items():
            threads[capper_id] = found[0]
            for extra, _ in found[1:]:
                await extra.delete(reason="Duplicate research thread")
        self.thread_cappers = {t.id: c for c, (t, _) in threads.items()}
        cappers = await self.roster() if self.roster else None
        if cappers is None:
            logger.warning("research_threads_roster_unavailable")
            return
        guild = channel.guild
        members = {c: guild.get_member(c) for c in cappers}
        wanted = {c for c, m in members.items() if m is not None and not m.bot}
        if not wanted and threads:
            await self.alert_staff("research_threads", "The capper roster came back empty, so no research threads "
                                                       "were removed. Check the tracker role.")
            return
        for capper_id in sorted(set(threads) - wanted):
            await threads.pop(capper_id)[0].delete(reason="No longer a capper")
            logger.info("research_thread_removed capper=%s", capper_id)
        for capper_id in sorted(wanted - set(threads)):
            threads[capper_id] = await self.create_capper_thread(channel, members[capper_id])
            logger.info("research_thread_added capper=%s thread=%s", capper_id, threads[capper_id][0].id)
        for capper_id in sorted(wanted & set(threads)):
            member, (thread, intro) = members[capper_id], threads[capper_id]
            if thread.name != thread_name(member):
                await thread.edit(name=thread_name(member))
            if intro.content != thread_intro(member, private):
                await intro.edit(content=thread_intro(member, private), allowed_mentions=discord.AllowedMentions.none())
            if private and not thread.archived:
                await self.limit_members(thread, member, guild)
        self.thread_cappers = {t.id: c for c, (t, _) in threads.items()}

    async def limit_members(self, thread, capper, guild) -> None:
        """Keeps the capper in their thread and removes anyone else who was added (a mention adds people)."""
        me = self.bot.user.id if self.bot.user else None
        present = {m.id for m in await thread.fetch_members()}
        if capper.id not in present:
            await thread.add_user(capper)
        for member_id in present - {capper.id, me}:
            member = guild.get_member(member_id)
            if member is not None and has_role(member, WEBSITE_OWNER_ROLE_ID):
                continue
            await thread.remove_user(discord.Object(id=member_id))
            logger.info("research_thread_member_removed thread=%s member=%s", thread.id, member_id)

    async def capper_for(self, thread) -> int | None:
        if thread.id in self.thread_cappers:
            return self.thread_cappers[thread.id]
        if thread.id == self.instructions_id or self.bot.user is None or thread.owner_id != self.bot.user.id:
            return None
        intro = await self.first_message(thread)
        match = THREAD_OWNER.search(intro.content or "") if intro is not None else None
        if match is None:
            return None
        self.thread_cappers[thread.id] = int(match.group(1))
        return self.thread_cappers[thread.id]

    # ---------- questions ----------

    async def ask_desk(self, question: str, history: list[dict], rules: list[dict] | None = None,
                       memories: list[str] | None = None, suggest_memory: bool = False) -> dict:
        payload = {"question": question, "history": history}
        if rules:
            payload["rules"] = rules
        if memories:
            payload["memories"] = memories
        if suggest_memory:
            payload["suggest_memory"] = True
        if self.http is not None:
            response = await self.http.post(f"{self.desk_url}/ask", json=payload, timeout=DESK_TIMEOUT)
        else:
            async with httpx.AsyncClient() as client:
                response = await client.post(f"{self.desk_url}/ask", json=payload, timeout=DESK_TIMEOUT)
        response.raise_for_status()
        return response.json()

    async def history_for(self, message: discord.Message) -> list[dict]:
        """Return recent question-answer pairs from this thread, including an explicitly referenced answer."""
        if self.bot.user is None:
            return []
        messages = [item async for item in message.channel.history(
            limit=HISTORY_MESSAGES, before=message, oldest_first=False,
        )]
        by_id = {item.id: item for item in messages}
        capper_id = await self.capper_for(message.channel)
        pairs = []
        for answer in reversed(messages):
            if (answer.author.id != self.bot.user.id or not answer.embeds
                    or not answer.embeds[0].description or not answer.reference
                    or answer.reference.message_id is None):
                continue
            question = by_id.get(answer.reference.message_id)
            if question is None or (question.author.id != capper_id and not has_role(question.author, WEBSITE_OWNER_ROLE_ID)):
                continue
            pairs.append((answer.id, {"question": question.content, "answer": answer.embeds[0].description}))

        ref = message.reference
        if ref is not None and ref.message_id is not None and ref.message_id not in {item[0] for item in pairs}:
            try:
                previous = by_id.get(ref.message_id) or await message.channel.fetch_message(ref.message_id)
                if (previous.author.id == self.bot.user.id and previous.embeds and previous.embeds[0].description
                        and previous.reference and previous.reference.message_id):
                    earlier = by_id.get(previous.reference.message_id) or await message.channel.fetch_message(
                        previous.reference.message_id
                    )
                    if earlier.author.id == capper_id or has_role(earlier.author, WEBSITE_OWNER_ROLE_ID):
                        pairs.append((previous.id, {"question": earlier.content, "answer": previous.embeds[0].description}))
            except discord.NotFound:
                pass
        pairs.sort(key=lambda item: item[0])
        selected = pairs[-HISTORY_EXCHANGES:]
        if ref is not None and ref.message_id is not None:
            referenced = next((item for item in pairs if item[0] == ref.message_id), None)
            if referenced is not None and referenced not in selected:
                selected = sorted([referenced, *pairs[-(HISTORY_EXCHANGES - 1):]], key=lambda item: item[0])
        return [pair for _, pair in selected]

    async def reply(self, message: discord.Message, content: str | None = None, embed: discord.Embed | None = None):
        await message.reply(content=content, embed=embed, mention_author=False,
                            allowed_mentions=discord.AllowedMentions.none())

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
        channel = message.channel
        if (not self.desk_url or not self.channel_id or message.guild is None
                or (GUILD_ID is not None and message.guild.id != GUILD_ID) or message.author.bot
                or message.webhook_id or getattr(channel, "parent_id", None) != self.channel_id):
            return
        question = " ".join(message.content.split())
        if not question or question.startswith(("!", "/")):
            return
        capper_id = await self.capper_for(channel)
        if capper_id is None:
            return
        if message.author.id != capper_id and not has_role(message.author, WEBSITE_OWNER_ROLE_ID):
            await self.reply(message, f"This is <@{capper_id}>'s research thread. Ask in your own thread; "
                                      "the instructions are pinned in the channel.")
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
            rules, rules_note = [], ""
            memory_row = None
            if message.author.id == capper_id:
                memory_row = await asyncio.to_thread(self.memory.get, channel.id, capper_id)
            memory_enabled = bool(memory_row and memory_row["enabled"])
            memories = [item["content"] for item in memory_row["memories"]] if memory_enabled else []
            if self.rules_for is not None:
                try:
                    rules = await self.rules_for(channel.id)
                except Exception as exc:
                    logger.warning("research_rules_unavailable message=%s error=%s", message.id, type(exc).__name__)
                    rules_note = RULES_NOT_LOADED
                    await self.alert_staff("research_rules", f"Research rulesets could not be loaded "
                                                             f"({type(exc).__name__}).")
            async with self.desk_lock:
                started = True
                self.waiting -= 1
                async with channel.typing():
                    result = await self.ask_desk(question, history, rules, memories, memory_enabled)
        except Exception as exc:
            logger.warning("research_desk_unavailable message=%s error=%s", message.id, type(exc).__name__)
            await self.reply(message, "Research is unavailable right now. Staff have been alerted; try again later.")
            await self.alert_staff("research_desk", f"The research desk did not answer ({type(exc).__name__}). "
                                                    f"Check research-desk on CT 116 ({self.desk_url}).")
            return
        finally:
            if not started:
                self.waiting -= 1
            self.busy_users.discard(message.author.id)
            await self.react(message, False)
        memory_note = ""
        if memory_enabled:
            try:
                latest_memory = await asyncio.to_thread(self.memory.get, channel.id, capper_id)
            except Exception as exc:
                await self.reply(message, "I couldn't verify your memory settings. Please try again.")
                await self.alert_staff("research_memory", f"Memory settings could not be verified "
                                                          f"({type(exc).__name__}).")
                return
            if not latest_memory or latest_memory["version"] != memory_row["version"]:
                await self.reply(message, "Your memory changed while I was answering. Please ask again.")
                return
            if result.get("memory_error") or "memory_suggestion" not in result:
                memory_note = "Memory suggestions are unavailable right now."
                await self.alert_staff("research_memory", "Memory suggestion failed or research desk is outdated.")
            elif result["memory_suggestion"]:
                try:
                    if await asyncio.to_thread(self.memory.propose, memory_row, result["memory_suggestion"]):
                        memory_note = "A memory suggestion is ready to review privately with `/memory list`."
                except Exception as exc:
                    logger.warning("research_memory_suggestion_save_failed message=%s error=%s",
                                   message.id, type(exc).__name__)
                    memory_note = "The memory suggestion could not be saved; check `/memory list`."
                    await self.alert_staff("research_memory", f"A memory suggestion could not be saved "
                                                              f"({type(exc).__name__}).")
            if memories and result.get("memories_applied") != len(memories) and result.get("answer"):
                memory_note += " Your saved memories were not applied to this answer."
                await self.alert_staff("research_memory", "The research desk did not apply saved memories.")
        if not result.get("is_research_question") and not result.get("answer"):
            # Each thread belongs to one capper, so there is no chatter to stay out of: say what the desk does.
            await self.reply(message, NOT_A_QUESTION)
            return
        if not result.get("answer"):
            notice = "I couldn't find web pages that answer that. Try naming the team, player, league or date."
            await self.reply(message, "\n".join(filter(None, (notice, memory_note))))
            return
        if rules and result.get("rules_applied") != len(rules):
            rules_note = RULES_NOT_APPLIED
            await self.alert_staff("research_rules", "The research desk answered without applying rulesets. "
                                                     "Deploy the current research_desk.py to CT 116.")
        await self.reply(message, content="\n".join(note for note in (rules_note, memory_note) if note) or None,
                         embed=answer_embed(result))
        logger.info("research_answered message=%s pages=%s seconds=%s", message.id,
                    result.get("pages_read"), result.get("seconds"))
