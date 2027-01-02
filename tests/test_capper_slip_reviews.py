import asyncio
import base64
import time
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call, create_autospec
from io import BytesIO
from PIL import Image

import pytest
import discord

import src.capper_slip_reviews as module
import src.forum_health as health
import src.services.sportsbook_share as shares
from src.capper_slip_reviews import CapperSlipReviews, SlipConfirmation, review_embed
from src.services.ballot_vote_service import approval_text, slip_rating, tail_rating
from src.services.slip_review_service import (
    confirmed_entry_payout, confirmed_legs, parse_cutoff, parse_event_start, response_choices, review_time,
)


def saved_row():
    now = datetime.now(timezone.utc)
    return {
        "message_id": "500", "state": "pending", "policy_version": "slip-v2",
        "review_message_id": "900", "eligible_voter_ids": ["42", "43", "44", "45", "46"],
        "cutoff_at": (now + timedelta(minutes=5)).isoformat(),
        "event_starts_at": (now + timedelta(minutes=10)).isoformat(),
        "reminder_sent": False, "response_states": {"42": {"yes": True}, "43": {"yes": True}},
        "review": {
            "author_id": "42", "slip_base64": "c2xpcA==", "source_text": "",
            "source_edited_at": None, "attachment_ids": ["700"],
            "parsed": {"units": 1.0, "legs": [{"selection": "Wolves ML", "odds": 100}]},
        },
    }


def test_review_embed_warns_when_payout_needs_confirmation():
    row = saved_row()
    row["policy_version"] = "slip-v3"
    row["review"]["parsed"]["entry_payout"] = {"type": "unclear"}

    fields = {field.name: field.value for field in review_embed(row).fields}

    assert "fixed whole-entry multiplier" in fields["Payout needs confirmation"]
    assert "Flex or tiered" in fields["Payout needs confirmation"]


def test_missing_original_image_is_not_treated_as_an_intentional_link_only_review():
    review = saved_row()["review"]
    review.update(slip_base64="", shared_slip=True, sportsbook_share_url="https://example.com/share")
    with pytest.raises(ValueError, match="evidence is missing"):
        module.review_slip_image(review)


def make_cog(monkeypatch):
    monkeypatch.setattr(module, "GUILD_ID", 123)
    monkeypatch.setattr(module, "CONFIRMATION_CHANNEL_ID", 200)
    monkeypatch.setattr(module, "FREE_PLAYS_CHANNEL_ID", 300)
    monkeypatch.setattr(module, "routed_ballot_entry", lambda _: None)
    monkeypatch.setattr(health, "GUILD_ID", 123)
    channel = SimpleNamespace(
        id=module.CAPPER_BALLOT_CHANNEL_ID, guild=SimpleNamespace(id=123),
        fetch_message=AsyncMock(), send=AsyncMock(), purge=AsyncMock(),
    )
    prompt = SimpleNamespace(id=900, jump_url="https://discord.com/channels/123/100/900",
                             edit=AsyncMock(), add_reaction=AsyncMock(), clear_reactions=AsyncMock())
    channel.fetch_message.return_value = prompt
    store = Mock(get=Mock(return_value=saved_row()), finalize=Mock(return_value=None),
                 pending=Mock(return_value=[]), interrupted=Mock(return_value=[]),
                 find=Mock(return_value=None), known_ids=Mock(return_value=set()), invalid_ids=Mock(return_value=[]),
                 claim_personal_free_play=Mock(return_value=False),
                 claim_personal_free_play_units_request=Mock(return_value=False),
                 complete_personal_free_play_units_request=Mock(return_value=False),
                 claim_personal_free_play_units_prompt_reissue=Mock(return_value=False),
                 complete_personal_free_play_units_prompt_reissue=Mock(return_value=False),
                 personal_free_play_units_prompt_reissues=Mock(return_value=[]),
                 mark_review_deleted=Mock(return_value=False),
                 delete_failed_review=Mock(return_value=True),
                 claim_personal_free_play_units=Mock(return_value=False),
                 complete_personal_free_play=Mock(return_value=False))
    author = SimpleNamespace(
        id=42, display_name="Ace", display_avatar=SimpleNamespace(url="https://example.com/avatar.png"),
    )
    guild = SimpleNamespace(id=123, get_member=Mock(return_value=author), fetch_member=AsyncMock(return_value=author))
    official = Mock()
    official.create_play_record.return_value = {
        "play_id": 7, "tracking_scope": "capper", "units": 1.0, "legs": 1, "odds": 100,
        "to_win": 1.0, "stars": None, "summary": "1u • 1-leg • +100",
        "play_text": "Leg 1: Wolves ML (+100)", "leg_records": [{"selection": "Wolves ML", "odds": 100}],
    }
    published = SimpleNamespace(id=1000, jump_url="https://discord.com/channels/123/200/1000")
    cog = CapperSlipReviews(
        Mock(user=SimpleNamespace(id=1), is_ready=Mock(return_value=True),
             get_guild=Mock(return_value=guild)), store=store,
        official=official, resolve_channel=AsyncMock(return_value=channel), is_tracked_operator=Mock(return_value=True),
        staff_alert=AsyncMock(), get_testing=Mock(return_value=False),
        tracked_operators=AsyncMock(return_value={42, 43, 44, 45, 46}), images=Mock(),
        request_insight=AsyncMock(return_value=True),
        publish_free_play=AsyncMock(return_value=published),
    )
    cog.needs_reconciliation = False
    cog.notice_thread_id = 400
    cog.submission_notice_ready = True
    cog.valid_source = AsyncMock(return_value=True)
    cog.has_submission_acknowledgement = AsyncMock(return_value=True)
    cog.publisher.publish_approved = AsyncMock(return_value={"play_id": 7})
    return cog, channel, prompt


@pytest.mark.parametrize(("shared", "link_only"), [(False, False), (True, False), (True, True)])
def test_free_forum_opt_in_completes_with_claimed_parent_not_new_thread(monkeypatch, shared, link_only):
    monkeypatch.setattr("src.play_presentation.UNABATED_API_KEY", "test-only")
    cog, channel, _ = make_cog(monkeypatch)
    row = saved_row()
    link = "https://sportsbook.fanduel.com/addToBetslip?shareCode=abc123"
    if shared:
        row["review"].update(shared_slip=True, source_text=link)
    if link_only:
        row["review"].update(slip_base64="", link_only=True, sportsbook_share_url=link)
    row.update(policy_version="slip-v3", state="rejected", decision={"outcome": "rejected"})
    cog.store.get.return_value = row
    cog.store.complete_personal_free_play.return_value = True
    cog.channel = AsyncMock(return_value=channel)
    cog.publish_free_play.return_value.channel = SimpleNamespace(id=1000)
    request = SimpleNamespace(guild_id=123, guild=cog.bot.get_guild(123), channel_id=channel.id,
                              user=SimpleNamespace(id=42))
    asyncio.run(cog.submit_v3_free_play(request, 500, "1"))
    cog.store.complete_personal_free_play.assert_called_once_with(500, 300, 1000, 7)
    published = cog.publish_free_play.await_args.args[2]
    if shared:
        assert published["sportsbook_share"].url == link
        assert published["link_only"] is link_only
        assert (cog.publish_free_play.await_args.args[3] is None) is link_only
        cog.bot.dispatch.assert_called_once_with(
            "sportsbook_lookup", cog.publish_free_play.return_value, 7,
            published["leg_records"], row["event_starts_at"], link,
        )
    else:
        cog.bot.dispatch.assert_called_once_with(
            "sportsbook_lookup", cog.publish_free_play.return_value, 7, published["leg_records"], row["event_starts_at"],
        )


@pytest.mark.parametrize("size", range(2, 9))
def test_all_support_thresholds(size):
    for yes in range(size + 1):
        for no in range(size - yes + 1):
            units = min(yes - 1, 3)
            assert slip_rating(yes, no, size) == ((units + 2, units) if yes >= 2 and yes > no else None)


@pytest.mark.parametrize("counts", [(1, 0, 1), (-1, 0, 5), (2, -1, 5), (3, 3, 5)])
def test_invalid_counts_raise(counts):
    with pytest.raises(ValueError):
        slip_rating(*counts)


@pytest.mark.parametrize("size", range(2, 9))
def test_tail_thresholds_cap_units_and_parlays(size):
    for tails in range(size + 1):
        units = min(tails, 3)
        assert tail_rating(tails, size, 1) == ((units + 2, units) if tails >= 2 else None)
        assert tail_rating(tails, size, 2) == ((3, 1) if tails >= 2 else None)
        assert tail_rating(tails, size, 3) is None


@pytest.mark.parametrize("args", [(1, 1, 1), (-1, 5, 1), (6, 5, 1), (2, 5, 0)])
def test_invalid_tail_counts_raise(args):
    with pytest.raises(ValueError):
        tail_rating(*args)


def test_cutoff_requires_timezone_and_converts_to_utc():
    assert review_time("2026-10-22T19:00-04:00").isoformat() == "2026-10-22T23:00:00+00:00"
    with pytest.raises(ValueError, match="timezone"):
        review_time("2026-10-22T19:00")
    with pytest.raises(ValueError, match="Use YYYY"):
        review_time("tonight")


@pytest.mark.parametrize("fraction", ["2", "21", "219", "2196", "21968", "219680"])
@pytest.mark.parametrize("offset", ["Z", "+00:00", "-04:00"])
def test_review_time_normalizes_postgres_fractions_for_python310(monkeypatch, fraction, offset):
    import src.datetime_utils as datetime_utils

    def python310_fromisoformat(value):
        assert value == f"2026-10-29T04:49:59.{fraction.ljust(6, '0')}{'+00:00' if offset == 'Z' else offset}"
        return datetime.fromisoformat(value)

    parser = Mock(wraps=datetime)
    parser.fromisoformat.side_effect = python310_fromisoformat
    monkeypatch.setattr(datetime_utils, "datetime", parser)
    value = f"2026-10-29T04:49:59.{fraction}{offset}"
    assert review_time(value) == datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
    parser.fromisoformat.assert_called_once()


def test_confirmed_legs_preserve_only_matching_metadata():
    previous = [{"selection": "Wolves ML", "odds": 100, "home_name": "Minnesota"}]
    assert confirmed_legs("Wolves ML | +100", previous) == previous
    assert confirmed_legs("Wolves ML | -120", previous) == [{**previous[0], "odds": -120}]
    assert confirmed_legs("Other ML | -110", previous) == [{"selection": "Other ML", "odds": -110}]
    for text in ["", "Wolves ML", "Wolves ML | nope", "Wolves ML | 0"]:
        with pytest.raises(ValueError):
            confirmed_legs(text, previous)


def test_confirmed_legs_allow_blank_odds_only_for_entry_payout_confirmation():
    assert confirmed_legs("Wolves ML | ", [], allow_missing_odds=True) == [
        {"selection": "Wolves ML", "odds": None},
    ]
    with pytest.raises(ValueError, match="valid odds"):
        confirmed_legs("Wolves ML | ", [])


def test_confirmed_entry_payout_requires_fixed_total_return_and_no_per_leg_odds():
    parsed = {"entry_payout": {"type": "fixed"}}
    legs = [{"selection": "A", "odds": None}, {"selection": "B", "odds": None}]
    assert confirmed_entry_payout("3X", parsed, legs) == {
        "type": "fixed", "multiplier": "3", "american_odds": 200,
    }
    with pytest.raises(ValueError, match="Flex and tiered"):
        confirmed_entry_payout("3x", {"entry_payout": {"type": "variable"}}, legs)
    with pytest.raises(ValueError, match="not both"):
        confirmed_entry_payout("3x", {}, [{"selection": "A", "odds": -110}])
    with pytest.raises(ValueError, match="Enter odds for every leg"):
        confirmed_entry_payout("", {}, legs)


def test_conflicts_are_unresolved_and_missing_never_means_no():
    row = saved_row()
    row["response_states"]["43"] = {"yes": True, "no": True}
    row["response_states"]["44"] = {"pass": True}
    assert response_choices(row) == {"42": "yes", "44": "pass"}
    fields = {field.name: field.value for field in review_embed(row).fields}
    assert fields["Live responses"] == "1 tailed (author included) | 4 have not tailed"
    assert fields["Provisional result"] == "Does not currently qualify - personal only"


def test_approval_distinguishes_respondent_and_team_unanimity():
    approval = {"policy_version": "slip-v1", "roster_size": 5, "counts": {"yes": 3, "no": 0, "pass": 0}}
    assert approval_text(approval, 2) == (
        "3 supported | 0 opposed | 0 passed | 2 did not respond | Official stake: 2u | Unanimous among respondents"
    )
    approval["counts"]["yes"] = 5
    assert approval_text(approval, 3).endswith("Unanimous team approval")
    approval["counts"] = {"yes": 3, "no": 0, "pass": 2}
    assert "Unanimous" not in approval_text(approval, 2)


def test_tail_approval_text_reports_tails_and_unanimity():
    approval = {"policy_version": "slip-v2", "roster_size": 5, "counts": {"yes": 2}}
    assert approval_text(approval, 2) == (
        "2 of 5 cappers tailed (author included) | 3 did not tail | Official stake: 2u"
    )
    approval["counts"]["yes"] = 5
    assert approval_text(approval, 3).endswith("Every capper tailed")


def test_author_modal_collects_stake_and_fixed_entry_payout(monkeypatch):
    async def check():
        cog, _, _ = make_cog(monkeypatch)
        modal = SlipConfirmation(cog, saved_row())
        assert modal.start.default == ""
        assert modal.start.required and modal.units.required and not modal.entry_payout.required
    asyncio.run(check())


def test_friendly_times():
    now = datetime(2026, 10, 22, 14, 0, tzinfo=timezone.utc)  # 10:00 AM ET
    start = parse_event_start("tonight 7:30 pm", now)
    assert start.isoformat() == "2026-10-22T23:30:00+00:00"
    assert parse_event_start("7pm", now).isoformat() == "2026-10-22T23:00:00+00:00"
    assert parse_event_start("9am", now).isoformat() == "2026-10-23T13:00:00+00:00"
    assert parse_event_start("Oct 24 1pm", now).isoformat() == "2026-10-24T17:00:00+00:00"
    assert parse_event_start("10/24 8:15 PM CT", now).isoformat() == "2026-10-25T01:15:00+00:00"
    assert parse_event_start("2026-10-22T19:00-04:00", now) == start - timedelta(minutes=30)
    assert parse_cutoff("", start, now) == start - timedelta(minutes=10)
    assert parse_cutoff("30 min before", start, now) == start - timedelta(minutes=30)
    assert parse_cutoff("1 hour", start, now) == start - timedelta(hours=1)
    assert parse_cutoff("6:45 PM", start, now).isoformat() == "2026-10-22T22:45:00+00:00"
    for bad in ["", "7", "soon"]:
        with pytest.raises(ValueError):
            parse_event_start(bad, now)


def test_confirm_opens_objective_review_without_a_vote_or_cutoff(monkeypatch):
    async def check():
        cog, channel, prompt = make_cog(monkeypatch)
        row = saved_row()
        row["policy_version"] = "slip-v3"
        row["cutoff_at"] = None
        row["event_starts_at"] = None
        updated = deepcopy(row)
        updated["event_starts_at"] = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        cog.store.get.side_effect = [row, updated]
        cog.evaluate = AsyncMock()
        interaction = SimpleNamespace(
            user=SimpleNamespace(id=42), guild_id=123, channel_id=module.CAPPER_BALLOT_CHANNEL_ID,
            followup=SimpleNamespace(send=AsyncMock()),
        )
        now = datetime.now(timezone.utc)
        start = now + timedelta(hours=1)
        await cog.confirm(interaction, 500, "Wolves ML | +100", start.isoformat(), "1.75", "")
        args = cog.store.open_v3.call_args.args
        assert args[:3] == (500, 42, {42, 43, 44, 45, 46})
        assert args[-1] == start
        assert args[3]["units"] == 1.75
        prompt.clear_reactions.assert_not_awaited()
        prompt.add_reaction.assert_not_awaited()
        channel.send.assert_awaited_once()
        assert "Author-selected stake: 1.75u" in channel.send.call_args.args[0]
        cog.evaluate.assert_awaited_once()
    asyncio.run(check())


def test_shared_inbox_confirmation_opens_the_same_review(monkeypatch):
    async def check():
        cog, channel, prompt = make_cog(monkeypatch)
        row = saved_row()
        row["policy_version"] = "slip-v3"
        row["cutoff_at"] = None
        row["event_starts_at"] = None
        row["review"]["source_channel_id"] = "500"
        updated = deepcopy(row)
        updated["event_starts_at"] = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        cog.store.get.side_effect = [row, updated]
        cog.evaluate = AsyncMock()
        monkeypatch.setattr(
            module, "shared_entry",
            lambda _: {"kind": "official", "thread_id": "100", "author_id": "42"},
        )
        interaction = SimpleNamespace(
            user=SimpleNamespace(id=42), guild_id=123, channel_id=100,
            followup=SimpleNamespace(send=AsyncMock()),
        )
        start = datetime.now(timezone.utc) + timedelta(hours=1)

        await cog.confirm(
            interaction, 500, "Wolves ML | +100", start.isoformat(), "1.75", "",
            shared_inbox_channel_id=100,
        )

        cog.store.open_v3.assert_called_once()
        assert cog.store.open_v3.call_args.args[3]["units"] == 1.75
        channel.send.assert_awaited_once()
        cog.evaluate.assert_awaited_once()
    asyncio.run(check())


def test_objective_review_rejection_never_auto_publishes_a_free_play(monkeypatch):
    cog, channel, prompt = make_cog(monkeypatch)
    row = saved_row()
    row.update(
        policy_version="slip-v3",
        event_starts_at=(datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat(),
        decision={"lead_id": "43"},
    )
    rejected = deepcopy(row)
    rejected.update(
        state="rejected",
        decision={
            "outcome": "rejected", "free_play_eligible": True,
            "eligibility_reason": "Three-leg parlays must have combined odds below +500.",
        },
    )
    cog.store.get.return_value = rejected
    cog.store.finalize_v3.return_value = rejected["decision"]

    asyncio.run(cog.evaluate_v3(channel, row))

    cog.publish_free_play.assert_not_awaited()
    assert prompt.edit.call_args.kwargs["embed"].title == "Not an official pick"
    controls = prompt.edit.call_args.kwargs["view"].children
    assert any(item.custom_id == "pm:sr:500:freeplay" for item in controls)


def test_objective_approval_button_records_only_explicit_peer_approval(monkeypatch):
    async def check():
        cog, _, _ = make_cog(monkeypatch)
        row = saved_row()
        row.update(policy_version="slip-v3", decision={"approval_required": True})
        interaction = SimpleNamespace(
            data={"custom_id": "pm:sr:500:approve"},
            guild_id=123, user=SimpleNamespace(id=43, bot=False),
            channel_id=module.CAPPER_BALLOT_CHANNEL_ID,
            message=SimpleNamespace(id=900),
            response=SimpleNamespace(defer=AsyncMock(), is_done=Mock(return_value=True)),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        cog.store.get.return_value = row
        cog.store.approve_v3.return_value = "saved"
        cog.evaluate_v3 = AsyncMock()

        await cog.on_interaction(interaction)

        cog.store.approve_v3.assert_called_once_with(500, 43)
        cog.evaluate_v3.assert_awaited_once()
        interaction.followup.send.assert_awaited_once_with("Your approval was recorded.", ephemeral=True)
    asyncio.run(check())


@pytest.mark.parametrize("kind", ["past", "wrong-author", "changed-source", "roster"])
def test_invalid_confirmation_does_not_open(monkeypatch, kind):
    async def check():
        cog, _, _ = make_cog(monkeypatch)
        row = saved_row()
        row["policy_version"] = "slip-v3"
        row["cutoff_at"] = None
        row["event_starts_at"] = None
        cog.store.get.return_value = row
        interaction = SimpleNamespace(
            user=SimpleNamespace(id=43 if kind == "wrong-author" else 42),
            guild_id=123, channel_id=module.CAPPER_BALLOT_CHANNEL_ID,
        )
        now = datetime.now(timezone.utc)
        start = now + timedelta(minutes=20)
        if kind == "past":
            start = now - timedelta(seconds=1)
        elif kind == "changed-source":
            cog.valid_source.return_value = False
        elif kind == "roster":
            cog.publisher.tracked_operators.return_value = None
        with pytest.raises(ValueError):
            await cog.confirm(interaction, 500, "Wolves ML | +100", start.isoformat(), "1", "")
        cog.store.open_v3.assert_not_called()
    asyncio.run(check())


def test_threshold_crossing_alone_does_not_publish(monkeypatch):
    cog, channel, prompt = make_cog(monkeypatch)
    asyncio.run(cog.evaluate(channel, saved_row()))
    cog.publisher.publish_approved.assert_not_awaited()
    assert "projected 2u" in str(prompt.edit.call_args.kwargs["embed"].to_dict())


def test_parlay_projection_is_capped_at_one_unit():
    row = saved_row()
    row["review"]["parsed"]["legs"].append({"selection": "Heat ML", "odds": -110})
    fields = {field.name: field.value for field in review_embed(row).fields}
    assert "projected 1u" in fields["Provisional result"]


def test_approved_review_uses_saved_original_and_existing_publisher(monkeypatch):
    cog, channel, prompt = make_cog(monkeypatch)
    row = saved_row()
    decision = {
        "outcome": "processing", "policy_version": "slip-v1", "yes": 2,
        "roster_size": 5, "counts": {"yes": 2, "no": 0, "pass": 0}, "units": 1, "stars": 3,
    }
    cog.store.finalize.return_value = decision
    asyncio.run(cog.evaluate(channel, row))
    args = cog.publisher.publish_approved.call_args
    assert args.args[1:] == (row["review"]["parsed"], decision)
    assert args.kwargs["slip"] == b"slip"
    cog.request_insight.assert_awaited_once_with(7)
    assert prompt.edit.call_args.kwargs["embed"].title == "Review closed - official pick published"


def test_justification_request_failure_does_not_fail_or_republish_official_pick(monkeypatch):
    cog, channel, prompt = make_cog(monkeypatch)
    cog.store.finalize.return_value = {
        "outcome": "processing", "policy_version": "slip-v1", "yes": 2,
        "roster_size": 5, "counts": {"yes": 2, "no": 0, "pass": 0}, "units": 1, "stars": 3,
    }
    cog.request_insight.side_effect = RuntimeError("team-discussion unavailable")
    asyncio.run(cog.evaluate(channel, saved_row()))
    cog.publisher.publish_approved.assert_awaited_once()
    cog.store.fail.assert_not_called()
    cog.publisher.staff_alert.assert_awaited_once()
    assert "Do not republish" in cog.publisher.staff_alert.call_args.args[1]
    assert prompt.edit.call_args.kwargs["embed"].title == "Review closed - official pick published"


@pytest.mark.parametrize("outcome", ["rejected", "expired"])
def test_unqualified_or_expired_review_publishes_personal_free_play(monkeypatch, outcome):
    cog, channel, prompt = make_cog(monkeypatch)
    thread = review_thread()
    thread.fetch_message.return_value = prompt
    channel = thread
    terminal_row = saved_row()
    if outcome == "rejected":
        terminal_row.update(state="rejected", votes={"yes": 1, "no": 1, "pass": 0})
    else:
        terminal_row.update(
            state="failed",
            error="Event already started; no late official publication is permitted.",
        )
    cog.store.get.return_value = terminal_row
    cog.store.claim_personal_free_play.return_value = True
    cog.store.complete_personal_free_play.return_value = True
    events = []

    async def save_record(*_):
        events.append("archive")

    async def delete_thread(**_):
        events.append("delete")

    cog.records = Mock(
        save=AsyncMock(side_effect=save_record),
        store=SimpleNamespace(source_deleted=lambda _: events.append("mark-deleted")),
    )
    thread.delete.side_effect = delete_thread
    cog.store.finalize.return_value = {
        "outcome": outcome, "counts": {"yes": 1, "no": 1, "pass": 0}, "roster_size": 5,
    }
    asyncio.run(cog.evaluate(channel, saved_row()))
    cog.publisher.publish_approved.assert_not_awaited()
    cog.request_insight.assert_not_awaited()
    assert prompt.edit.call_args.kwargs["view"] is None
    cog.publish_free_play.assert_awaited_once()
    assert cog.publisher.official.create_play_record.call_args.kwargs["tracking_scope"] == "capper"
    assert cog.publisher.official.create_play_record.call_args.kwargs["ballot_message_id"] == "500"
    cog.store.complete_personal_free_play.assert_called_once_with(500, module.FREE_PLAYS_CHANNEL_ID, 1000, 7)
    if outcome == "expired":
        assert prompt.edit.call_args.kwargs["embed"].title == "Review closed - personal Free Play only"
        cog.store.fail.assert_not_called()
        cog.records.save.assert_not_awaited()
        thread.delete.assert_not_awaited()
        cog.publisher.staff_alert.assert_not_awaited()
    else:
        cog.records.save.assert_awaited_once_with(thread, cog.store.get.return_value)
        assert events == ["archive", "delete", "mark-deleted"]


def test_qualified_review_over_team_limit_posts_at_capped_units(monkeypatch):
    cog, _, prompt = make_cog(monkeypatch)
    thread = review_thread()
    thread.fetch_message.return_value = prompt
    terminal_row = saved_row()
    terminal_row["state"] = "rejected"
    terminal_row["review"]["parsed"]["units"] = 3
    cog.store.get.return_value = terminal_row
    cog.store.claim_personal_free_play.return_value = True
    cog.store.complete_personal_free_play.return_value = True
    cog.store.finalize.return_value = {
        "outcome": "rejected", "team_daily_limit": True,
        "counts": {"yes": 3}, "roster_size": 5, "units": 3,
    }
    cog.records = Mock(
        save=AsyncMock(), store=SimpleNamespace(source_deleted=Mock()),
    )

    asyncio.run(cog.evaluate(thread, saved_row()))

    cog.publisher.publish_approved.assert_not_awaited()
    assert cog.publisher.official.create_play_record.call_args.kwargs["units"] == 1
    assert cog.publisher.official.create_play_record.call_args.kwargs["tracking_scope"] == "capper"
    assert "daily team limit reached" in prompt.edit.call_args.kwargs["embed"].title
    cog.publish_free_play.assert_awaited_once()


@pytest.mark.parametrize(("stake", "published"), [(0.5, 0.5), (1, 1), (2, 1), (3, 1)])
def test_fallback_free_play_publishes_capped_stake(monkeypatch, stake, published):
    cog, _, _ = make_cog(monkeypatch)
    row = saved_row()
    row.update(state="failed", error="saved review unavailable")
    row["review"]["parsed"]["units"] = stake
    cog.store.claim_personal_free_play.return_value = True
    cog.store.complete_personal_free_play.return_value = True

    asyncio.run(cog.post_or_request_personal_free_play(row, "review failed"))

    assert cog.publisher.official.create_play_record.call_args.kwargs["units"] == published
    assert row["review"]["parsed"]["units"] == stake


def test_fallback_parlay_with_oversized_stake_posts_at_one_unit(monkeypatch):
    cog, _, _ = make_cog(monkeypatch)
    row = saved_row()
    row.update(state="failed", error="saved review unavailable")
    row["review"]["parsed"]["units"] = 2
    row["review"]["parsed"]["legs"].append({"selection": "Second leg", "odds": -110})
    cog.store.claim_personal_free_play.return_value = True
    cog.store.complete_personal_free_play.return_value = True

    asyncio.run(cog.post_or_request_personal_free_play(row, "review failed"))

    assert cog.publisher.official.create_play_record.call_args.kwargs["units"] == 1
    cog.store.claim_personal_free_play_units_request.assert_not_called()


def test_technical_failure_posts_personal_free_play_once(monkeypatch):
    async def check():
        cog, _, _ = make_cog(monkeypatch)
        row = saved_row()
        row.update(state="failed", error="saved capper review thread is unavailable")
        cog.store.get.return_value = row
        cog.store.fail.side_effect = lambda *_: None
        cog.store.claim_personal_free_play.return_value = True
        cog.store.complete_personal_free_play.return_value = True

        await cog.fail(500, "saved capper review thread is unavailable")

        cog.store.claim_personal_free_play.assert_called_once_with(
            500, module.FREE_PLAYS_CHANNEL_ID, "saved capper review thread is unavailable",
        )
        cog.publisher.publish_approved.assert_not_awaited()
        assert cog.publisher.official.create_play_record.call_args.kwargs["tracking_scope"] == "capper"
        cog.publish_free_play.assert_awaited_once_with(
            cog.bot.get_guild.return_value, cog.bot.get_guild.return_value.get_member.return_value,
            cog.publisher.official.create_play_record.return_value, b"slip",
        )
        cog.store.complete_personal_free_play.assert_called_once_with(
            500, module.FREE_PLAYS_CHANNEL_ID, 1000, 7,
        )
        assert "regular capper Free Play" in cog.publisher.staff_alert.call_args.args[1]
    asyncio.run(check())


def test_claimed_free_play_fallback_is_not_sent_again(monkeypatch):
    async def check():
        cog, _, _ = make_cog(monkeypatch)
        row = saved_row()
        row.update(state="failed", error="saved capper review thread is unavailable")
        row["review"]["personal_free_play"] = {"state": "sending"}
        cog.store.get.return_value = row
        cog.store.claim_personal_free_play.return_value = False

        await cog.fail(500, "saved capper review thread is unavailable")

        cog.store.claim_personal_free_play.assert_not_called()
        cog.publish_free_play.assert_not_awaited()
        cog.store.complete_personal_free_play.assert_not_called()
        assert "sending" in cog.publisher.staff_alert.call_args.args[1]
    asyncio.run(check())


@pytest.mark.parametrize("units", [None, "", 0, -1, 4, "nan", "invalid"])
def test_technical_failure_without_valid_capper_units_posts_at_one_unit(monkeypatch, units):
    async def check():
        cog, channel, _ = make_cog(monkeypatch)
        channel.id = module.CONFIRMATION_CHANNEL_ID
        row = saved_row()
        row.update(state="failed", error="saved capper review thread is unavailable")
        row["review"]["parsed"]["units"] = units
        cog.store.get.return_value = row
        cog.store.fail.side_effect = lambda *_: None
        cog.store.claim_personal_free_play.return_value = True
        cog.store.complete_personal_free_play.return_value = True

        await cog.fail(500, "saved capper review thread is unavailable")

        cog.store.claim_personal_free_play.assert_called_once()
        cog.store.claim_personal_free_play_units_request.assert_not_called()
        assert cog.publisher.official.create_play_record.call_args.kwargs["units"] == 1
        cog.publish_free_play.assert_awaited_once()
        channel.send.assert_not_awaited()
    asyncio.run(check())


@pytest.mark.parametrize("outcome", ["rejected", "expired"])
def test_unqualified_review_without_units_posts_without_prompt(monkeypatch, outcome):
    cog, _, prompt = make_cog(monkeypatch)
    thread = review_thread()
    thread.fetch_message.return_value = prompt
    row = saved_row()
    row["review"]["parsed"]["units"] = None
    if outcome == "rejected":
        row["state"] = "rejected"
    else:
        row.update(state="failed", error="Event already started; no late official publication is permitted.")
    cog.store.get.return_value = row
    cog.store.claim_personal_free_play.return_value = True
    cog.store.complete_personal_free_play.return_value = True
    cog.store.finalize.return_value = {"outcome": outcome, "counts": {"yes": 1}, "roster_size": 5}
    cog.records = Mock(save=AsyncMock(), store=SimpleNamespace(source_deleted=Mock()))

    asyncio.run(cog.evaluate(thread, saved_row()))

    assert cog.publisher.official.create_play_record.call_args.kwargs["units"] == 1
    cog.publish_free_play.assert_awaited_once()
    cog.store.claim_personal_free_play_units_request.assert_not_called()


def test_waiting_unit_prompt_is_published_automatically(monkeypatch):
    cog, channel, prompt = make_cog(monkeypatch)
    channel.id = module.CONFIRMATION_CHANNEL_ID
    row = saved_row()
    row["state"] = "failed"
    row["review"]["parsed"]["units"] = 1
    row["review"]["personal_free_play"] = {
        "state": "sending", "prompt_channel_id": "200", "prompt_message_id": "900",
    }
    cog.store.get.return_value = row
    cog.store.awaiting_personal_free_play_units.return_value = [{
        "message_id": "500", "prompt_channel_id": "200", "prompt_message_id": "900",
    }]
    cog.store.claim_personal_free_play_units.return_value = True
    cog.store.complete_personal_free_play.return_value = True

    asyncio.run(cog.publish_waiting_personal_free_plays())

    cog.store.claim_personal_free_play_units.assert_called_once_with(500, 300, 42, 200, 900, 1.5)
    cog.publish_free_play.assert_awaited_once()
    assert cog.publisher.official.create_play_record.call_args.kwargs["units"] == 1
    assert prompt.edit.call_args.kwargs["view"] is None
    channel.send.assert_not_awaited()
    cog.publisher.staff_alert.assert_not_awaited()


def test_waiting_unit_claim_refusal_never_publishes(monkeypatch):
    cog, _, _ = make_cog(monkeypatch)
    cog.store.awaiting_personal_free_play_units.return_value = [{
        "message_id": "500", "prompt_channel_id": "200", "prompt_message_id": "900",
    }]

    asyncio.run(cog.publish_waiting_personal_free_plays())

    cog.publish_free_play.assert_not_awaited()
    cog.publisher.staff_alert.assert_awaited_once()


def test_units_request_button_is_authorized_and_opens_modal(monkeypatch):
    async def check():
        cog, _, _ = make_cog(monkeypatch)
        row = saved_row()
        row.update(state="failed", error="saved review unavailable")
        row["review"]["parsed"]["units"] = None
        row["review"]["personal_free_play"] = {
            "state": "awaiting_units", "prompt_channel_id": "200", "prompt_message_id": "900",
        }
        cog.store.get.return_value = row
        interaction = SimpleNamespace(
            data={"custom_id": "pm:freeplay_units:500"},
            guild_id=123, channel_id=200, message=SimpleNamespace(id=900),
            user=SimpleNamespace(id=42, bot=False),
            response=SimpleNamespace(send_modal=AsyncMock(), send_message=AsyncMock(), is_done=Mock(return_value=False)),
        )

        await cog.on_interaction(interaction)

        interaction.response.send_modal.assert_awaited_once()
        assert interaction.response.send_modal.call_args.args[0].ballot_id == 500
        assert interaction.response.send_modal.call_args.args[0].prompt_id == 900
        interaction.response.send_message.assert_not_awaited()
    asyncio.run(check())


def test_units_request_button_rejects_another_author(monkeypatch):
    async def check():
        cog, _, _ = make_cog(monkeypatch)
        row = saved_row()
        row.update(state="rejected", decision={"outcome": "rejected"})
        row["review"]["personal_free_play"] = {
            "state": "awaiting_units", "prompt_channel_id": "200", "prompt_message_id": "900",
        }
        cog.store.get.return_value = row
        interaction = SimpleNamespace(
            data={"custom_id": "pm:freeplay_units:500"},
            guild_id=123, channel_id=200, message=SimpleNamespace(id=900),
            user=SimpleNamespace(id=43, bot=False),
            response=SimpleNamespace(send_modal=AsyncMock(), send_message=AsyncMock(), is_done=Mock(return_value=False)),
        )

        await cog.on_interaction(interaction)

        interaction.response.send_modal.assert_not_awaited()
        interaction.response.send_message.assert_awaited_once()
        assert interaction.response.send_message.call_args.kwargs["ephemeral"]
    asyncio.run(check())


def test_saved_unit_prompt_gets_button_restored(monkeypatch):
    async def check():
        cog, channel, prompt = make_cog(monkeypatch)
        channel.id = module.CONFIRMATION_CHANNEL_ID
        prompt.author = cog.bot.user
        prompt.components = []
        cog.store.awaiting_personal_free_play_units.return_value = [{
            "message_id": "500", "ballot_state": "failed",
            "prompt_channel_id": "200", "prompt_message_id": "900",
        }]

        await cog.restore_free_play_units_buttons()

        prompt.edit.assert_awaited_once()
        assert prompt.edit.call_args.kwargs["view"].children[0].custom_id == "pm:freeplay_units:500"
    asyncio.run(check())


def test_missing_saved_unit_prompt_is_reissued_and_saved(monkeypatch):
    async def check():
        cog, channel, replacement = make_cog(monkeypatch)
        channel.id = module.CONFIRMATION_CHANNEL_ID
        replacement.id = 901
        replacement.jump_url = "https://discord.com/channels/123/200/901"
        row = {
            "message_id": "500", "ballot_state": "failed",
            "prompt_channel_id": "200", "prompt_message_id": "900",
        }
        saved = saved_row()
        saved.update(state="failed")
        saved["review"]["personal_free_play"] = {
            "state": "awaiting_units", "prompt_channel_id": "200", "prompt_message_id": "900",
        }
        cog.store.awaiting_personal_free_play_units.return_value = [row]
        cog.store.get.return_value = saved
        cog.store.claim_personal_free_play_units_prompt_reissue.return_value = True
        cog.store.complete_personal_free_play_units_prompt_reissue.return_value = True
        channel.fetch_message.side_effect = discord.NotFound(
            SimpleNamespace(status=404, reason="Not Found"),
            {"code": 10008, "message": "Unknown Message"},
        )
        channel.send.return_value = replacement

        await cog.restore_free_play_units_buttons()

        cog.store.claim_personal_free_play_units_prompt_reissue.assert_called_once_with(500, module.FREE_PLAYS_CHANNEL_ID, 200, 900)
        cog.store.complete_personal_free_play_units_prompt_reissue.assert_called_once_with(
            500, module.FREE_PLAYS_CHANNEL_ID, 200, 900, 200, 901,
        )
        channel.send.assert_awaited_once()
        assert channel.send.call_args.kwargs.get("view") is None
        assert replacement.edit.await_count == 1
        assert replacement.edit.call_args.kwargs["view"].children[0].custom_id == "pm:freeplay_units:500"
        cog.publisher.staff_alert.assert_not_awaited()
    asyncio.run(check())


def test_missing_saved_unit_prompt_reissue_claim_refusal_does_not_send(monkeypatch):
    async def check():
        cog, channel, _ = make_cog(monkeypatch)
        channel.id = module.CONFIRMATION_CHANNEL_ID
        row = {
            "message_id": "500", "ballot_state": "failed",
            "prompt_channel_id": "200", "prompt_message_id": "900",
        }
        saved = saved_row()
        saved.update(state="failed")
        saved["review"]["personal_free_play"] = {
            "state": "awaiting_units", "prompt_channel_id": "200", "prompt_message_id": "900",
        }
        cog.store.awaiting_personal_free_play_units.return_value = [row]
        cog.store.get.return_value = saved
        cog.store.claim_personal_free_play_units_prompt_reissue.return_value = False
        channel.fetch_message.side_effect = discord.NotFound(
            SimpleNamespace(status=404, reason="Not Found"),
            {"code": 10008, "message": "Unknown Message"},
        )

        await cog.restore_free_play_units_buttons()

        channel.send.assert_not_awaited()
        cog.store.complete_personal_free_play_units_prompt_reissue.assert_not_called()
        cog.publisher.staff_alert.assert_awaited_once()
    asyncio.run(check())


def test_unknown_channel_does_not_trigger_prompt_reissue(monkeypatch):
    async def check():
        cog, channel, _ = make_cog(monkeypatch)
        channel.id = module.CONFIRMATION_CHANNEL_ID
        cog.store.awaiting_personal_free_play_units.return_value = [{
            "message_id": "500", "ballot_state": "failed",
            "prompt_channel_id": "200", "prompt_message_id": "900",
        }]
        channel.fetch_message.side_effect = discord.NotFound(
            SimpleNamespace(status=404, reason="Not Found"),
            {"code": 10003, "message": "Unknown Channel"},
        )

        await cog.restore_free_play_units_buttons()

        cog.store.claim_personal_free_play_units_prompt_reissue.assert_not_called()
        channel.send.assert_not_awaited()
        cog.publisher.staff_alert.assert_awaited_once()
    asyncio.run(check())


@pytest.mark.parametrize("units", ["0", "0.1", "1.01", "4", "nan"])
def test_invalid_modal_units_do_not_claim_publication(monkeypatch, units):
    async def check():
        cog, _, _ = make_cog(monkeypatch)
        interaction = SimpleNamespace(guild_id=123, channel_id=200, user=SimpleNamespace(id=42))

        with pytest.raises(ValueError):
            await cog.submit_free_play_units(interaction, 500, 900, units)

        cog.store.claim_personal_free_play_units.assert_not_called()
        cog.publisher.official.create_play_record.assert_not_called()
    asyncio.run(check())


@pytest.mark.parametrize("units", [0.5, 1.5])
def test_author_supplied_units_publish_regular_tracked_free_play(monkeypatch, units):
    async def check():
        cog, channel, prompt = make_cog(monkeypatch)
        channel.id = module.CONFIRMATION_CHANNEL_ID
        row = saved_row()
        row.update(state="failed", error="saved review unavailable")
        row["review"]["parsed"]["units"] = units
        row["review"]["personal_free_play"] = {
            "state": "sending", "prompt_channel_id": "200", "prompt_message_id": "900", "provided_by": "42",
        }
        cog.store.get.return_value = row
        cog.store.claim_personal_free_play_units.return_value = True
        cog.store.complete_personal_free_play.return_value = True
        interaction = SimpleNamespace(guild_id=123, channel_id=200, user=SimpleNamespace(id=42))

        message, play_id = await cog.submit_free_play_units(interaction, 500, 900, str(units))

        assert message.id == 1000 and play_id == 7
        cog.store.claim_personal_free_play_units.assert_called_once_with(
            500, module.FREE_PLAYS_CHANNEL_ID, 42, 200, 900, units,
        )
        assert cog.publisher.official.create_play_record.call_args.kwargs["units"] == units
        assert cog.publisher.official.create_play_record.call_args.kwargs["tracking_scope"] == "capper"
        cog.store.complete_personal_free_play.assert_called_once_with(500, module.FREE_PLAYS_CHANNEL_ID, 1000, 7)
        prompt.edit.assert_awaited_once()
        assert f"selected {units:g}u" in prompt.edit.call_args.kwargs["content"]
    asyncio.run(check())


def test_changed_source_fails_closed(monkeypatch):
    cog, channel, _ = make_cog(monkeypatch)
    cog.valid_source.return_value = False
    asyncio.run(cog.evaluate(channel, saved_row()))
    cog.store.finalize.assert_not_called()
    cog.store.fail.assert_called_once()
    cog.publisher.staff_alert.assert_awaited_once()


def test_deleted_ballot_thread_marks_its_review_for_quota(monkeypatch):
    async def check():
        cog, _, _ = make_cog(monkeypatch)
        payload = SimpleNamespace(
            thread_id=500, guild_id=123, parent_id=module.CAPPER_BALLOT_CHANNEL_ID,
        )
        cog.store.mark_review_deleted.return_value = True

        await cog.on_raw_thread_delete(payload)

        cog.store.mark_review_deleted.assert_called_once_with(500)
        cog.publisher.staff_alert.assert_not_awaited()
    asyncio.run(check())


def test_deleted_non_ballot_thread_does_not_change_review_quota(monkeypatch):
    async def check():
        cog, _, _ = make_cog(monkeypatch)
        payload = SimpleNamespace(thread_id=500, guild_id=123, parent_id=999)

        await cog.on_raw_thread_delete(payload)

        cog.store.mark_review_deleted.assert_not_called()
        cog.publisher.staff_alert.assert_not_awaited()
    asyncio.run(check())


def test_staff_can_remove_failed_review_and_private_archive(monkeypatch):
    async def check():
        cog, _, _ = make_cog(monkeypatch)
        archive_forum_id = module.CAPPER_RECORD_CHANNEL_ID or 400
        monkeypatch.setattr(module, "CAPPER_RECORD_CHANNEL_ID", archive_forum_id)
        row = {
            "message_id": "500", "state": "failed", "policy_version": "slip-v2",
            "review": {"source_channel_id": module.CAPPER_BALLOT_CHANNEL_ID},
        }
        cog.store.find.return_value = row
        cog.records.store = SimpleNamespace(
            record=Mock(return_value={"record_date": "2026-11-14", "record_message_id": "600"}),
            day=Mock(return_value={
                "forum_channel_id": str(archive_forum_id), "thread_id": "700",
            }),
        )
        archive_thread = Mock(spec=discord.Thread)
        archive_thread.guild = SimpleNamespace(id=123)
        archive_thread.parent_id = archive_forum_id
        archive_message = SimpleNamespace(
            author=SimpleNamespace(id=1), delete=create_autospec(discord.Message, instance=True).delete,
        )
        archive_thread.fetch_message = AsyncMock(return_value=archive_message)
        review_thread = Mock(spec=discord.Thread)
        review_thread.guild = SimpleNamespace(id=123)
        review_thread.parent_id = module.CAPPER_BALLOT_CHANNEL_ID
        review_thread.delete = AsyncMock()
        guild = SimpleNamespace(
            id=123, owner_id=999,
            fetch_channel=AsyncMock(side_effect=[archive_thread, review_thread]),
        )
        staff_member = Mock(spec=discord.Member)
        staff_member.id = 999
        staff_member.guild_permissions.manage_guild = True
        interaction = SimpleNamespace(
            guild_id=123, guild=guild, user=staff_member,
            response=SimpleNamespace(defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )

        await cog.remove_failed_review.callback(cog, interaction, "500")

        archive_message.delete.assert_awaited_once()
        review_thread.delete.assert_awaited_once()
        cog.store.delete_failed_review.assert_called_once_with(500)
        assert "were removed" in interaction.followup.send.call_args.args[0]
    asyncio.run(check())


def test_failed_review_removal_rejects_non_failed_reviews(monkeypatch):
    async def check():
        cog, _, _ = make_cog(monkeypatch)
        cog.store.find.return_value = {"message_id": "500", "state": "pending", "review": {}}
        interaction = SimpleNamespace(
            guild_id=123, guild=SimpleNamespace(owner_id=999),
            user=Mock(spec=discord.Member),
            response=SimpleNamespace(defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        interaction.user.id = 999
        interaction.user.guild_permissions.manage_guild = True

        await cog.remove_failed_review.callback(cog, interaction, "500")

        cog.store.delete_failed_review.assert_not_called()
        assert "Only failed reviews" in interaction.followup.send.call_args.args[0]
    asyncio.run(check())


def test_offline_across_cutoff_fails_instead_of_guessing(monkeypatch):
    cog, channel, _ = make_cog(monkeypatch)
    row = saved_row()
    row["cutoff_at"] = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
    asyncio.run(cog.reconcile_reactions(channel, row))
    cog.store.fail.assert_called_once()
    cog.store.respond.assert_not_called()


def test_recovery_reconciles_live_reaction_removals(monkeypatch):
    cog, channel, prompt = make_cog(monkeypatch)
    prompt.reactions = []
    asyncio.run(cog.reconcile_reactions(channel, saved_row()))
    assert (500, 43, "yes_remove") in [call.args for call in cog.store.respond.call_args_list]


def test_reminder_is_claimed_once_and_targets_only_missing_voters(monkeypatch):
    cog, channel, _ = make_cog(monkeypatch)
    row = saved_row()
    row["cutoff_at"] = (datetime.now(timezone.utc) + timedelta(seconds=90)).isoformat()
    asyncio.run(cog.evaluate(channel, row))
    cog.store.claim_reminder.assert_called_once_with(500)
    text = channel.send.call_args.args[0]
    assert "<@42>" not in text and "<@43>" not in text
    assert "<@44>" in text and "<@45>" in text and "<@46>" in text


def test_cleanup_preserves_active_and_interrupted_messages(monkeypatch):
    cog, channel, _ = make_cog(monkeypatch)
    row = saved_row()
    cog.store.pending.return_value = [row]
    interrupted = deepcopy(row)
    interrupted.update(message_id="501", review_message_id="901")
    cog.store.interrupted.return_value = [interrupted]
    asyncio.run(cog.daily_cleanup.coro(cog))
    check = channel.purge.call_args.kwargs["check"]
    for message_id in (500, 900, 501, 901):
        assert not check(SimpleNamespace(id=message_id))
    assert check(SimpleNamespace(id=999))


def test_intake_keeps_private_original_and_displays_slip_on_review_message(monkeypatch):
    async def check():
        cog, channel, _ = make_cog(monkeypatch)
        raw = BytesIO()
        Image.new("RGB", (10, 10), "white").save(raw, format="JPEG")
        image = SimpleNamespace(id=700, size=len(raw.getvalue()), content_type="image/jpeg",
                                url="https://cdn/slip", read=AsyncMock(return_value=raw.getvalue()))
        source = SimpleNamespace(
            id=500, author=SimpleNamespace(id=42), content="Wolves ML", attachments=[image],
            edited_at=None, channel=channel, jump_url="https://discord.com/channels/123/100/500",
            created_at=datetime.now(timezone.utc),
            guild=SimpleNamespace(filesize_limit=10 * 1024 * 1024),
        )
        cog.publisher.images.extract_play.return_value = {"legs": [{"selection": "Wolves ML", "odds": 100}]}
        channel.send.return_value = SimpleNamespace(id=900)
        await cog.intake(source, [image])
        review = cog.store.register.call_args.args[1]
        assert base64.b64decode(review["slip_base64"]).startswith(b"\x89PNG")
        assert cog.publisher.images.extract_play.call_args.args[0] == "data:image/png;base64," + review["slip_base64"]
        sent = channel.send.call_args.kwargs
        assert sent["file"].filename == "slip-500.png"
        assert sent["embed"].image.url == "attachment://slip-500.png"
        cog.store.update_review.assert_called_with(500, review_message_id="900")
    asyncio.run(check())


@pytest.mark.parametrize("action", ["cancel", "confirm"])
def test_controls_acknowledge_before_slow_database_and_prepare_modal_safely(monkeypatch, action):
    async def check():
        cog, _, prompt = make_cog(monkeypatch)
        row = saved_row()
        if action == "confirm":
            row["cutoff_at"] = None
            row["event_starts_at"] = None
        acknowledged = []
        started = time.monotonic()
        request = SimpleNamespace(
            data={"custom_id": f"pm:sr:500:{action}"}, guild_id=123,
            channel_id=module.CAPPER_BALLOT_CHANNEL_ID, message=prompt,
            user=SimpleNamespace(id=42, bot=False),
            response=SimpleNamespace(defer=AsyncMock(side_effect=lambda **_: acknowledged.append(time.monotonic())),
                                     is_done=lambda: bool(acknowledged)),
            followup=SimpleNamespace(send=AsyncMock()),
        )

        def lookup(_):
            assert acknowledged, "Database work must never precede the initial response"
            if cog.store.get.call_count == 1:
                time.sleep(3.1)
            return row

        cog.store.get.side_effect = lookup
        cog.store.respond.return_value = "saved"
        cog.evaluate = AsyncMock()
        prompt.remove_reaction = AsyncMock()
        await cog.on_interaction(request)
        assert acknowledged[0] - started < 1
        request.response.defer.assert_awaited_once_with(ephemeral=True)
        if action == "confirm":
            view = request.followup.send.call_args.kwargs["view"]
            fresh = SimpleNamespace(user=request.user, response=SimpleNamespace(send_modal=AsyncMock()))
            await view.open_form.callback(fresh)
            assert isinstance(fresh.response.send_modal.call_args.args[0], SlipConfirmation)
    asyncio.run(check())


def test_invalid_intake_warns_once_across_restart_but_reconsiders_edits(monkeypatch):
    async def check():
        cog, channel, _ = make_cog(monkeypatch)
        saved = {}

        def claim(message_id, fingerprint, reason, forum_id):
            changed = saved.get(message_id) != fingerprint
            saved[message_id] = fingerprint
            return changed

        cog.store.claim_invalid.side_effect = claim
        images = [SimpleNamespace(id=700), SimpleNamespace(id=701)]
        source = SimpleNamespace(id=500, author=SimpleNamespace(id=42), content="", edited_at=None,
                                 attachments=images, channel=channel)
        await cog.intake(source, images)
        await cog.intake(source, images)
        assert channel.send.await_count == 1
        restarted, restarted_channel, _ = make_cog(monkeypatch)
        restarted.store.claim_invalid.side_effect = claim
        source.channel = restarted_channel
        await restarted.intake(source, images)
        restarted_channel.send.assert_not_awaited()
        source.content = "edited submission"
        source.edited_at = datetime.now(timezone.utc)
        await restarted.intake(source, images)
        restarted_channel.send.assert_awaited_once()
        cog.store.register.assert_not_called()
    asyncio.run(check())


def test_gateway_queue_is_bounded_deduplicated_and_reconciliation_is_slower(monkeypatch):
    async def check():
        cog, _, _ = make_cog(monkeypatch)
        forum, thread = forum_channel(), review_thread()
        cog.checked_forum.resolve = AsyncMock(return_value=forum)
        cog.publisher.resolve_channel.return_value = thread
        cog.discover_thread = AsyncMock()
        await cog.on_thread_create(thread)
        await cog.on_thread_create(thread)
        assert cog.intake_queue.qsize() == 1
        await cog.intake_worker.coro(cog)
        cog.discover_thread.assert_awaited_once_with(forum, thread)
        assert not cog.queued_ids and cog.intake_queue.empty()
        overflow = review_thread(1100)
        overflow.send = AsyncMock()
        cog.publisher.resolve_channel.return_value = overflow
        for value in range(1000, 1101):
            await cog.queue_intake(value)
        assert cog.intake_queue.qsize() == 100
        cog.publisher.staff_alert.assert_awaited_once()
        assert "recheck this post automatically" in overflow.send.call_args.args[0]
        assert cog.scan_slips.minutes == 5
    asyncio.run(check())


def test_invalid_archived_post_is_rechecked_after_reconnect_cursor(monkeypatch):
    async def check():
        cog, _, _ = make_cog(monkeypatch)
        forum, thread = forum_channel(), review_thread()
        forum.guild.fetch_channel = AsyncMock(return_value=thread)
        cog.store.scan_state.return_value = {
            "started_at": "2026-01-01T00:00:00+00:00", "forum_scanned_at": "2026-10-28T00:00:00+00:00",
        }
        cog.store.invalid_ids.return_value = [500]
        cog.forum_threads = AsyncMock(return_value=[])
        cog.discover_thread = AsyncMock()
        await cog.discover(forum)
        cog.discover_thread.assert_awaited_once()
        cog.store.advance_forum.assert_called_once()
    asyncio.run(check())


def test_scan_failure_does_not_disable_gateway_intake_after_notice_verified(monkeypatch):
    async def check():
        cog, _, _ = make_cog(monkeypatch)
        cog.ensure_submission_notice = AsyncMock()
        cog.discover = AsyncMock(side_effect=RuntimeError("database unavailable"))
        await cog.scan_slips.coro(cog)
        assert cog.submission_notice_ready
        cog.publisher.staff_alert.assert_awaited_once()
    asyncio.run(check())


def test_notice_failure_disables_intake_and_skips_discovery(monkeypatch):
    async def check():
        cog, _, _ = make_cog(monkeypatch)
        cog.ensure_submission_notice = AsyncMock(side_effect=RuntimeError("notice unavailable"))
        cog.discover = AsyncMock()
        await cog.scan_slips.coro(cog)
        assert not cog.submission_notice_ready
        cog.discover.assert_not_awaited()
        cog.publisher.staff_alert.assert_awaited_once()
    asyncio.run(check())


@pytest.mark.parametrize("kind", ["oversized", "gif", "invalid-bytes", "guild-limit"])
def test_invalid_photos_never_reach_openai_or_register(monkeypatch, kind):
    async def check():
        cog, channel, _ = make_cog(monkeypatch)
        raw = BytesIO()
        Image.new("RGB", (10, 10), "white").save(raw, format="PNG")
        image = SimpleNamespace(
            id=700, size=11 * 1024 * 1024 if kind == "oversized" else len(raw.getvalue()),
            content_type="image/gif" if kind == "gif" else "image/png",
            read=AsyncMock(return_value=b"not an image" if kind == "invalid-bytes" else raw.getvalue()),
        )
        source = SimpleNamespace(id=500, author=SimpleNamespace(id=42), content="", edited_at=None,
                                 attachments=[image], channel=channel,
                                 guild=SimpleNamespace(filesize_limit=1 if kind == "guild-limit" else 10 * 1024 * 1024))
        await cog.intake(source, [image])
        cog.store.register.assert_not_called()
        cog.publisher.images.extract_play.assert_not_called()
        cog.store.claim_invalid.assert_called_once()
        channel.send.assert_awaited_once()
    asyncio.run(check())


def test_submission_notice_uncertainty_never_creates_a_duplicate(monkeypatch):
    async def check():
        cog, _, _ = make_cog(monkeypatch)
        forum = forum_channel()
        cog.checked_forum.resolve = AsyncMock(return_value=forum)
        select = Mock(return_value=SimpleNamespace(data=[{"thread_id": "sending"}]))
        monkeypatch.setattr(module.supabase_service, "select", select)
        forum.create_thread = AsyncMock()
        with pytest.raises(RuntimeError, match="uncertain"):
            await cog.ensure_submission_notice()
        forum.create_thread.assert_not_awaited()
    asyncio.run(check())


def test_health_is_staff_only_and_reports_failures_without_sends_or_mutation(monkeypatch):
    async def check():
        cog, _, _ = make_cog(monkeypatch)
        request = SimpleNamespace(guild_id=123, guild=SimpleNamespace(owner_id=99),
                                  user=SimpleNamespace(id=42),
                                  response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock()),
                                  followup=SimpleNamespace(send=AsyncMock()))
        cog.health_report = AsyncMock(return_value=["FAIL Database readiness"])
        await cog.health_command.callback(cog, request)
        cog.health_report.assert_not_awaited()
        request.response.send_message.assert_awaited_once()
        member = Mock(spec=discord.Member)
        member.id, member.guild_permissions = 99, discord.Permissions.all()
        request.user = member
        await cog.health_command.callback(cog, request)
        request.response.defer.assert_awaited_once_with(ephemeral=True)
        assert request.followup.send.call_args.args[0] == "FAIL Database readiness"
        cog.store.register.assert_not_called()
        cog.publisher.publish_approved.assert_not_awaited()
    asyncio.run(check())


def test_one_failed_post_never_blocks_other_posts_or_advances_recovery_cursor(monkeypatch):
    async def check():
        cog, _, _ = make_cog(monkeypatch)
        forum, first, second = forum_channel(), review_thread(), review_thread(501)
        cog.store.scan_state.return_value = {"started_at": "2026-01-01T00:00:00+00:00"}
        cog.forum_threads = AsyncMock(return_value=[first, second])
        cog.discover_thread = AsyncMock(side_effect=[RuntimeError("locked post"), None])
        await cog.discover(forum)
        assert cog.discover_thread.await_count == 2
        cog.store.advance_forum.assert_not_called()
        cog.publisher.staff_alert.assert_awaited_once()
    asyncio.run(check())


def test_health_report_distinguishes_database_and_stopped_workers_without_side_effects(monkeypatch):
    async def check():
        cog, _, _ = make_cog(monkeypatch)
        cog.bot.intents = discord.Intents.all()
        cog.checked_forum.resolve = AsyncMock()
        cog.records.checked_forum.resolve = AsyncMock()
        cog.store.rpc.return_value = {
            "version": 1, "pending": 2, "interrupted": 0, "record_jobs": 3, "uncertain_records": 1,
        }
        report = await cog.health_report()
        assert any("schema v1; pending=2" in line for line in report)
        assert any(line.startswith("FAIL Staff reconciliation") for line in report)
        assert "FAIL Worker intake_worker" in report
        assert any("Portal" in line for line in report)
        cog.store.register.assert_not_called()
        cog.publisher.staff_alert.assert_not_awaited()
    asyncio.run(check())


def test_publication_failure_is_durable_and_never_retried_by_reaction(monkeypatch):
    cog, _, _ = make_cog(monkeypatch)
    row = saved_row()
    cog.store.pending.return_value = [row]
    cog.store.respond.return_value = "saved"
    cog.evaluate = AsyncMock(side_effect=RuntimeError("uncertain send"))
    payload = SimpleNamespace(
        guild_id=123, channel_id=module.CAPPER_BALLOT_CHANNEL_ID, message_id=900,
        emoji=module.TAIL, user_id=43,
    )
    asyncio.run(cog.reaction(payload, added=True))
    cog.store.fail.assert_called_once_with(500, "uncertain send")
    cog.publisher.staff_alert.assert_awaited_once()


def test_review_reactions_do_not_dispatch_settlement_and_ignore_other_channels(monkeypatch):
    cog, _, _ = make_cog(monkeypatch)
    row = saved_row()
    cog.store.pending.return_value = [row]
    cog.store.respond.return_value = "saved"
    cog.evaluate = AsyncMock()
    payload = SimpleNamespace(guild_id=123, channel_id=module.CAPPER_BALLOT_CHANNEL_ID,
                              message_id=900, emoji=module.TAIL, user_id=43)
    asyncio.run(cog.reaction(payload, added=True))
    cog.store.respond.assert_called_once_with(500, 43, "yes_add")
    cog.publisher.official.settle_play.assert_not_called()
    cog.store.respond.reset_mock()
    payload.channel_id = 999
    asyncio.run(cog.reaction(payload, added=True))
    cog.store.respond.assert_not_called()


def forum_channel():
    forum = Mock(spec=discord.ForumChannel)
    forum.id = module.CAPPER_BALLOT_CHANNEL_ID
    default = SimpleNamespace(id=0, permissions=discord.Permissions.none(), is_bot_managed=lambda: False)
    capper = SimpleNamespace(id=module.TRACKER_ROLE_ID, permissions=discord.Permissions.none(), is_bot_managed=lambda: False)
    forum.guild = SimpleNamespace(id=123, default_role=default, me=SimpleNamespace(id=1), owner_id=99,
                                  roles=[default, capper], get_role=lambda _: capper, chunked=False,
                                  get_member=Mock(return_value=SimpleNamespace(id=42)))
    forum.permissions_for.return_value = discord.Permissions.none()
    forum.permissions_for.side_effect = lambda target: forum.permissions_for.return_value if target is default else discord.Permissions.all()
    forum.flags = SimpleNamespace(require_tag=False)
    forum.overwrites = {}
    return forum


def review_thread(thread_id=500):
    thread = Mock(spec=discord.Thread)
    thread.id, thread.parent_id = thread_id, module.CAPPER_BALLOT_CHANNEL_ID
    thread.owner_id = 42
    thread.name = "1.75u Wolves ML"
    thread.guild = SimpleNamespace(id=123)
    thread.archived, thread.locked = False, False
    thread.fetch_message = AsyncMock()
    thread.delete = AsyncMock()
    thread.edit = AsyncMock(return_value=thread)
    return thread


def test_forum_discovery_reads_only_new_starter_slips(monkeypatch):
    cog, _, _ = make_cog(monkeypatch)
    forum, thread, known = forum_channel(), review_thread(), review_thread(501)
    thread.fetch_message.return_value = SimpleNamespace(
        created_at=datetime.now(timezone.utc), author=SimpleNamespace(id=42, bot=False),
        attachments=[SimpleNamespace(content_type="image/png")],
    )
    cog.store.scan_state.return_value = {"started_at": "2026-01-01T00:00:00+00:00"}
    cog.store.find.side_effect = lambda value, **kwargs: saved_row() if value == 501 else None
    cog.store.known_ids.return_value = {501}
    cog.forum_threads = AsyncMock(return_value=[thread, known])
    cog.intake = AsyncMock()
    asyncio.run(cog.discover(forum))
    thread.fetch_message.assert_awaited_once_with(500)
    known.fetch_message.assert_not_awaited()
    cog.intake.assert_awaited_once_with(thread.fetch_message.return_value, thread.fetch_message.return_value.attachments)


def test_bot_created_shared_ballot_uses_verified_submitter(monkeypatch):
    cog, _, _ = make_cog(monkeypatch)
    forum, thread = forum_channel(), review_thread()
    member = SimpleNamespace(id=42, bot=False)
    forum.guild.get_member.return_value = member
    thread.fetch_message.return_value = SimpleNamespace(
        created_at=datetime.now(timezone.utc), author=SimpleNamespace(id=1, bot=True),
        attachments=[SimpleNamespace(content_type="image/png")],
    )
    monkeypatch.setattr(module, "shared_entry", lambda _: {"kind": "official", "author_id": "42"})
    cog.intake = AsyncMock()
    asyncio.run(cog.discover_thread(forum, thread, since=datetime(2026, 1, 1, tzinfo=timezone.utc)))
    source = cog.intake.await_args.args[0]
    assert source.author is member
    assert source.message is thread.fetch_message.return_value
    cog.has_submission_acknowledgement.assert_awaited_once_with(42)


def test_bot_created_ballot_without_verified_share_is_ignored(monkeypatch):
    cog, _, _ = make_cog(monkeypatch)
    forum, thread = forum_channel(), review_thread()
    thread.fetch_message.return_value = SimpleNamespace(
        created_at=datetime.now(timezone.utc), author=SimpleNamespace(id=1, bot=True),
    )
    monkeypatch.setattr(module, "shared_entry", lambda _: None)
    cog.intake = AsyncMock()
    asyncio.run(cog.discover_thread(forum, thread, since=datetime(2026, 1, 1, tzinfo=timezone.utc)))
    cog.intake.assert_not_awaited()


def test_shared_ballot_verifies_bot_starter_and_submitter_before_publication(monkeypatch):
    cog, _, _ = make_cog(monkeypatch)
    thread = review_thread()
    thread.guild = SimpleNamespace(get_member=Mock(return_value=SimpleNamespace(id=42)), fetch_member=AsyncMock())
    starter = SimpleNamespace(
        author=SimpleNamespace(id=1), content="slip", edited_at=None, attachments=[],
    )
    thread.fetch_message.return_value = starter
    row = saved_row()
    row["review"].update(source_discord_author_id="1", source_text="slip", attachment_ids=[])
    entry = {"kind": "official", "author_id": "42"}
    monkeypatch.setattr(module, "shared_entry", lambda _: entry)

    async def check():
        assert await CapperSlipReviews.valid_source(cog, thread, row)
        cog.valid_source = AsyncMock(return_value=True)
        result = await cog.publishing_source(thread, row)
        assert result.author.id == 42 and result.message is starter
        entry["author_id"] = "43"
        assert not await CapperSlipReviews.valid_source(cog, thread, row)

    asyncio.run(check())


@pytest.mark.parametrize("acknowledged", [False, True])
def test_submission_acknowledgement_is_required_before_image_intake(monkeypatch, acknowledged):
    async def check():
        cog, _, _ = make_cog(monkeypatch)
        forum, thread = forum_channel(), review_thread()
        member = SimpleNamespace(id=42, send=AsyncMock())
        forum.guild.get_member.return_value = member
        image = SimpleNamespace(content_type="image/png")
        thread.fetch_message.return_value = SimpleNamespace(
            created_at=datetime.now(timezone.utc), author=SimpleNamespace(id=42, bot=False),
            attachments=[image],
        )
        cog.has_submission_acknowledgement.return_value = acknowledged
        cog.intake = AsyncMock()
        await cog.discover_thread(forum, thread, since=datetime(2026, 1, 1, tzinfo=timezone.utc))
        cog.has_submission_acknowledgement.assert_awaited_once_with(42)
        if acknowledged:
            cog.intake.assert_awaited_once()
            thread.delete.assert_not_awaited()
            member.send.assert_not_awaited()
        else:
            thread.delete.assert_awaited_once()
            cog.intake.assert_not_awaited()
            member.send.assert_awaited_once()
            assert str(cog.notice_thread_id) in member.send.call_args.args[0]
            assert module.ACKNOWLEDGEMENT_EMOJI in member.send.call_args.args[0]
            cog.store.register.assert_not_called()
            cog.publisher.images.extract_play.assert_not_called()
    asyncio.run(check())


@pytest.mark.parametrize(("title", "problem"), [
    ("New Jersey Devils", "Put your stake in the post title"),
    ("-2u Devils PL", "The -2u stake in your post title is not allowed."),
    ("Devils PL \u22121.25 units", "The -1.25u stake in your post title is not allowed."),
    (".2u Devils PL", "The 0.2u stake in your post title is not allowed."),
    ("4u Devils PL", "The 4u stake in your post title is not allowed."),
    ("1.1u Devils PL", "0.25u increments"),
    ("1.75u Devils PL", None),
])
def test_post_title_stake_is_required_before_image_intake(monkeypatch, title, problem):
    async def check():
        cog, _, _ = make_cog(monkeypatch)
        forum, thread = forum_channel(), review_thread()
        thread.name, thread.send = title, AsyncMock()
        thread.fetch_message.return_value = SimpleNamespace(
            id=500, created_at=datetime.now(timezone.utc), author=SimpleNamespace(id=42, bot=False),
            content="", edited_at=None, attachments=[SimpleNamespace(id=700, content_type="image/png")],
            channel=thread,
        )
        cog.store.claim_invalid.return_value = True
        cog.intake = AsyncMock()
        await cog.discover_thread(forum, thread, since=datetime(2026, 1, 1, tzinfo=timezone.utc))
        if problem is None:
            cog.intake.assert_awaited_once()
            thread.send.assert_not_awaited()
            return
        cog.intake.assert_not_awaited()
        assert problem in thread.send.call_args.args[0]
        assert "Edit the post title" in thread.send.call_args.args[0]
        first = cog.store.claim_invalid.call_args.args[1]
        thread.name = "Devils PL"
        await cog.discover_thread(forum, thread, since=datetime(2026, 1, 1, tzinfo=timezone.utc))
        assert cog.store.claim_invalid.call_args.args[1] != first
    asyncio.run(check())


@pytest.mark.parametrize(("title", "units"), [
    ("0.25u Devils PL", 0.25), ("0.5u Devils PL", 0.5), ("1.5u Devils PL", 1.5),
])
def test_direct_free_stake_routes_without_official_review(monkeypatch, title, units):
    cog, _, _ = make_cog(monkeypatch)
    forum, thread = forum_channel(), review_thread()
    thread.name = title
    message = SimpleNamespace(
        id=500, created_at=datetime.now(timezone.utc), author=SimpleNamespace(id=42, bot=False),
        content="", attachments=[SimpleNamespace(id=700, content_type="image/png")], channel=thread,
    )
    thread.fetch_message.return_value = message
    router = SimpleNamespace(route_ballot_free_play=AsyncMock())
    cog.bot.get_cog.return_value = router
    cog.intake = AsyncMock()

    asyncio.run(cog.discover_thread(forum, thread, since=datetime(2026, 1, 1, tzinfo=timezone.utc)))

    router.route_ballot_free_play.assert_awaited_once_with(message, forum.guild.get_member(42), units)
    cog.intake.assert_not_awaited()


def test_already_routed_ballot_cannot_become_official_after_rename(monkeypatch):
    cog, _, _ = make_cog(monkeypatch)
    monkeypatch.setattr(module, "routed_ballot_entry", lambda _: {"message_id": "500"})
    forum, thread = forum_channel(), review_thread()
    thread.name = "2u Devils PL"
    thread.fetch_message.return_value = SimpleNamespace(
        created_at=datetime.now(timezone.utc), author=SimpleNamespace(id=42, bot=False),
    )
    cog.intake = AsyncMock()

    asyncio.run(cog.discover_thread(forum, thread, since=datetime(2026, 1, 1, tzinfo=timezone.utc)))

    cog.intake.assert_not_awaited()


def test_renaming_a_ballot_post_requeues_it(monkeypatch):
    async def check():
        cog, _, _ = make_cog(monkeypatch)
        before, after = review_thread(), review_thread()
        before.name = "1.5u Wolves ML"
        after.name = "1.75u Wolves ML"
        await cog.on_thread_update(before, before)
        assert cog.intake_queue.empty()
        await cog.on_thread_update(before, after)
        assert cog.intake_queue.qsize() == 1
    asyncio.run(check())


def slip_source(channel):
    raw = BytesIO()
    Image.new("RGB", (10, 10), "white").save(raw, format="JPEG")
    image = SimpleNamespace(id=700, size=len(raw.getvalue()), content_type="image/jpeg",
                            url="https://cdn/slip", read=AsyncMock(return_value=raw.getvalue()))
    source = SimpleNamespace(
        id=500, author=SimpleNamespace(id=42), content="", attachments=[image],
        edited_at=None, channel=channel, jump_url="https://discord.com/channels/123/500/500",
        created_at=datetime.now(timezone.utc), guild=SimpleNamespace(filesize_limit=10 * 1024 * 1024),
    )
    return source, image


def test_shared_ballot_keeps_title_units_and_uses_saved_link_at_publication(monkeypatch):
    cog, _, prompt = make_cog(monkeypatch)
    channel = review_thread()
    channel.name, channel.send = "1.25u", AsyncMock(return_value=prompt)
    source, image = slip_source(channel)
    url = "https://sportsbook.draftkings.com/social/post/12345678-1234-4567-89ab-123456789abc?slipAdd"
    source.content = f"3u\n{url}"
    cog.publisher.images.extract_play.return_value = {"units": 3, "legs": [{"selection": "Wolves ML", "odds": 100}]}
    asyncio.run(cog.intake(source, [image]))

    review = cog.store.update_review.call_args_list[0].kwargs["review"]
    assert review["parsed"]["units"] == 1.25
    assert url not in cog.publisher.images.extract_play.call_args.args[1]
    assert cog.publisher.images.extract_play.call_args.kwargs["require_readable"]
    cog.publisher.publish_approved.assert_not_awaited()
    row = {**saved_row(), "review": review, "policy_version": "slip-v3"}
    cog.store.get.return_value = row
    cog.store.finalize_v3.return_value = {"outcome": "processing", "units": 1.25}
    channel.fetch_message.side_effect = [prompt, source]
    asyncio.run(cog.evaluate_v3(channel, row))
    sent = cog.publisher.publish_approved.await_args
    assert sent.kwargs["share"].url == url and sent.kwargs["slip"] == base64.b64decode(review["slip_base64"])


def test_shared_ballot_reads_link_from_discord_embed_without_text_or_attachment(monkeypatch):
    cog, channel, prompt = make_cog(monkeypatch)
    thread = review_thread()
    thread.name, thread.send = "1.75u MTL@MIN o5.5", AsyncMock(return_value=prompt)
    url = "https://sports.nj.betmgm.com/en/sports?options=123-456-789"
    # Discord serves previews of other sites' images from its images-ext hosts.
    preview = "https://images-ext-1.discordapp.net/external/hash/https/example.org/slip.png"
    thread.embeds = [SimpleNamespace(
        url=url,
        image=SimpleNamespace(url="https://example.org/slip.png", proxy_url=preview),
        thumbnail=SimpleNamespace(url=None, proxy_url=None),
    )]
    source, _ = slip_source(thread)
    source.author.bot = False
    source.content, source.attachments = "", []
    source.embeds = thread.embeds
    thread.fetch_message.return_value = source
    raw = BytesIO()
    Image.new("RGB", (10, 10), "white").save(raw, format="PNG")
    monkeypatch.setattr(shares, "download_artwork", Mock(return_value=raw.getvalue()))
    cog.publisher.images.extract_play.return_value = {
        "units": None, "legs": [{"selection": "Over 5.5", "odds": -145}],
    }

    asyncio.run(cog.discover_locked_thread(
        forum_channel(), thread, since=datetime(2026, 1, 1, tzinfo=timezone.utc),
    ))

    review = cog.store.register.call_args.args[1]
    assert review["source_text"] == ""
    assert review["shared_slip"] is True and review["sportsbook_share_url"] == url
    assert review["parsed"]["units"] == 1.75
    assert cog.publisher.images.extract_play.call_args.args[1].startswith("Read only this shared ticket.")
    assert url not in cog.publisher.images.extract_play.call_args.args[1]
    cog.publisher.staff_alert.assert_not_awaited()


def test_link_only_review_registers_and_publishes_without_an_image(monkeypatch):
    cog, _, prompt = make_cog(monkeypatch)
    thread = review_thread()
    thread.name, thread.send = "1.75u Wolves ML", AsyncMock(return_value=prompt)
    source, _ = slip_source(thread)
    source.content = "https://sports.nj.betmgm.com/en/sports?options=123-456-789"
    source.attachments, source.embeds = [], []
    monkeypatch.setattr(module, "slip_image", AsyncMock(return_value=None))
    monkeypatch.setattr(module, "extract_shared_play", Mock(return_value={
        "units": None, "legs": [{"selection": "Wolves ML", "odds": 100}],
    }))
    asyncio.run(cog.intake(source, []))
    review = cog.store.update_review.call_args_list[0].kwargs["review"]
    assert review["slip_base64"] == "" and review["shared_slip"] is True
    row = {**saved_row(), "review": review, "policy_version": "slip-v3"}
    cog.store.get.return_value = row
    cog.store.finalize_v3.return_value = {"outcome": "processing", "units": 1.75}
    thread.fetch_message.side_effect = [prompt, source]
    asyncio.run(cog.evaluate_v3(thread, row))
    assert cog.publisher.publish_approved.await_args.kwargs["slip"] is None


def test_registration_error_without_ballot_is_reported_once_and_not_failed(monkeypatch):
    cog, channel, _ = make_cog(monkeypatch)
    source, image = slip_source(channel)
    cog.store.register.side_effect = RuntimeError("registration unavailable")
    cog.store.claim_invalid.side_effect = [True, False]

    asyncio.run(cog.intake(source, [image]))
    asyncio.run(cog.intake(source, [image]))

    cog.store.fail.assert_not_called()
    cog.publisher.staff_alert.assert_awaited_once()
    assert "registration" in cog.publisher.staff_alert.await_args.args[1].lower()
    channel.send.assert_awaited_once()
    assert "don't repost" in channel.send.await_args.args[0]


def test_uncertain_registration_never_fails_a_ballot_that_was_saved(monkeypatch):
    cog, channel, _ = make_cog(monkeypatch)
    source, image = slip_source(channel)
    cog.store.find.side_effect = [None, {"message_id": "500"}]
    cog.store.register.side_effect = RuntimeError("response lost")

    asyncio.run(cog.intake(source, [image]))

    cog.store.fail.assert_not_called()
    cog.store.claim_invalid.assert_not_called()
    assert "uncertain" in cog.publisher.staff_alert.await_args.args[1]
    assert "don't repost" in channel.send.await_args.args[0]


@pytest.mark.parametrize(("title", "shown", "prefill"), [
    (None, "Not set yet", ""), ("1.5u Wolves ML", "1.5u", "1.5"),
])
def test_slip_without_units_still_prompts_and_title_stake_prefills_form(monkeypatch, title, shown, prefill):
    async def check():
        cog, channel, _ = make_cog(monkeypatch)
        if title:
            channel = review_thread()
            channel.name, channel.send = title, AsyncMock()
        source, image = slip_source(channel)
        cog.publisher.images.extract_play.return_value = {
            "units": None, "legs": [{"selection": "Wolves ML", "odds": 100}],
        }
        channel.send.return_value = SimpleNamespace(id=900)
        await cog.intake(source, [image])
        cog.store.fail.assert_not_called()
        assert "Confirm play details" in str(channel.send.call_args.kwargs["view"].children)
        assert shown in channel.send.call_args.kwargs["embed"].fields[0].value
        review = cog.store.update_review.call_args_list[0].kwargs["review"]
        modal = SlipConfirmation(cog, {"message_id": "500", "review": review})
        assert modal.units.default == prefill
    asyncio.run(check())


def test_intake_failure_always_tells_capper_even_if_failure_bookkeeping_breaks(monkeypatch):
    async def check():
        cog, channel, _ = make_cog(monkeypatch)
        source, image = slip_source(channel)
        cog.publisher.images.extract_play.side_effect = RuntimeError("vision outage")
        cog.store.fail.side_effect = RuntimeError("database down")
        with pytest.raises(RuntimeError, match="database down"):
            await cog.intake(source, [image])
        sent = channel.send.call_args.args[0]
        assert sent.startswith("<@42>, slip review could not be prepared")
        assert "staff have been alerted" in sent and "vision outage" not in sent
    asyncio.run(check())


def test_objective_review_failure_tells_author_and_never_posts_free_play(monkeypatch):
    async def check():
        cog, _, _ = make_cog(monkeypatch)
        row = saved_row()
        row.update(state="failed", policy_version="slip-v3")
        row["review"]["source_channel_id"] = "500"
        cog.store.get.return_value = row
        cog.store.fail.side_effect = lambda *_: None
        thread = review_thread()
        thread.send = AsyncMock()
        cog.publisher.resolve_channel.return_value = thread
        await cog.fail(500, "Original slip was edited or deleted.")
        cog.store.claim_personal_free_play.assert_not_called()
        cog.publish_free_play.assert_not_awaited()
        assert "Nothing was posted" in cog.publisher.staff_alert.call_args.args[1]
        assert thread.send.call_args.args[0].startswith("<@42>, this slip review stopped and was not posted")
    asyncio.run(check())


def test_blocked_intake_tells_capper_once_in_their_post(monkeypatch):
    async def check():
        cog, _, _ = make_cog(monkeypatch)
        cog.checked_forum.resolve = AsyncMock(return_value=forum_channel())
        paused, broken = review_thread(), review_thread(501)
        paused.send, broken.send = AsyncMock(), AsyncMock()
        cog.submission_notice_ready = False
        cog.publisher.resolve_channel.return_value = paused
        for _ in range(2):
            await cog.queue_intake(paused.id)
            await cog.intake_worker.coro(cog)
        paused.send.assert_awaited_once()
        assert "slip intake is paused" in paused.send.call_args.args[0]
        cog.submission_notice_ready = True
        cog.discover_thread = AsyncMock(side_effect=RuntimeError("boom"))
        cog.publisher.resolve_channel.return_value = broken
        await cog.queue_intake(broken.id)
        await cog.intake_worker.coro(cog)
        assert "could not process it yet" in broken.send.call_args.args[0]
        assert "boom" in cog.publisher.staff_alert.call_args.args[1]
    asyncio.run(check())


@pytest.mark.parametrize("already_queued", [False, True])
def test_testing_mode_explains_pause_once_and_allows_later_intake(monkeypatch, already_queued):
    async def check():
        cog, _, _ = make_cog(monkeypatch)
        forum, thread = forum_channel(), review_thread()
        cog.checked_forum.resolve = AsyncMock(return_value=forum)
        cog.discover_thread = AsyncMock()
        thread.send = AsyncMock()

        async def resolve(*args, **kwargs):
            await asyncio.sleep(0)
            return thread

        cog.publisher.resolve_channel.side_effect = resolve
        if already_queued:
            await cog.on_thread_create(thread)
        cog.publisher.get_testing.return_value = True
        if already_queued:
            await cog.intake_worker.coro(cog)
        else:
            await asyncio.gather(cog.on_thread_create(thread), cog.queue_intake(thread.id))
        thread.send.assert_awaited_once()
        notice = thread.send.call_args.args[0]
        assert "testing mode" in notice and "paused" in notice and "automatically" in notice
        assert not cog.queued_ids and cog.intake_queue.empty()
        cog.discover_thread.assert_not_awaited()
        cog.store.register.assert_not_called()

        cog.publisher.get_testing.return_value = False
        cog.ensure_submission_notice = AsyncMock()
        cog.forum_threads = AsyncMock(return_value=[thread])
        cog.store.scan_state.return_value = {"started_at": "2026-01-01T00:00:00+00:00"}
        await cog.scan_slips.coro(cog)
        cog.discover_thread.assert_awaited_once_with(forum, thread, since=datetime(2026, 1, 1, tzinfo=timezone.utc))
    asyncio.run(check())


@pytest.mark.parametrize("failure", ["lookup", "delete", "dm"])
def test_acknowledgement_failures_are_explicit_and_never_intake(monkeypatch, failure):
    async def check():
        cog, _, _ = make_cog(monkeypatch)
        forum, thread = forum_channel(), review_thread()
        member = SimpleNamespace(id=42, send=AsyncMock())
        forum.guild.get_member.return_value = member
        thread.fetch_message.return_value = SimpleNamespace(
            created_at=datetime.now(timezone.utc), author=SimpleNamespace(id=42, bot=False), attachments=[],
        )
        cog.has_submission_acknowledgement.return_value = False
        cog.intake = AsyncMock()
        denied = discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "Missing access")
        if failure == "lookup":
            cog.has_submission_acknowledgement.side_effect = denied
        elif failure == "delete":
            thread.delete.side_effect = denied
        else:
            member.send.side_effect = denied
        if failure == "dm":
            await cog.discover_thread(forum, thread, since=datetime(2026, 1, 1, tzinfo=timezone.utc))
            thread.delete.assert_awaited_once()
            cog.publisher.staff_alert.assert_awaited_once()
            assert "DM could not be delivered" in cog.publisher.staff_alert.call_args.args[1]
        else:
            with pytest.raises(discord.Forbidden):
                await cog.discover_thread(forum, thread, since=datetime(2026, 1, 1, tzinfo=timezone.utc))
            member.send.assert_not_awaited()
            if failure == "lookup":
                thread.delete.assert_not_awaited()
        cog.intake.assert_not_awaited()
    asyncio.run(check())


@pytest.mark.parametrize("kind", ["correct", "wrong-emoji", "wrong-user", "bot", "removed"])
def test_acknowledgement_checks_live_reaction_users_on_exact_notice(monkeypatch, kind):
    async def check():
        cog, _, _ = make_cog(monkeypatch)
        thread = review_thread(cog.notice_thread_id)
        cog.publisher.resolve_channel.return_value = thread
        user = SimpleNamespace(id=43 if kind == "wrong-user" else 42, bot=kind == "bot")
        async def users(**kwargs):
            yield user
        reaction = SimpleNamespace(
            emoji="\N{THUMBS DOWN SIGN}" if kind == "wrong-emoji" else module.ACKNOWLEDGEMENT_EMOJI,
            users=users,
        )
        thread.fetch_message.return_value = SimpleNamespace(
            author=cog.bot.user, reactions=[] if kind == "removed" else [reaction],
        )
        result = await CapperSlipReviews.has_submission_acknowledgement(cog, 42)
        assert result is (kind == "correct")
        thread.fetch_message.assert_awaited_once_with(cog.notice_thread_id)
    asyncio.run(check())


def test_acknowledgement_thread_is_never_processed_or_deleted(monkeypatch):
    async def check():
        cog, _, _ = make_cog(monkeypatch)
        forum, thread = forum_channel(), review_thread(cog.notice_thread_id)
        await cog.discover_thread(forum, thread)
        thread.fetch_message.assert_not_awaited()
        thread.delete.assert_not_awaited()
        cog.has_submission_acknowledgement.assert_not_awaited()
    asyncio.run(check())


def test_registered_review_is_not_deleted_when_acknowledgement_is_removed(monkeypatch):
    async def check():
        cog, _, _ = make_cog(monkeypatch)
        cog.store.find.return_value = saved_row()
        cog.has_submission_acknowledgement.return_value = False
        forum, thread = forum_channel(), review_thread()
        await cog.discover_thread(forum, thread)
        thread.delete.assert_not_awaited()
        thread.fetch_message.assert_not_awaited()
        cog.has_submission_acknowledgement.assert_not_awaited()
    asyncio.run(check())


def test_share_inbox_is_unpinned_so_read_first_can_be_pinned(monkeypatch):
    async def check():
        cog, _, _ = make_cog(monkeypatch)
        forum, notice, inbox = forum_channel(), review_thread(700), review_thread(800)
        inbox.owner_id = cog.bot.user.id
        inbox.flags = SimpleNamespace(pinned=True)
        monkeypatch.setattr(module.supabase_service, "select",
                            Mock(return_value=SimpleNamespace(data=[{"thread_id": "800"}])))
        cog.publisher.resolve_channel.side_effect = None
        cog.publisher.resolve_channel.return_value = inbox
        full = discord.HTTPException(SimpleNamespace(status=400, reason="Bad Request"), {"code": 30047})
        notice.edit.side_effect = [full, None]

        await cog.pin_submission_notice(forum, notice)

        assert inbox.edit.await_args.kwargs["pinned"] is False
        assert notice.edit.await_count == 2
        cog.publisher.staff_alert.assert_not_awaited()
    asyncio.run(check())


def test_deleted_notice_is_replaced_once_and_earlier_slips_wait_for_new_handshake(monkeypatch):
    async def check():
        cog, _, prompt = make_cog(monkeypatch)
        forum, replacement, slip = forum_channel(), review_thread(700), review_thread(500)
        cog.checked_forum.resolve = AsyncMock(return_value=forum)
        saved = {"forum_channel_id": str(forum.id), "thread_id": "400"}
        monkeypatch.setattr(module.supabase_service, "select", Mock(return_value=SimpleNamespace(data=[saved])))
        update = Mock(return_value=SimpleNamespace(data=[saved]))
        monkeypatch.setattr(module.supabase_service, "update", update)
        missing = discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), {"code": 10003, "message": "Unknown Channel"})
        error = RuntimeError("submission notice=400 is not reachable")
        error.__cause__ = missing
        cog.publisher.resolve_channel.side_effect = [error] + [replacement] * 10
        replacement.owner_id = cog.bot.user.id
        replacement.flags = SimpleNamespace(pinned=False)
        notice = SimpleNamespace(id=replacement.id, author=cog.bot.user, content=module.SUBMISSION_NOTICE,
                                 add_reaction=AsyncMock(), reactions=[])
        forum.create_thread.return_value = SimpleNamespace(thread=replacement, message=notice)
        replacement.fetch_message.return_value = notice

        async def history(**kwargs):
            for reply in ():
                yield reply

        replacement.history = history
        cog.discover = AsyncMock()
        await cog.scan_slips.coro(cog)
        assert cog.submission_notice_ready and cog.notice_thread_id == replacement.id
        assert update.call_args_list == [
            call("capper_forum_notices", {"thread_id": "sending"}, saved),
            call("capper_forum_notices", {"thread_id": "700"}, {"forum_channel_id": str(forum.id), "thread_id": "sending"}),
        ]
        replacement.edit.assert_awaited_once_with(pinned=True, reason="Keep privacy and submission rules visible before upload")
        notice.add_reaction.assert_awaited_once_with(module.ACKNOWLEDGEMENT_EMOJI)
        replacement.fetch_message.assert_not_awaited()
        cog.discover.assert_awaited_once_with(forum)

        saved["thread_id"] = "700"
        cog.notice_thread_id = None
        replacement.flags.pinned = True
        await cog.ensure_submission_notice()
        forum.create_thread.assert_awaited_once()
        assert cog.notice_thread_id == 700

        # Another post holding the forum's only pin slot must not pause intake, and alerts staff once.
        replacement.flags.pinned = False
        replacement.edit.side_effect = discord.HTTPException(
            SimpleNamespace(status=400, reason="Bad Request"), {"code": 30047, "message": "Maximum pinned"})
        cog.publisher.staff_alert.reset_mock()
        await cog.scan_slips.coro(cog)
        await cog.scan_slips.coro(cog)
        assert cog.submission_notice_ready
        cog.publisher.staff_alert.assert_awaited_once()
        assert cog.publisher.staff_alert.await_args.args[0] == "capper_notice_pin"
        cog.publisher.staff_alert.reset_mock()
        replacement.flags.pinned = True

        del cog.has_submission_acknowledgement
        source, image = slip_source(slip)
        source.author.bot = False
        slip.fetch_message.return_value = source
        slip.send = AsyncMock(return_value=prompt)
        cog.store.claim_invalid.side_effect = [True, False]
        cog.intake = AsyncMock()
        since = datetime(2026, 1, 1, tzinfo=timezone.utc)
        await cog.discover_thread(forum, slip, since=since)
        await cog.discover_thread(forum, slip, since=since)
        slip.send.assert_awaited_once()
        slip.delete.assert_not_awaited()
        cog.intake.assert_not_awaited()
        assert "/700/700" in slip.send.await_args.args[0]

        async def users(**kwargs):
            yield source.author

        notice.reactions.append(SimpleNamespace(emoji=module.ACKNOWLEDGEMENT_EMOJI, users=users))
        await cog.discover_thread(forum, slip, since=since)
        cog.intake.assert_awaited_once_with(source, [image])
        slip.delete.assert_not_awaited()
        cog.publisher.staff_alert.assert_not_awaited()
    asyncio.run(check())


@pytest.mark.parametrize("wrong", ["forum", "guild", "owner", "author", "unrelated"])
def test_saved_notice_must_be_the_bot_rules_post_before_any_changes(monkeypatch, wrong):
    cog, _, _ = make_cog(monkeypatch)
    forum, thread = forum_channel(), review_thread(701)
    cog.checked_forum.resolve = AsyncMock(return_value=forum)
    cog.publisher.resolve_channel.return_value = thread
    monkeypatch.setattr(module.supabase_service, "select", Mock(return_value=SimpleNamespace(data=[{"thread_id": "701"}])))
    if wrong == "forum":
        thread.parent_id = 1234
    if wrong == "guild":
        thread.guild.id = 5678
    thread.owner_id = 42 if wrong == "owner" else cog.bot.user.id
    if wrong != "unrelated":
        thread.name = module.NOTICE_TITLE
    thread.archived = True
    message = SimpleNamespace(id=thread.id, author=SimpleNamespace(id=42) if wrong == "author" else cog.bot.user,
                              content="Other content", edit=AsyncMock(), add_reaction=AsyncMock())
    thread.fetch_message.return_value = message
    with pytest.raises(RuntimeError, match="outside|bot-owned|READ FIRST"):
        asyncio.run(cog.ensure_submission_notice())
    forum.create_thread.assert_not_awaited()
    thread.edit.assert_not_awaited()
    message.edit.assert_not_awaited()
    message.add_reaction.assert_not_awaited()


@pytest.mark.parametrize("failure", ["denied", "missing-message", "lost-claim"])
def test_notice_recovery_fails_closed_without_creating_a_duplicate(monkeypatch, failure):
    cog, _, _ = make_cog(monkeypatch)
    forum = forum_channel()
    cog.checked_forum.resolve = AsyncMock(return_value=forum)
    monkeypatch.setattr(module.supabase_service, "select", Mock(return_value=SimpleNamespace(data=[{"thread_id": "400"}])))
    update = Mock(return_value=SimpleNamespace(data=[]))
    monkeypatch.setattr(module.supabase_service, "update", update)
    if failure == "denied":
        cause = discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "Missing access")
    else:
        code = 10008 if failure == "missing-message" else 10003
        cause = discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), {"code": code, "message": "Missing"})
    error = RuntimeError("not reachable")
    error.__cause__ = cause
    cog.publisher.resolve_channel.side_effect = error
    cog.discover = AsyncMock()

    asyncio.run(cog.scan_slips.coro(cog))

    assert not cog.submission_notice_ready
    assert update.call_count == (1 if failure == "lost-claim" else 0)
    forum.create_thread.assert_not_awaited()
    cog.discover.assert_not_awaited()
    cog.publisher.staff_alert.assert_awaited_once()


@pytest.mark.parametrize("bot_reacted", [False, True])
@pytest.mark.parametrize("transient_status", [None, 429, 503])
def test_submission_notice_explains_acknowledgement_and_seeds_handshake(monkeypatch, bot_reacted, transient_status):
    async def check():
        cog, _, _ = make_cog(monkeypatch)
        forum, thread = forum_channel(), review_thread(cog.notice_thread_id)
        cog.checked_forum.resolve = AsyncMock(return_value=forum)
        cog.publisher.resolve_channel.return_value = thread
        thread.name = module.NOTICE_TITLE
        thread.owner_id = cog.bot.user.id
        thread.flags = SimpleNamespace(pinned=True)
        notice = SimpleNamespace(
            id=thread.id, author=cog.bot.user, content="Old rules", edit=AsyncMock(), add_reaction=AsyncMock(),
            reactions=[SimpleNamespace(emoji=module.ACKNOWLEDGEMENT_EMOJI, me=bot_reacted)],
        )
        thread.fetch_message.return_value = notice
        if transient_status is not None:
            monkeypatch.setattr("src.discord_retry.asyncio.sleep", AsyncMock())
            error = discord.HTTPException(
                SimpleNamespace(status=transient_status, reason="Temporarily unavailable", headers={}), "Try later",
            )
            thread.fetch_message.side_effect = [error, notice]
        reply = SimpleNamespace(id=thread.id + 1, delete=AsyncMock())
        async def history(**kwargs):
            yield reply
        thread.history = history
        monkeypatch.setattr(module.supabase_service, "select", Mock(
            return_value=SimpleNamespace(data=[{"thread_id": str(thread.id)}]),
        ))
        await cog.ensure_submission_notice()
        notice.edit.assert_awaited_once()
        text = notice.edit.call_args.kwargs["content"]
        assert module.ACKNOWLEDGEMENT_EMOJI in text
        assert "Unacknowledged posts are deleted" in text
        assert "This READ FIRST thread is read-only" in text
        assert f"one post per slip** in <#{module.CAPPER_BALLOT_CHANNEL_ID}>" in text
        assert f"Do not submit in <#{module.OFFICIAL_CHANNEL_ID}>" in text
        assert "The bot creates a thread there for each approved pick" in text
        assert "Confirm play details" in text and "Open form" in text
        assert "SHARE SLIPS HERE" in text
        assert "Free: 0.25-1.50u; Official: >1.50-3u" in text
        assert "title stake (1.75u-3u, 0.25u steps)" in text
        assert "1.75u Lakers ML" in text and "title stake" in text
        assert "the body may be blank" in text
        assert "first 3 official picks per Eastern day (4 for" in text
        assert "Each extra pick needs one other active capper's approval." in text
        assert "three team plays daily (Eastern)" not in text
        assert len(text.encode("utf-16-le")) // 2 <= 2000
        if bot_reacted:
            notice.add_reaction.assert_not_awaited()
        else:
            notice.add_reaction.assert_awaited_once_with(module.ACKNOWLEDGEMENT_EMOJI)
        reply.delete.assert_awaited_once()
        cog.publisher.staff_alert.assert_not_awaited()
        forum.create_thread.assert_not_awaited()
    asyncio.run(check())


@pytest.mark.parametrize("bot", [False, True])
@pytest.mark.parametrize("starter", [False, True])
def test_notice_thread_deletes_all_replies_but_preserves_starter(monkeypatch, bot, starter):
    async def check():
        cog, _, _ = make_cog(monkeypatch)
        cog.queue_intake = AsyncMock()
        thread = review_thread(cog.notice_thread_id)
        message = SimpleNamespace(
            id=thread.id if starter else thread.id + 1,
            channel=thread, guild=thread.guild, author=SimpleNamespace(bot=bot), delete=AsyncMock(),
        )
        await cog.on_message(message)
        if starter:
            message.delete.assert_not_awaited()
        else:
            message.delete.assert_awaited_once()
        cog.queue_intake.assert_not_awaited()
    asyncio.run(check())


@pytest.mark.parametrize("kind", ["other-thread", "other-guild", "other-forum"])
def test_notice_read_only_gate_does_not_delete_elsewhere(monkeypatch, kind):
    async def check():
        cog, _, _ = make_cog(monkeypatch)
        thread = review_thread(500 if kind == "other-thread" else cog.notice_thread_id)
        if kind == "other-guild":
            thread.guild.id = 456
        if kind == "other-forum":
            thread.parent_id = 456
        message = SimpleNamespace(
            id=thread.id + 1, channel=thread, guild=thread.guild,
            author=SimpleNamespace(bot=False), delete=AsyncMock(),
        )
        await cog.on_message(message)
        message.delete.assert_not_awaited()
    asyncio.run(check())


@pytest.mark.parametrize("missing", [False, True])
def test_notice_reply_delete_errors_are_not_silently_ignored(monkeypatch, missing):
    async def check():
        cog, _, _ = make_cog(monkeypatch)
        exception = discord.NotFound if missing else discord.Forbidden
        message = create_autospec(discord.Message, instance=True)
        message.id = 123
        message.delete.side_effect = exception(
            SimpleNamespace(status=404 if missing else 403, reason="Unavailable"), "Unavailable",
        )
        if missing:
            await cog.delete_notice_reply(message)
            cog.publisher.staff_alert.assert_not_awaited()
        else:
            with pytest.raises(discord.Forbidden):
                await cog.delete_notice_reply(message)
            cog.publisher.staff_alert.assert_awaited_once()
    asyncio.run(check())


def test_scan_recovers_reported_postgres_cursor_without_alert_or_republishing(monkeypatch):
    import src.datetime_utils as datetime_utils
    import src.services.slip_review_service as slip_service

    def python310_fromisoformat(value):
        if value == "2026-10-29T04:49:59.21968+00:00":
            raise ValueError("Invalid isoformat string")
        return datetime.fromisoformat(value)

    parser = Mock(wraps=datetime)
    parser.fromisoformat.side_effect = python310_fromisoformat
    monkeypatch.setattr(datetime_utils, "datetime", parser)
    monkeypatch.setattr(slip_service, "datetime", parser)

    async def check():
        cog, _, _ = make_cog(monkeypatch)
        forum, thread, known = forum_channel(), review_thread(), review_thread(501)
        cog.checked_forum.resolve = AsyncMock(return_value=forum)
        cog.ensure_submission_notice = AsyncMock()
        cog.store.scan_state.return_value = {
            "started_at": "2026-10-22T03:29:29.619288+00:00",
            "forum_scanned_at": "2026-10-29T04:49:59.21968+00:00",
        }
        cog.forum_threads = AsyncMock(return_value=[thread, known])
        cog.store.known_ids.return_value = {501}
        thread.fetch_message.return_value = SimpleNamespace(
            created_at=datetime.now(timezone.utc), author=SimpleNamespace(id=42, bot=False),
            attachments=[SimpleNamespace(content_type="image/png")],
        )
        cog.intake = AsyncMock()
        await cog.scan_slips.coro(cog)
        cog.forum_threads.assert_awaited_once_with(
            forum, since=datetime(2026, 10, 29, 4, 49, 59, 219680, tzinfo=timezone.utc),
        )
        cog.intake.assert_awaited_once_with(thread.fetch_message.return_value, thread.fetch_message.return_value.attachments)
        known.fetch_message.assert_not_awaited()
        cog.store.advance_forum.assert_called_once()
        cog.publisher.staff_alert.assert_not_awaited()
        cog.publisher.publish_approved.assert_not_awaited()
        assert cog.submission_notice_ready
    asyncio.run(check())


def test_forum_thread_listing_includes_archived_posts_and_filters_other_forums(monkeypatch):
    cog, _, _ = make_cog(monkeypatch)
    forum = forum_channel()
    active, archived, other = review_thread(500), review_thread(501), review_thread(502)
    other.parent_id = 999
    forum.threads = [active, other]

    async def history(**kwargs):
        yield archived

    forum.archived_threads = history
    assert [thread.id for thread in asyncio.run(cog.forum_threads(forum))] == [500, 501]


def test_forum_reactions_route_to_saved_thread_and_ignore_sibling_posts(monkeypatch):
    cog, _, _ = make_cog(monkeypatch)
    thread = review_thread()
    row = saved_row()
    row["review"]["source_channel_id"] = "500"
    cog.store.pending.return_value = [row]
    cog.store.respond.return_value = "saved"
    cog.publisher.resolve_channel.return_value = thread
    cog.evaluate = AsyncMock()
    payload = SimpleNamespace(guild_id=123, channel_id=500, message_id=900, emoji=module.TAIL, user_id=43)
    asyncio.run(cog.reaction(payload, added=True))
    cog.store.respond.assert_called_once_with(500, 43, "yes_add")
    assert cog.evaluate.call_args.args[0] is thread
    cog.store.respond.reset_mock()
    payload.channel_id = 501
    asyncio.run(cog.reaction(payload, added=True))
    cog.store.respond.assert_not_called()


def test_restart_recovery_resolves_and_reopens_saved_thread(monkeypatch):
    cog, _, _ = make_cog(monkeypatch)
    row, thread = saved_row(), review_thread()
    row["review"]["source_channel_id"] = "500"
    cog.store.get.return_value = row
    thread.archived = True
    cog.publisher.resolve_channel.return_value = thread
    cog.reconcile_reactions = AsyncMock()
    asyncio.run(cog.process_row(forum_channel(), row, reconcile=True))
    cog.publisher.resolve_channel.assert_awaited_with(500, "saved capper review thread", required=True)
    thread.edit.assert_awaited_once()
    cog.reconcile_reactions.assert_awaited_once_with(thread, row)


def test_nightly_forum_cleanup_records_before_deleting_and_preserves_active_posts(monkeypatch):
    cog, _, _ = make_cog(monkeypatch)
    forum = forum_channel()
    completed, active, interrupted, unknown = [review_thread(value) for value in (500, 501, 502, 503)]
    row = saved_row()
    row.update(state="published")
    row["review"]["source_channel_id"] = "500"
    pending = deepcopy(row)
    pending.update(message_id="501", state="pending")
    pending["review"]["source_channel_id"] = "501"
    processing = deepcopy(row)
    processing.update(message_id="502", state="processing")
    processing["review"]["source_channel_id"] = "502"
    cog.publisher.resolve_channel.return_value = forum
    cog.store.pending.return_value = [pending]
    cog.store.interrupted.return_value = [processing]
    cog.store.find.side_effect = lambda value: row if value == 500 else None
    cog.store.get.return_value = row
    cog.forum_threads = AsyncMock(return_value=[completed, active, interrupted, unknown])
    events = []

    async def record(*args):
        events.append("record")

    async def delete(**kwargs):
        events.append("delete")

    cog.records = Mock(save=AsyncMock(side_effect=record))
    completed.delete.side_effect = delete
    asyncio.run(cog.daily_cleanup.coro(cog))
    assert events == ["record", "delete"]
    for thread in (active, interrupted, unknown):
        thread.delete.assert_not_awaited()


def test_record_failure_prevents_source_deletion_and_alerts_staff(monkeypatch):
    cog, _, _ = make_cog(monkeypatch)
    thread = review_thread()
    row = saved_row()
    row["state"] = "rejected"
    row["review"]["source_channel_id"] = "500"
    cog.publisher.resolve_channel.return_value = forum_channel()
    cog.forum_threads = AsyncMock(return_value=[thread])
    cog.store.find.return_value = row
    cog.store.get.return_value = row
    cog.records = Mock(save=AsyncMock(side_effect=RuntimeError("record forum unavailable")))
    asyncio.run(cog.daily_cleanup.coro(cog))
    thread.delete.assert_not_awaited()
    cog.publisher.staff_alert.assert_awaited_once()


def test_valid_source_detects_edits_even_when_text_was_restored(monkeypatch):
    cog, channel, _ = make_cog(monkeypatch)
    source = SimpleNamespace(author=SimpleNamespace(id=42), content="", edited_at=datetime.now(timezone.utc),
                             attachments=[SimpleNamespace(id=700)])
    channel.fetch_message.return_value = source
    assert not asyncio.run(CapperSlipReviews.valid_source(cog, channel, saved_row()))


def test_slow_publication_does_not_block_another_reviews_deadline(monkeypatch):
    async def check():
        cog, channel, _ = make_cog(monkeypatch)
        first = saved_row()
        second = deepcopy(first)
        second["message_id"] = "501"
        cog.store.get.side_effect = lambda message_id: first if message_id == 500 else second
        started, release, second_done = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def evaluate(_, row):
            if row["message_id"] == "500":
                started.set()
                await release.wait()
            else:
                second_done.set()

        cog.evaluate = evaluate
        first_task = asyncio.create_task(cog.process_row(channel, first))
        await started.wait()
        try:
            await asyncio.wait_for(cog.process_row(channel, second), timeout=1)
            assert second_done.is_set()
        finally:
            release.set()
            await first_task
    asyncio.run(check())


def test_inflight_image_extraction_is_not_treated_as_interrupted_intake(monkeypatch):
    cog, channel, _ = make_cog(monkeypatch)
    row = saved_row()
    row["review_message_id"] = None
    row["review"].pop("parsed")
    cog.intake_ids.add(500)
    asyncio.run(cog.evaluate(channel, row))
    cog.store.fail.assert_not_called()
    cog.valid_source.assert_not_awaited()


def test_testing_mode_requires_reaction_recovery_before_live_processing_resumes(monkeypatch):
    cog, _, _ = make_cog(monkeypatch)
    cog.publisher.get_testing.return_value = True
    asyncio.run(cog.process_reviews.coro(cog))
    assert cog.needs_reconciliation
    cog.store.finalize.assert_not_called()
    cog.store.pending.assert_not_called()
