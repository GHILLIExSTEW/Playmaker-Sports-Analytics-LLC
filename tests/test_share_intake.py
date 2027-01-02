import asyncio
from datetime import datetime, timezone
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import pytest
from PIL import Image

import src.share_intake as module


URL = "https://sportsbook.fanduel.com/addToBetslip?shareCode=abc123"


def source(*, content=URL, snapshots=(), attachments=(), embeds=()):
    return SimpleNamespace(
        id=500, author=SimpleNamespace(id=42, bot=False), content=content,
        message_snapshots=list(snapshots), attachments=list(attachments), embeds=list(embeds),
        created_at=datetime.now(timezone.utc), jump_url="https://discord.com/channels/1/100/500",
    )


def test_shared_content_accepts_forwarded_embed_url_and_image():
    image = SimpleNamespace(content_type="image/png", size=100)
    snapshot = SimpleNamespace(content="", attachments=[image], embeds=[SimpleNamespace(url=URL)])
    text, images = module.shared_content(source(content="", snapshots=[snapshot]))
    assert text == URL
    assert images == [image]


def test_shared_content_accepts_large_forwarded_image_but_enforces_upper_limit():
    image = SimpleNamespace(content_type="image/png", size=module.MAX_PHOTO_BYTES + 1)
    snapshot = SimpleNamespace(content="", attachments=[image], embeds=[])
    assert module.shared_content(source(content="", snapshots=[snapshot]))[1] == [image]
    image.size = module.MAX_SHARED_PHOTO_BYTES + 1
    with pytest.raises(ValueError, match="50 MB"):
        module.shared_content(source(content="", snapshots=[snapshot]))


def test_large_shared_file_is_normalized_before_reupload(monkeypatch):
    image = SimpleNamespace(
        size=module.MAX_PHOTO_BYTES + 1, read=AsyncMock(return_value=b"large image"), to_file=AsyncMock(),
    )
    normalize = Mock(return_value=b"normalized")
    monkeypatch.setattr(module, "sanitize_shared_photo", normalize)
    files = asyncio.run(module.shared_files([image], module.MAX_PHOTO_BYTES))
    try:
        normalize.assert_called_once_with(b"large image", module.MAX_PHOTO_BYTES * 4 // 5)
        assert files[0].filename == "slip.png" and files[0].fp.read() == b"normalized"
        image.to_file.assert_not_awaited()
    finally:
        module.close_shared_files(files)


def test_fanatics_short_link_requires_attached_slip_before_routing():
    url = "https://fanatics.onelink.me/5kut/abc12345"
    image = SimpleNamespace(content_type="image/png", size=100)
    message = source(content=url, attachments=[image], embeds=[SimpleNamespace(url=url)])
    assert module.shared_content(message) == (url, [image])
    with pytest.raises(ValueError, match="Fanatics.*full slip image"):
        module.shared_content(source(content=url))


@pytest.mark.parametrize("message", [
    source(content=""),
    source(content=URL, snapshots=[SimpleNamespace(content="", attachments=[], embeds=[])] * 2),
    source(content="", attachments=[SimpleNamespace(content_type="text/plain", size=10)]),
    source(content="https://example.com/not-a-slip"),
])
def test_shared_content_rejects_unusable_or_multiple_shares(message):
    with pytest.raises(ValueError):
        module.shared_content(message)


@pytest.mark.parametrize(("units", "kind"), [
    ("0.25", "free"), ("0.5", "free"), ("1.5", "free"), ("1.75", "official"), ("3", "official"),
])
def test_submit_routes_once_and_keeps_author(monkeypatch, units, kind):
    monkeypatch.setattr(module, "GUILD_ID", 123)
    monkeypatch.setattr(module, "FREE_PLAYS_CHANNEL_ID", 300)
    entry = {
        "message_id": "500", "thread_id": "100", "author_id": "42", "state": "ready", "prompt_id": "600",
    }
    monkeypatch.setattr(module, "get_entry", lambda _: entry.copy())

    def update(_, values, expected):
        if any(entry.get(key) != value for key, value in expected.items()):
            return False
        entry.update(values)
        return True

    monkeypatch.setattr(module, "update_entry", update)
    inbox = Mock(spec=discord.Thread)
    inbox.id = 100
    original = source()
    prompt = SimpleNamespace(edit=AsyncMock())
    inbox.fetch_message = AsyncMock(side_effect=lambda message_id: original if message_id == 500 else prompt)
    forum = Mock(spec=discord.ForumChannel)
    forum.guild = SimpleNamespace(id=123, filesize_limit=10 * 1024 * 1024)
    new_thread = SimpleNamespace(id=700, jump_url="https://discord.com/channels/123/700")
    forum.create_thread = AsyncMock(return_value=SimpleNamespace(thread=new_thread))
    reviews = SimpleNamespace(
        submission_notice_ready=True, channel=AsyncMock(return_value=forum),
        has_submission_acknowledgement=AsyncMock(return_value=True),
    )
    bot = Mock()
    bot.get_cog.return_value = reviews
    resolve = AsyncMock(side_effect=lambda channel_id, *args, **kwargs: inbox if channel_id == 100 else forum)
    cog = module.ShareIntake(
        bot, resolve_channel=resolve, staff_alert=AsyncMock(), get_testing=lambda: False,
        is_tracked_operator=lambda _: True,
    )
    cog.thread_id = 100
    cog.dispatch = AsyncMock()
    author = SimpleNamespace(id=42)
    interaction = SimpleNamespace(
        guild_id=123, channel_id=100, user=author, followup=SimpleNamespace(send=AsyncMock()),
    )

    async def check():
        await cog.submit(interaction, 500, units)
        with pytest.raises(ValueError, match="already been processed"):
            await cog.submit(interaction, 500, units)

    asyncio.run(check())
    assert entry["state"] == "created" and entry["kind"] == kind
    forum.create_thread.assert_awaited_once()
    assert forum.create_thread.await_args.kwargs["name"] == f"{units}u Shared slip"
    assert forum.create_thread.await_args.kwargs["content"] == URL
    cog.dispatch.assert_awaited_once_with("500", 700, kind, author)
    assert reviews.has_submission_acknowledgement.await_count == (1 if kind == "official" else 0)
    assert reviews.channel.await_count == (1 if kind == "official" else 0)
    if kind == "free":
        assert resolve.await_args_list[1].args[0] == 300
    prompt.edit.assert_awaited_once()
    if kind == "official":
        assert prompt.edit.await_args.kwargs["view"].children[0].label == "Confirm play details"
    else:
        assert prompt.edit.await_args.kwargs["view"] is None


def test_shared_official_confirm_button_opens_modal_in_inbox(monkeypatch):
    monkeypatch.setattr(module, "GUILD_ID", 123)
    entry = {
        "message_id": "500", "thread_id": "100", "author_id": "42", "prompt_id": "600",
        "state": "created", "kind": "official", "target_thread_id": "700",
    }
    monkeypatch.setattr(module, "get_entry", lambda _: entry)
    row = {
        "message_id": "700", "state": "pending", "event_starts_at": None,
        "review": {
            "author_id": "42", "source_channel_id": "700", "source_text": URL,
            "source_edited_at": None, "attachment_ids": [],
            "parsed": {"units": 1.25, "legs": [{"selection": "Wolves ML", "odds": 100}]},
        },
    }
    reviews = SimpleNamespace(store=SimpleNamespace(get=Mock(return_value=row)))
    bot = Mock()
    bot.get_cog.return_value = reviews
    cog = module.ShareIntake(
        bot, resolve_channel=AsyncMock(), staff_alert=AsyncMock(),
        get_testing=lambda: False, is_tracked_operator=lambda _: True,
    )
    cog.thread_id = 100
    interaction = SimpleNamespace(
        guild_id=123, channel_id=100, user=SimpleNamespace(id=42, bot=False),
        message=SimpleNamespace(id=600),
        data={"custom_id": "pm:share-confirm:500:700"},
        response=SimpleNamespace(defer=AsyncMock(), send_modal=AsyncMock(), send_message=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock()),
    )

    asyncio.run(cog.on_interaction(interaction))

    interaction.response.defer.assert_awaited_once_with(ephemeral=True)
    view = interaction.followup.send.await_args.kwargs["view"]
    assert view.owner_id == 42


def test_shared_stake_accepts_trailing_u(monkeypatch):
    monkeypatch.setattr(module, "GUILD_ID", 123)
    monkeypatch.setattr(module, "FREE_PLAYS_CHANNEL_ID", 300)
    entry = {
        "message_id": "500", "thread_id": "100", "author_id": "42", "state": "ready", "prompt_id": "600",
    }
    monkeypatch.setattr(module, "get_entry", lambda _: entry.copy())
    def update(_, values, expected):
        entry.update(values)
        return True
    monkeypatch.setattr(module, "update_entry", update)
    inbox = Mock(spec=discord.Thread)
    inbox.id = 100
    inbox.fetch_message = AsyncMock(side_effect=[
            source(),
            SimpleNamespace(edit=AsyncMock()),
        ])
    forum = Mock(spec=discord.ForumChannel)
    forum.guild = SimpleNamespace(id=123)
    forum.create_thread = AsyncMock(return_value=SimpleNamespace(
        thread=SimpleNamespace(id=700, jump_url="https://discord.com/channels/123/700"),
    ))
    cog = module.ShareIntake(
        Mock(), resolve_channel=AsyncMock(side_effect=[inbox, forum]),
        staff_alert=AsyncMock(), get_testing=lambda: False, is_tracked_operator=lambda _: True,
    )
    cog.thread_id = 100
    cog.dispatch = AsyncMock()
    cog.bot = Mock()
    cog.bot.get_cog.return_value = SimpleNamespace(
        submission_notice_ready=True, channel=AsyncMock(return_value=forum),
        has_submission_acknowledgement=AsyncMock(return_value=True),
    )
    interaction = SimpleNamespace(
        guild_id=123, channel_id=100, user=SimpleNamespace(id=42),
        followup=SimpleNamespace(send=AsyncMock()),
    )

    asyncio.run(cog.submit(interaction, 500, "1.5u"))

    assert forum.create_thread.await_args.kwargs["name"] == "1.5u Shared slip"


def test_submit_refuses_other_user_and_invalid_stake(monkeypatch):
    monkeypatch.setattr(module, "GUILD_ID", 123)
    monkeypatch.setattr(module, "get_entry", lambda _: {
        "message_id": "500", "thread_id": "100", "author_id": "42", "state": "ready", "prompt_id": "600",
    })
    cog = module.ShareIntake(
        Mock(), resolve_channel=AsyncMock(), staff_alert=AsyncMock(), get_testing=lambda: False,
        is_tracked_operator=lambda _: True,
    )
    interaction = SimpleNamespace(guild_id=123, channel_id=100, user=SimpleNamespace(id=43))
    with pytest.raises(ValueError):
        asyncio.run(cog.submit(interaction, 500, "1.75"))
    for units in ("0.1", "1.51", "1.6", "3.25", "nan", "garbage"):
        with pytest.raises(ValueError):
            asyncio.run(cog.submit(interaction, 500, units))
    cog.resolve_channel.assert_not_awaited()


@pytest.mark.parametrize("action", ["stake", "official", "free"])
def test_new_and_existing_prompts_open_the_same_stake_modal(monkeypatch, action):
    monkeypatch.setattr(module, "GUILD_ID", 123)
    cog = module.ShareIntake(
        Mock(), resolve_channel=AsyncMock(), staff_alert=AsyncMock(), get_testing=lambda: False,
        is_tracked_operator=lambda _: True,
    )
    cog.thread_id = 100
    interaction = SimpleNamespace(
        guild_id=123, channel_id=100, user=SimpleNamespace(bot=False),
        message=SimpleNamespace(id=600), data={"custom_id": f"pm:share:500:{action}"},
        response=SimpleNamespace(send_modal=AsyncMock()),
    )
    asyncio.run(cog.on_interaction(interaction))
    assert isinstance(interaction.response.send_modal.await_args.args[0], module.SharedStakeModal)


@pytest.mark.parametrize("send_error", [None, RuntimeError("uncertain"), ValueError("invalid after send")])
@pytest.mark.parametrize("image", [False, True])
def test_direct_ballot_routing_claims_once_and_preserves_original(monkeypatch, send_error, image):
    monkeypatch.setattr(module, "GUILD_ID", 123)
    monkeypatch.setattr(module, "FREE_PLAYS_CHANNEL_ID", 300)
    state = {}

    def claim_once(table, values, key):
        if state:
            return False
        state.update(values)
        return True

    def update(_, values, expected):
        assert all(state.get(key) == value for key, value in expected.items())
        state.update(values)
        return True

    monkeypatch.setattr(module, "claim", claim_once)
    monkeypatch.setattr(module, "update_entry", update)
    forum = Mock(spec=discord.ForumChannel)
    forum.guild = SimpleNamespace(id=123, filesize_limit=10 * 1024 * 1024)
    thread = SimpleNamespace(id=700, jump_url="https://discord.com/channels/123/700")
    forum.create_thread = AsyncMock(
        side_effect=send_error,
        return_value=SimpleNamespace(thread=thread),
    )
    cog = module.ShareIntake(
        Mock(), resolve_channel=AsyncMock(return_value=forum), staff_alert=AsyncMock(),
        get_testing=lambda: False, is_tracked_operator=lambda _: True,
    )
    cog.dispatch = AsyncMock()
    message = source()
    if image:
        image_bytes = BytesIO()
        Image.new("RGB", (20, 20), "white").save(image_bytes, format="PNG")
        message.content = ""
        message.attachments = [SimpleNamespace(
            content_type="image/png", size=100, read=AsyncMock(return_value=image_bytes.getvalue()),
        )]
    message.channel = SimpleNamespace(id=500, send=AsyncMock())
    author = SimpleNamespace(id=42)

    async def check():
        if send_error:
            with pytest.raises(RuntimeError, match="staff must verify"):
                await cog.route_ballot_free_play(message, author, 1.5)
        else:
            await cog.route_ballot_free_play(message, author, 1.5)
        await cog.route_ballot_free_play(message, author, 1.5)

    asyncio.run(check())
    assert state["source_kind"] == "ballot"
    assert state["state"] == ("sending" if send_error else "created")
    forum.create_thread.assert_awaited_once()
    if image:
        file = forum.create_thread.await_args.kwargs["files"][0]
        assert file.filename == "slip.png" and file.fp.closed
        assert message.attachments[0].read.await_count == 2
    if not send_error:
        cog.dispatch.assert_awaited_once_with("500", 700, "free", author)
        message.channel.send.assert_awaited_once()
    else:
        cog.dispatch.assert_not_awaited()


def test_free_dispatch_retries_unreadable_starter(monkeypatch):
    monkeypatch.setattr(module, "FREE_PLAY_STARTER_DELAYS", (0, 0))
    monkeypatch.setattr(module, "GUILD_ID", 123)
    monkeypatch.setattr(module, "CAPPER_BALLOT_CHANNEL_ID", 200)
    monkeypatch.setattr(module, "get_entry", lambda _: {
        "state": "created", "kind": "free", "target_thread_id": "700",
        "author_id": "42", "thread_id": "500",
    })
    states = []
    monkeypatch.setattr(module, "update_entry", lambda _, values, expected: states.append(values) or True)
    bot = Mock(user=SimpleNamespace(id=1))
    submission = Mock(spec=module.PlaySubmission)
    submission.handle_message = AsyncMock()
    bot.get_cog.return_value = submission
    thread = Mock(spec=discord.Thread)
    response = Mock(status=404, reason="Not Found")
    not_ready = discord.NotFound(response, {"code": 10008, "message": "Unknown Message"})
    starter = SimpleNamespace(author=SimpleNamespace(id=1))
    thread.fetch_message = AsyncMock(side_effect=[not_ready, starter])
    review_channel = Mock(spec=discord.Thread, id=500, parent_id=200, guild=SimpleNamespace(id=123))
    cog = module.ShareIntake(
        bot, resolve_channel=AsyncMock(side_effect=[thread, review_channel]), staff_alert=AsyncMock(),
        get_testing=lambda: False, is_tracked_operator=lambda _: True,
    )
    author = SimpleNamespace(id=42)
    asyncio.run(cog.dispatch("500", 700, "free", author))
    assert thread.fetch_message.await_count == 2
    submission.handle_message.assert_awaited_once_with(starter, shared_author=author, review_channel=review_channel)
    assert states == [{"dispatch_state": "sending"}, {"dispatch_state": "done"}]


def test_free_dispatch_rejects_review_channel_outside_ballot_forum(monkeypatch):
    monkeypatch.setattr(module, "GUILD_ID", 123)
    monkeypatch.setattr(module, "CAPPER_BALLOT_CHANNEL_ID", 200)
    monkeypatch.setattr(module, "get_entry", lambda _: {
        "state": "created", "kind": "free", "target_thread_id": "700",
        "author_id": "42", "thread_id": "500",
    })
    monkeypatch.setattr(module, "update_entry", lambda *_: True)
    submission = Mock(spec=module.PlaySubmission)
    submission.handle_message = AsyncMock()
    bot = Mock()
    bot.get_cog.return_value = submission
    thread = Mock(spec=discord.Thread)
    review_channel = Mock(spec=discord.Thread, id=500, parent_id=999, guild=SimpleNamespace(id=123))
    cog = module.ShareIntake(
        bot, resolve_channel=AsyncMock(side_effect=[thread, review_channel]), staff_alert=AsyncMock(),
        get_testing=lambda: False, is_tracked_operator=lambda _: True,
    )
    with pytest.raises(RuntimeError, match="outside the ballot forum"):
        asyncio.run(cog.dispatch("500", 700, "free", SimpleNamespace(id=42)))
    submission.handle_message.assert_not_awaited()


def test_inbox_is_created_without_using_the_forums_only_pin(monkeypatch):
    monkeypatch.setattr(module, "GUILD_ID", 123)
    thread = Mock(spec=discord.Thread)
    thread.id = 100
    thread.archived = False
    thread.flags = SimpleNamespace(pinned=False)
    thread.edit = AsyncMock()
    starter = SimpleNamespace(content=module.INBOX_TEXT)
    forum = Mock(spec=discord.ForumChannel)
    forum.id = 200
    forum.create_thread = AsyncMock(return_value=SimpleNamespace(thread=thread, message=starter))
    reviews = SimpleNamespace(channel=AsyncMock(return_value=forum))
    bot = Mock(user=SimpleNamespace(id=1))
    bot.get_cog.return_value = reviews
    store = Mock()
    store.select.return_value = SimpleNamespace(data=[])
    store.update.return_value = SimpleNamespace(data=[{"thread_id": "100"}])
    monkeypatch.setattr(module, "supabase_service", store)
    monkeypatch.setattr(module, "claim", lambda *args: True)
    cog = module.ShareIntake(
        bot, resolve_channel=AsyncMock(), staff_alert=AsyncMock(),
        get_testing=lambda: False, is_tracked_operator=lambda _: True,
    )
    asyncio.run(cog.ensure_inbox())
    assert cog.thread_id == 100
    assert forum.create_thread.await_args.kwargs["name"] == module.INBOX_TITLE
    assert "0.25–1.5u routes to Free Plays" in starter.content
    assert "first valid Official stake is 1.75u" in starter.content
    thread.edit.assert_not_awaited()


@pytest.mark.parametrize("archived", [False, True])
@pytest.mark.parametrize("transient_error", [False, True])
def test_existing_unpinned_inbox_is_reused_and_reopened(monkeypatch, archived, transient_error):
    monkeypatch.setattr(module, "GUILD_ID", 123)
    thread = Mock(spec=discord.Thread)
    thread.id, thread.parent_id, thread.owner_id = 100, 200, 1
    thread.guild = SimpleNamespace(id=123)
    thread.archived = archived
    thread.flags = SimpleNamespace(pinned=False)
    starter = SimpleNamespace(author=SimpleNamespace(id=1), content=module.INBOX_TEXT)
    thread.fetch_message = AsyncMock(return_value=starter)
    if transient_error:
        monkeypatch.setattr("src.discord_retry.asyncio.sleep", AsyncMock())
        error = discord.DiscordServerError(
            SimpleNamespace(status=503, reason="Service Unavailable", headers={}), "upstream timeout",
        )
        thread.fetch_message.side_effect = [error, starter]
    thread.edit = AsyncMock(return_value=thread)
    forum = Mock(spec=discord.ForumChannel)
    forum.id = 200
    forum.create_thread = AsyncMock()
    bot = Mock(user=SimpleNamespace(id=1))
    bot.get_cog.return_value = SimpleNamespace(channel=AsyncMock(return_value=forum))
    store = Mock()
    store.select.return_value = SimpleNamespace(data=[{"thread_id": "100"}])
    monkeypatch.setattr(module, "supabase_service", store)
    cog = module.ShareIntake(
        bot, resolve_channel=AsyncMock(return_value=thread), staff_alert=AsyncMock(),
        get_testing=lambda: False, is_tracked_operator=lambda _: True,
    )
    asyncio.run(cog.ensure_inbox())
    assert cog.thread_id == 100
    assert thread.fetch_message.await_count == (2 if transient_error else 1)
    forum.create_thread.assert_not_awaited()
    if archived:
        thread.edit.assert_awaited_once_with(archived=False, reason="Keep shared slip inbox available")
    else:
        thread.edit.assert_not_awaited()


def test_repeated_message_delivery_creates_only_one_prompt(monkeypatch):
    state = {}
    def claim(_, values, key):
        if state:
            return False
        state.update(values)
        return True

    def update(_, values, expected):
        if any(state.get(key) != value for key, value in expected.items()):
            return False
        state.update(values)
        return True

    monkeypatch.setattr(module, "claim", claim)
    monkeypatch.setattr(module, "update_entry", update)
    cog = module.ShareIntake(
        Mock(), resolve_channel=AsyncMock(), staff_alert=AsyncMock(),
        get_testing=lambda: False, is_tracked_operator=lambda _: True,
    )
    message = source()
    message.channel = SimpleNamespace(id=100, send=AsyncMock(return_value=SimpleNamespace(id=600)))

    async def check():
        await asyncio.gather(cog.prepare(message), cog.prepare(message))

    asyncio.run(check())
    message.channel.send.assert_awaited_once()
    assert state["state"] == "ready" and state["prompt_id"] == "600"
