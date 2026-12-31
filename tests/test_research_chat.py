import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import httpx

import src.research_chat as module

CHANNEL = 1587143428452655197
THREAD = 7001
BOT_ID = 999
CAPPER = 42
OWNER_ROLE = module.WEBSITE_OWNER_ROLE_ID


def desk_result(**overrides):
    result = {
        "is_research_question": True,
        "answer": "Maye is expected to practice this week [1]; a Week 18 return is possible [2].",
        "sources": [
            {"n": 1, "title": "Maye [likely] to practice", "url": "https://example.com/a_(b)", "site": "example.com",
             "published": "2026-12-27"},
            {"n": 2, "title": "Week 18 return", "url": "https://news.example.org/b", "site": "news.example.org",
             "published": ""},
            {"n": 3, "title": "Not cited", "url": "https://other.example.net/c", "site": "other.example.net",
             "published": ""},
        ],
        "cited": [1, 2], "pages_read": 3, "seconds": 21.6,
    }
    result.update(overrides)
    return result


@asynccontextmanager
async def typing():
    yield


def message(content="Is Drake Maye playing this week?", *, thread_id=THREAD, parent_id=CHANNEL, author_id=CAPPER,
            bot=False, reference=None, roles=()):
    async def empty_history(**kwargs):
        if False:
            yield None

    channel = SimpleNamespace(id=thread_id, parent_id=parent_id, owner_id=BOT_ID, typing=typing,
                              fetch_message=AsyncMock(), history=empty_history)
    return SimpleNamespace(
        id=500, content=content, guild=SimpleNamespace(id=123), channel=channel, webhook_id=None,
        author=SimpleNamespace(id=author_id, bot=bot, roles=[SimpleNamespace(id=r) for r in roles]),
        reference=reference, reply=AsyncMock(), add_reaction=AsyncMock(), remove_reaction=AsyncMock(),
    )


def cog(monkeypatch, result=None, error=None, roster=None):
    monkeypatch.setattr(module, "GUILD_ID", 123)
    monkeypatch.setattr(module, "TRACKER_ROLE_ID", 555)
    http = SimpleNamespace(post=AsyncMock())
    if error is not None:
        http.post.side_effect = error
    else:
        response = Mock()
        response.json.return_value = result if result is not None else desk_result()
        response.raise_for_status.return_value = None
        http.post.return_value = response
    bot = SimpleNamespace(user=SimpleNamespace(id=BOT_ID), is_ready=lambda: False)
    alert = AsyncMock()
    chat = module.ResearchChat(bot, staff_alert=alert, roster=roster, desk_url="http://desk:8089/", http=http,
                               channel_id=CHANNEL)
    chat.memory = SimpleNamespace(get=Mock(return_value=None), propose=Mock())
    chat.thread_cappers[THREAD] = CAPPER
    return chat, http, alert


# ---------- questions ----------

def test_capper_question_in_own_thread_gets_cited_answer(monkeypatch):
    chat, http, _ = cog(monkeypatch)
    msg = message()
    asyncio.run(chat.on_message(msg))
    assert http.post.await_args.args[0] == "http://desk:8089/ask"
    assert http.post.await_args.kwargs["json"] == {"question": "Is Drake Maye playing this week?", "history": []}
    embed = msg.reply.await_args.kwargs["embed"]
    assert embed.description.startswith("Maye is expected to practice")
    sources = embed.fields[0].value
    assert "[1] [Maye (likely) to practice](https://example.com/a_%28b%29) · example.com · 2026-12-27" in sources
    assert "[2] [Week 18 return](https://news.example.org/b) · news.example.org" in sources
    assert "Not cited" not in sources
    assert "3 web pages in 22s" in embed.footer.text
    assert isinstance(msg.reply.await_args.kwargs["allowed_mentions"], discord.AllowedMentions)
    msg.add_reaction.assert_awaited_once_with(module.WORKING_REACTION)
    msg.remove_reaction.assert_awaited_once()


def test_other_members_are_pointed_to_their_own_thread(monkeypatch):
    chat, http, _ = cog(monkeypatch)
    msg = message(author_id=43)
    asyncio.run(chat.on_message(msg))
    http.post.assert_not_awaited()
    assert f"<@{CAPPER}>'s research thread" in msg.reply.await_args.kwargs["content"]
    assert msg.reply.await_args.kwargs["allowed_mentions"].users is False


def test_owners_can_ask_in_any_capper_thread(monkeypatch):
    chat, http, _ = cog(monkeypatch)
    asyncio.run(chat.on_message(message(author_id=43, roles=[OWNER_ROLE])))
    http.post.assert_awaited_once()


def test_thread_owner_is_read_from_the_opening_message_when_not_cached(monkeypatch):
    chat, http, _ = cog(monkeypatch)
    chat.thread_cappers.clear()
    msg = message()
    intro = SimpleNamespace(content=module.thread_intro(SimpleNamespace(id=CAPPER, display_name="Kaleb")))

    async def history(limit=None, oldest_first=None, before=None):
        if before is None:
            yield intro

    msg.channel.history = history
    asyncio.run(chat.on_message(msg))
    http.post.assert_awaited_once()
    assert chat.thread_cappers[THREAD] == CAPPER


def test_non_capper_threads_other_channels_bots_commands_and_empty_messages_are_ignored(monkeypatch):
    chat, http, _ = cog(monkeypatch)
    member_post = message(thread_id=8000)
    member_post.channel.owner_id = 43  # a post a member made themselves
    for msg in (message(parent_id=1), message(bot=True), message("!help"), message("/injuries"), message("   "),
                member_post):
        asyncio.run(chat.on_message(msg))
        msg.reply.assert_not_awaited()
    http.post.assert_not_awaited()


def test_research_chat_is_off_without_a_desk_url(monkeypatch):
    chat, http, _ = cog(monkeypatch)
    chat.desk_url = ""
    msg = message()
    asyncio.run(chat.on_message(msg))
    http.post.assert_not_awaited()
    msg.reply.assert_not_awaited()


def test_non_questions_get_a_short_how_to(monkeypatch):
    chat, _, _ = cog(monkeypatch, result={"is_research_question": False})
    msg = message("hello")
    asyncio.run(chat.on_message(msg))
    assert msg.reply.await_args.kwargs["content"] == module.NOT_A_QUESTION
    msg.remove_reaction.assert_awaited_once()


def test_no_sources_says_so(monkeypatch):
    chat, _, _ = cog(monkeypatch, result=desk_result(answer="", sources=[], error="no_sources"))
    msg = message()
    asyncio.run(chat.on_message(msg))
    assert "couldn't find web pages" in msg.reply.await_args.kwargs["content"]


def test_desk_down_replies_and_alerts_staff_once(monkeypatch):
    chat, _, alert = cog(monkeypatch, error=httpx.ConnectTimeout("timed out"))
    first, second = message(), message(author_id=43, roles=[OWNER_ROLE])
    asyncio.run(chat.on_message(first))
    asyncio.run(chat.on_message(second))
    assert "unavailable" in first.reply.await_args.kwargs["content"]
    assert "unavailable" in second.reply.await_args.kwargs["content"]
    alert.assert_awaited_once()
    assert chat.waiting == 0 and not chat.busy_users


def test_follow_up_sends_earlier_question_and_answer(monkeypatch):
    chat, http, _ = cog(monkeypatch)
    original = SimpleNamespace(id=500, content="Is Drake Maye playing this week?",
                               author=SimpleNamespace(id=CAPPER, roles=[]))
    answer = SimpleNamespace(
        id=600,
        author=SimpleNamespace(id=BOT_ID), embeds=[SimpleNamespace(description="He is expected to sit [1].")],
        reference=SimpleNamespace(message_id=500, resolved=None),
    )
    msg = message("What about next week?", reference=SimpleNamespace(message_id=600, resolved=None))
    msg.id = 700
    msg.channel.fetch_message.side_effect = lambda message_id: {600: answer, 500: original}[message_id]
    asyncio.run(chat.on_message(msg))
    assert http.post.await_args.kwargs["json"]["history"] == [
        {"question": "Is Drake Maye playing this week?", "answer": "He is expected to sit [1]."},
    ]


def test_recent_thread_history_is_bounded_and_excludes_other_members(monkeypatch):
    chat, http, _ = cog(monkeypatch)
    msg = message("Latest question")
    messages = []
    for number in range(5):
        question = SimpleNamespace(id=100 + number * 2, content=f"Question {number}",
                                   author=SimpleNamespace(id=43 if number == 4 else CAPPER, roles=[]))
        answer = SimpleNamespace(
            id=101 + number * 2, author=SimpleNamespace(id=BOT_ID),
            embeds=[SimpleNamespace(description=f"Answer {number}")],
            reference=SimpleNamespace(message_id=question.id),
        )
        messages.extend([answer, question])

    async def history(**kwargs):
        assert kwargs["before"] is msg and kwargs["limit"] == module.HISTORY_MESSAGES
        for item in reversed(messages):
            yield item

    msg.channel.history = history
    asyncio.run(chat.on_message(msg))
    assert http.post.await_args.kwargs["json"]["history"] == [
        {"question": f"Question {number}", "answer": f"Answer {number}"} for number in (1, 2, 3)
    ]


def test_reply_to_older_answer_keeps_it_with_recent_context(monkeypatch):
    chat, http, _ = cog(monkeypatch)
    msg = message("Follow up", reference=SimpleNamespace(message_id=101, resolved=None))
    messages = []
    for number in range(5):
        question = SimpleNamespace(id=100 + number * 2, content=f"Question {number}",
                                   author=SimpleNamespace(id=CAPPER, roles=[]))
        answer = SimpleNamespace(id=101 + number * 2, author=SimpleNamespace(id=BOT_ID),
                                 embeds=[SimpleNamespace(description=f"Answer {number}")],
                                 reference=SimpleNamespace(message_id=question.id))
        messages.extend([answer, question])

    async def history(**kwargs):
        for item in reversed(messages):
            yield item

    msg.channel.history = history
    asyncio.run(chat.on_message(msg))
    assert http.post.await_args.kwargs["json"]["history"] == [
        {"question": f"Question {number}", "answer": f"Answer {number}"} for number in (0, 3, 4)
    ]


def test_reply_to_a_member_is_not_a_follow_up(monkeypatch):
    chat, http, _ = cog(monkeypatch)
    other = SimpleNamespace(author=SimpleNamespace(id=7), embeds=[], reference=None)
    msg = message("anyone know the spread?", reference=SimpleNamespace(message_id=600, resolved=None))
    msg.channel.fetch_message.return_value = other
    asyncio.run(chat.on_message(msg))
    assert http.post.await_args.kwargs["json"]["history"] == []


def test_one_question_at_a_time_per_member(monkeypatch):
    chat, http, _ = cog(monkeypatch)
    release = asyncio.Event()
    response = Mock()
    response.json.return_value = desk_result()

    async def slow_post(*args, **kwargs):
        await release.wait()
        return response

    http.post.side_effect = slow_post

    async def scenario():
        first, second = message(), message("Second question?")
        task = asyncio.create_task(chat.on_message(first))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        await chat.on_message(second)
        release.set()
        await task
        return first, second

    first, second = asyncio.run(scenario())
    assert "still working on your last question" in second.reply.await_args.kwargs["content"]
    assert "embed" in first.reply.await_args.kwargs
    assert http.post.await_count == 1


def test_long_answers_and_source_lists_fit_discord_limits():
    sources = [{"n": i, "title": "T" * 200, "url": f"https://example.com/{'x' * 150}/{i}", "site": "example.com",
                "published": "2026-12-27"} for i in range(1, 11)]
    embed = module.answer_embed(desk_result(answer="word " * 1200, sources=sources, cited=list(range(1, 11))))
    assert len(embed.description) <= 4096
    assert len(embed.fields[0].value) <= 1024
    assert embed.fields[0].value.startswith("[1] ")


# ---------- private capper threads ----------

PRIVATE = discord.ChannelType.private_thread


class FakeMessage(SimpleNamespace):
    pass


def fake_message(message_id, content, author_id=BOT_ID, kind=discord.MessageType.default):
    msg = FakeMessage(id=message_id, content=content, author=SimpleNamespace(id=author_id), type=kind,
                      delete=AsyncMock(), pin=AsyncMock())

    async def edit(content, **kwargs):
        msg.content = content

    msg.edit = AsyncMock(side_effect=edit)
    return msg


class FakeThread:
    def __init__(self, thread_id, name, intro_text=None, *, owner_id=BOT_ID, last_message_id=None, archived=False,
                 kind=PRIVATE, members=()):
        self.id, self.name, self.owner_id, self.type = thread_id, name, owner_id, kind
        self.archived = archived
        self.messages = [fake_message(thread_id + 1, intro_text)] if intro_text is not None else []
        self.last_message_id = last_message_id if last_message_id is not None else (
            self.messages[-1].id if self.messages else None)
        self.member_ids = set(members)
        self.delete = AsyncMock()
        self.purge = AsyncMock(return_value=[1, 2, 3])
        self.edit = AsyncMock(side_effect=self._edit)
        self.add_user = AsyncMock(side_effect=lambda m: self.member_ids.add(m.id))
        self.remove_user = AsyncMock(side_effect=lambda m: self.member_ids.discard(m.id))

    @property
    def intro(self):
        return self.messages[0]

    async def _edit(self, **kwargs):
        for key, value in kwargs.items():
            if key != "reason":
                setattr(self, key, value)
        return self

    async def history(self, limit=None, oldest_first=None):
        for msg in self.messages[:limit]:
            yield msg

    async def send(self, content, **kwargs):
        msg = fake_message(self.id + 1 + len(self.messages), content)
        self.messages.append(msg)
        self.last_message_id = msg.id
        return msg

    async def fetch_members(self):
        return [SimpleNamespace(id=i) for i in sorted(self.member_ids)]


def member(member_id, name, *, bot=False, roles=()):
    return SimpleNamespace(id=member_id, display_name=name, bot=bot, roles=[SimpleNamespace(id=r) for r in roles])


class FakeChannel:
    def __init__(self, threads=(), archived=(), members=(), pins=()):
        self.threads = list(threads)
        self.archived = list(archived)
        self.members = {m.id: m for m in members}
        self.guild = SimpleNamespace(get_member=self.members.get)
        self.pinned = list(pins)
        self.sent = []
        self.created = []
        self.next_id = 9000

    async def archived_threads(self, private=False, limit=None):
        assert private, "private threads must be listed with private=True"
        for thread in self.archived:
            yield thread

    async def create_thread(self, *, name, type, invitable, **kwargs):
        assert type == PRIVATE and invitable is False
        self.next_id += 10
        thread = FakeThread(self.next_id, name)
        self.created.append(thread)
        self.threads.append(thread)
        return thread

    async def pins(self):
        return list(self.pinned)

    async def send(self, content, **kwargs):
        msg = fake_message(8000 + len(self.sent), content)

        async def pin(reason=None):
            self.pinned.append(msg)

        msg.pin = AsyncMock(side_effect=pin)
        self.sent.append(msg)
        return msg

    async def history(self, limit=None):
        for msg in [fake_message(8500, "", kind=discord.MessageType.pins_add)]:
            yield msg


def instructions_pin():
    return fake_message(7000, module.INSTRUCTIONS_PRIVATE)


def capper_thread(thread_id, capper_id, name, **kwargs):
    kwargs.setdefault("members", {capper_id, BOT_ID})
    return FakeThread(thread_id, name, module.thread_intro(member(capper_id, name)), **kwargs)


def channel_cog(monkeypatch, channel, roster_ids):
    chat, _, alert = cog(monkeypatch, roster=AsyncMock(return_value=roster_ids))
    chat.thread_cappers.clear()
    chat.get_channel = AsyncMock(return_value=channel)
    return chat, alert


def test_reconcile_pins_instructions_and_makes_a_private_thread_per_capper(monkeypatch):
    channel = FakeChannel(members=[member(42, "Kaleb"), member(43, "Rob")])
    chat, _ = channel_cog(monkeypatch, channel, {42, 43})
    asyncio.run(chat.reconcile())
    assert [m.content for m in channel.pinned] == [module.INSTRUCTIONS_PRIVATE]
    assert [t.name for t in channel.created] == ["Kaleb", "Rob"]
    kaleb, rob = channel.created
    assert kaleb.member_ids == {42} and rob.member_ids == {43}
    assert "Research thread for <@43>" in rob.intro.content
    assert chat.thread_cappers == {kaleb.id: 42, rob.id: 43}


def test_reconcile_leaves_existing_instructions_and_restores_edited_text(monkeypatch):
    pin = fake_message(7000, "old text\n" + module.INSTRUCTIONS_MARK)
    channel = FakeChannel(pins=[pin])
    chat, _ = channel_cog(monkeypatch, channel, set())
    asyncio.run(chat.reconcile())
    assert pin.content == module.INSTRUCTIONS_PRIVATE
    assert channel.sent == []


def test_reconcile_removes_threads_of_former_cappers_and_keeps_current_ones(monkeypatch):
    kept = capper_thread(2000, 42, "Kaleb")
    gone = capper_thread(2100, 43, "Rob", archived=True)
    other = FakeThread(2200, "someone else's", "hi", owner_id=43)
    channel = FakeChannel([kept, other], archived=[gone], members=[member(42, "Kaleb")], pins=[instructions_pin()])
    chat, _ = channel_cog(monkeypatch, channel, {42})
    asyncio.run(chat.reconcile())
    gone.delete.assert_awaited_once()
    kept.delete.assert_not_awaited()
    other.delete.assert_not_awaited()
    assert channel.created == []
    assert chat.thread_cappers == {2000: 42}


def test_reconcile_keeps_only_the_capper_and_owners_in_a_thread(monkeypatch):
    thread = capper_thread(2000, 42, "Kaleb", members={BOT_ID, 44, 45})
    channel = FakeChannel([thread], members=[member(42, "Kaleb"), member(44, "Mentioned"),
                                             member(45, "Owner", roles=[OWNER_ROLE])], pins=[instructions_pin()])
    chat, _ = channel_cog(monkeypatch, channel, {42})
    asyncio.run(chat.reconcile())
    assert thread.member_ids == {BOT_ID, 42, 45}


def test_reconcile_renames_thread_when_capper_changes_name(monkeypatch):
    thread = capper_thread(2000, 42, "Old Name")
    channel = FakeChannel([thread], members=[member(42, "New Name")], pins=[instructions_pin()])
    chat, _ = channel_cog(monkeypatch, channel, {42})
    asyncio.run(chat.reconcile())
    assert thread.name == "New Name"
    assert thread.intro.content.startswith("**New Name's research thread**")


def test_reconcile_deletes_duplicate_threads_keeping_the_oldest(monkeypatch):
    first, second = capper_thread(2000, 42, "Kaleb"), capper_thread(2100, 42, "Kaleb")
    channel = FakeChannel([second, first], members=[member(42, "Kaleb")], pins=[instructions_pin()])
    chat, _ = channel_cog(monkeypatch, channel, {42})
    asyncio.run(chat.reconcile())
    second.delete.assert_awaited_once()
    first.delete.assert_not_awaited()


def test_reconcile_changes_nothing_when_roster_unreadable_or_empty(monkeypatch):
    thread = capper_thread(2000, 42, "Kaleb")
    for roster_ids in (None, set()):
        channel = FakeChannel([thread], members=[member(42, "Kaleb")], pins=[instructions_pin()])
        chat, alert = channel_cog(monkeypatch, channel, roster_ids)
        asyncio.run(chat.reconcile())
        thread.delete.assert_not_awaited()
        assert channel.created == []
        assert chat.thread_cappers == {2000: 42}
    alert.assert_awaited_once()  # empty roster alerts staff; unreadable only logs


def test_role_change_triggers_a_reconcile(monkeypatch):
    chat, _, _ = cog(monkeypatch)
    calls = []
    chat.schedule_reconcile = lambda: calls.append(1)
    role = SimpleNamespace(id=555)
    guild = SimpleNamespace(id=123)
    before = SimpleNamespace(roles=[], display_name="Kaleb", guild=guild)
    after = SimpleNamespace(roles=[role], display_name="Kaleb", guild=guild)
    asyncio.run(chat.on_member_update(before, after))
    asyncio.run(chat.on_member_update(after, before))
    asyncio.run(chat.on_member_update(before, before))  # unrelated change
    assert len(calls) == 2


def test_reconcile_preserves_existing_research_messages(monkeypatch):
    busy = capper_thread(2000, 42, "Kaleb", last_message_id=2500, archived=True)
    channel = FakeChannel([busy], members=[member(42, "Kaleb")], pins=[instructions_pin()])
    chat, _ = channel_cog(monkeypatch, channel, {42})
    asyncio.run(chat.reconcile())
    busy.purge.assert_not_awaited()
    assert not hasattr(chat, "daily_clear")
    assert "Daily reset" not in module.INSTRUCTIONS_PRIVATE
    assert "Cleared daily" not in busy.intro.content


# ---------- forum mode ----------

class FakeForumThread(FakeThread):
    """A forum post: its opening message has the thread's own ID."""

    def __init__(self, thread_id, name, intro_text, *, owner_id=BOT_ID, locked=False, pinned=False, **kwargs):
        super().__init__(thread_id, name, None, owner_id=owner_id, kind=discord.ChannelType.public_thread, **kwargs)
        self.messages = [fake_message(thread_id, intro_text)]
        self.last_message_id = kwargs.get("last_message_id") or thread_id
        self.locked = locked
        self.flags = SimpleNamespace(pinned=pinned)

    async def _edit(self, **kwargs):
        for key, value in kwargs.items():
            if key == "pinned":
                self.flags.pinned = value
            elif key != "reason":
                setattr(self, key, value)
        return self


class FakeForum(FakeChannel):
    async def archived_threads(self, limit=None):
        for thread in self.archived:
            yield thread

    async def create_thread(self, *, name, content, **kwargs):
        assert "type" not in kwargs, "forum posts are created without a thread type"
        self.next_id += 10
        thread = FakeForumThread(self.next_id, name, content)
        self.created.append(thread)
        self.threads.append(thread)
        return SimpleNamespace(thread=thread, message=thread.intro)


def forum_cog(monkeypatch, forum, roster_ids):
    chat, alert = channel_cog(monkeypatch, forum, roster_ids)
    chat.is_forum = lambda channel: isinstance(channel, FakeForum)
    return chat, alert


def forum_post(thread_id, capper_id, name, **kwargs):
    return FakeForumThread(thread_id, name, module.thread_intro(member(capper_id, name), False), **kwargs)


def test_forum_gets_a_pinned_locked_instructions_post_and_a_post_per_capper(monkeypatch):
    forum = FakeForum(members=[member(42, "Kaleb"), member(43, "Rob")])
    chat, _ = forum_cog(monkeypatch, forum, {42, 43})
    asyncio.run(chat.reconcile())
    assert [t.name for t in forum.created] == [module.INSTRUCTIONS_TITLE, "Kaleb", "Rob"]
    instructions, kaleb, rob = forum.created
    assert instructions.flags.pinned and instructions.locked
    assert instructions.intro.content == module.INSTRUCTIONS_FORUM
    assert "Only you" not in module.INSTRUCTIONS_FORUM and "Only you" not in rob.intro.content
    assert "Research thread for <@43>" in rob.intro.content
    assert chat.thread_cappers == {kaleb.id: 42, rob.id: 43}
    kaleb.add_user.assert_not_awaited()  # forum posts have no member list to manage


def test_forum_removes_former_cappers_and_keeps_instructions_and_member_posts(monkeypatch):
    instructions = FakeForumThread(1000, module.INSTRUCTIONS_TITLE, module.INSTRUCTIONS_FORUM, locked=True,
                                   pinned=True)
    kept, gone = forum_post(2000, 42, "Kaleb"), forum_post(2100, 43, "Rob", archived=True)
    member_post = FakeForumThread(2200, "my post", "hello", owner_id=43)
    forum = FakeForum([instructions, kept, member_post], archived=[gone], members=[member(42, "Kaleb")])
    chat, _ = forum_cog(monkeypatch, forum, {42})
    asyncio.run(chat.reconcile())
    gone.delete.assert_awaited_once()
    for thread in (instructions, kept, member_post):
        thread.delete.assert_not_awaited()
    assert forum.created == []
    assert chat.instructions_id == 1000 and chat.thread_cappers == {2000: 42}


def test_forum_restores_edited_or_unpinned_instructions(monkeypatch):
    instructions = FakeForumThread(1000, module.INSTRUCTIONS_TITLE, "old\n" + module.INSTRUCTIONS_MARK)
    forum = FakeForum([instructions])
    chat, _ = forum_cog(monkeypatch, forum, set())
    asyncio.run(chat.reconcile())
    assert instructions.intro.content == module.INSTRUCTIONS_FORUM
    assert instructions.flags.pinned and instructions.locked


def test_switching_to_a_forum_rewrites_private_wording_in_existing_posts(monkeypatch):
    post = FakeForumThread(2000, "Kaleb", module.thread_intro(member(42, "Kaleb")))  # private-thread wording
    forum = FakeForum([post], members=[member(42, "Kaleb")])
    chat, _ = forum_cog(monkeypatch, forum, {42})
    asyncio.run(chat.reconcile())
    assert post.intro.content == module.thread_intro(member(42, "Kaleb"), False)


def test_forum_reconcile_preserves_existing_research_messages(monkeypatch):
    busy = forum_post(2000, 42, "Kaleb", last_message_id=2500)
    forum = FakeForum([busy], members=[member(42, "Kaleb")])
    chat, _ = forum_cog(monkeypatch, forum, {42})
    asyncio.run(chat.reconcile())
    busy.purge.assert_not_awaited()
    assert "Daily reset" not in module.INSTRUCTIONS_FORUM
