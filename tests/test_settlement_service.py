from scripts import settle_outstanding
from src.services.settlement_service import SettlementService


def test_tally_for_win():
    assert SettlementService.tally_for_result("win", 10) == 10.0


def test_tally_for_win_uses_positive_odds():
    assert SettlementService.tally_for_result("win", 10, 250) == 25.0


def test_tally_for_win_uses_negative_odds():
    assert SettlementService.tally_for_result("win", 10, -110) == 9.09


def test_tally_for_loss():
    assert SettlementService.tally_for_result("loss", 10) == -10.0


def test_tally_for_loss_ignores_odds():
    assert SettlementService.tally_for_result("loss", 10, 250) == -10.0


def test_tally_for_partial():
    assert SettlementService.tally_for_result("partial", 10) == 5.0


def test_tally_for_partial_uses_odds():
    assert SettlementService.tally_for_result("partial", 10, 200) == 10.0


def test_regrade_validates_payload():
    result = SettlementService.validate_regrade(legs_left=2, odds=164)
    assert result["legs_left"] == 2
    assert result["odds"] == 164


def test_outstanding_script_only_loads_open_and_regraded_official_plays(monkeypatch):
    rows = {
        "plays": [
            {"id": 1, "tracking_scope": "official", "status": "open"},
            {"id": 2, "tracking_scope": "official", "status": "regraded"},
            {"id": 3, "tracking_scope": "capper", "status": "open"},
            {"id": 4, "tracking_scope": "test", "status": "open"},
            {"id": 5, "tracking_scope": "official", "status": "win"},
        ],
        "play_legs": [
            {"play_id": 1, "leg_number": 2},
            {"play_id": 1, "leg_number": 1},
            {"play_id": 2, "leg_number": 1},
            {"play_id": 3, "leg_number": 1},
        ],
    }

    class Query:
        def __init__(self, table):
            self.rows = rows[table][:]

        def select(self, columns):
            return self

        def eq(self, column, value):
            self.rows = [row for row in self.rows if row[column] == value]
            return self

        def in_(self, column, values):
            self.rows = [row for row in self.rows if row[column] in values]
            return self

        def order(self, column):
            return self

    class Client:
        def table(self, name):
            return Query(name)

    monkeypatch.setattr(settle_outstanding.play_features_service, "_client", lambda: Client())
    monkeypatch.setattr(settle_outstanding.play_features_service, "_all", lambda build: build().rows)

    plays = settle_outstanding.outstanding_plays()

    assert [play["id"] for play in plays] == [1, 2]
    assert [leg["leg_number"] for leg in plays[0]["leg_records"]] == [1, 2]
