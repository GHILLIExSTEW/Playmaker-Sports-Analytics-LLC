from __future__ import annotations

import math
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any


MAX_CAPPER_UNITS = 3
MIN_OFFICIAL_UNITS = Decimal("1.5")
UNIT_INCREMENT = Decimal("0.25")
MIN_FREE_PLAY_UNITS = Decimal("0.5")
MAX_FREE_PLAY_UNITS = Decimal("1.5")


class PlayService:
    """Business logic for official play validation and profit calculations."""

    @staticmethod
    def calculate_to_win(units: float, odds: int) -> float:
        odds_int = int(odds)
        if odds_int == 0:
            raise ValueError("odds cannot be 0")
        if odds_int > 0:
            profit = float(units * (odds_int / 100.0))
        else:
            profit = float(units * (100.0 / abs(odds_int)))
        return round(profit, 2)

    @staticmethod
    def combine_american_odds(odds_values: list[int]) -> int:
        decimal_total = PlayService.combined_decimal_odds(odds_values)
        if decimal_total >= 2:
            return int(((decimal_total - 1) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        return -int((Decimal(100) / (decimal_total - 1)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))

    @staticmethod
    def combined_decimal_odds(odds_values: list[int]) -> Decimal:
        if not odds_values or any(int(odds) == 0 for odds in odds_values):
            raise ValueError("Each leg must have non-zero odds.")
        total = Decimal(1)
        for value in odds_values:
            odds = int(value)
            total *= (
                Decimal(100 + odds) / Decimal(100)
                if odds > 0 else
                Decimal(100 + abs(odds)) / Decimal(abs(odds))
            )
        return total

    @staticmethod
    def validate_official_odds(odds_values: list[int]) -> str | None:
        if not 1 <= len(odds_values) <= 3 or any(int(value) == 0 for value in odds_values):
            return "Official picks must have 1–3 legs with non-zero odds."
        if len(odds_values) == 1:
            odds = int(odds_values[0])
            if odds > 350:
                return "Singles must be +350 or lower; negative odds have no lower limit."
            return None

        combined = PlayService.combined_decimal_odds(odds_values)
        maximum_return = Decimal(6)
        if len(odds_values) == 2 and combined > maximum_return:
            return "Two-leg parlays must have combined odds of +500 or lower."
        if len(odds_values) == 3 and combined >= maximum_return:
            return "Three-leg parlays must have combined odds below +500."
        return None

    @staticmethod
    def validate_official_entry_odds(legs: int, odds: int) -> str | None:
        if not 1 <= legs <= 3 or odds == 0:
            return "Official picks must have 1–3 legs with non-zero odds."
        if legs == 1:
            if odds > 350:
                return "Singles must be +350 or lower; negative odds have no lower limit."
            return None
        decimal_return = (
            Decimal(1) + Decimal(odds) / Decimal(100)
            if odds > 0 else
            Decimal(1) + Decimal(100) / Decimal(abs(odds))
        )
        if legs == 2 and decimal_return > Decimal(6):
            return "Two-leg parlays must have combined odds of +500 or lower."
        if legs == 3 and decimal_return >= Decimal(6):
            return "Three-leg parlays must have combined odds below +500."
        return None

    @staticmethod
    def validate_official_units(units: Any) -> str | None:
        try:
            value = Decimal(str(units))
        except (InvalidOperation, TypeError, ValueError):
            return "Official stake must be between 1.5u and 3u in 0.25u increments."
        if not value.is_finite() or not MIN_OFFICIAL_UNITS <= value <= Decimal(MAX_CAPPER_UNITS):
            return "Official stake must be between 1.5u and 3u in 0.25u increments."
        if value % UNIT_INCREMENT:
            return "Official stake must use 0.25u increments."
        return None

    @staticmethod
    def validate_play(units: Any, legs: Any, odds: Any) -> dict[str, str] | None:
        try:
            units_value = float(units)
        except (TypeError, ValueError, InvalidOperation):
            return {"message": "Units must be a valid number."}
        if not math.isfinite(units_value):
            return {"message": "Units must be a valid number."}

        try:
            legs_value = int(legs)
        except (TypeError, ValueError):
            return {"message": "Legs must be a valid integer."}

        try:
            odds_value = int(odds)
        except (TypeError, ValueError):
            return {"message": "Odds must be a valid integer."}

        if units_value <= 0:
            return {"message": "Units must be greater than zero."}
        if legs_value < 1:
            return {"message": "Legs must be at least 1."}
        if odds_value == 0:
            return {"message": "Odds cannot be zero."}

        return None

    @staticmethod
    def validate_capper_units(units: Any) -> str | None:
        try:
            units_value = float(units)
        except (TypeError, ValueError, InvalidOperation):
            return "Units must be a valid number."
        if not math.isfinite(units_value):
            return "Units must be a valid number."
        if units_value > MAX_CAPPER_UNITS:
            return f"Personal capper plays cannot exceed {MAX_CAPPER_UNITS} units."
        return None

    @staticmethod
    def validate_free_play_units(units: Any) -> str | None:
        try:
            value = Decimal(str(units))
        except (InvalidOperation, TypeError, ValueError):
            return "Free Play stake must be between 0.5u and 1.5u in 0.25u increments."
        if not value.is_finite() or not MIN_FREE_PLAY_UNITS <= value <= MAX_FREE_PLAY_UNITS:
            return f"Free Play units must be at least {MIN_FREE_PLAY_UNITS}u and at most {MAX_FREE_PLAY_UNITS}u."
        if value % UNIT_INCREMENT:
            return "Free Play stake must use 0.25u increments."
        return None

    @staticmethod
    def normalize_odds(value: Any) -> int:
        text = str(value).translate({0x2212: "-", 0x2013: "-", 0x2014: "-"})
        text = re.sub(r"[\s()\[\],]", "", text)
        if text.lower() in {"even", "evens", "ev", "pk"}:
            return 100
        if text[-1:] in {"x", "X", "\u00d7"} and len(text) > 1:
            # Sleeper shows a payout multiplier (total return per 1 staked), e.g. 1.99x.
            try:
                multiplier = Decimal(text[:-1])
            except InvalidOperation as exc:
                raise ValueError("Odds must be an integer like -110 or +164, or a multiplier like 1.99x") from exc
            if not multiplier.is_finite() or multiplier <= 1:
                raise ValueError("A multiplier must be greater than 1.00x.")
            profit = multiplier - 1
            rounded = (profit * 100 if profit >= 1 else 100 / profit).quantize(
                Decimal("1"), rounding=ROUND_HALF_UP,
            )
            return int(rounded) if profit >= 1 else -int(rounded)
        if not text:
            raise ValueError("Odds cannot be empty.")
        if text.startswith("+"):
            text = text[1:]
        try:
            if "." in text:
                decimal_odds = Decimal(text)
                if not decimal_odds.is_finite() or decimal_odds <= 1:
                    raise ValueError
                return int(((decimal_odds - 1) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            return int(text)
        except ValueError as exc:
            raise ValueError("Odds must be an integer like -110 or +164") from exc

    @staticmethod
    def status_for_settlement(result: str) -> str:
        normalized = (result or "").strip().lower()
        if normalized in {"win", "loss", "void", "partial", "regraded"}:
            return normalized
        return "open"
