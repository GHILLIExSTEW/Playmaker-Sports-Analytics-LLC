import math

import pytest

from src.services.play_service import PlayService


def test_calculate_to_win_for_positive_odds():
    service = PlayService()
    assert math.isclose(service.calculate_to_win(10, 150), 15.0, rel_tol=1e-9)


def test_calculate_to_win_for_negative_odds():
    service = PlayService()
    assert math.isclose(service.calculate_to_win(10, -110), 9.09, rel_tol=1e-9)


def test_validate_play_rejects_bad_input():
    service = PlayService()
    bad = service.validate_play(units=0, legs=0, odds=0)
    assert bad is not None
    assert "units" in bad["message"].lower()


def test_validate_play_accepts_valid_input():
    service = PlayService()
    ok = service.validate_play(units=2.5, legs=2, odds=164)
    assert ok is None


def test_validate_play_accepts_five_units():
    service = PlayService()
    assert service.validate_play(units=5, legs=1, odds=-125) is None
    assert service.calculate_to_win(5, -125) == 4.0


def test_combine_american_odds_for_multiple_legs():
    service = PlayService()
    assert service.combine_american_odds([-110, -110]) == 264


@pytest.mark.parametrize("units", [3.01, 10, float("nan"), float("inf")])
def test_personal_capper_stake_limit_rejects_invalid_or_over_three_units(units):
    assert PlayService.validate_capper_units(units) is not None


@pytest.mark.parametrize("units", [0.1, 1.25, 3])
def test_personal_capper_stake_limit_allows_up_to_three_units(units):
    assert PlayService.validate_capper_units(units) is None


def test_normalize_decimal_odds_to_american():
    service = PlayService()
    assert service.normalize_odds("1.44") == 44
    assert service.normalize_odds("1.57") == 57
    assert service.normalize_odds("\u2212110") == -110
    assert service.normalize_odds("(+150)") == 150
    assert service.normalize_odds("EVEN") == 100
    assert service.normalize_odds("1.99x") == -101
    assert service.normalize_odds("3.5x") == 250
    assert service.normalize_odds("2x") == 100


@pytest.mark.parametrize(("odds", "error"), [
    ([-110], None),
    ([350], None),
    ([351], "Singles"),
    ([100, 100], None),
    ([100, 200], None),
    ([100, 201], "Two-leg"),
    ([-150, -150, -150], None),
    ([100, 100, -200], "Three-leg"),
])
def test_official_odds_follow_leg_specific_combined_caps(odds, error):
    result = PlayService.validate_official_odds(odds)
    if error is None:
        assert result is None
    else:
        assert error in result


@pytest.mark.parametrize("units", ["1.75", "2.75", "3"])
def test_official_stakes_allow_quarter_units_between_one_and_three_quarters_and_three(units):
    assert PlayService.validate_official_units(units) is None


@pytest.mark.parametrize("units", ["0.75", "1", "1.25", "1.5", "1.51", "1.6", "1.74", "3.25", "nan", "inf", "unknown"])
def test_official_stakes_reject_out_of_range_or_non_quarter_units(units):
    assert PlayService.validate_official_units(units) is not None


@pytest.mark.parametrize("units", ["0.25", "0.5", "0.75", "1", "1.25", "1.5"])
def test_free_play_stakes_allow_quarter_units_from_quarter_to_one_and_a_half(units):
    assert PlayService.validate_free_play_units(units) is None


@pytest.mark.parametrize("units", ["0", "0.1", "1.01", "1.75", "nan", "inf"])
def test_free_play_stakes_reject_invalid_or_over_cap_units(units):
    assert PlayService.validate_free_play_units(units) is not None


def test_fixed_entry_multiplier_conversion_uses_whole_entry_return():
    assert PlayService.normalize_odds("1.5x") == -200
    assert PlayService.normalize_odds("2x") == 100
    assert PlayService.normalize_odds("3x") == 200
    assert PlayService.normalize_odds("3.5x") == 250


def test_three_leg_odds_limit_uses_unrounded_combined_price():
    assert PlayService.validate_official_odds([100, 100, -200]) is not None


@pytest.mark.parametrize(("legs", "odds", "error"), [
    (1, -10000, None), (1, 350, None), (1, 351, "Singles"),
    (2, 500, None), (2, 501, "Two-leg"),
    (3, 499, None), (3, 500, "Three-leg"),
    (4, 100, "1–3 legs"),
])
def test_fixed_entry_payout_uses_official_leg_count_odds_window(legs, odds, error):
    result = PlayService.validate_official_entry_odds(legs, odds)
    if error is None:
        assert result is None
    else:
        assert error in result
