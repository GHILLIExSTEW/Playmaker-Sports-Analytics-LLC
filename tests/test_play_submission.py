import asyncio
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import pytest
from PIL import Image

import src.bot as bot_module
import src.play_submission as module
import src.services.sportsbook_share as shares
from src.play_submission import (
    AutoImageView, AutoUnitsModal, ConfirmImageView, EditImageBetModal, LegModal, PlayModal, PlaySubmission,
)


def submission():
    return PlaySubmission(
        official=Mock(create_play_record=Mock(return_value={"play_id": 7})),
        get_testing=Mock(return_value=False), is_tracked_operator=Mock(return_value=True),
        publish_play=AsyncMock(return_value=SimpleNamespace(id=101)),
        official_post_target=Mock(return_value=("OFFICIAL_CHANNEL_ID", 777)),
        confirm_recorded=AsyncMock(), repost_play=AsyncMock(return_value=None),
        announce_play=AsyncMock(), staff_alert=AsyncMock(), images=Mock(),
    )


def request(user_id=42, roles=()):
    return SimpleNamespace(
        id=999, channel_id=module.CAPPER_CHANNEL_ID, guild_id=123, guild=SimpleNamespace(id=123),
        user=SimpleNamespace(
            id=user_id, display_name="Ace", roles=[SimpleNamespace(id=role) for role in roles],
        ),
        channel=None, message=None,
        response=SimpleNamespace(
            defer=AsyncMock(), send_message=AsyncMock(), send_modal=AsyncMock(), edit_message=AsyncMock(),
        ),
        followup=SimpleNamespace(send=AsyncMock(), edit_message=AsyncMock()),
    )


def parsed():
    return {"units": 2, "team_name": "Home", "legs": [{"selection": "Home ML", "odds": 150}], "image_url": "https://cdn/slip"}


def message(channel_id=None):
    return SimpleNamespace(
        id=8, author=SimpleNamespace(id=42, bot=False, mention="<@42>"), guild=object(),
        channel=SimpleNamespace(id=channel_id or module.CAPPER_CHANNEL_ID, send=AsyncMock()), content="2u",
        attachments=[SimpleNamespace(content_type="image/png", url="https://cdn/slip")],
    )


def test_manual_record_preserves_create_publish_link_confirm_order():
    cog = submission()
    events = []
    cog.official.create_play_record.side_effect = lambda **kwargs: events.append("create") or {"play_id": 7}
    cog.official.attach_message_id.side_effect = lambda *args: events.append("link")

    async def publish(*args):
        events.append("publish")
        return SimpleNamespace(id=101)

    async def confirm(*args):
        events.append("confirm")

    async def announce(*args):
        events.append("announce")

    cog.publish_play.side_effect = publish
    cog.confirm_recorded.side_effect = confirm
    cog.announce_play.side_effect = announce
    interaction = request()
    asyncio.run(cog.record_modal_play(interaction, 2, 1, [150], "Home", "Home ML", parsed()["legs"]))
    assert events == ["create", "publish", "link", "confirm", "announce"]
    assert cog.official.create_play_record.call_args.kwargs["discord_user_id"] == "42"
    assert cog.official.create_play_record.call_args.kwargs["tracking_scope"] == "capper"
    cog.publish_play.assert_awaited_once_with(interaction, {"play_id": 7}, ("CAPPER_CHANNEL_ID", module.CAPPER_CHANNEL_ID))
    cog.official.attach_message_id.assert_called_once_with(7, 101)


def test_shared_free_play_channel_rejects_high_manual_and_image_stakes(monkeypatch):
    monkeypatch.setattr(module, "FREE_PLAYS_CHANNEL_ID", module.CAPPER_CHANNEL_ID)
    cog = submission()
    interaction = request()

    asyncio.run(cog.record_modal_play(interaction, 2, 1, [150], "Home", "Home ML", parsed()["legs"]))
    assert "at most 1.5u" in interaction.followup.send.call_args.args[0]
    cog.official.create_play_record.assert_not_called()

    cog.official.get_play_for_message.return_value = None
    view = ConfirmImageView(cog, 42, parsed(), 8)
    asyncio.run(view.confirm.callback(interaction))
    assert "at most 1.5u" in interaction.followup.send.call_args.args[0]
    cog.official.create_play_record.assert_not_called()


def test_shared_free_play_channel_rejects_high_stake_before_collecting_legs(monkeypatch):
    monkeypatch.setattr(module, "FREE_PLAYS_CHANNEL_ID", module.CAPPER_CHANNEL_ID)
    cog = submission()
    interaction = request()
    modal = PlayModal(cog)
    modal.units._value = "2"
    modal.legs._value = "2"

    asyncio.run(modal.on_submit(interaction))

    assert "at most 1.5u" in interaction.response.send_message.call_args.args[0]
    cog.official.save_draft_leg.assert_not_called()


@pytest.mark.parametrize("failure", ["database", "validation", "publish"])
def test_manual_record_failure_does_not_claim_success(failure):
    cog = submission()
    if failure == "database":
        cog.official.create_play_record.side_effect = RuntimeError("database unavailable")
    elif failure == "validation":
        cog.official.create_play_record.return_value = {"error": "Invalid units"}
    else:
        cog.publish_play.side_effect = RuntimeError("channel unavailable")
    interaction = request()
    asyncio.run(cog.record_modal_play(interaction, 2, 1, [150], "", "", []))
    assert interaction.followup.send.call_args.kwargs["ephemeral"]
    cog.official.attach_message_id.assert_not_called()
    cog.confirm_recorded.assert_not_awaited()
    cog.announce_play.assert_not_awaited()


@pytest.mark.parametrize("deny", ["guild", "role", "channel"])
def test_play_command_preserves_permissions_and_channel(monkeypatch, deny):
    monkeypatch.setattr(module, "OFFICIAL_ROLE_IDS", {88})
    monkeypatch.setattr(module, "CAPPER_CHANNEL_ID", 777)
    cog = submission()
    interaction = request(roles=[88])
    if deny == "guild":
        interaction.guild = None
    elif deny == "role":
        interaction.user.roles = []
    else:
        interaction.channel_id = 888
    asyncio.run(cog.play_command.callback(cog, interaction))
    interaction.response.send_modal.assert_not_awaited()
    assert interaction.response.send_message.call_args.kwargs["ephemeral"]


def test_play_command_opens_cog_owned_modal(monkeypatch):
    monkeypatch.setattr(module, "OFFICIAL_ROLE_IDS", {88})
    monkeypatch.setattr(module, "CAPPER_CHANNEL_ID", 777)
    cog = submission()
    interaction = request(roles=[88])
    asyncio.run(cog.play_command.callback(cog, interaction))
    modal = interaction.response.send_modal.call_args.args[0]
    assert isinstance(modal, PlayModal) and modal.submission is cog


def test_allowlisted_user_can_post_without_operator_roles(monkeypatch):
    monkeypatch.setattr(module, "PLAY_POSTER_USER_IDS", {42})
    monkeypatch.setattr(module, "OFFICIAL_ROLE_IDS", {88})
    monkeypatch.setattr(module, "CAPPER_CHANNEL_ID", 777)
    cog = submission()
    cog.is_tracked_operator.return_value = False
    interaction = request(roles=[])
    asyncio.run(cog.play_command.callback(cog, interaction))
    assert isinstance(interaction.response.send_modal.call_args.args[0], PlayModal)


def test_allowlisted_user_can_start_image_play_intake(monkeypatch):
    monkeypatch.setattr(module, "PLAY_POSTER_USER_IDS", {42})
    cog = submission()
    cog.is_tracked_operator.return_value = False
    cog.images.extract_play.return_value = parsed()
    incoming = message()
    consumed = asyncio.run(cog.handle_message(incoming))
    assert not consumed
    cog.images.extract_play.assert_called_once()
    incoming.channel.send.assert_awaited_once()


@pytest.mark.parametrize("legs", [1, 3])
def test_manual_modal_saves_first_leg_and_continues_or_records(legs):
    cog = submission()
    cog.record_modal_play = AsyncMock()
    cog.official.get_draft_legs.return_value = [{"leg_number": 1, "selection": "Home", "odds": 150}]
    interaction = request()

    async def check():
        modal = PlayModal(cog)
        for name, value in {
            "units": "2", "legs": str(legs), "leg_one": "Home", "leg_one_odds": "+150", "team_name": "Home",
        }.items():
            getattr(modal, name)._value = value
        await modal.on_submit(interaction)

    asyncio.run(check())
    args = cog.official.save_draft_leg.call_args.args
    assert args[1:] == ("42", 2, legs, 1, "Home", 150, "Home")
    if legs == 1:
        cog.record_modal_play.assert_awaited_once()
        cog.official.clear_draft_legs.assert_called_once_with(args[0], "42")
    else:
        cog.record_modal_play.assert_not_awaited()
        view = interaction.followup.send.call_args.kwargs["view"]
        assert view.submission is cog and view.leg_number == 2
        cog.official.clear_draft_legs.assert_not_called()


def test_manual_modal_rejects_personal_stake_over_three_units():
    cog = submission()
    interaction = request()

    async def check():
        modal = PlayModal(cog)
        for name, value in {
            "units": "10", "legs": "1", "leg_one": "Home", "leg_one_odds": "+150", "team_name": "Home",
        }.items():
            getattr(modal, name)._value = value
        await modal.on_submit(interaction)

    asyncio.run(check())
    assert interaction.response.send_message.call_args.args == ("Personal capper plays cannot exceed 3 units.",)
    cog.official.save_draft_leg.assert_not_called()


def test_final_leg_records_from_database_draft_and_clears():
    cog = submission()
    cog.record_modal_play = AsyncMock()
    rows = [{"leg_number": 1, "selection": "Home", "odds": 150}, {"leg_number": 2, "selection": "Away", "odds": -110}]
    cog.official.get_draft_legs.return_value = rows
    interaction = request()

    async def check():
        modal = LegModal(cog, "draft", 2, 2, [150], "", 2, ["Home"])
        modal.leg_details._value, modal.leg_odds._value = "Away", "-110"
        await modal.on_submit(interaction)

    asyncio.run(check())
    assert cog.record_modal_play.call_args.args[3] == [150, -110]
    assert cog.record_modal_play.call_args.args[-1] is rows
    cog.official.clear_draft_legs.assert_called_once_with("draft", "42")


def test_image_intake_opens_review_without_recording(monkeypatch):
    monkeypatch.setattr(module, "CAPPER_CHANNEL_ID", 777)
    cog = submission()
    cog.images.extract_play.return_value = parsed()
    source = message()

    async def check():
        assert not await cog.handle_message(source)

    asyncio.run(check())
    view = source.channel.send.call_args.kwargs["view"]
    assert isinstance(view, AutoImageView)
    assert view.submission is cog and view.owner_id == 42 and view.source_message_id == 8
    cog.official.create_play_record.assert_not_called()
    cog.images.extract_play.assert_called_once_with("https://cdn/slip", "2u")


def test_free_forum_confirmation_credits_capper_and_uses_replacement_link(monkeypatch):
    monkeypatch.setattr(module, "FREE_PLAYS_CHANNEL_ID", 1582269786027597855)
    monkeypatch.setattr(module, "FREE_PLAY_STARTER_DELAYS", (0,))
    cog = submission()
    cog.images.extract_play.return_value = {**parsed(), "units": None}
    cog.official.get_play_for_message.return_value = None
    source = message()
    source.content = ""
    thread = Mock(spec=discord.Thread, id=source.id, parent_id=module.FREE_PLAYS_CHANNEL_ID, guild=SimpleNamespace(id=123))
    thread.name = "Home ML"
    cog.publish_play.return_value = SimpleNamespace(
        id=101, channel=SimpleNamespace(id=101), webhook_id=777, jump_url="https://discord.com/channels/@me/101/101",
    )
    source.delete = AsyncMock()
    source.channel = thread
    interaction = request()
    interaction.channel, interaction.channel_id = thread, thread.id
    interaction.message = SimpleNamespace(id=303, channel=thread, delete=AsyncMock())

    async def check():
        thread.fetch_message.return_value = source
        await asyncio.gather(cog.on_thread_create(thread), cog.handle_message(source))
        thread.send.assert_awaited_once()
        review = thread.send.call_args.kwargs["view"]
        await review.review_image.callback(interaction)
        modal = interaction.response.send_modal.call_args.args[0]
        modal.units._value = "2"
        await modal.on_submit(interaction)
        assert "1.5u" in interaction.response.send_message.call_args.args[0]
        modal.units._value = "1.5"
        await modal.on_submit(interaction)
        confirm = interaction.response.edit_message.call_args.kwargs["view"]
        await confirm.confirm.callback(interaction)

    asyncio.run(check())
    cog.images.extract_play.assert_called_once_with("https://cdn/slip", "Home ML")
    record = cog.official.create_play_record.call_args.kwargs
    assert record["tracking_scope"] == "capper" and record["free_play_thread_id"] == str(thread.id)
    assert record["discord_user_id"] == str(source.author.id)
    assert cog.publish_play.call_args.args[2] == ("FREE_PLAYS_CHANNEL_ID", thread.id)
    cog.official.attach_message_id.assert_not_called()
    assert cog.confirm_recorded.await_args.args[1]["free_play_url"] == "https://discord.com/channels/123/101/101"
    assert cog.confirm_recorded.await_args.args[1]["free_play_thread_id"] == "101"
    cog.confirm_recorded.assert_awaited_once_with(interaction, cog.official.create_play_record.return_value)
    cog.repost_play.assert_not_awaited()
    thread.fetch_message.assert_not_awaited()
    source.delete.assert_not_awaited()
    interaction.message.delete.assert_not_awaited()
    cog.staff_alert.assert_not_awaited()


def test_shared_free_play_waits_for_matching_preview_and_keeps_it_through_confirmation(monkeypatch):
    monkeypatch.setattr(module, "FREE_PLAYS_CHANNEL_ID", 303)
    cog = submission()
    source = message()
    url = "https://sportsbook.fanduel.com/addToBetslip?shareCode=abc123"
    proxy = "https://media.discordapp.net/external/preview/slip.png"
    source.content, source.attachments = "", []
    source.embeds = [discord.Embed.from_dict({
        "url": url, "image": {"url": "https://example.org/image", "proxy_url": proxy},
    })]
    source.channel = Mock(spec=discord.Thread, id=source.id, parent_id=303)
    source.channel.name = "0.75u"
    source.channel.fetch_message.return_value = SimpleNamespace(
        content=source.content, attachments=[], embeds=[discord.Embed.from_dict({
            "url": url, "image": {"url": "https://example.org/image", "proxy_url": proxy},
        })],
    )
    raw = BytesIO()
    Image.new("RGB", (20, 20)).save(raw, format="PNG")
    download = Mock(return_value=raw.getvalue())
    monkeypatch.setattr(shares, "download_artwork", download)
    cog.images.extract_play.return_value = parsed()
    cog.publish_play.return_value.channel = SimpleNamespace(id=101)
    interaction = request()
    interaction.channel, interaction.channel_id = source.channel, source.id

    async def check():
        await cog.handle_message(source)
        view = source.channel.send.await_args.kwargs["view"]
        await view.review_image.callback(interaction)
        cog.official.create_play_record.assert_not_called()
        await interaction.response.edit_message.await_args.kwargs["view"].confirm.callback(interaction)

    asyncio.run(check())
    download.assert_called_once_with(proxy)
    assert cog.images.extract_play.call_args.args[0].startswith("data:image/png;base64,")
    assert url not in cog.images.extract_play.call_args.args[1]
    assert cog.official.create_play_record.call_args.kwargs["units"] == 0.75
    published = cog.publish_play.await_args.args[1]
    assert published["sportsbook_share"].url == url
    assert published["shared_slip_image"].startswith(b"\x89PNG")
    cog.staff_alert.assert_not_awaited()


def test_link_only_free_play_keeps_intent_through_confirmation(monkeypatch):
    monkeypatch.setattr(module, "FREE_PLAYS_CHANNEL_ID", 303)
    cog = submission()
    source = message()
    source.content = "https://sports.nj.betmgm.com/en/sports?options=123-456-789"
    source.attachments, source.embeds = [], []
    source.channel = Mock(spec=discord.Thread, id=source.id, parent_id=303)
    source.channel.name = "0.75u"
    monkeypatch.setattr(module, "slip_image", AsyncMock(return_value=None))
    monkeypatch.setattr(module, "extract_shared_play", Mock(return_value=parsed()))
    cog.publish_play.return_value.channel = SimpleNamespace(id=101)
    interaction = request()
    interaction.channel, interaction.channel_id = source.channel, source.id

    async def check():
        await cog.handle_message(source)
        view = source.channel.send.await_args.kwargs["view"]
        await view.review_image.callback(interaction)
        await interaction.response.edit_message.await_args.kwargs["view"].confirm.callback(interaction)

    asyncio.run(check())
    published = cog.publish_play.await_args.args[1]
    assert published["link_only"] is True and published["shared_slip_image"] is None
    assert published["sportsbook_share"].book == "BetMGM"
    cog.staff_alert.assert_not_awaited()


def test_bot_created_free_play_credits_shared_author_and_stake(monkeypatch):
    monkeypatch.setattr(module, "FREE_PLAYS_CHANNEL_ID", 303)
    cog = submission()
    source = message()
    source.author = SimpleNamespace(id=1, bot=True)
    source.webhook_id = None
    source.channel = Mock(spec=discord.Thread, id=source.id, parent_id=303)
    source.channel.name = "0.75u Shared slip"
    cog.images.extract_play.return_value = parsed()
    author = SimpleNamespace(id=42, bot=False, mention="<@42>")
    asyncio.run(cog.handle_message(source, shared_author=author))
    view = source.channel.send.await_args.kwargs["view"]
    assert view.owner_id == 42
    assert view.parsed["units"] == 0.75
    assert view.parsed["shared_intake"] is True


def test_shared_free_play_binds_record_before_publication(monkeypatch):
    monkeypatch.setattr(module, "FREE_PLAYS_CHANNEL_ID", 303)
    events = []
    monkeypatch.setattr(
        module, "bind_shared_free_play",
        lambda thread_id, author_id, play_id: events.append(("bind", thread_id, author_id, play_id)) or True,
    )
    cog = submission()
    cog.official.create_play_record.return_value = {"play_id": 7}
    cog.publish_play.side_effect = lambda *args: events.append(("publish",)) or SimpleNamespace(
        id=101, channel=SimpleNamespace(id=101),
    )
    thread = Mock(spec=discord.Thread, id=8, parent_id=303)
    interaction = request()
    interaction.channel, interaction.channel_id = thread, 8
    view = module.ConfirmImageView(cog, 42, {**parsed(), "units": 1, "shared_intake": True}, 8)
    asyncio.run(view.confirm.callback(interaction))
    assert events == [("bind", 8, 42, 7), ("publish",)]


def test_shared_free_play_review_and_confirmation_stay_in_ballots(monkeypatch):
    monkeypatch.setattr(module, "FREE_PLAYS_CHANNEL_ID", 303)
    bind = Mock(return_value=True)
    monkeypatch.setattr(module, "bind_shared_free_play", bind)
    cog = submission()
    cog.images.extract_play.return_value = parsed()
    cog.publish_play.return_value.channel = SimpleNamespace(id=101)
    source = message()
    source.author = SimpleNamespace(id=1, bot=True)
    source.webhook_id = None
    source.channel = Mock(spec=discord.Thread, id=8, parent_id=303)
    source.channel.name = "0.75u Shared slip"
    ballot = Mock(spec=discord.Thread, id=500)
    author = SimpleNamespace(id=42, bot=False, mention="<@42>")
    interaction = request()
    interaction.channel, interaction.channel_id = ballot, 500
    interaction.message = SimpleNamespace(channel=ballot, edit=AsyncMock())

    async def check():
        await cog.handle_message(source, shared_author=author, review_channel=ballot)
        source.channel.send.assert_not_awaited()
        view = ballot.send.await_args.kwargs["view"]
        await view.review_image.callback(interaction)
        confirm = interaction.response.edit_message.await_args.kwargs["view"]
        await confirm.confirm.callback(interaction)

    asyncio.run(check())
    bind.assert_called_once_with(8, 42, 7)
    assert cog.official.create_play_record.call_args.kwargs["free_play_thread_id"] == "8"
    assert cog.publish_play.await_args.args[2] == ("FREE_PLAYS_CHANNEL_ID", 8)
    cog.confirm_recorded.assert_awaited_once()
    assert "https://discord.com/channels/123/101/101" in interaction.followup.send.await_args.args[0]
    assert interaction.message.edit.await_args.kwargs["view"] is None


def test_ballot_free_play_edit_enforces_free_stake_and_cancel_uses_target(monkeypatch):
    cancel = Mock(return_value=True)
    monkeypatch.setattr(module, "cancel_shared_slip", cancel)
    cog = submission()
    interaction = request()
    interaction.channel_id = 500
    interaction.message = SimpleNamespace(channel=SimpleNamespace(), edit=AsyncMock())
    data = {**parsed(), "units": 1, "shared_intake": True,
            "shared_free_thread_id": 8, "shared_review_channel_id": 500}
    modal = EditImageBetModal(cog, 42, data, 8, interaction.message)
    modal.units._value = "2"
    modal.team._value = "Home"
    modal.selections._value = "Home ML"
    modal.odds._value = "150"
    asyncio.run(modal.on_submit(interaction))
    assert "1.5u" in interaction.response.send_message.await_args.args[0]
    asyncio.run(ConfirmImageView(cog, 42, data, 8).cancel.callback(interaction))
    cancel.assert_called_once_with(8, 42)


def test_ballot_free_play_rejects_confirmation_from_another_channel():
    cog = submission()
    interaction = request()
    interaction.channel_id = 501
    data = {**parsed(), "units": 1, "shared_intake": True,
            "shared_free_thread_id": 8, "shared_review_channel_id": 500}
    asyncio.run(ConfirmImageView(cog, 42, data, 8).confirm.callback(interaction))
    assert "cannot be confirmed here" in interaction.followup.send.await_args.args[0]
    cog.official.create_play_record.assert_not_called()


@pytest.mark.parametrize("readable", [True, False])
def test_free_forum_thread_create_waits_for_late_starter(monkeypatch, readable):
    monkeypatch.setattr(module, "FREE_PLAYS_CHANNEL_ID", 303)
    monkeypatch.setattr(module, "FREE_PLAY_STARTER_DELAYS", (0, 0, 0))
    cog = submission()
    cog.images.extract_play.return_value = parsed()
    source = message()
    thread = Mock(spec=discord.Thread, id=source.id, parent_id=303, jump_url="https://discord.com/channels/1/8")
    thread.name = "2u"
    source.channel = thread
    late = discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), {"code": 10008, "message": "Unknown Message"})
    thread.fetch_message.side_effect = [late, source] if readable else [late] * 3

    asyncio.run(cog.on_thread_create(thread))

    assert thread.fetch_message.await_count == (2 if readable else 3)
    if readable:
        thread.send.assert_awaited_once()
        cog.staff_alert.assert_not_awaited()
    else:
        thread.send.assert_not_awaited()
        cog.staff_alert.assert_awaited_once()
        assert thread.jump_url in cog.staff_alert.await_args.args[1]


@pytest.mark.parametrize("case", ["reply", "other_forum", "unauthorized", "testing"])
def test_free_forum_ignores_non_submissions(monkeypatch, case):
    monkeypatch.setattr(module, "FREE_PLAYS_CHANNEL_ID", 303)
    cog = submission()
    source = message()
    source.channel = Mock(spec=discord.Thread, id=9 if case == "reply" else source.id,
                          parent_id=304 if case == "other_forum" else 303)
    cog.is_tracked_operator.return_value = case != "unauthorized"
    cog.get_testing.return_value = case == "testing"
    asyncio.run(cog.handle_message(source))
    cog.images.extract_play.assert_not_called()


def test_test_channel_consumes_message_without_recording(monkeypatch):
    monkeypatch.setattr(module, "TEST_CHANNEL_ID", 777)
    cog = submission()
    cog.get_testing.return_value = True
    cog.images.extract_play.return_value = parsed()
    source = message(777)
    assert asyncio.run(cog.handle_message(source))
    assert "Nothing will be recorded" in source.channel.send.call_args.args[0]
    cog.official.create_play_record.assert_not_called()


def test_test_channel_without_image_still_consumes_routing(monkeypatch):
    monkeypatch.setattr(module, "TEST_CHANNEL_ID", 777)
    cog = submission()
    cog.get_testing.return_value = True
    source = message(777)
    source.attachments = []
    assert asyncio.run(cog.handle_message(source))
    cog.images.extract_play.assert_not_called()


def test_other_channel_does_not_parse(monkeypatch):
    monkeypatch.setattr(module, "CAPPER_CHANNEL_ID", 888)
    cog = submission()
    assert not asyncio.run(cog.handle_message(message(777)))
    cog.images.extract_play.assert_not_called()


@pytest.mark.parametrize("reposted", [True, False])
def test_image_confirmation_tracks_exactly_one_published_card(reposted):
    cog = submission()
    cog.official.get_play_for_message.return_value = None
    repost = SimpleNamespace(id=202) if reposted else None
    cog.repost_play.return_value = repost
    interaction = request()
    source_message = SimpleNamespace(id=8, delete=AsyncMock())
    interaction.channel = SimpleNamespace(fetch_message=AsyncMock(return_value=source_message))
    interaction.message = SimpleNamespace(delete=AsyncMock())

    async def check():
        view = ConfirmImageView(cog, 42, parsed(), 8)
        await view.confirm.callback(interaction)
        assert view.is_finished()
        await view.confirm.callback(interaction)
        cog.official.create_play_record.assert_called_once()

    asyncio.run(check())
    cog.official.attach_message_id.assert_called_once_with(7, 202 if reposted else 101)
    cog.confirm_recorded.assert_awaited_once()
    interaction.message.delete.assert_awaited_once()
    if reposted:
        cog.announce_play.assert_not_awaited()
        cog.publish_play.assert_not_awaited()
        source_message.delete.assert_not_awaited()
    else:
        cog.publish_play.assert_awaited_once()
        assert cog.publish_play.call_args.args[1]["image_url"] == "https://cdn/slip"
        source_message.delete.assert_awaited_once()
        assert cog.announce_play.call_args.args[-1].id == 101


def test_image_confirmation_reports_source_image_cleanup_failure():
    cog = submission()
    cog.official.get_play_for_message.return_value = None
    cog.repost_play.return_value = None
    source_message = SimpleNamespace(
        id=8,
        delete=AsyncMock(side_effect=discord.Forbidden(
            SimpleNamespace(status=403, reason="Forbidden"), "Missing permissions",
        )),
    )
    interaction = request()
    interaction.channel = SimpleNamespace(fetch_message=AsyncMock(return_value=source_message))
    interaction.message = SimpleNamespace(delete=AsyncMock())

    asyncio.run(ConfirmImageView(cog, 42, parsed(), 8).confirm.callback(interaction))

    cog.publish_play.assert_awaited_once()
    cog.staff_alert.assert_awaited_once()
    assert "duplicate image" in cog.staff_alert.call_args.args[1]
    cog.official.attach_message_id.assert_called_once_with(7, 101)


def test_concurrent_image_confirmation_only_creates_once():
    cog = submission()
    interaction = request()

    async def check():
        view = ConfirmImageView(cog, 42, parsed())
        await asyncio.gather(view.confirm.callback(interaction), view.confirm.callback(request()))
        cog.official.create_play_record.assert_called_once()

    asyncio.run(check())


def test_image_confirmation_rejects_other_uploader():
    cog = submission()
    stranger = request(43)

    async def check():
        view = ConfirmImageView(cog, 42, parsed())
        assert not await view.interaction_check(stranger)
        assert await view.interaction_check(request())

    asyncio.run(check())
    assert stranger.response.send_message.call_args.kwargs["ephemeral"]
    cog.official.create_play_record.assert_not_called()


def test_image_review_bet_can_be_edited_before_recording():
    cog = submission()
    values = parsed()
    review_message = SimpleNamespace(id=303)
    interaction = request()

    async def check():
        view = ConfirmImageView(cog, 42, values, 8)
        await view.edit_bet.callback(interaction)
        modal = interaction.response.send_modal.call_args.args[0]
        assert isinstance(modal, EditImageBetModal)
        modal.units._value = "3"
        modal.team._value = "Away"
        modal.selections._value = "Away ML\nOver 2.5"
        modal.odds._value = "-110\n+120"
        interaction.message = review_message
        await modal.on_submit(interaction)

    interaction.message = review_message
    asyncio.run(check())
    assert values["units"] == 3
    assert values["team_name"] == "Away"
    assert values["legs"] == [
        {"selection": "Away ML", "odds": -110},
        {"selection": "Over 2.5", "odds": 120},
    ]
    updated_view = interaction.response.edit_message.call_args.kwargs["view"]
    assert isinstance(updated_view, ConfirmImageView)
    assert updated_view.parsed is values
    cog.official.create_play_record.assert_not_called()


def test_image_edit_rejects_mismatched_selection_and_odds_counts():
    cog = submission()
    interaction = request()

    async def check():
        modal = EditImageBetModal(cog, 42, parsed(), 8, SimpleNamespace(id=303))
        modal.units._value = "2"
        modal.team._value = "Home"
        modal.selections._value = "Home ML\nAway ML"
        modal.odds._value = "+150"
        await modal.on_submit(interaction)

    asyncio.run(check())
    assert "exactly one odds" in interaction.response.send_message.call_args.args[0]
    interaction.response.edit_message.assert_not_awaited()


def test_image_edit_rejects_personal_stake_over_three_units():
    cog = submission()
    interaction = request()
    modal = EditImageBetModal(cog, 42, parsed(), 8, SimpleNamespace(id=303))
    modal.units._value = "10"
    modal.team._value = "Home"
    modal.selections._value = "Home ML"
    modal.odds._value = "+150"

    asyncio.run(modal.on_submit(interaction))

    assert interaction.response.send_message.call_args.args == ("Personal capper plays cannot exceed 3 units.",)
    interaction.response.edit_message.assert_not_awaited()


def test_image_review_carries_owner_through_units_entry():
    cog = submission()
    values = parsed()
    values["units"] = None
    interaction = request()
    interaction.message = SimpleNamespace(id=303)

    async def check():
        view = AutoImageView(cog, 42, values, 8)
        await view.review_image.callback(interaction)
        modal = interaction.response.send_modal.call_args.args[0]
        assert isinstance(modal, AutoUnitsModal) and modal.submission is cog
        modal.units._value = "2"
        await modal.on_submit(interaction)
        confirmation = interaction.response.edit_message.call_args.kwargs["view"]
        assert confirmation.owner_id == 42 and confirmation.submission is cog

    asyncio.run(check())


def test_auto_units_modal_rejects_personal_stake_over_three_units():
    cog = submission()
    interaction = request()
    modal = AutoUnitsModal(cog, 42, parsed(), 8, SimpleNamespace(id=303))
    modal.units._value = "10"

    asyncio.run(modal.on_submit(interaction))

    assert interaction.response.send_message.call_args.args == ("Personal capper plays cannot exceed 3 units.",)
    interaction.response.edit_message.assert_not_awaited()


def test_bot_routes_submission_once_then_prefix_commands(monkeypatch):
    cog = submission()
    cog.handle_message = AsyncMock(return_value=False)
    monkeypatch.setattr(bot_module.bot, "get_cog", lambda name: cog)
    monkeypatch.setattr(bot_module.bot, "process_commands", AsyncMock())
    monkeypatch.setattr(bot_module, "member_bet_vault", None)
    source = message()
    asyncio.run(bot_module.on_message(source))
    cog.handle_message.assert_awaited_once_with(source)
    bot_module.bot.process_commands.assert_awaited_once_with(source)
    cog.handle_message.return_value = True
    bot_module.bot.process_commands.reset_mock()
    asyncio.run(bot_module.on_message(source))
    bot_module.bot.process_commands.assert_not_awaited()


def test_image_extraction_failure_notifies_and_alerts(monkeypatch):
    monkeypatch.setattr(module, "CAPPER_CHANNEL_ID", 777)
    cog = submission()
    cog.images.extract_play.side_effect = RuntimeError("provider response 503: {raw provider body}")
    source = message()
    source.jump_url = "https://discord/message"
    assert not asyncio.run(cog.handle_message(source))
    public = source.channel.send.call_args.args[0]
    assert "could not read" in public and "/play" in public
    # Raw provider text stays out of the public channel but reaches staff.
    assert "raw provider body" not in public
    assert "raw provider body" in cog.staff_alert.call_args.args[1]
    cog.official.create_play_record.assert_not_called()


def test_unreadable_slip_reason_is_shown_to_the_author(monkeypatch):
    monkeypatch.setattr(module, "CAPPER_CHANNEL_ID", 777)
    cog = submission()
    cog.images.extract_play.side_effect = module.BallotUnreadable("No odds are shown for the second leg.")
    source = message()
    source.jump_url = "https://discord/message"
    asyncio.run(cog.handle_message(source))
    assert "No odds are shown for the second leg." in source.channel.send.call_args.args[0]


def test_whole_entry_payout_slip_points_author_to_slip_reviews(monkeypatch):
    monkeypatch.setattr(module, "CAPPER_CHANNEL_ID", 777)
    monkeypatch.setattr(module, "CAPPER_BALLOT_CHANNEL_ID", 888)
    cog = submission()
    cog.images.extract_play.return_value = {
        "units": 1, "entry_payout": {"type": "fixed", "multiplier": "5", "american_odds": 400},
        "legs": [{"selection": "Pick one", "odds": None}, {"selection": "Pick two", "odds": None}],
    }
    source = message()
    source.jump_url = "https://discord/message"
    assert not asyncio.run(cog.handle_message(source))
    public = source.channel.send.call_args.args[0]
    assert "whole entry (5x)" in public and "<#888>" in public
    cog.official.create_play_record.assert_not_called()
