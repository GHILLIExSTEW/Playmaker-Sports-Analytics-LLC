from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.services.official_play_service import OfficialPlayService
import src.services.official_play_service as official_play_module


@pytest.mark.parametrize("current_id", ["502", "503"])
def test_free_play_move_guards_old_reply_and_recognizes_committed_retry(monkeypatch, current_id):
    service = OfficialPlayService()
    play = {
        "id": 7, "user_id": 42, "tracking_scope": "capper", "status": "open",
        "message_id": "501", "free_play_thread_id": "500",
    }
    update = Mock(return_value=SimpleNamespace(data=[]))
    monkeypatch.setattr(official_play_module.supabase_service, "update", update)
    monkeypatch.setattr(service, "_fetch_play", lambda _: {**play, "free_play_thread_id": current_id, "message_id": "502"})
    if current_id == "502":
        service.move_free_play_card(play, 502, 502)
    else:
        with pytest.raises(RuntimeError, match="linked"):
            service.move_free_play_card(play, 502, 502)
    update.assert_called_once_with(
        "plays", {"free_play_thread_id": "502", "message_id": "502"},
        {"id": 7, "user_id": 42, "tracking_scope": "capper", "free_play_thread_id": "500", "message_id": "501"},
    )


def test_settle_play_updates_valid_play_columns(monkeypatch):
    service = OfficialPlayService()
    updates = []

    monkeypatch.setattr(service, "_fetch_play", lambda play_id: {"units": 2})

    def update(table, payload, match, allowed=None):
        updates.append((table, payload, match, allowed))
        return SimpleNamespace(data=[{"id": 42}])

    monkeypatch.setattr(official_play_module.supabase_service, "update", update)

    outcome = service.settle_play(42, "win")

    assert outcome == {"result": "win", "tally": 2.0}
    assert updates[0][0] == "plays"
    assert updates[0][2] == {"id": 42}
    assert updates[0][3] == {"status": ["open", "regraded"]}
    assert set(updates[0][1]) == {"status", "settled_at"}
    assert datetime.fromisoformat(updates[0][1]["settled_at"]).tzinfo is not None


def test_settle_play_loses_race_to_a_different_result(monkeypatch):
    service = OfficialPlayService()
    statuses = iter([{"units": 2, "status": "open"}, {"units": 2, "status": "win"}])
    monkeypatch.setattr(service, "_fetch_play", lambda play_id: next(statuses))
    monkeypatch.setattr(official_play_module.supabase_service, "update",
                        Mock(return_value=SimpleNamespace(data=[])))
    with pytest.raises(official_play_module.PlayAlreadySettled, match="already settled as WIN") as raised:
        service.settle_play(42, "loss")
    assert raised.value.status == "win"


def test_settle_play_treats_already_committed_same_result_as_success(monkeypatch):
    service = OfficialPlayService()
    statuses = iter([{"units": 2, "status": "open"}, {"units": 2, "status": "win"}])
    monkeypatch.setattr(service, "_fetch_play", lambda play_id: next(statuses))
    monkeypatch.setattr(official_play_module.supabase_service, "update",
                        Mock(return_value=SimpleNamespace(data=[])))
    assert service.settle_play(42, "win") == {"result": "win", "tally": 2.0}


def test_new_play_carries_unique_submission_key_and_idempotent_insert(monkeypatch):
    service = OfficialPlayService()
    monkeypatch.setattr(service, "_ensure_default_sport", lambda: 1)
    monkeypatch.setattr(service, "_ensure_user", lambda *args: 2)
    monkeypatch.setattr(service, "free_play_conflict", lambda *args: None)
    monkeypatch.setattr(official_play_module.supabase_service, "select", Mock(return_value=SimpleNamespace(data=[])))
    insert = Mock(return_value=SimpleNamespace(data=[{"id": 7}]))
    upsert = Mock()
    monkeypatch.setattr(official_play_module.supabase_service, "insert", insert)
    monkeypatch.setattr(official_play_module.supabase_service, "upsert", upsert)
    for _ in range(2):
        service.create_play_record("900", "Ace", 1, 1, "-110", tracking_scope="capper",
                                   leg_records=[{"selection": "Team ML", "odds": -110}])
    keys = [call.args[1]["submission_key"] for call in insert.call_args_list]
    assert len(set(keys)) == 2 and all(len(key) == 36 for key in keys)
    assert all(call.kwargs == {"idempotency_column": "submission_key"} for call in insert.call_args_list)
    # Legs are always written with a replay-safe upsert.
    assert all(call.args[0] == "play_legs" and call.args[2] == ["play_id", "leg_number"] for call in upsert.call_args_list)


def test_edit_play_overwrites_legs_before_trimming_and_never_deletes_all(monkeypatch):
    service = OfficialPlayService()
    monkeypatch.setattr(service, "_fetch_play", lambda _: {"units": 1, "team_approval": None})
    monkeypatch.setattr(service, "get_play_legs", lambda _: [
        {"leg_number": 1, "selection": "A ML", "odds": 100, "details": {"sport": "nfl"}},
        {"leg_number": 2, "selection": "B ML", "odds": 100, "details": None},
    ])
    order = []
    monkeypatch.setattr(official_play_module.supabase_service, "update", lambda *args, **kwargs: order.append("update"))
    monkeypatch.setattr(official_play_module.supabase_service, "upsert",
                        lambda table, rows, conflict: order.append(("upsert", table, rows, conflict)))
    monkeypatch.setattr(official_play_module.supabase_service, "delete",
                        Mock(side_effect=AssertionError("must not delete every leg")))
    monkeypatch.setattr(official_play_module.supabase_service, "_execute", lambda operation: order.append("trim"))
    service.edit_play_record(7, 1, "", ["A ML"], [-110])
    assert order[0] == "update" and order[-1] == "trim"
    _, table, rows, conflict = order[1]
    assert table == "play_legs" and conflict == ["play_id", "leg_number"]
    assert rows == [{"play_id": 7, "leg_number": 1, "selection": "A ML", "odds": -110, "details": {"sport": "nfl"}}]


def test_fixed_entry_payout_cannot_use_per_leg_editor(monkeypatch):
    service = OfficialPlayService()
    monkeypatch.setattr(service, "_fetch_play", lambda _: {"entry_payout": 3.0})
    update = Mock()
    monkeypatch.setattr(official_play_module.supabase_service, "update", update)

    with pytest.raises(ValueError, match="cannot be edited as per-leg odds"):
        service.edit_play_record(7, 1, "", ["A ML"], [-110])

    update.assert_not_called()


def test_regrading_fixed_entry_payout_clears_original_payout(monkeypatch):
    service = OfficialPlayService()
    update = Mock()
    monkeypatch.setattr(official_play_module.supabase_service, "update", update)

    service.regrade_play(7, 1, 150, "Regraded with remaining-leg odds")

    assert update.call_args.args[1]["entry_payout"] is None


def test_edit_free_play_cannot_raise_stake_above_one_unit(monkeypatch):
    service = OfficialPlayService()
    monkeypatch.setattr(service, "_fetch_play", lambda _: {
        "units": 1, "tracking_scope": "capper", "ballot_message_id": "500", "team_approval": None,
    })
    update = Mock()
    monkeypatch.setattr(official_play_module.supabase_service, "update", update)
    with pytest.raises(ValueError, match="at most 1.5u"):
        service.edit_play_record(7, 2, "", ["A ML"], [-110])
    update.assert_not_called()


def test_ballot_free_play_cannot_be_recorded_above_one_unit():
    result = OfficialPlayService().create_play_record(
        "900", "Ace", 2, 1, "-110", tracking_scope="capper", ballot_message_id="500",
    )
    assert "at most 1.5u" in result["error"]


@pytest.mark.parametrize(("ballot_id", "thread_id", "policy"), [
    ("500", None, "slip-v3"),
    ("500", None, None),
    (None, "600", None),
])
def test_free_play_allows_quarter_stake_parlay_above_one_unit(monkeypatch, ballot_id, thread_id, policy):
    service = OfficialPlayService()
    monkeypatch.setattr(service, "_ensure_default_sport", lambda: 1)
    monkeypatch.setattr(service, "_ensure_user", lambda *args: 2)
    monkeypatch.setattr(service, "free_play_conflict", lambda *args: None)
    monkeypatch.setattr(official_play_module.supabase_service, "select", Mock(return_value=SimpleNamespace(data=[])))
    monkeypatch.setattr(
        official_play_module.supabase_service, "insert",
        Mock(return_value=SimpleNamespace(data=[{"id": 7}])),
    )
    upsert = Mock()
    monkeypatch.setattr(official_play_module.supabase_service, "upsert", upsert)

    result = service.create_play_record(
        "900", "Ace", 1.5, 2, "+264", tracking_scope="capper", ballot_message_id=ballot_id,
        free_play_thread_id=thread_id, free_play_policy_version=policy,
        leg_records=[{"selection": "A ML", "odds": 100}, {"selection": "B ML", "odds": 100}],
    )

    assert result["units"] == 1.5
    assert upsert.call_args.args[1][0]["odds"] == 100


def test_official_fixed_entry_payout_persists_aggregate_odds_without_fake_leg_odds(monkeypatch):
    service = OfficialPlayService()
    monkeypatch.setattr(service, "_ensure_default_sport", lambda: 1)
    monkeypatch.setattr(service, "_ensure_user", lambda *args: 2)
    monkeypatch.setattr(
        official_play_module.supabase_service, "select",
        Mock(return_value=SimpleNamespace(data=[])),
    )
    insert = Mock(return_value=SimpleNamespace(data=[{"id": 7}]))
    upsert = Mock()
    monkeypatch.setattr(official_play_module.supabase_service, "insert", insert)
    monkeypatch.setattr(official_play_module.supabase_service, "upsert", upsert)
    payout = {"type": "fixed", "multiplier": "3.5", "american_odds": 250}
    approval = {
        "policy_version": "slip-v3", "author_id": "42", "voter_choices": {"42": "yes"},
        "units": 1.25, "stars": None, "peer_approval_count": 0, "approval_required": False,
        "peer_approver_id": None,
    }

    result = service.create_play_record(
        "42", "Ace", 1.25, 2, 250, tracking_scope="official", ballot_message_id="500",
        team_approval=approval, entry_payout=payout,
        leg_records=[{"selection": "Pick one", "odds": None}, {"selection": "Pick two", "odds": None}],
    )

    assert result["play_id"] == 7
    assert insert.call_args.args[1]["odds"] == 250
    assert insert.call_args.args[1]["entry_payout"] == payout
    assert [leg["odds"] for leg in upsert.call_args.args[1]] == [None, None]


@pytest.mark.parametrize("recover", [False, True])
def test_ballot_metadata_is_on_play_and_response_not_legs(monkeypatch, recover):
    service = OfficialPlayService()
    monkeypatch.setattr(service, "_ensure_default_sport", lambda: 1)
    monkeypatch.setattr(service, "_ensure_user", lambda *args: 2)
    saved = {"id": 7, "user_id": 2, "sport_id": 1, "team_name": None, "play_text": "", "units": 2, "legs": 1, "odds": -118,
             "tracking_scope": "official", "stars": 4, "status": "open", "message_id": None}
    monkeypatch.setattr(official_play_module.supabase_service, "select", Mock(return_value=SimpleNamespace(data=[saved] if recover else [])))
    insert = Mock(return_value=SimpleNamespace(data=[{"id": 7}]))
    upsert = Mock()
    monkeypatch.setattr(official_play_module.supabase_service, "insert", insert)
    monkeypatch.setattr(official_play_module.supabase_service, "upsert", upsert)
    result = service.create_play_record(
        "900", "Official Playmaker Picks", 2, 1, "-118",
        leg_records=[{"selection": "Capitals ML", "odds": -118}],
        tracking_scope="official", stars=4, ballot_message_id="500",
    )
    assert result["stars"] == 4 and result["tracking_scope"] == "official"
    assert result["play_id"] == 7
    if recover:
        insert.assert_not_called()
    else:
        assert insert.call_args.args[1]["ballot_message_id"] == "500"
    assert set(upsert.call_args.args[1][0]) == {"play_id", "leg_number", "selection", "odds", "details"}


def test_personal_capper_play_over_three_units_is_rejected():
    service = OfficialPlayService()

    result = service.create_play_record(
    "900", "Ace", 10, 2, "+235125",
    tracking_scope="capper",
    leg_records=[
        {"selection": "L. James over 0.5 points", "odds": 100},
        {"selection": "P. Pritchard 2+ rebounds", "odds": 100},
    ],
    )

    assert result == {"error": "Personal capper plays cannot exceed 3 units."}


def test_capper_parlay_above_one_unit_is_rejected():
    service = OfficialPlayService()
    result = service.create_play_record(
        "900", "Ace", 2, 2, "+264", tracking_scope="capper",
        leg_records=[{"selection": "A ML", "odds": 100}, {"selection": "B ML", "odds": 100}],
    )
    assert result == {"error": "Personal capper parlays cannot be staked above 1 unit."}


def make_conflict_tables(monkeypatch, tables):
    class FakeQuery:
        def __init__(self, data):
            self._data = data

        def __getattr__(self, name):
            return lambda *args, **kwargs: self

        def execute(self):
            return SimpleNamespace(data=self._data)

    client = SimpleNamespace(table=lambda name: FakeQuery(tables[name]))
    monkeypatch.setattr(official_play_module.supabase_service, "_ensure_client", lambda: client)
    monkeypatch.setattr(official_play_module.supabase_service, "_execute", lambda operation: operation())


def test_free_play_conflict_blocks_open_official_legs_for_everyone(monkeypatch):
    service = OfficialPlayService()
    make_conflict_tables(monkeypatch, {
        "plays": [{"id": 11}],
        "play_legs": [{"play_id": 11, "selection": "Wolves  ML"}],
        "capper_ballots": [],
    })
    conflict = service.free_play_conflict("43", [{"selection": "wolves ml"}])
    assert "open official play #11" in conflict
    assert service.free_play_conflict("43", [{"selection": "Heat ML"}]) is None


def test_free_play_conflict_blocks_legs_cancelled_from_review_today(monkeypatch):
    service = OfficialPlayService()
    make_conflict_tables(monkeypatch, {
        "plays": [],
        "play_legs": [],
        "capper_ballots": [{"message_id": "500", "review": {"parsed": {"legs": [{"selection": "Wolves ML"}]}}}],
    })
    conflict = service.free_play_conflict("42", [{"selection": "Wolves ML"}])
    assert "cancelled a team review" in conflict.casefold()


def test_tail_policy_official_stake_must_match_tail_rating(monkeypatch):
    service = OfficialPlayService()
    monkeypatch.setattr(service, "_ensure_default_sport", lambda: 1)
    monkeypatch.setattr(service, "_ensure_user", lambda *args: 2)
    monkeypatch.setattr(official_play_module.supabase_service, "select", Mock(return_value=SimpleNamespace(data=[])))
    monkeypatch.setattr(official_play_module.supabase_service, "insert", Mock(return_value=SimpleNamespace(data=[{"id": 7}])))
    monkeypatch.setattr(official_play_module.supabase_service, "upsert", Mock())
    decision = {
        "policy_version": "slip-v2", "author_id": "42", "voter_choices": {"42": "yes", "43": "yes"},
        "yes": 2, "roster_size": 5, "counts": {"yes": 2}, "units": 2, "stars": 4,
    }
    result = service.create_play_record(
        "900", "Official", 2, 1, "-110", stars=4, ballot_message_id="500", team_approval=decision,
    )
    assert result["units"] == 2 and result["team_approval"] == decision
    with pytest.raises(ValueError, match="must match"):
        service.create_play_record(
            "900", "Official", 3, 1, "-110", stars=5, ballot_message_id="500", team_approval=decision,
        )


@pytest.mark.parametrize("scope", ["capper", "official"])
def test_created_play_returns_saved_team_details_for_card_artwork(monkeypatch, scope):
    service = OfficialPlayService()
    monkeypatch.setattr(service, "_ensure_sport", lambda _: 1)
    monkeypatch.setattr(service, "_ensure_user", lambda *args: 2)
    monkeypatch.setattr(service, "free_play_conflict", lambda *args: None)
    monkeypatch.setattr(
        official_play_module.supabase_service, "select",
        Mock(return_value=SimpleNamespace(data=[])),
    )
    insert = Mock(return_value=SimpleNamespace(data=[{"id": 361}]))
    upsert = Mock()
    monkeypatch.setattr(official_play_module.supabase_service, "insert", insert)
    monkeypatch.setattr(official_play_module.supabase_service, "upsert", upsert)
    leg = {
        "selection": "DAL Stars moneyline (3-way, excluding OT)",
        "odds": -105,
        "sport": "NHL",
        "home_name": "Dallas Stars",
        "away_name": "Montreal Canadiens",
        "market": "moneyline",
        "side": "home",
        "scope": "full_game",
    }

    result = service.create_play_record(
        "900", "Ace", 2.1, 1, "-105", tracking_scope=scope, leg_records=[leg],
    )

    saved_leg = upsert.call_args.args[1][0]
    assert result["leg_records"] == [{
        "selection": saved_leg["selection"],
        "odds": saved_leg["odds"],
        "details": saved_leg["details"],
    }]
    assert result["leg_records"][0]["details"]["sport"] == "hockey"
    assert result["leg_records"][0]["details"]["home_name"] == "Dallas Stars"


def test_new_capper_play_snapshots_selected_frame_path(monkeypatch):
    service = OfficialPlayService()
    path = "capper-frames/11111111-1111-1111-1111-111111111111/aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa.webp"
    monkeypatch.setattr(service, "_ensure_default_sport", lambda: 1)
    monkeypatch.setattr(service, "_ensure_user", lambda *args: 2)
    monkeypatch.setattr(
        official_play_module.supabase_service, "select",
        Mock(return_value=SimpleNamespace(data=[{"play_card_frame_path": path}])),
    )
    insert = Mock(return_value=SimpleNamespace(data=[{"id": 7}]))
    monkeypatch.setattr(official_play_module.supabase_service, "insert", insert)
    monkeypatch.setattr(official_play_module.supabase_service, "upsert", Mock())

    result = service.create_play_record("900", "Ace", 1, 1, "-110", tracking_scope="capper")

    assert result["capper_frame_path"] == path
    assert insert.call_args.args[1]["capper_frame_path"] == path


def test_team_approval_is_persisted_and_must_match_official_stake(monkeypatch):
    service = OfficialPlayService()
    monkeypatch.setattr(service, "_ensure_default_sport", lambda: 1)
    monkeypatch.setattr(service, "_ensure_user", lambda *args: 2)
    monkeypatch.setattr(official_play_module.supabase_service, "select", Mock(return_value=SimpleNamespace(data=[])))
    insert = Mock(return_value=SimpleNamespace(data=[{"id": 7}]))
    monkeypatch.setattr(official_play_module.supabase_service, "insert", insert)
    decision = {"yes": 2, "counts": {"no": 0}, "roster_size": 3, "units": 2, "stars": 4}
    result = service.create_play_record(
        "900", "Official", 2, 1, "-110", stars=4, ballot_message_id="500", team_approval=decision,
    )
    assert result["team_approval"] == decision
    assert insert.call_args.args[1]["team_approval"] == decision
    with pytest.raises(ValueError, match="must match"):
        service.create_play_record(
            "900", "Official", 1, 1, "-110", stars=3, ballot_message_id="500", team_approval=decision,
        )


def test_ballot_assigned_units_cannot_be_manually_edited(monkeypatch):
    service = OfficialPlayService()
    monkeypatch.setattr(service, "_fetch_play", lambda _: {"units": 2, "team_approval": {"yes": 2}})
    update = Mock()
    monkeypatch.setattr(official_play_module.supabase_service, "update", update)
    with pytest.raises(ValueError, match="cannot be edited"):
        service.edit_play_record(7, 1, "Team", ["Team ML"], [-110])
    update.assert_not_called()


@pytest.mark.parametrize("yes,size,units", [(2, 5, 1), (3, 5, 2), (4, 4, 3), (7, 7, 3)])
def test_slip_approval_uses_additional_supporters_not_legacy_majority(monkeypatch, yes, size, units):
    service = OfficialPlayService()
    monkeypatch.setattr(service, "_ensure_default_sport", lambda: 1)
    monkeypatch.setattr(service, "_ensure_user", lambda *args: 2)
    monkeypatch.setattr(official_play_module.supabase_service, "select", Mock(return_value=SimpleNamespace(data=[])))
    monkeypatch.setattr(official_play_module.supabase_service, "insert", Mock(return_value=SimpleNamespace(data=[{"id": 7}])))
    decision = {
        "policy_version": "slip-v1", "author_id": "42", "voter_choices": {"42": "yes"},
        "yes": yes, "roster_size": size, "counts": {"yes": yes, "no": 0, "pass": 0},
        "units": units, "stars": units + 2,
    }
    result = service.create_play_record(
        "900", "Official", units, 1, "-110", stars=units + 2,
        ballot_message_id="500", team_approval=decision,
    )
    assert result["units"] == units
    assert result["team_approval"] == decision
    decision["voter_choices"]["42"] = "pass"
    with pytest.raises(ValueError, match="author"):
        service.create_play_record(
            "900", "Official", units, 1, "-110", stars=units + 2,
            ballot_message_id="500", team_approval=decision,
        )


@pytest.mark.parametrize("selection,odds", [("Other ML", 100), ("Wolves ML", -110)])
def test_approved_slip_selection_and_odds_cannot_be_edited(monkeypatch, selection, odds):
    service = OfficialPlayService()
    monkeypatch.setattr(service, "_fetch_play", lambda _: {
        "units": 1, "team_name": None, "team_approval": {"policy_version": "slip-v1"},
    })
    monkeypatch.setattr(service, "get_play_legs", lambda _: [{"selection": "Wolves ML", "odds": 100}])
    update = Mock()
    monkeypatch.setattr(official_play_module.supabase_service, "update", update)
    with pytest.raises(ValueError, match="fresh slip review"):
        service.edit_play_record(7, 1, "", [selection], [odds])
    update.assert_not_called()