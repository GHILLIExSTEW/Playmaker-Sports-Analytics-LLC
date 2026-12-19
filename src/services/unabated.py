"""Optional post-publication sportsbook matching. Never upload the original slip."""
from __future__ import annotations

import asyncio
import logging
import math
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import urlsplit
from uuid import UUID

import httpx

from src.datetime_utils import parse_iso_datetime
from src.services.play_features_service import EASTERN, team_key, team_matches
from src.services.sportsbook_share import sportsbook_share

logger = logging.getLogger(__name__)

BASE_URL = "https://data.unabated.com/api/v1/bet/"
# Each key must wait this long between calls; the next permitted time is tracked per key.
MIN_CALL_INTERVAL = 5.0
_next_call: dict[str, float] = {}
GAMBLY = {"gambly.com", "www.gambly.com"}
LEAGUES = {
    "nfl": "NFL", "ncaa": "NCAAF", "basketball": "NBA", "baseball": "MLB", "hockey": "NHL",
}
MARKETS = {
    "moneyline": {"moneyline", "ml"},
    "spread": {"spread", "pointspread", "puckline", "runline"},
    "total": {"total", "totals", "totalpoints", "totalgoals", "totalruns", "overunder"},
}


@dataclass(frozen=True)
class BookOption:
    label: str
    url: str


def _game_day(timestamp: str) -> str | None:
    try:
        start = parse_iso_datetime(timestamp)
        if start.tzinfo is None or start <= datetime.now(timezone.utc):
            return None
        return start.astimezone(EASTERN).date().isoformat()
    except (ValueError, OverflowError):
        return None


def _pick(leg: dict, starts_at: str | None) -> dict | None:
    details = leg.get("details") or {}
    league = LEAGUES.get(details.get("sport"))
    away, home = details.get("away_name"), details.get("home_name")
    day = details.get("event_date")
    if starts_at:
        confirmed_day = _game_day(starts_at)
        if day and day != confirmed_day:
            return None
        day = confirmed_day
    if not league or not away or not home or not day or details.get("scope") not in {
        "full_game", "full_game_including_overtime",
    }:
        return None
    market, side, line = details.get("market"), details.get("side"), details.get("line")
    if market not in MARKETS or side not in ({"over", "under"} if market == "total" else {"away", "home"}):
        return None
    # The author confirms the displayed selection, not the image reader's hidden grading fields.
    displayed = leg["selection"].lower().translate({0x2212: "-", 0x2013: "-", 0x2014: "-"})
    if re.search(r"\b(?:half|period|quarter|inning|regulation|team total|live)\b", displayed):
        return None
    selection = side if market == "total" else details[f"{side}_name"]
    if market == "total":
        total = re.search(r"\b(over|under|o|u)\s*(\d+(?:\.\d+)?)\b", displayed)
        if not total or total[1][0] != side[0] or float(total[2]) != line:
            return None
    else:
        team = re.split(r"\s*(?:[+-]\s*\d|\b(?:ml|money\s*line|to win|spread|puck line|run line)\b)", displayed)[0]
        if not team_matches(selection, team) or team_matches(home if side == "away" else away, team):
            return None
        if market == "spread":
            spread = re.search(r"([+-])\s*(\d+(?:\.\d+)?)\b", displayed)
            if not spread or float(spread[1] + spread[2]) != line:
                return None
        elif not re.search(r"\b(?:ml|money\s*line|to win)\b", displayed):
            return None
    if market != "moneyline":
        if line is None or not math.isfinite(line):
            return None
        selection += f" {line:+g}" if market == "spread" else f" {line:g}"
    when = parse_iso_datetime(starts_at).astimezone(EASTERN).strftime("%Y-%m-%d %H:%M") if starts_at else day
    return {
        "text": f"{league}, {when} Eastern, {away} at {home}: full game {market} {selection}",
        "league": league, "day": day, "away": away, "home": home,
        "market": market, "side": side, "line": line, "starts_at": starts_at,
    }


def _matches(pick: dict, bet: dict) -> bool:
    # A complete leg count alone doesn't establish the event, period, side or alternate line.
    metadata, odds = bet.get("metadata"), bet.get("odds")
    if not isinstance(metadata, dict) or not isinstance(odds, dict) or bet.get("player") or bet.get("isLive"):
        return False
    if (str(metadata.get("league")).upper() != pick["league"]
            or _game_day(str(metadata.get("timestamp"))) != pick["day"]
            or team_key(str(bet.get("periodType"))) not in {"game", "fullgame", "fullgameincludingovertime"}
            or team_key(str(bet.get("betType"))) not in MARKETS[pick["market"]]):
        return False
    # Two games can have the same teams and date, particularly in baseball.
    if pick["starts_at"]:
        expected = parse_iso_datetime(pick["starts_at"])
        actual = parse_iso_datetime(metadata["timestamp"])
        if expected.replace(second=0, microsecond=0) != actual.replace(second=0, microsecond=0):
            return False
    teams = re.split(r"\s+(@|at|vs\.?|v\.)\s+", str(bet.get("event")), flags=re.IGNORECASE)
    if len(teams) != 3:
        return False
    away, home = pick["away"], pick["home"]
    forward = team_matches(away, teams[0]) and team_matches(home, teams[2])
    reverse = team_matches(home, teams[0]) and team_matches(away, teams[2])
    if forward == reverse or (reverse and teams[1].lower() in {"@", "at"}):
        return False
    side = str(odds.get("type") or "").strip()
    if pick["market"] == "total":
        if side.lower() not in {pick["side"], pick["side"][0]}:
            return False
    elif side.lower() in {"home", "away"}:
        if not forward or side.lower() != pick["side"]:
            return False
    elif not team_matches(pick[pick["side"]], side) or team_matches(
        home if pick["side"] == "away" else away, side,
    ):
        return False
    if pick["market"] == "moneyline":
        return odds.get("points") in (None, "", "0", "0.0", 0)
    try:
        return float(str(odds.get("points"))) == pick["line"]
    except ValueError:
        return False


def _complete(slip: dict, picks: list[dict]) -> bool:
    bets = slip.get("betslipBets")
    if (not isinstance(bets, list) or len(bets) != len(picks)
            or slip.get("legsRequested") != len(picks) or slip.get("legsMatched") != len(picks)):
        return False
    remaining = picks.copy()
    for bet in bets:
        if not isinstance(bet, dict):
            return False
        matches = [pick for pick in remaining if _matches(pick, bet)]
        if len(matches) != 1:
            return False
        remaining.remove(matches[0])
    return True


def _safe_url(url: object, *, hosted: bool) -> bool:
    if (not isinstance(url, str) or not url.isascii() or not url.isprintable()
            or len(url) > 512 or "\\" in url or " " in url):
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    if parts.scheme != "https" or not parts.path.strip("/"):
        return False
    if parts.netloc in GAMBLY:
        if hosted:
            return re.fullmatch(r"/share-bet/[\w-]+/?", parts.path) is not None
        return parts.path.startswith("/deeplink/") and ".." not in parts.path
    if hosted:
        return False
    try:
        return sportsbook_share(url) is not None
    except ValueError:
        return False


def _options(result: dict, picks: list[dict]) -> list[BookOption]:
    slips = result.get("betSlips")
    if not slips:
        return []
    if not isinstance(slips, list):
        raise ValueError("Unexpected Unabated betSlips format.")
    matched = [slip for slip in slips if isinstance(slip, dict) and _complete(slip, picks)]
    # A hosted comparison may also contain partial parlays. In that case link only full books.
    if len(matched) == len(slips) and _safe_url(result.get("shareUrl"), hosted=True):
        return [BookOption("Choose sportsbook", result["shareUrl"])]
    options = {}
    for slip in matched:
        name, link = slip.get("book"), slip.get("deepLink")
        if isinstance(name, str) and re.fullmatch(r"[\w .+-]{1,50}", name) and _safe_url(link, hosted=False):
            options[name.casefold()] = BookOption(f"Open in {name}", link)
    return list(options.values())


async def _throttle(api_key: str) -> None:
    # Reserve the slot synchronously so concurrent lookups queue behind each other per key.
    now = time.monotonic()
    slot = max(now, _next_call.get(api_key, 0.0))
    _next_call[api_key] = slot + MIN_CALL_INTERVAL
    if slot > now:
        await asyncio.sleep(slot - now)


async def _generate(client: httpx.AsyncClient, api_key: str, text: str) -> dict:
    await _throttle(api_key)
    response = await client.post("generate", json={
        "type": "text", "generateMobileLinks": True, "content": {"text": text},
    })
    submitted = response.raise_for_status().json()
    if not isinstance(submitted, dict) or str(submitted.get("status")).lower() not in {"pending", "processing"}:
        raise ValueError("Unabated did not accept the bet slip.")
    request_id = UUID(str(submitted.get("requestId")))
    while True:
        await _throttle(api_key)
        response = await client.get(f"status/{request_id}")
        result = response.raise_for_status().json()
        if not isinstance(result, dict) or UUID(str(result.get("requestId"))) != request_id:
            raise ValueError("Unabated returned an unexpected request ID.")
        status = str(result.get("status")).lower()
        if status == "complete":
            return result
        if status != "processing":
            raise ValueError("Unabated could not generate the bet slip.")


def _retry_with_next_key(exc: Exception) -> bool:
    return isinstance(exc, (httpx.TimeoutException, asyncio.TimeoutError)) or (
        isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 429
    )


async def find_sportsbooks(
    api_keys: str | Sequence[str], legs: list[dict], starts_at: str | None,
) -> list[BookOption]:
    picks = []
    for leg in legs:
        pick = _pick(leg, starts_at if len(legs) == 1 and starts_at else leg.get("event_start"))
        if not pick:
            return []
        picks.append(pick)
    if not picks:
        return []
    text = ("Parlay:\n" if len(picks) > 1 else "") + "\n".join(pick["text"] for pick in picks)
    keys = [api_keys] if isinstance(api_keys, str) else list(dict.fromkeys(api_keys))
    # Prefer the key that has rested longest; a timed-out or rate-limited key hands over to the next.
    keys.sort(key=lambda key: _next_call.get(key, 0.0))
    for index, api_key in enumerate(keys):
        try:
            async with httpx.AsyncClient(
                base_url=BASE_URL, headers={"X-Api-Key": api_key}, follow_redirects=False, timeout=8,
            ) as client:
                result = await asyncio.wait_for(_generate(client, api_key, text), timeout=45)
            return _options(result, picks)
        except (httpx.HTTPError, asyncio.TimeoutError) as exc:
            if index == len(keys) - 1 or not _retry_with_next_key(exc):
                raise
            logger.warning("unabated_key_failover attempt=%s reason=%s", index + 1, type(exc).__name__)
    return []
