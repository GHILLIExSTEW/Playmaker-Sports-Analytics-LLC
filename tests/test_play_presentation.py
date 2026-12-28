import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import discord
import pytest

pytestmark = pytest.mark.usefixtures("mock_play_cards")

import src.bot as bot_module
import src.play_presentation as module
from src.play_presentation import PlayPresentation, build_engagement_view
from src.services.sportsbook_share import sportsbook_share
from src.services.unabated import BookOption


def cog():
    presentation = PlayPresentation(
        Mock(user=SimpleNamespace(id=999)), official=Mock(), features=Mock(),
        get_testing=Mock(return_value=False), play_post_target=Mock(return_value=("CONFIRMATION_CHANNEL_ID", 101)),
        resolve_channel=AsyncMock(return_value=SimpleNamespace(id=101, send=AsyncMock())),
        staff_alert=AsyncMock(),
    )
    presentation.capper_webhook = AsyncMock(return_value=SimpleNamespace(id=777, send=AsyncMock(), edit_message=AsyncMock()))
    return presentation


def click(custom_id="pm:tail:7"):
    return SimpleNamespace(
        type=discord.InteractionType.component, data={"custom_id": custom_id},
        user=SimpleNamespace(id=42),
        message=None,
        response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock(), is_done=Mock(return_value=False)),
        followup=SimpleNamespace(send=AsyncMock()), edit_original_response=AsyncMock(),
    )


def payload():
    return {"play_id": 7, "summary": "Pick", "units": 1, "odds": 150, "to_win": 1.5}


def http_error():
    return discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "Missing permissions")


@pytest.mark.parametrize("status", ["open", "regraded"])
@pytest.mark.parametrize("tailing", [True, False])
def test_tail_toggle_preserves_member_identity_and_private_confirmation(status, tailing):
    presentation = cog()
    presentation.official._fetch_play.return_value = {"status": status}
    presentation.features.toggle_tail.return_value = (tailing, 3)
    request = click()
    asyncio.run(presentation.handle_tail_click(request, 7))
    presentation.features.toggle_tail.assert_called_once_with(7, 42)
    request.response.defer.assert_awaited_once()
    assert request.followup.send.call_args.kwargs["ephemeral"]
    text = request.followup.send.call_args.args[0]
    assert ("You're tailing" if tailing else "Removed your tail") in text


@pytest.mark.parametrize("status", ["win", "loss", "void", "partial"])
def test_closed_play_tail_is_not_mutated(status):
    presentation = cog()
    presentation.official._fetch_play.return_value = {"status": status}
    request = click()
    asyncio.run(presentation.handle_tail_click(request, 7))
    presentation.features.toggle_tail.assert_not_called()
    assert "tails are closed" in request.followup.send.call_args.args[0]


def test_tail_count_update_keeps_other_buttons_and_does_not_store_view():
    presentation = cog()
    presentation.official._fetch_play.return_value = {"status": "open"}
    presentation.features.toggle_tail.return_value = (True, 4)
    request = click()
    url = "https://sportsbook.fanduel.com/addToBetslip?shareCode=abc123"
    request.message = SimpleNamespace(components=[discord.components.ActionRow({
        "type": 1, "components": [
            {"type": 2, "style": 3, "label": "Tail (0)", "custom_id": "pm:tail:7"},
            {"type": 2, "style": 2, "label": "Details", "custom_id": "details:7"},
            {"type": 2, "style": 5, "label": "Open in FanDuel", "url": url},
        ],
    })])
    asyncio.run(presentation.handle_tail_click(request, 7))
    view = request.edit_original_response.call_args.kwargs["view"]
    assert [(item.custom_id, item.label) for item in view.children] == [
        ("pm:tail:7", "Tail (4)"), ("details:7", "Details"), (None, "Open in FanDuel"),
    ]
    assert view.children[2].url == url
    assert view.is_finished()


def test_tail_dispatch_owns_existing_button_id():
    presentation = cog()
    presentation.handle_tail_click = AsyncMock()
    request = click()
    asyncio.run(presentation.on_play_feature_interaction(request))
    presentation.handle_tail_click.assert_awaited_once_with(request, 7)


@pytest.mark.parametrize("webhook", [False, True])
def test_generated_book_choice_preserves_card_and_current_tails_then_expires_on_settlement(monkeypatch, webhook, forum_files):
    monkeypatch.setattr(module, "UNABATED_API_KEY", "test-only")
    option = BookOption("Choose sportsbook", "https://www.gambly.com/share-bet/abc")
    monkeypatch.setattr(module, "find_sportsbooks", AsyncMock(return_value=[option]))
    presentation = cog()
    legs = [{"selection": "Wolves ML", "odds": 150}]
    saved = {**payload(), "id": 7, "status": "open", "tracking_scope": "capper" if webhook else "official", "message_id": "500"}
    presentation.official._fetch_play.return_value = saved
    presentation.official.get_play_legs.return_value = legs
    thread = Mock(spec=discord.Thread, id=500, parent_id=module.FREE_PLAYS_CHANNEL_ID if webhook else module.OFFICIAL_CHANNEL_ID,
                  archived=False)
    presentation.resolve_channel.return_value = thread
    embed = discord.Embed(title="Play #7").set_image(url="https://cdn.example.org/playmaker-card-7.png")
    message = SimpleNamespace(
        id=500, channel=thread, guild=thread.guild, webhook_id=777 if webhook else None, edit=AsyncMock(),
        embeds=[embed], attachments=[SimpleNamespace(filename="playmaker-card-7.png", url=embed.image.url)],
        components=[discord.components.ActionRow({"type": 1, "components": [
            {"type": 2, "style": 3, "label": "Tail (4)", "custom_id": "pm:tail:7"},
        ]})],
    )
    thread.fetch_message.return_value = message
    card = SimpleNamespace(id=500, channel=SimpleNamespace(id=500))
    asyncio.run(presentation.on_sportsbook_lookup(card, 7, legs, None))
    edit = presentation.capper_webhook.return_value.edit_message if webhook else message.edit
    edit.assert_awaited_once()
    kwargs = edit.await_args.kwargs
    assert [button.label for button in kwargs["view"].children] == ["Tail (4)", "Choose sportsbook"]
    assert kwargs["view"].children[1].url == option.url
    assert "1/1" in kwargs["embed"].footer.text and "Odds may differ" in kwargs["embed"].footer.text
    assert "playmaker-card-7.png" in kwargs["embed"].image.url
    assert "attachments" not in kwargs and saved["odds"] == 150
    if webhook:
        assert kwargs["thread"] is thread
    message.embeds = [kwargs["embed"]]
    message.components = [discord.components.ActionRow(row) for row in kwargs["view"].to_components()]
    saved["status"] = "win"
    asyncio.run(presentation.update_play_message(message, 7, "win"))
    assert edit.await_count == 2
    assert [button.label for button in edit.await_args.kwargs["view"].children] == ["Tail (4)"]
    assert not edit.await_args.kwargs["embed"].footer.text
    presentation.staff_alert.assert_not_awaited()


@pytest.mark.parametrize("case", ["chooser", "no-match", "individual", "changed-link"])
def test_shared_link_is_replaced_only_by_a_verified_chooser(monkeypatch, case):
    monkeypatch.setattr(module, "UNABATED_API_KEY", "test-only")
    options = {
        "chooser": [BookOption("Choose sportsbook", "https://www.gambly.com/share-bet/abc")],
        "no-match": [],
        "individual": [BookOption("Open in FanDuel", "https://www.gambly.com/deeplink/odds/1")],
        "changed-link": [BookOption("Choose sportsbook", "https://www.gambly.com/share-bet/abc")],
    }
    monkeypatch.setattr(module, "find_sportsbooks", AsyncMock(return_value=options[case]))
    presentation = cog()
    legs = [{"selection": "Wolves ML", "odds": 150}]
    presentation.official._fetch_play.return_value = {"status": "open", "message_id": "500"}
    presentation.official.get_play_legs.return_value = legs
    thread = Mock(spec=discord.Thread, id=500, archived=False)
    presentation.resolve_channel.return_value = thread
    embed = discord.Embed(title="Play #7").set_image(url="https://cdn.example.org/playmaker-card-7.png")
    original = "https://sportsbook.fanduel.com/addToBetslip?shareCode=abc123"
    message = SimpleNamespace(
        id=500, channel=thread, webhook_id=None, edit=AsyncMock(), embeds=[embed],
        attachments=[SimpleNamespace(filename="playmaker-card-7.png", url=embed.image.url)],
        components=[discord.components.ActionRow({"type": 1, "components": [
            {"type": 2, "style": 3, "label": "Tail (4)", "custom_id": "pm:tail:7"},
            {"type": 2, "style": 5, "label": "Open in FanDuel", "url": original},
        ]})],
    )
    thread.fetch_message.return_value = message
    card = SimpleNamespace(id=500, channel=SimpleNamespace(id=500))
    expected = original + "different" if case == "changed-link" else original
    asyncio.run(presentation.on_sportsbook_lookup(card, 7, legs, None, expected))
    if case == "chooser":
        view = message.edit.await_args.kwargs["view"]
        assert [(item.label, item.url) for item in view.children] == [
            ("Tail (4)", None), ("Choose sportsbook", options[case][0].url),
        ]
    else:
        message.edit.assert_not_awaited()


@pytest.mark.parametrize("case", ["no-match", "timeout", "settled", "changed"])
def test_book_lookup_does_not_change_a_card_on_failure_or_stale_results(monkeypatch, case):
    monkeypatch.setattr(module, "UNABATED_API_KEY", "test-only")
    lookup = AsyncMock(return_value=[] if case == "no-match" else [BookOption("Choose sportsbook", "https://gambly.com/share-bet/abc")])
    if case == "timeout":
        lookup.side_effect = asyncio.TimeoutError()
    monkeypatch.setattr(module, "find_sportsbooks", lookup)
    presentation = cog()
    presentation.official._fetch_play.return_value = {"status": "win" if case == "settled" else "open", "message_id": "500"}
    presentation.official.get_play_legs.return_value = [{"selection": "Other pick"}]
    asyncio.run(presentation.on_sportsbook_lookup(SimpleNamespace(id=500), 7, [{"selection": "Home ML"}], None))
    presentation.resolve_channel.assert_not_awaited()
    assert presentation.staff_alert.await_count == (1 if case == "timeout" else 0)


def test_book_lookup_rejects_changed_leg_details_even_when_selection_text_matches(monkeypatch):
    monkeypatch.setattr(module, "UNABATED_API_KEY", "test-only")
    monkeypatch.setattr(module, "find_sportsbooks", AsyncMock(return_value=[
        BookOption("Choose sportsbook", "https://gambly.com/share-bet/abc"),
    ]))
    presentation = cog()
    presentation.official._fetch_play.return_value = {"status": "open", "message_id": "500"}
    presentation.official.get_play_legs.return_value = [
        {"selection": "Home ML", "odds": 150, "details": {"event_date": "2099-12-21"}},
    ]
    leg = {"selection": "Home ML", "odds": 150, "details": {"event_date": "2099-12-20"}}
    asyncio.run(presentation.on_sportsbook_lookup(SimpleNamespace(id=500), 7, [leg], None))
    presentation.resolve_channel.assert_not_awaited()


def test_undated_free_play_can_use_a_unique_cached_event_without_changing_record(monkeypatch):
    monkeypatch.setattr(module, "UNABATED_API_KEY", "test-only")
    lookup = AsyncMock(return_value=[])
    monkeypatch.setattr(module, "find_sportsbooks", lookup)
    presentation = cog()
    start = "2099-12-20T01:00:00Z"
    presentation.features.find_event.return_value = ({"start_at": start}, False)
    leg = {"selection": "Wild ML", "details": {"home_name": "Minnesota Wild", "away_name": "Montreal Canadiens"}}
    card = SimpleNamespace(created_at=discord.utils.utcnow())
    asyncio.run(presentation.on_sportsbook_lookup(card, 7, [leg], None))
    assert lookup.await_args.args[1] == [{**leg, "event_start": start}]
    assert "event_start" not in leg


@pytest.mark.parametrize("custom_id", ["pm:as:7:win", "pm:asx:7", "pm:insight:7", "unrelated:7"])
def test_listener_ignores_other_workflow_buttons(custom_id):
    presentation = cog()
    presentation.handle_tail_click = AsyncMock()
    request = click(custom_id)
    asyncio.run(presentation.on_play_feature_interaction(request))
    presentation.handle_tail_click.assert_not_awaited()
    request.response.send_message.assert_not_awaited()
    request.followup.send.assert_not_awaited()


def test_noncomponent_interaction_is_ignored():
    presentation = cog()
    request = click()
    request.type = discord.InteractionType.application_command
    asyncio.run(presentation.on_play_feature_interaction(request))
    presentation.official._fetch_play.assert_not_called()


def test_retired_follow_buttons_remain_private_and_do_not_subscribe():
    presentation = cog()
    request = click("pm:follow:7")
    asyncio.run(presentation.on_play_feature_interaction(request))
    request.response.send_message.assert_awaited_once_with("Follow alerts have been retired.", ephemeral=True)
    presentation.official._fetch_play.assert_not_called()
    presentation.features.toggle_tail.assert_not_called()


@pytest.mark.parametrize("custom_id", ["pm:tail:bad", "pm:tail:0", "pm:tail:7:extra", "pm:tail:"])
def test_malformed_tail_button_reports_error_without_mutation(custom_id, caplog):
    presentation = cog()
    request = click(custom_id)
    asyncio.run(presentation.on_play_feature_interaction(request))
    presentation.features.toggle_tail.assert_not_called()
    assert request.response.send_message.call_args.kwargs["ephemeral"]
    assert "play_feature_interaction_failed" in caplog.text


def test_tail_database_failure_reports_after_defer():
    presentation = cog()
    presentation.official._fetch_play.side_effect = RuntimeError("offline")
    request = click()
    request.response.is_done.return_value = True
    asyncio.run(presentation.on_play_feature_interaction(request))
    presentation.features.toggle_tail.assert_not_called()
    assert "Something went wrong" in request.followup.send.call_args.args[0]
    assert request.followup.send.call_args.kwargs["ephemeral"]


def test_publishing_preserves_author_image_and_explicit_target():
    presentation = cog()
    request = SimpleNamespace(guild=SimpleNamespace(id=123), user=SimpleNamespace(display_name="Ace", display_avatar=SimpleNamespace(url="https://example.com/avatar.png")))
    data = {**payload(), "image_url": "https://example.com/slip.png"}
    asyncio.run(presentation.publish_play_message(request, data, ("OFFICIAL_CHANNEL_ID", 303)))
    presentation.resolve_channel.assert_awaited_once_with(303, "OFFICIAL_CHANNEL_ID", required=True)
    embed = presentation.resolve_channel.return_value.send.call_args.kwargs["embed"]
    assert embed.author.name == "Ace"
    assert embed.image.url == data["image_url"]


def test_publishing_capper_play_in_standard_channel_mentions_rookie_only(monkeypatch, mock_play_cards):
    monkeypatch.setattr(module, "HIGHROLLER_ROLE_ID", 789)
    monkeypatch.setattr(module, "ROOKIE_ROLE_ID", 456)
    monkeypatch.setattr(module, "FREE_PLAY_ROLE_ID", 123)
    presentation = cog()
    request = SimpleNamespace(guild=SimpleNamespace(id=123), user=SimpleNamespace(display_name="Ace", display_avatar=SimpleNamespace(url="https://example.com/avatar.png")))
    data = {**payload(), "tracking_scope": "capper"}
    asyncio.run(presentation.publish_play_message(request, data, ("CAPPER_CHANNEL_ID", 303)))
    sent = presentation.capper_webhook.return_value.send.call_args.kwargs
    assert sent["content"] == "<@&456>"
    assert sent["allowed_mentions"].to_dict() == {"roles": [456], "parse": []}
    assert sent["allowed_mentions"].replied_user is False
    assert sent["embed"].author.name is None
    assert sent["username"] == "Ace"
    assert sent["avatar_url"] == request.user.display_avatar.url
    assert sent["wait"] is True
    assert sent["embed"].image.url.startswith("attachment://playmaker-card-")
    assert sent["embed"].fields == []
    assert sent["embed"].description is None
    assert "file" in sent
    assert mock_play_cards.call_args.args[0]["tracking_scope"] == "capper"


def test_publishing_capper_play_in_free_channel_mentions_rookie_and_free_plays(monkeypatch, mock_play_cards):
    monkeypatch.setattr(module, "HIGHROLLER_ROLE_ID", 789)
    monkeypatch.setattr(module, "ROOKIE_ROLE_ID", 456)
    monkeypatch.setattr(module, "FREE_PLAY_ROLE_ID", 654)
    monkeypatch.setattr(module, "FREE_PLAYS_CHANNEL_ID", 303)
    presentation = cog()
    presentation.resolve_channel.return_value.id = 303
    request = SimpleNamespace(
        guild=SimpleNamespace(id=123),
        user=SimpleNamespace(display_name="Ace", display_avatar=SimpleNamespace(url="https://example.com/avatar.png")),
    )
    asyncio.run(presentation.publish_play_message(
        request, {**payload(), "tracking_scope": "capper"}, ("FREE_PLAYS_CHANNEL_ID", 303),
    ))
    sent = presentation.capper_webhook.return_value.send.call_args.kwargs
    assert sent["content"] == "<@&456> <@&654>"
    assert sent["allowed_mentions"].to_dict() == {"roles": [456, 654], "parse": []}


def test_publishing_unqualified_ballot_uses_regular_capper_card(monkeypatch, mock_play_cards):
    monkeypatch.setattr(module, "HIGHROLLER_ROLE_ID", 789)
    monkeypatch.setattr(module, "ROOKIE_ROLE_ID", 456)
    monkeypatch.setattr(module, "FREE_PLAY_ROLE_ID", 654)
    monkeypatch.setattr(module, "FREE_PLAYS_CHANNEL_ID", 303)
    presentation = cog()
    presentation.resolve_channel.return_value = SimpleNamespace(id=303, guild=SimpleNamespace(id=123))
    guild = SimpleNamespace(id=123)
    author = SimpleNamespace(
        display_name="Ace", display_avatar=SimpleNamespace(url="https://example.com/avatar.png"),
    )
    slip = b"saved sportsbook slip"

    asyncio.run(presentation.publish_capper_free_play(
        guild, author, {**payload(), "tracking_scope": "capper", "play_text": "Wolves ML (+100)"}, slip=slip,
    ))

    presentation.resolve_channel.assert_awaited_once_with(303, "FREE_PLAYS_CHANNEL_ID", required=True)
    sent = presentation.capper_webhook.return_value.send.call_args.kwargs
    assert sent["content"] == "<@&456> <@&654>"
    assert sent["username"] == "Ace"
    assert sent["embed"].title == "Play #7 • Open"
    assert sent["embed"].fields == []
    assert sent["embed"].description is None
    assert sent["embed"].image.url.startswith("attachment://playmaker-card-")
    assert mock_play_cards.call_args.kwargs["slip"] == slip


def test_free_forum_ballot_creates_card_without_deleting_any_post(monkeypatch, forum_files):
    monkeypatch.setattr(module, "FREE_PLAYS_CHANNEL_ID", 303)
    presentation = cog()
    guild = SimpleNamespace(id=123)
    author = SimpleNamespace(display_name="Ace", display_avatar=SimpleNamespace(url="https://example.com/avatar.png"))
    forum = Mock(spec=discord.ForumChannel, id=303, guild=guild)
    forum.flags.require_tag = False
    data = {**payload(), "tracking_scope": "capper"}
    presentation.resolve_channel.return_value = forum
    card = asyncio.run(presentation.publish_capper_free_play(guild, author, data, slip=b"slip"))
    assert card is forum.create_thread.return_value.message
    sent = forum.create_thread.call_args.kwargs
    assert sent["embed"].author.name == "Ace"
    assert "free_play_thread_id" not in forum_files.call_args.args[0]
    assert [f.filename for f in sent["files"]] == ["playmaker-matchup-7.png", "playmaker-card-7.png"]
    assert sent["embed"].thumbnail.url is None
    assert sent["embed"].image.url == "attachment://playmaker-card-7.png"
    presentation.capper_webhook.assert_not_awaited()
    assert sent["view"].children[0].custom_id == "pm:tail:7"
    assert sent["allowed_mentions"].to_dict()["roles"] == [module.ROOKIE_ROLE_ID, module.FREE_PLAY_ROLE_ID]
    presentation.staff_alert.assert_not_awaited()


@pytest.fixture
def existing_free_play(forum_files):
    presentation = cog()
    forum = Mock(spec=discord.ForumChannel, id=module.FREE_PLAYS_CHANNEL_ID)
    forum.flags.require_tag = True
    forum.permissions_for.return_value = discord.Permissions.all()
    thread = MagicMock(spec=discord.Thread, id=500, parent_id=forum.id, guild=forum.guild,
                       owner_id=42, archived=False, locked=False, applied_tags=[discord.Object(id=91)])
    thread.parent = forum
    thread.name = "0.5u"
    forum.threads = [thread]
    presentation.bot.get_channel.return_value = forum
    author = SimpleNamespace(id=42, bot=False, display_name="Ace", display_avatar=SimpleNamespace(url="https://example.com/ace.png"))
    starter = SimpleNamespace(id=500, author=author, webhook_id=None, attachments=[SimpleNamespace(content_type="image/png")], delete=AsyncMock())
    old = SimpleNamespace(
        id=501, author=presentation.bot.user, channel=thread, webhook_id=None, pinned=False, reactions=[], edited_at=None,
        embeds=[discord.Embed(title="Play #7").set_image(url="https://cdn.example.com/playmaker-card-7.png?x=1")],
        attachments=[], delete=AsyncMock(), edit=AsyncMock(),
    )
    card = SimpleNamespace(
        id=502, webhook_id=777, channel=SimpleNamespace(id=502), jump_url="https://discord.com/channels/@me/502/502",
        embeds=[discord.Embed().set_image(url="https://example.com/playmaker-card-7.png")],
        attachments=[SimpleNamespace(filename="playmaker-matchup-7.png", content_type="image/png", width=128, height=128)],
        components=[SimpleNamespace(children=[SimpleNamespace(custom_id="pm:tail:7")])], delete=AsyncMock(),
    )
    thread.fetch_message.side_effect = {500: starter, 501: old, 502: card}.__getitem__
    thread.history.return_value.__aiter__.return_value = []
    presentation.capper_webhook.return_value.channel_id = forum.id
    presentation.capper_webhook.return_value.send.return_value = card
    presentation.features.tail_count.return_value = 4
    presentation.official.free_play_card_ids.return_value = {500: 501}
    presentation.official.get_play_for_message.return_value = {
        **payload(), "id": 7, "user_id": 8, "discord_user_id": "42", "status": "open",
        "tracking_scope": "capper", "free_play_thread_id": "500", "message_id": "501",
    }
    presentation.official._fetch_play.return_value = presentation.official.get_play_for_message.return_value
    presentation.official.get_play_legs.return_value = [{"selection": "Home ML"}]
    return presentation, thread, starter, old, card


@pytest.mark.parametrize("shared", [False, True])
def test_direct_free_play_prepares_images_then_deletes_and_creates_new_webhook_thread(existing_free_play, shared, monkeypatch):
    monkeypatch.setattr(module, "UNABATED_API_KEY", "test-only")
    presentation, thread, starter, old, card = existing_free_play
    data = presentation.official.get_play_for_message.return_value
    data.update(message_id=None, legs=1, leg_records=[{"selection": "Home ML", "odds": 150}])
    url = "https://sportsbook.fanduel.com/addToBetslip?shareCode=abc123"
    if shared:
        data.update(sportsbook_share=sportsbook_share(url), shared_slip_image=b"original slip", legs=2)
        data["leg_records"].append({"selection": "Wolves +3.5", "odds": -110})
    presentation.resolve_channel.return_value = thread
    hook = presentation.capper_webhook.return_value
    events = []

    async def remove(**kwargs):
        module.play_card_service.forum_files.assert_awaited_once()
        presentation.capper_webhook.assert_awaited_once_with(thread.parent)
        events.append("delete")

    async def send(**kwargs):
        events.append("post")
        return card

    thread.delete.side_effect = remove
    hook.send.side_effect = send
    presentation.official.move_free_play_card.side_effect = lambda *args: events.append("track")
    request = SimpleNamespace(guild=thread.guild, user=starter.author)
    result = asyncio.run(presentation.publish_play_message(request, data, ("FREE_PLAYS_CHANNEL_ID", thread.id)))
    assert result is card and events == ["delete", "post", "track"]
    sent = hook.send.await_args.kwargs
    assert sent["applied_tags"] == thread.applied_tags
    if shared:
        presentation.bot.dispatch.assert_called_once_with(
            "sportsbook_lookup", card, 7, data["leg_records"], None, url,
        )
        assert sent["thread_name"] == "2-Leg Parlay (+150)"
        assert module.play_card_service.forum_files.await_args.kwargs["slip"] == b"original slip"
        assert sent["view"].children[1].url == url and sent["view"].children[1].label == "Open in FanDuel"
        assert url not in sent["content"] and url not in str(sent["embed"].to_dict())
    else:
        presentation.bot.dispatch.assert_called_once_with("sportsbook_lookup", card, 7, data["leg_records"], None)
        assert sent["thread_name"] == thread.name and len(sent["view"].children) == 1
    assert "thread" not in sent and sent["wait"]
    assert sent["username"] == "Ace" and sent["avatar_url"] == starter.author.display_avatar.url
    assert sent["allowed_mentions"].to_dict()["roles"] == [module.ROOKIE_ROLE_ID, module.FREE_PLAY_ROLE_ID]
    assert sent["view"].children[0].custom_id == "pm:tail:7"
    assert [f.filename for f in sent["files"]] == ["playmaker-matchup-7.png", "playmaker-card-7.png"]
    assert sent["embed"].thumbnail.url is None
    assert sent["embed"].author.name is None
    assert sent["embed"].image.url == "attachment://playmaker-card-7.png"
    thread.send.assert_not_awaited()
    starter.delete.assert_not_awaited()
    presentation.staff_alert.assert_not_awaited()


@pytest.mark.parametrize(("title", "count", "expected"), [
    ("1u Shared slip", 1, "Straight Bet (+150)"),
    ("1.5u Shared slip", 2, "2-Leg Parlay (+150)"),
    ("1u My Wolves pick", 1, "1u My Wolves pick"),
])
def test_free_play_only_renames_placeholder_titles(existing_free_play, title, count, expected):
    presentation, thread, starter, _, _ = existing_free_play
    thread.name = title
    data = presentation.official.get_play_for_message.return_value
    data.update(message_id=None, legs=count, leg_records=[{"selection": "Home ML", "odds": 150}] * count)
    asyncio.run(presentation.replace_free_play_post(thread, starter.author, data, module.build_play_embed(data)))
    assert presentation.capper_webhook.return_value.send.await_args.kwargs["thread_name"] == expected


@pytest.mark.parametrize("verified", [True, False])
def test_bot_created_free_play_requires_matching_shared_author(existing_free_play, monkeypatch, verified):
    presentation, thread, starter, _, card = existing_free_play
    thread.owner_id = presentation.bot.user.id
    play = presentation.official.get_play_for_message.return_value
    play.update(message_id=None, legs=1, leg_records=[{"selection": "Home ML", "odds": 150}])
    monkeypatch.setattr(module, "shared_entry", lambda _: {
        "kind": "free", "author_id": "42" if verified else "84",
    })
    if verified:
        result = asyncio.run(presentation.replace_free_play_post(
            thread, starter.author, play, module.build_play_embed(play),
        ))
        assert result is card
    else:
        with pytest.raises(ValueError, match="original capper"):
            asyncio.run(presentation.replace_free_play_post(
                thread, starter.author, play, module.build_play_embed(play),
            ))
        thread.delete.assert_not_awaited()


@pytest.mark.parametrize("settled,webhook", [(False, False), (True, True)])
def test_existing_free_play_replaces_entire_post_without_repinging(existing_free_play, settled, webhook):
    presentation, thread, starter, old, card = existing_free_play
    play = presentation.official.get_play_for_message.return_value
    if webhook:
        old.webhook_id = 777
        old.author = SimpleNamespace(id=777)
    if settled:
        play["status"] = "win"
        old.reactions = [SimpleNamespace(emoji=module.WIN_REACTION)]

    asyncio.run(presentation.on_ready())
    asyncio.run(presentation.on_ready())
    presentation.official.free_play_card_ids.assert_called_once_with([thread.id])
    presentation.official.get_play_for_message.assert_called_once_with(old.id)
    presentation.official.move_free_play_card.assert_called_once_with(play, card.channel.id, card.id)
    presentation.official.create_play_record.assert_not_called()
    sent = presentation.capper_webhook.return_value.send.await_args.kwargs
    assert sent["thread_name"] == thread.name and sent["username"] == "Ace" and "thread" not in sent
    assert sent["avatar_url"] == starter.author.display_avatar.url
    assert sent["silent"] and "content" not in sent and sent["allowed_mentions"].to_dict()["parse"] == []
    assert sent["view"].children[0].label == "Tail (4)"
    assert sent["embed"].title.endswith("Win" if settled else "Open")
    old.delete.assert_not_awaited()
    old.edit.assert_not_awaited()
    starter.delete.assert_not_awaited()
    thread.delete.assert_awaited_once()
    presentation.staff_alert.assert_not_awaited()


@pytest.mark.parametrize("case", ["recover", "wrong_owner", "unrelated_hook", "other_messages", "missing_slip", "unknown_channel"])
def test_free_play_backfill_missing_starter_requires_verified_lone_webhook_and_saved_slip(existing_free_play, case):
    presentation, thread, starter, old, card = existing_free_play
    play = presentation.official.get_play_for_message.return_value
    play["status"] = "win"
    old.webhook_id = 888 if case == "unrelated_hook" else 777
    old.author = SimpleNamespace(id=old.webhook_id)
    thread.message_count = 0  # The gateway reported zero for threads with a surviving webhook reply.
    thread.history.return_value.__aiter__.return_value = [old, starter] if case == "other_messages" else [old]
    thread.owner_id = 84 if case == "wrong_owner" else starter.author.id
    thread.owner = None
    thread.guild.fetch_member = AsyncMock(return_value=starter.author)
    missing = discord.NotFound(
        SimpleNamespace(status=404, reason="Not Found"), {"code": 10003 if case == "unknown_channel" else 10008},
    )
    thread.fetch_message.side_effect = [old, missing, old]
    if case == "missing_slip":
        module.play_card_service.forum_files.side_effect = ValueError("Missing saved slip")

    asyncio.run(presentation.on_ready())

    hook = presentation.capper_webhook.return_value
    if case != "recover":
        thread.delete.assert_not_awaited()
        hook.send.assert_not_awaited()
        presentation.official.move_free_play_card.assert_not_called()
        presentation.staff_alert.assert_awaited_once()
        return
    thread.guild.fetch_member.assert_awaited_once_with(starter.author.id)
    assert module.play_card_service.forum_files.await_args.kwargs["source"] is None
    thread.delete.assert_awaited_once()
    sent = hook.send.await_args.kwargs
    assert sent["username"] == starter.author.display_name and sent["silent"]
    assert sent["embed"].title.endswith("Win")
    presentation.official.move_free_play_card.assert_called_once_with(play, card.channel.id, card.id)
    presentation.staff_alert.assert_not_awaited()


@pytest.mark.parametrize("case", ["testing", "locked", "archived", "starter", "other_author", "grading", "interrupted"])
def test_free_play_backfill_skips_ineligible_or_already_posted_cards(existing_free_play, case):
    presentation, thread, starter, old, card = existing_free_play
    if case == "testing":
        presentation.get_testing.return_value = True
    elif case in {"locked", "archived"}:
        setattr(thread, case, True)
    elif case == "starter":
        presentation.official.free_play_card_ids.return_value = {500: 500}
    elif case == "other_author":
        starter.author.id = 84
    elif case == "grading":
        old.reactions = [SimpleNamespace(emoji=module.LOSS_REACTION)]
    elif case == "interrupted":
        card.reference = None
        thread.history.return_value.__aiter__.return_value = [card]
    asyncio.run(presentation.on_ready())
    presentation.capper_webhook.assert_not_awaited()
    presentation.official.move_free_play_card.assert_not_called()
    thread.delete.assert_not_awaited()
    starter.delete.assert_not_awaited()
    old.delete.assert_not_awaited()
    old.edit.assert_not_awaited()


@pytest.mark.parametrize("failure", ["permissions", "other_hook", "wrong_forum", "artwork", "new_reaction", "raced", "database", "delete"])
def test_free_play_preflight_failure_never_creates_a_duplicate_or_deletes_the_source(existing_free_play, failure):
    presentation, thread, starter, old, card = existing_free_play
    if failure == "permissions":
        thread.parent.permissions_for.return_value = discord.Permissions.none()
    elif failure == "other_hook":
        old.webhook_id = 888
    elif failure == "wrong_forum":
        presentation.capper_webhook.return_value.channel_id = 999
    elif failure == "artwork":
        module.play_card_service.forum_files.side_effect = ValueError("missing slip")
    elif failure == "new_reaction":
        changed = SimpleNamespace(**{**vars(old), "reactions": [SimpleNamespace(emoji=module.WIN_REACTION)]})
        thread.fetch_message.side_effect = [old, starter, changed]
    elif failure == "raced":
        presentation.official._fetch_play.return_value = {**presentation.official._fetch_play.return_value, "status": "win"}
    elif failure == "delete":
        thread.delete.side_effect = http_error()
    else:
        presentation.official._fetch_play.side_effect = RuntimeError("database unavailable")
    asyncio.run(presentation.on_ready())
    if failure != "delete":
        thread.delete.assert_not_awaited()
    presentation.capper_webhook.return_value.send.assert_not_awaited()
    presentation.official.move_free_play_card.assert_not_called()
    old.delete.assert_not_awaited()
    old.edit.assert_not_awaited()
    thread.send.assert_not_awaited()
    starter.delete.assert_not_awaited()
    presentation.staff_alert.assert_awaited_once()


def test_free_play_missing_thumbnail_alert_links_to_the_guild_even_if_not_cached(existing_free_play):
    presentation, thread, starter, old, card = existing_free_play
    thread.guild.id = 123
    card.attachments = []
    card.embeds[0].set_thumbnail(url="https://example.com/playmaker-matchup-7.png")
    asyncio.run(presentation.on_ready())
    presentation.official.move_free_play_card.assert_called_once()
    alert = presentation.staff_alert.await_args.args[1]
    assert "thumbnail" in alert and "https://discord.com/channels/123/502/502" in alert


@pytest.mark.parametrize("failure", ["send", "link"])
def test_free_play_failure_after_delete_alerts_without_replaying_or_removing_new_card(existing_free_play, failure):
    presentation, thread, starter, old, card = existing_free_play
    if failure == "send":
        presentation.capper_webhook.return_value.send.side_effect = http_error()
    else:
        presentation.official.move_free_play_card.side_effect = RuntimeError("database offline")
    asyncio.run(presentation.on_ready())
    thread.delete.assert_awaited_once()
    presentation.capper_webhook.return_value.send.assert_awaited_once()
    thread.send.assert_not_awaited()
    card.delete.assert_not_awaited()
    presentation.staff_alert.assert_awaited_once()


@pytest.mark.parametrize("operation", ["settle", "refresh", "backfill", "resize"])
def test_replacement_starter_retains_both_images_on_edit(existing_free_play, monkeypatch, operation):
    presentation, thread, starter, old, card = existing_free_play
    play = presentation.official._fetch_play.return_value
    play.update(free_play_thread_id="502", message_id="502", status="win")
    card.channel = Mock(spec=discord.Thread, id=502, parent_id=thread.parent_id, archived=False, locked=False)
    card.author = SimpleNamespace(id=777)
    card.guild = thread.guild
    monkeypatch.setattr(module, "find_free_play_reply", AsyncMock(return_value=card))
    if operation == "settle":
        asyncio.run(presentation.update_play_message(card, 7, "win"))
    elif operation in {"backfill", "resize"}:
        preview = card.attachments[0]
        if operation == "backfill":
            card.attachments = []
            card.embeds[0].set_thumbnail(url="https://example.com/playmaker-matchup-7.png")
        else:
            preview.width = preview.height = 64
        card.channel.fetch_message.return_value = card
        asyncio.run(presentation.backfill_free_play_post(card.channel, card.id))
        preview.width = preview.height = 128
        card.attachments = [preview]
        card.embeds[0].set_thumbnail(url=None)
        asyncio.run(presentation.backfill_free_play_post(card.channel, card.id))
        presentation.capper_webhook.return_value.edit_message.assert_awaited_once()
        presentation.capper_webhook.return_value.send.assert_not_awaited()
        card.channel.delete.assert_not_awaited()
    else:
        asyncio.run(presentation.refresh_play_card(card.guild, 7))
    edit = presentation.capper_webhook.return_value.edit_message.await_args
    assert edit.args == (502,) and edit.kwargs["thread"] is card.channel
    assert edit.kwargs["embed"].thumbnail.url is None
    assert edit.kwargs["embed"].image.url == "attachment://playmaker-card-7.png"
    assert [f.filename for f in edit.kwargs["attachments"]] == ["playmaker-matchup-7.png", "playmaker-card-7.png"]
    presentation.staff_alert.assert_not_awaited()


@pytest.mark.parametrize("scope", ["capper", "official"])
def test_publishing_forwards_team_details_to_card_artwork(scope, mock_play_cards):
    presentation = cog()
    presentation.bot.user = SimpleNamespace(
        display_name="Playmaker", display_avatar=SimpleNamespace(url="https://example.com/bot.png"),
    )
    request = SimpleNamespace(
        guild=SimpleNamespace(id=123),
        user=SimpleNamespace(display_name="Ace", display_avatar=SimpleNamespace(url="https://example.com/avatar.png")),
    )
    legs = [{"selection": "DAL Stars moneyline", "odds": -105, "details": {
        "sport": "hockey", "market": "moneyline", "side": "home",
        "home_name": "Dallas Stars", "away_name": "Montreal Canadiens",
    }}]
    data = {**payload(), "tracking_scope": scope, "leg_records": legs}

    asyncio.run(presentation.publish_play_message(request, data))

    assert mock_play_cards.call_args.kwargs["legs"] == legs


def test_publishing_capper_play_removes_highroller_mentions_from_embed(monkeypatch, mock_play_cards):
    monkeypatch.setattr(module, "HIGHROLLER_ROLE_ID", 789)
    presentation = cog()
    request = SimpleNamespace(guild=SimpleNamespace(id=123), user=SimpleNamespace(display_name="Ace", display_avatar=SimpleNamespace(url="https://example.com/avatar.png")))
    data = {
        **payload(),
        "tracking_scope": "capper",
        "legs": 1,
        "summary": "<@&789>",
        "play_text": "Pick <@&789>",
    }
    asyncio.run(presentation.publish_play_message(request, data, ("CAPPER_CHANNEL_ID", 303)))
    embed = presentation.capper_webhook.return_value.send.call_args.kwargs["embed"]
    assert embed.description is None
    assert embed.fields == []
    assert mock_play_cards.call_args.args[0]["play_text"] == "Pick"


def test_publishing_official_play_does_not_add_rookie_mention(monkeypatch):
    presentation = cog()
    presentation.bot.user = SimpleNamespace(
        display_name="Playmaker Picks Team",
        display_avatar=SimpleNamespace(url="https://example.com/bot.png"),
    )
    request = SimpleNamespace(guild=SimpleNamespace(id=123), user=SimpleNamespace(display_name="Ace", display_avatar=SimpleNamespace(url="https://example.com/avatar.png")))
    data = {**payload(), "tracking_scope": "official"}
    asyncio.run(presentation.publish_play_message(request, data, ("OFFICIAL_CHANNEL_ID", 303)))
    sent = presentation.resolve_channel.return_value.send.call_args.kwargs
    assert "content" not in sent and "allowed_mentions" not in sent
    assert sent["embed"].author.name == presentation.bot.user.display_name


def test_official_forum_preview_survives_grading_without_reposting_or_ping(forum_files):
    presentation = cog()
    presentation.bot.user = SimpleNamespace(id=999, display_name="Team", display_avatar=SimpleNamespace(url="https://cdn/team"))
    guild = SimpleNamespace(id=123)
    forum = Mock(spec=discord.ForumChannel, id=module.OFFICIAL_CHANNEL_ID, guild=guild)
    forum.flags.require_tag = False
    presentation.resolve_channel.return_value = forum
    data = {**payload(), "tracking_scope": "official", "legs": 1}
    asyncio.run(presentation.publish_play_message(SimpleNamespace(guild=guild), data))
    sent = forum.create_thread.await_args.kwargs
    assert sent["embed"].author.name == "Team"
    assert sent["embed"].thumbnail.url is None
    assert sent["embed"].image.url == "attachment://playmaker-card-7.png"
    assert [f.filename for f in sent["files"]] == ["playmaker-matchup-7.png", "playmaker-card-7.png"]
    presentation.official._fetch_play.return_value = {**data, "id": 7, "status": "win"}
    card = SimpleNamespace(
        id=500, guild=guild, channel=Mock(spec=discord.Thread, id=500, parent_id=forum.id, archived=False),
        embeds=[sent["embed"]], attachments=[], edit=AsyncMock(),
    )
    asyncio.run(presentation.update_play_message(card, 7, "win"))
    edit = card.edit.await_args.kwargs
    assert edit["embed"].title.endswith("Win") and edit["embed"].author.name == "Team"
    assert [f.filename for f in edit["attachments"]] == ["playmaker-matchup-7.png", "playmaker-card-7.png"]
    assert "content" not in edit and "view" not in edit
    forum.create_thread.assert_awaited_once()
    presentation.staff_alert.assert_not_awaited()


def test_publish_missing_channel_raises_without_claiming_success():
    presentation = cog()
    presentation.resolve_channel.return_value = None
    with pytest.raises(RuntimeError, match="unavailable"):
        asyncio.run(presentation.publish_play_message(Mock(), payload()))


@pytest.mark.parametrize("operation", ["settle", "refresh"])
def test_capper_card_regenerates_on_settlement_and_refresh(operation, mock_play_cards):
    presentation = cog()
    play = {
        "id": 7, "message_id": "500", "tracking_scope": "capper",
        "status": "win", "units": 2, "odds": -110,
    }
    presentation.official._fetch_play.return_value = play
    presentation.official.get_play_legs.return_value = [{"selection": "Purdue -2.5"}]
    original = discord.Embed()
    original.set_author(name="Ace")
    message = SimpleNamespace(
        id=500, guild=SimpleNamespace(id=123), author=SimpleNamespace(id=999),
        embeds=[original], attachments=[], edit=AsyncMock(),
    )
    presentation.fetch_guild_message = AsyncMock(return_value=message)
    if operation == "settle":
        asyncio.run(presentation.update_play_message(message, 7, "win"))
    else:
        asyncio.run(presentation.refresh_play_card(message.guild, 7))
    mock_play_cards.assert_awaited_once_with(
        play, message.guild, source=message, legs=presentation.official.get_play_legs.return_value, slip=None,
    )
    edited = message.edit.call_args.kwargs
    assert edited["embed"].author.name == "Ace"
    assert edited["embed"].image.url.startswith("attachment://playmaker-card-")
    assert edited["attachments"]
    assert "view" not in edited and "content" not in edited
    presentation.staff_alert.assert_not_awaited()


def test_capper_repost_renders_original_slip_and_preserves_capper_identity(monkeypatch, mock_play_cards):
    monkeypatch.setattr(module, "HIGHROLLER_ROLE_ID", 789)
    monkeypatch.setattr(module, "ROOKIE_ROLE_ID", 456)
    monkeypatch.setattr(module, "FREE_PLAY_ROLE_ID", 654)
    presentation = cog()
    source = SimpleNamespace(
        content="", embeds=[], attachments=[SimpleNamespace(content_type="image/png", read=AsyncMock(return_value=b"original"))],
        delete=AsyncMock(),
    )
    channel = SimpleNamespace(
        id=module.FREE_PLAYS_CHANNEL_ID,
        guild=SimpleNamespace(id=123), fetch_message=AsyncMock(return_value=source), send=AsyncMock(),
    )
    author = SimpleNamespace(display_name="Ace", display_avatar=SimpleNamespace(url="https://example.com/avatar.png"))
    data = {**payload(), "tracking_scope": "capper"}
    asyncio.run(presentation.repost_official_play(channel, 500, data, author))
    sent = presentation.capper_webhook.return_value.send.call_args.kwargs
    assert sent["content"] == "<@&456> <@&654>"
    assert sent["allowed_mentions"].to_dict() == {"roles": [456, 654], "parse": []}
    assert sent["embed"].author.name is None
    assert sent["username"] == "Ace"
    assert sent["embed"].fields == []
    assert sent["file"]
    assert mock_play_cards.call_args.kwargs["slip"] == b"original"
    assert mock_play_cards.call_args.kwargs["source"] is source
    assert mock_play_cards.call_args.args[0]["tracking_scope"] == "capper"
    source.delete.assert_awaited_once()


@pytest.mark.parametrize("operation", ["settle", "refresh"])
def test_webhook_capper_cards_edit_through_owned_webhook(operation):
    presentation = cog()
    presentation.official._fetch_play.return_value = {
        "id": 7, "message_id": "500", "tracking_scope": "capper", "status": "win", "units": 2, "odds": 100,
    }
    presentation.official.get_play_legs.return_value = []
    original = discord.Embed()
    original.set_author(name="Ace", icon_url="https://example.com/avatar.png")
    message = SimpleNamespace(
        id=500, webhook_id=777, channel=SimpleNamespace(id=303), guild=SimpleNamespace(id=123),
        author=SimpleNamespace(id=777), embeds=[original], attachments=[], edit=AsyncMock(),
    )
    presentation.fetch_guild_message = AsyncMock(return_value=message)
    if operation == "settle":
        asyncio.run(presentation.update_play_message(message, 7, "win"))
    else:
        asyncio.run(presentation.refresh_play_card(message.guild, 7))
    presentation.capper_webhook.return_value.edit_message.assert_awaited_once()
    assert presentation.capper_webhook.return_value.edit_message.call_args.kwargs["embed"].author.name is None
    message.edit.assert_not_awaited()
    presentation.staff_alert.assert_not_awaited()


def test_unrelated_webhook_cannot_be_edited():
    presentation = cog()
    message = SimpleNamespace(id=500, webhook_id=888, channel=SimpleNamespace(id=303), edit=AsyncMock())
    with pytest.raises(ValueError, match="unrelated webhook"):
        asyncio.run(presentation.edit_play_message(message, embed=discord.Embed()))
    presentation.capper_webhook.return_value.edit_message.assert_not_awaited()


def test_webhook_embed_only_edit_keeps_image_bound_to_attachment():
    presentation = cog()
    embed = discord.Embed()
    embed.set_author(name="Ace")
    embed.set_image(url="https://cdn.discordapp.com/card.png")
    message = SimpleNamespace(
        id=500, webhook_id=777, channel=SimpleNamespace(id=303),
        attachments=[SimpleNamespace(url=embed.image.url, filename="card.png")],
    )
    asyncio.run(presentation.edit_play_message(message, embed=embed))
    edited = presentation.capper_webhook.return_value.edit_message.call_args.kwargs["embed"]
    assert edited.author.name is None
    assert edited.image.url == "attachment://card.png"


def test_capper_webhook_reuses_only_bot_owned_named_hook():
    presentation = cog()
    del presentation.capper_webhook
    own = SimpleNamespace(id=777, name="Playmaker Capper Plays", user=SimpleNamespace(id=999), token="test")
    unrelated = SimpleNamespace(id=888, name=own.name, user=SimpleNamespace(id=42), token="test")
    channel = SimpleNamespace(id=303, webhooks=AsyncMock(return_value=[unrelated, own]), create_webhook=AsyncMock())

    async def run():
        assert await presentation.capper_webhook(channel) is own
        assert await presentation.capper_webhook(channel) is own
    asyncio.run(run())
    channel.webhooks.assert_awaited_once()
    channel.create_webhook.assert_not_awaited()


def test_webhook_card_in_forum_post_edits_through_parent_webhook():
    presentation = cog()
    del presentation.capper_webhook
    own = SimpleNamespace(
        id=777, name="Playmaker Capper Plays", user=SimpleNamespace(id=999), token="test", edit_message=AsyncMock(),
    )
    forum = SimpleNamespace(id=303, webhooks=AsyncMock(return_value=[own]), create_webhook=AsyncMock())
    thread = Mock(spec=discord.Thread, id=500, parent_id=303, archived=True, locked=False)
    thread.parent = forum
    message = SimpleNamespace(id=501, webhook_id=777, channel=thread)
    asyncio.run(presentation.edit_play_message(message, content="Updated"))
    own.edit_message.assert_awaited_once_with(501, content="Updated", thread=thread)
    assert thread.edit.await_args.kwargs["archived"] is False


def test_settled_card_http_failure_alerts_without_undoing_result():
    presentation = cog()
    message = SimpleNamespace(id=500, embeds=[], edit=AsyncMock(side_effect=http_error()))
    asyncio.run(presentation.update_play_message(message, 7, "win"))
    presentation.staff_alert.assert_awaited_once()
    presentation.official.settle_play.assert_not_called()


@pytest.mark.parametrize("author", [999, 42])
def test_refresh_edits_only_bot_owned_cards_from_current_record(author):
    presentation = cog()
    presentation.official._fetch_play.return_value = {
        "id": 7, "message_id": "500", "status": "regraded", "units": 2, "odds": -110,
    }
    message = SimpleNamespace(author=SimpleNamespace(id=author), embeds=[], edit=AsyncMock())
    presentation.fetch_guild_message = AsyncMock(return_value=message)
    asyncio.run(presentation.refresh_play_card(None, 7))
    if author == 999:
        assert message.edit.call_args.kwargs["embed"].title == "Play #7 • Regraded"
    else:
        message.edit.assert_not_awaited()


def test_refresh_database_failure_alerts_explicitly():
    presentation = cog()
    presentation.official._fetch_play.side_effect = RuntimeError("offline")
    asyncio.run(presentation.refresh_play_card(None, 7))
    presentation.staff_alert.assert_awaited_once()


def test_fetch_message_skips_missing_and_forbidden_channels():
    presentation = cog()
    found = object()
    guild = SimpleNamespace(get_channel=Mock(return_value=None), text_channels=[
        SimpleNamespace(fetch_message=AsyncMock(side_effect=http_error())),
        SimpleNamespace(fetch_message=AsyncMock(return_value=found)),
    ])
    assert asyncio.run(presentation.fetch_guild_message(guild, 500)) is found
    assert asyncio.run(presentation.fetch_guild_message(None, 500)) is None


def test_free_play_refresh_uses_saved_thread_and_distinct_card_id():
    presentation = cog()
    forum = Mock(spec=discord.ForumChannel, id=module.FREE_PLAYS_CHANNEL_ID)
    thread = Mock(spec=discord.Thread, id=forum.id + 1, parent_id=forum.id, archived=False)
    guild = SimpleNamespace(get_channel=Mock(return_value=forum), get_thread=Mock(return_value=thread))
    forum.guild = guild
    card = SimpleNamespace(id=thread.id + 1, guild=guild, channel=thread, embeds=[], author=presentation.bot.user,
                           attachments=[], edit=AsyncMock())
    thread.fetch_message.return_value = card
    presentation.official._fetch_play.return_value = {
        **payload(), "id": 7, "tracking_scope": "capper", "status": "open",
        "message_id": str(card.id), "free_play_thread_id": str(thread.id),
    }
    asyncio.run(presentation.refresh_play_card(guild, 7))
    guild.get_thread.assert_called_once_with(thread.id)
    thread.fetch_message.assert_awaited_once_with(card.id)
    card.edit.assert_awaited_once()
    presentation.staff_alert.assert_not_awaited()


def test_archived_official_post_is_found_by_starter_id_and_reopened_for_edit():
    presentation = cog()
    forum = Mock(spec=discord.ForumChannel, id=100)
    thread = Mock(spec=discord.Thread, id=500, parent_id=100, archived=True, locked=False)
    card = SimpleNamespace(id=500, channel=thread, edit=AsyncMock())
    thread.fetch_message.return_value = card
    guild = SimpleNamespace(
        get_channel=Mock(return_value=forum), text_channels=[],
        get_thread=Mock(return_value=None), fetch_channel=AsyncMock(return_value=thread),
    )
    forum.guild = guild
    found = asyncio.run(presentation.fetch_guild_message(guild, 500))
    assert found is card
    guild.fetch_channel.assert_awaited_once_with(500)
    thread.edit.assert_not_awaited()
    asyncio.run(presentation.edit_play_message(found, content="Updated"))
    assert thread.edit.await_args.kwargs["archived"] is False
    card.edit.assert_awaited_once_with(content="Updated")


def test_repost_send_failure_closes_file_and_preserves_original():
    presentation = cog()
    file = SimpleNamespace(filename="slip.png", close=Mock())
    source = SimpleNamespace(
        content="", attachments=[SimpleNamespace(content_type="image/png", to_file=AsyncMock(return_value=file))],
        delete=AsyncMock(),
    )
    channel = SimpleNamespace(fetch_message=AsyncMock(return_value=source), send=AsyncMock(side_effect=RuntimeError("offline")))
    author = SimpleNamespace(display_name="Ace", display_avatar=SimpleNamespace(url="https://example.com/avatar.png"))
    assert asyncio.run(presentation.repost_official_play(channel, 500, payload(), author)) is None
    file.close.assert_called_once()
    source.delete.assert_not_awaited()
    presentation.staff_alert.assert_awaited_once()


def test_failed_source_deletion_keeps_successful_repost_and_alerts():
    presentation = cog()
    source = SimpleNamespace(content="", attachments=[], delete=AsyncMock(side_effect=http_error()))
    sent = SimpleNamespace(id=501)
    channel = SimpleNamespace(fetch_message=AsyncMock(return_value=source), send=AsyncMock(return_value=sent))
    author = SimpleNamespace(display_name="Ace", display_avatar=SimpleNamespace(url="https://example.com/avatar.png"))
    assert asyncio.run(presentation.repost_official_play(channel, 500, payload(), author)) is sent
    presentation.staff_alert.assert_awaited_once()
    assert "was reposted" in presentation.staff_alert.call_args.args[1]


@pytest.mark.parametrize("separate", [False, True])
def test_tail_bar_uses_card_or_reply_without_author_ping(separate):
    presentation = cog()
    card = SimpleNamespace(id=500, edit=AsyncMock())
    tracked = SimpleNamespace(id=501, reply=AsyncMock()) if separate else None
    asyncio.run(presentation.announce_new_play(payload(), "Ace", card, tracked))
    if separate:
        tracked.reply.assert_awaited_once()
        assert tracked.reply.call_args.kwargs["mention_author"] is False
        view = tracked.reply.call_args.kwargs["view"]
        card.edit.assert_not_awaited()
    else:
        view = card.edit.call_args.kwargs["view"]
    assert view.children[0].custom_id == "pm:tail:7" and view.is_finished()


def test_tail_bar_failure_reports_without_claiming_record_failed():
    presentation = cog()
    card = SimpleNamespace(id=500, edit=AsyncMock(side_effect=http_error()))
    asyncio.run(presentation.announce_new_play(payload(), "Ace", card, None))
    presentation.staff_alert.assert_awaited_once()
    assert "was recorded" in presentation.staff_alert.call_args.args[1]


def test_bot_bridges_delegate_to_loaded_owner(load_presentation):
    presentation = load_presentation()
    message = SimpleNamespace(id=500)
    user = SimpleNamespace(id=42)
    guild = SimpleNamespace(id=123)
    channel = SimpleNamespace(id=101)
    presentation.publish_play_message = AsyncMock(return_value=message)
    presentation.update_play_message = AsyncMock()
    presentation.fetch_guild_message = AsyncMock(return_value=message)
    presentation.refresh_play_card = AsyncMock()
    presentation.repost_official_play = AsyncMock(return_value=message)
    presentation.announce_new_play = AsyncMock()

    async def check():
        assert await bot_module.publish_play_message(user, payload(), ("OFFICIAL_CHANNEL_ID", 101)) is message
        await bot_module.update_play_message(message, 7, "win")
        assert await bot_module.fetch_guild_message(guild, 500) is message
        await bot_module.refresh_play_card(guild, 7)
        assert await bot_module.repost_official_play(channel, 500, payload(), user) is message
        await bot_module.announce_new_play(payload(), "Ace", message, message)
    asyncio.run(check())
    presentation.publish_play_message.assert_awaited_once_with(user, payload(), ("OFFICIAL_CHANNEL_ID", 101))
    presentation.update_play_message.assert_awaited_once_with(message, 7, "win")
    presentation.fetch_guild_message.assert_awaited_once_with(guild, 500)
    presentation.refresh_play_card.assert_awaited_once_with(guild, 7)
    presentation.repost_official_play.assert_awaited_once_with(channel, 500, payload(), user)
    presentation.announce_new_play.assert_awaited_once_with(payload(), "Ace", message, message)


def test_missing_presentation_cog_is_explicit(monkeypatch):
    monkeypatch.setattr(bot_module.bot, "get_cog", Mock(return_value=None))
    with pytest.raises(RuntimeError, match="not loaded"):
        bot_module.get_play_presentation()


def test_engagement_view_uses_persistent_id():
    async def build():
        return build_engagement_view(7, 3)
    view = asyncio.run(build())
    assert view.children[0].custom_id == "pm:tail:7" and view.children[0].label == "Tail (3)"
    assert view.is_finished()
