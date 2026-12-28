import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import httpx

import src.research_chat as module

CHANNEL = 1587131718815719454
BOT_ID = 999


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


def message(content="Is Drake Maye playing this week?", *, channel_id=CHANNEL, parent_id=None, author_id=42,
            bot=False, reference=None):
    channel = SimpleNamespace(id=channel_id, parent_id=parent_id, typing=typing, fetch_message=AsyncMock())
    return SimpleNamespace(
        id=500, content=content, guild=SimpleNamespace(id=123), channel=channel, webhook_id=None,
        author=SimpleNamespace(id=author_id, bot=bot), reference=reference,
        reply=AsyncMock(), add_reaction=AsyncMock(), remove_reaction=AsyncMock(),
    )


def cog(monkeypatch, result=None, error=None):
    monkeypatch.setattr(module, "GUILD_ID", 123)
    monkeypatch.setattr(module, "RESEARCH_CHANNEL_ID", CHANNEL)
    http = SimpleNamespace(post=AsyncMock())
    if error is not None:
        http.post.side_effect = error
    else:
        response = Mock()
        response.json.return_value = result if result is not None else desk_result()
        response.raise_for_status.return_value = None
        http.post.return_value = response
    bot = SimpleNamespace(user=SimpleNamespace(id=BOT_ID))
    alert = AsyncMock()
    return module.ResearchChat(bot, staff_alert=alert, desk_url="http://desk:8089/", http=http), http, alert


def test_question_in_research_channel_gets_cited_answer(monkeypatch):
    chat, http, _ = cog(monkeypatch)
    msg = message()
    asyncio.run(chat.on_message(msg))
    http.post.assert_awaited_once()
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


def test_threads_under_research_channel_are_answered(monkeypatch):
    chat, http, _ = cog(monkeypatch)
    asyncio.run(chat.on_message(message(channel_id=777, parent_id=CHANNEL)))
    http.post.assert_awaited_once()


def test_other_channels_bots_commands_and_empty_messages_are_ignored(monkeypatch):
    chat, http, _ = cog(monkeypatch)
    for msg in (message(channel_id=1), message(bot=True), message("!help"), message("/injuries"), message("   ")):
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


def test_chatter_gets_no_reply(monkeypatch):
    chat, _, _ = cog(monkeypatch, result={"is_research_question": False})
    msg = message("thanks bro")
    asyncio.run(chat.on_message(msg))
    msg.reply.assert_not_awaited()
    msg.remove_reaction.assert_awaited_once()


def test_no_sources_says_so(monkeypatch):
    chat, _, _ = cog(monkeypatch, result=desk_result(answer="", sources=[], error="no_sources"))
    msg = message()
    asyncio.run(chat.on_message(msg))
    assert "couldn't find web pages" in msg.reply.await_args.kwargs["content"]


def test_desk_down_replies_and_alerts_staff_once(monkeypatch):
    chat, _, alert = cog(monkeypatch, error=httpx.ConnectTimeout("timed out"))
    first, second = message(), message(author_id=43)
    asyncio.run(chat.on_message(first))
    asyncio.run(chat.on_message(second))
    assert "unavailable" in first.reply.await_args.kwargs["content"]
    assert "unavailable" in second.reply.await_args.kwargs["content"]
    alert.assert_awaited_once()
    assert chat.waiting == 0 and not chat.busy_users


def test_follow_up_sends_earlier_question_and_answer(monkeypatch):
    chat, http, _ = cog(monkeypatch)
    original = SimpleNamespace(content="Is Drake Maye playing this week?")
    answer = SimpleNamespace(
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
