from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.services.play_features_service import (
    EASTERN,
    build_recap,
    clean_leg_details,
    combine_leg_results,
    current_streak,
    format_record,
    grade_leg,
    individual_capper_plays,
    play_sport_slug,
    previous_month,
    previous_week,
    record_summary,
    PlayFeaturesService,
    team_matches,
    vault_leaderboard,
)


def final(home, away, status="FT"):
    return {"status_code": status, "home_score": home, "away_score": away}


def test_clean_leg_details_keeps_known_fields_and_rejects_unknown_sport():
    details = clean_leg_details({
        "selection": "Lakers -3.5", "sport": "Basketball", "home_name": " Los Angeles  Lakers ",
        "away_name": "Celtics", "event_date": "2026-10-05", "market": "Spread", "side": "Home",
        "line": "-3.5", "scope": "full_game", "extra": "ignored",
    })
    assert details == {
        "sport": "basketball", "home_name": "Los Angeles Lakers", "away_name": "Celtics",
        "event_date": "2026-10-05", "market": "spread", "side": "home", "line": -3.5, "scope": "full_game",
    }
    assert clean_leg_details({"selection": "x", "sport": "curling"}) is None
    assert clean_leg_details({"selection": "x"}) is None
    assert clean_leg_details({"sport": "nfl", "event_date": "soon", "line": True})["event_date"] is None


@pytest.mark.parametrize(("sport", "expected"), [
    ("NBA", "basketball"),
    ("NHL", "hockey"),
    ("NCAAF", "ncaa"),
    ("College Football", "ncaa"),
])
def test_clean_leg_details_normalizes_league_names(sport, expected):
    assert clean_leg_details({"sport": sport})["sport"] == expected


def test_play_sport_slug():
    assert play_sport_slug([{"details": {"sport": "nfl"}}, {"details": {"sport": "nfl"}}]) == "nfl"
    assert play_sport_slug([{"details": {"sport": "nfl"}}, {"details": {"sport": "hockey"}}]) == "mixed"
    assert play_sport_slug([{"details": None}]) is None


def test_team_matches_requires_meaningful_fragment():
    assert team_matches("Lakers", "Los Angeles Lakers")
    assert team_matches("LA Lakers", "LA Lakers")
    assert not team_matches("LA", "Los Angeles Lakers")
    assert not team_matches("", "Lakers")


@pytest.mark.parametrize(("slip", "api", "expected"), [
    ("SF 49ers", "San Francisco 49ers", True),
    ("LA Chargers", "Los Angeles Chargers", True),
    ("Los Angeles Clippers", "LA Clippers", True),
    ("Jackson St", "Jackson State", True),
    ("NY Jets", "New York Giants", False),
    ("LA Rams", "Los Angeles Chargers", False),
])
def test_team_matches_city_codes(slip, api, expected):
    assert team_matches(slip, api) is expected


def test_find_event_ignores_slip_date_far_from_posting():
    event = {
        "event_id": 515712, "start_at": "2026-12-18T02:00:00Z", "home_name": "Oklahoma",
        "away_name": "Jackson State", "status_code": "NS", "home_score": None, "away_score": None,
    }
    query = Mock()
    for method in ("select", "eq", "gte", "lt"):
        getattr(query, method).return_value = query
    query.execute.return_value = SimpleNamespace(data=[event])
    client = Mock()
    client.table.return_value = query
    service = PlayFeaturesService(database=Mock())
    service.db._ensure_client.return_value = client
    service.db._execute.side_effect = lambda operation: operation()
    details = {"sport": "basketball", "home_name": "Oklahoma", "away_name": "Jackson St", "event_date": "2020-12-17"}

    found = service.find_event(details, "2026-12-17T21:20:42+00:00")

    assert found[0]["id"] == "515712"
    query.gte.assert_called_once_with("start_at", "2026-12-17T09:20:42+00:00")
    query.lt.assert_called_once_with("start_at", "2026-12-21T21:20:42+00:00")


def test_grade_leg_moneyline_spread_total():
    assert grade_leg({"market": "moneyline", "side": "home"}, final(110, 100)) == "win"
    assert grade_leg({"market": "moneyline", "side": "away"}, final(110, 100)) == "loss"
    assert grade_leg({"market": "spread", "side": "home", "line": -10}, final(110, 100)) == "void"
    assert grade_leg({"market": "spread", "side": "away", "line": 10.5}, final(110, 100)) == "win"
    assert grade_leg({"market": "total", "side": "over", "line": 209.5}, final(110, 100)) == "win"
    assert grade_leg({"market": "total", "side": "under", "line": 209.5}, final(110, 100)) == "loss"
    assert grade_leg({"market": "total", "side": "over", "line": 200}, final({"total": 110}, {"total": 100})) == "win"


def test_grade_leg_refuses_unfinished_partial_or_unknown_markets():
    assert grade_leg({"market": "moneyline", "side": "home"}, final(1, 0, status="Q4")) is None
    assert grade_leg({"market": "moneyline", "side": "home", "scope": "partial"}, final(1, 0)) is None
    assert grade_leg({"market": "other", "side": "home"}, final(1, 0)) is None
    assert grade_leg({"market": "spread", "side": "home"}, final(1, 0)) is None
    assert grade_leg({"market": "moneyline", "side": "home"}, final(None, 0)) is None


def test_combine_leg_results():
    assert combine_leg_results(["win", None, "loss"]) == "loss"
    assert combine_leg_results(["win", "win"]) == "win"
    assert combine_leg_results(["void", "void"]) == "void"
    assert combine_leg_results(["win", "void"]) is None
    assert combine_leg_results(["win", None]) is None
    assert combine_leg_results([]) is None


def play(play_id, user_id, status, units=1, odds=100, settled="2026-10-05T15:00:00+00:00", message_id=None, sport_id=1):
    return {
        "id": play_id, "user_id": user_id, "status": status, "units": units, "odds": odds, "sport_id": sport_id,
        "message_id": message_id or str(play_id), "created_at": settled, "settled_at": settled,
    }


def test_record_summary_and_format():
    summary = record_summary([play(1, 1, "win"), play(2, 1, "loss"), play(3, 1, "void"), play(4, 1, "open")])
    assert (summary["wins"], summary["losses"], summary["voids"]) == (1, 1, 1)
    assert summary["net"] == 0
    assert summary["risked"] == 2
    assert format_record(summary) == "1-1-1"


def test_current_streak_ignores_pushes():
    plays = [
        play(1, 1, "loss", settled="2026-10-01T12:00:00+00:00"),
        play(2, 1, "win", settled="2026-10-02T12:00:00+00:00"),
        play(3, 1, "void", settled="2026-10-03T12:00:00+00:00"),
        play(4, 1, "win", settled="2026-10-04T12:00:00+00:00"),
    ]
    assert current_streak(plays) == "W2"
    assert current_streak([]) == "—"


def test_previous_week_and_month_boundaries():
    now = datetime(2026, 10, 5, 10, 0, tzinfo=EASTERN)  # Monday
    start, end = previous_week(now)
    assert (start.date().isoformat(), end.date().isoformat()) == ("2026-09-28", "2026-10-05")
    start, end = previous_month(datetime(2026, 10, 1, 10, 0, tzinfo=EASTERN))
    assert (start.date().isoformat(), end.date().isoformat()) == ("2026-09-01", "2026-10-01")


def test_build_recap_dedupes_messages_and_ranks_cappers():
    plays = [
        play(1, 1, "win", units=2, odds=150),
        play(2, 1, "win", units=2, odds=150, message_id="1"),  # duplicate tracked message
        play(3, 2, "loss", units=1),
        play(4, 2, "win", units=1, settled="2026-09-01T12:00:00+00:00"),  # outside the period
    ]
    users = [{"id": 1, "display_name": "Ace"}, {"id": 2, "username": "Bee"}]
    start = datetime(2026, 9, 28, tzinfo=EASTERN)
    end = datetime(2026, 10, 5, 23, tzinfo=EASTERN)
    recap = build_recap(plays, users, {1: "nfl"}, start, end)
    assert recap["count"] == 2
    assert [row["name"] for row in recap["cappers"]] == ["Ace", "Bee"]
    assert recap["cappers"][0]["net"] == 3
    assert recap["cappers"][1]["streak"] == "L1"
    assert recap["sports"][0]["sport"] == "NFL"
    assert recap["best_play"]["id"] == 1


def test_approved_team_play_is_also_an_individual_capper_record():
    approved = play(1, 42, "win", units=3)
    approved.update(tracking_scope="official", team_approval={
        "author_id": "42",
        "voter_choices": {"42": "yes", "84": "yes", "126": "no"},
    })
    records = individual_capper_plays([approved], [
        {"id": 2, "discord_user_id": "42"},
        {"id": 3, "discord_user_id": "84"},
        {"id": 4, "discord_user_id": "126"},
    ])
    assert [row["user_id"] for row in records] == ["2", "3"]
    assert all(row["status"] == "win" for row in records)
    # The author keeps the full official stake; the tailing capper is capped at 1u.
    assert [row["units"] for row in records] == [3, 1.0]
    assert individual_capper_plays([
        {**approved, "team_approval": {"voter_choices": {"42": "no"}}},
        {**approved, "tracking_scope": "test"},
    ], [{"id": 2, "discord_user_id": "42"}]) == []


@pytest.mark.parametrize(("status", "expected"), [
    ("win", [("Ace", 1, 0, 2, 2.0), ("Bee", 1, 0, 1, 1.0)]),
    ("loss", [("Bee", 0, 1, 1, -1.0), ("Ace", 0, 1, 2, -2.0)]),
])
def test_team_record_counts_once_with_full_stake_for_the_author_and_1u_for_tails(status, expected):
    approved = play(1, 99, status, units=2, odds=100, settled="2026-10-05T15:00:00+00:00")
    approved.update(tracking_scope="official", team_approval={
        "author_id": "42", "voter_choices": {"42": "yes", "84": "yes"},
    })
    users = [
        {"id": 2, "discord_user_id": "42", "display_name": "Ace"},
        {"id": 3, "discord_user_id": "84", "display_name": "Bee"},
    ]

    recap = build_recap(
        [approved], users, {},
        datetime(2026, 10, 1, tzinfo=EASTERN), datetime(2026, 10, 8, tzinfo=EASTERN),
    )

    assert recap["count"] == 1
    assert recap["total"]["wins"] == expected[0][1]
    assert recap["total"]["losses"] == expected[0][2]
    assert [(row["name"], row["wins"], row["losses"], row["risked"], row["net"])
            for row in recap["cappers"]] == expected


def test_personal_stats_credits_a_supporting_voter_at_a_1u_capped_stake():
    approved = play(1, 1, "loss", units=2, odds=100, settled="2026-10-05T15:00:00+00:00")
    approved.update(tracking_scope="official", team_approval={"voter_choices": {"111": "yes", "222": "yes"}})
    service = PlayFeaturesService(database=Mock())
    service.personal_history = Mock(return_value=(
        [approved],
        [{"id": 1, "discord_user_id": "111"}, {"id": 2, "discord_user_id": "222"}],
        {1: "nfl"},
    ))
    service.vault_bets = Mock(return_value=[])
    service.db.select.return_value = SimpleNamespace(data=[])

    stats = service.personal_stats(222, datetime(2026, 10, 5, 12, tzinfo=EASTERN))

    assert stats["capper"]["all_time"]["losses"] == 1
    assert stats["capper"]["all_time"]["risked"] == 1
    assert stats["capper"]["all_time"]["net"] == -1

    author = service.personal_stats(111, datetime(2026, 10, 5, 12, tzinfo=EASTERN))

    assert author["capper"]["all_time"]["risked"] == 2
    assert author["capper"]["all_time"]["net"] == -2


def test_personal_capper_stats_obey_their_created_date_cutoff():
    before = play(1, 1, "loss", settled="2026-10-10T12:00:00+00:00")
    before["created_at"] = "2026-10-09T23:30:00+00:00"
    after = play(2, 1, "win", settled="2026-10-10T12:00:00+00:00")
    after["created_at"] = "2026-10-10T04:00:00+00:00"
    service = PlayFeaturesService(database=Mock())
    service.personal_history = Mock(return_value=(
        [before, after], [{"id": 1, "discord_user_id": "111"}], {},
    ))
    service.vault_bets = Mock(return_value=[])
    service.db.select.return_value = SimpleNamespace(data=[])

    stats = service.personal_stats(111, capper_start_date=date(2026, 10, 10))

    assert stats["capper"]["all_time"]["wins"] == 1
    assert stats["capper"]["all_time"]["losses"] == 0


def test_capper_tail_stats_cap_each_tailed_play_at_1u():
    tailed = play(9, 1, "win", units=3, odds=100)
    service = PlayFeaturesService(database=Mock())
    service.personal_history = Mock(return_value=([tailed], [], {}))
    service.vault_bets = Mock(return_value=[])
    service.db.select.return_value = SimpleNamespace(data=[{"play_id": 9}])

    when = datetime(2026, 10, 5, 12, tzinfo=EASTERN)
    member = service.personal_stats(555, when)
    capper = service.personal_stats(555, when, is_capper=True)

    assert (member["tails"]["risked"], member["tails"]["net"], member["tails"]["capped"]) == (3, 3, False)
    assert (capper["tails"]["risked"], capper["tails"]["net"], capper["tails"]["capped"]) == (1, 1, True)


def test_personal_history_uses_the_scoped_database_rpc():
    user = {"id": 2, "discord_user_id": "222", "display_name": "Bee", "username": "bee"}
    play_rows = [play(index, 1, "loss") for index in range(1, 1002)]
    client = Mock()
    client.rpc.return_value.order.return_value = client.rpc.return_value
    client.rpc.return_value.range.side_effect = [
        SimpleNamespace(execute=Mock(return_value=SimpleNamespace(data=play_rows[:1000]))),
        SimpleNamespace(execute=Mock(return_value=SimpleNamespace(data=play_rows[1000:]))),
    ]
    service = PlayFeaturesService(database=Mock())
    service.db._ensure_client.return_value = client
    service.db._execute.side_effect = lambda operation: operation()
    service.db.select.side_effect = [
        SimpleNamespace(data=[user]),
        SimpleNamespace(data=[{"id": 1, "api_slug": "nfl"}]),
    ]

    plays, users, sports = service.personal_history(222)

    assert plays == play_rows
    assert users == [user]
    assert sports == {1: "nfl"}
    assert client.rpc.call_args_list[0].args == (
        "member_personal_stats_plays", {"p_discord_user_id": "222"},
    )
    assert client.rpc.return_value.range.call_args_list == [
        ((0, 999),), ((1000, 1999),),
    ]
    assert client.rpc.return_value.order.call_count == 2
    assert service.db.select.call_args_list[0].args == (
        "users", "id,discord_user_id,display_name,username", {"discord_user_id": "222"},
    )


def test_find_event_reuses_cached_candidates_for_the_same_window():
    event = {
        "event_id": 11, "start_at": "2026-10-05T19:00:00Z",
        "home_name": "Lakers", "away_name": "Celtics", "status_code": "FT",
        "home_score": 110, "away_score": 100,
    }

    class Query:
        def __init__(self):
            self.rows = [event]

        def select(self, *_args):
            return self

        def eq(self, *_args):
            return self

        def gte(self, *_args):
            return self

        def lt(self, *_args):
            return self

        def execute(self):
            return SimpleNamespace(data=self.rows)

    client = Mock()
    client.table.return_value = Query()
    service = PlayFeaturesService(database=Mock())
    service.db._ensure_client.return_value = client
    service.db._execute.side_effect = lambda operation: operation()
    details = {
        "sport": "basketball", "home_name": "Los Angeles Lakers",
        "away_name": "Boston Celtics", "event_date": "2026-10-05",
    }
    cache = {}

    first = service.find_event(details, "2026-10-05T12:00:00Z", cache)
    second = service.find_event(details, "2026-10-05T12:00:00Z", cache)

    assert first == second
    assert first[0]["id"] == "11"
    client.table.assert_called_once_with("api_sports_events")


def test_build_recap_groups_league_aliases_into_correct_records():
    plays = []
    next_id = 1
    for sport_id, statuses in (
        (1, ["win", "win"]), (2, ["win", "win"]),
        (3, ["win", "win"]), (4, ["win", "loss", "loss"]),
        (5, ["loss"]), (6, ["win", "win"]),
    ):
        for status in statuses:
            plays.append(play(
                next_id, 1, status, settled="2026-10-19T15:00:00+00:00", sport_id=sport_id,
            ))
            next_id += 1

    recap = build_recap(
        plays, [], {1: "basketball", 2: "nba", 3: "hockey", 4: "nhl", 5: "ncaaf", 6: "nfl"},
        datetime(2026, 10, 19, tzinfo=EASTERN), datetime(2026, 10, 26, tzinfo=EASTERN),
    )

    assert recap["count"] == 12
    assert (recap["total"]["wins"], recap["total"]["losses"]) == (9, 3)
    assert {
        row["sport"]: (row["wins"], row["losses"])
        for row in recap["sports"]
    } == {
        "NBA": (4, 0), "NHL": (3, 2), "NCAAF": (0, 1), "NFL": (2, 0),
    }


def test_build_recap_prefers_structured_leg_sport_to_stored_sport_id():
    play_with_details = play(1, 1, "loss", settled="2026-10-22T15:00:00+00:00")
    play_with_details["leg_records"] = [{"details": {"sport": "NCAAF"}}]
    recap = build_recap(
        [play_with_details], [], {1: "basketball"},
        datetime(2026, 10, 19, tzinfo=EASTERN), datetime(2026, 10, 26, tzinfo=EASTERN),
    )
    assert recap["sports"][0]["sport"] == "NCAAF"
    assert (recap["sports"][0]["wins"], recap["sports"][0]["losses"]) == (0, 1)


def test_vault_leaderboard_filters_period_and_sorts():
    bets = [
        {"owner_id": "a", "owner_name": "A", "status": "win", "units": 1, "odds": 200, "settled_at": "2026-10-03T12:00:00+00:00"},
        {"owner_id": "b", "owner_name": "B", "status": "win", "units": 1, "odds": 100, "settled_at": "2026-10-03T12:00:00+00:00"},
        {"owner_id": "b", "owner_name": "B", "status": "loss", "units": 5, "odds": 100, "settled_at": "2026-09-03T12:00:00+00:00"},
        {"owner_id": "c", "owner_name": "C", "status": "win", "units": None, "odds": 100, "settled_at": "2026-10-03T12:00:00+00:00"},
    ]
    board = vault_leaderboard(bets, datetime(2026, 10, 1, tzinfo=EASTERN), datetime(2026, 11, 1, tzinfo=EASTERN))
    assert [row["name"] for row in board] == ["A", "B"]
    assert board[0]["net"] == 2
