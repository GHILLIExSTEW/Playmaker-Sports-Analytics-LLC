import asyncio
import json
from unittest.mock import AsyncMock

import httpx
import pytest

from src.services import unabated

REQUEST = "00000000-0000-4000-8000-000000000001"
SHARE = "https://www.gambly.com/share-bet/abc_123?utm_campaign=test"
START = "2099-12-20T01:00:00Z"
TOTAL = {
    "selection": "MTL @ MIN Over 5.5", "odds": -145,
    "details": {
        "sport": "hockey", "event_date": "2099-12-19", "scope": "full_game",
        "away_name": "Montreal Canadiens", "home_name": "Minnesota Wild",
        "market": "total", "side": "over", "line": 5.5,
    },
}
BET = {
    "event": "Montreal Canadiens @ Minnesota Wild", "metadata": {"timestamp": START, "league": "NHL"},
    "periodType": "Full Game", "betType": "Total Goals", "isLive": False,
    "odds": {"type": "Over", "points": "5.5", "value": "-155"},
}


def slip(book, *bets):
    return {
        "book": book, "legsMatched": len(bets), "legsRequested": len(bets),
        "betslipBets": list(bets), "deepLink": f"https://www.gambly.com/deeplink/{book}?tracking=abc",
    }


def provider(monkeypatch, *results):
    requests = []
    responses = iter([{"status": "pending", "requestId": REQUEST}, *results])

    def respond(request):
        requests.append(request)
        assert request.headers["X-Api-Key"] == "test-only"
        assert request.url.host == "data.unabated.com"
        result = next(responses)
        if isinstance(result, int):
            return httpx.Response(result)
        return httpx.Response(200, json={"requestId": REQUEST, **result})

    client = httpx.AsyncClient
    monkeypatch.setattr(unabated.httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(respond), **kw))
    monkeypatch.setattr(unabated.asyncio, "sleep", AsyncMock())
    return requests


def test_generate_from_public_details_only_then_offer_all_matching_books_at_changed_prices(monkeypatch):
    requests = provider(monkeypatch, {"status": "Processing"}, {
        "status": "Complete", "shareUrl": SHARE, "betSlips": [slip("FanDuel", BET), slip("DraftKings", BET)],
    })
    leg = {**TOTAL, "details": {**TOTAL["details"], "event_date": None}, "source_text": "private"}
    options = asyncio.run(unabated.find_sportsbooks("test-only", [leg], START))
    assert options == [unabated.BookOption("Choose sportsbook", SHARE)]
    assert [(request.method, request.url.path) for request in requests] == [
        ("POST", "/api/v1/bet/generate"),
        ("GET", f"/api/v1/bet/status/{REQUEST}"), ("GET", f"/api/v1/bet/status/{REQUEST}"),
    ]
    body = json.loads(requests[0].content)
    assert body["type"] == "text" and body["generateMobileLinks"]
    assert set(body["content"]) == {"text"}
    assert "Montreal Canadiens at Minnesota Wild" in body["content"]["text"]
    assert "2099-12-19" in body["content"]["text"] and "over 5.5" in body["content"]["text"]
    assert b"private" not in requests[0].content and b"-145" not in requests[0].content
    assert leg["odds"] == -145


def test_mixed_book_results_only_link_complete_parlays_in_any_leg_order(monkeypatch):
    spread = {
        "selection": "Minnesota Wild -1.5", "odds": 160,
        "details": {**TOTAL["details"], "market": "spread", "side": "home", "line": -1.5},
    }
    bet = {**BET, "betType": "Puck Line", "odds": {"type": "Minnesota Wild", "points": "-1.5"}}
    full = slip("DraftKings", bet, BET)
    second = slip("BetMGM", BET, bet)
    provider(monkeypatch, {
        "status": "Complete", "shareUrl": SHARE, "betSlips": [
            full, second, {**slip("FanDuel", BET), "legsRequested": 2}, slip("Caesars", BET, BET),
            {**slip("Bad", bet, BET), "deepLink": "https://www.gambly.com.evil.test/deeplink/2"},
        ],
    })
    options = asyncio.run(unabated.find_sportsbooks("test-only", [TOTAL, spread], START))
    assert [item.url for item in options] == [full["deepLink"], second["deepLink"]]


def test_single_moneyline_falls_back_to_verified_book_url_not_untrusted_comparison(monkeypatch):
    leg = {
        "selection": "Minnesota Wild ML", "odds": -120,
        "details": {**TOTAL["details"], "market": "moneyline", "side": "home", "line": None},
    }
    bet = {**BET, "betType": "Money Line", "odds": {"type": "Minnesota Wild", "value": "-125"}}
    link = "https://sportsbook.fanduel.com/addToBetslip?shareCode=abc"
    provider(monkeypatch, {
        "status": "Complete", "shareUrl": "https://gambly.com.evil.test/share-bet/123",
        "betSlips": [
            {**slip("FanDuel", bet), "deepLink": link},
            {**slip("MGM", bet), "deepLink": "https://sports.betmgm.com/login"},
            slip("DraftKings", {**bet, "odds": {"type": "Montreal Canadiens"}}),
        ],
    })
    assert asyncio.run(unabated.find_sportsbooks("test-only", [leg], START)) == [unabated.BookOption("Open in FanDuel", link)]


@pytest.mark.parametrize("change", [
    {"event": "Boston Bruins @ Minnesota Wild"}, {"metadata": {"timestamp": "2099-12-21T01:00:00Z", "league": "NHL"}},
    {"metadata": {"timestamp": "2099-12-19T18:00:00Z", "league": "NHL"}},
    {"isLive": True}, {"periodType": "First period"}, {"betType": "Team total"},
    {"odds": {"type": "Under", "points": "5.5"}}, {"odds": {"type": "Over", "points": "6.5"}},
])
def test_provider_full_match_count_is_not_enough(monkeypatch, change):
    provider(monkeypatch, {"status": "Complete", "shareUrl": SHARE, "betSlips": [slip("MGM", {**BET, **change})]})
    assert not asyncio.run(unabated.find_sportsbooks("test-only", [TOTAL], START))


def test_one_unverified_leg_prevents_search_for_a_partial_ticket(monkeypatch):
    requests = provider(monkeypatch)
    assert not asyncio.run(unabated.find_sportsbooks("test-only", [TOTAL, {"selection": "Over 5.5"}], START))
    assert not asyncio.run(unabated.find_sportsbooks("test-only", [{**TOTAL, "selection": "Under 5.5"}], START))
    assert not requests


@pytest.mark.parametrize("failure", [403, 429, {"status": "Error"}, {"status": "Complete", "requestId": "invalid"}])
def test_generation_errors_never_resubmit_or_publish_links(monkeypatch, failure):
    requests = provider(monkeypatch, failure)
    with pytest.raises((httpx.HTTPStatusError, ValueError)):
        asyncio.run(unabated.find_sportsbooks("test-only", [TOTAL], START))
    assert [req.method for req in requests] == ["POST", "GET"]


_REAL_CLIENT = httpx.AsyncClient


def two_keys(monkeypatch, behavior):
    calls, sleeps = [], []
    real_client = _REAL_CLIENT

    def respond(request):
        key = request.headers["X-Api-Key"]
        calls.append((key, request.method))
        outcome = behavior(key, request)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(unabated.httpx, "AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(respond), **kw))
    monkeypatch.setattr(unabated.asyncio, "sleep", AsyncMock(side_effect=lambda seconds: sleeps.append(seconds)))
    monkeypatch.setattr(unabated, "_next_call", {})
    return calls, sleeps


def test_timeout_on_first_key_falls_back_to_second_key(monkeypatch):
    def behavior(key, request):
        if key == "first":
            return httpx.ReadTimeout("slow", request=request)
        if request.method == "POST":
            return httpx.Response(200, json={"status": "pending", "requestId": REQUEST})
        return httpx.Response(200, json={
            "requestId": REQUEST, "status": "Complete", "shareUrl": SHARE, "betSlips": [slip("FanDuel", BET)],
        })

    calls, _ = two_keys(monkeypatch, behavior)
    options = asyncio.run(unabated.find_sportsbooks(["first", "second"], [TOTAL], START))
    assert options == [unabated.BookOption("Choose sportsbook", SHARE)]
    assert calls == [("first", "POST"), ("second", "POST"), ("second", "GET")]


def test_non_timeout_failures_do_not_use_second_key_and_last_timeout_is_raised(monkeypatch):
    calls, _ = two_keys(monkeypatch, lambda key, request: httpx.Response(403))
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(unabated.find_sportsbooks(["first", "second"], [TOTAL], START))
    assert calls == [("first", "POST")]

    calls, _ = two_keys(monkeypatch, lambda key, request: httpx.ReadTimeout("slow", request=request))
    with pytest.raises(httpx.ReadTimeout):
        asyncio.run(unabated.find_sportsbooks(["first", "second"], [TOTAL], START))
    assert calls == [("first", "POST"), ("second", "POST")]


def test_each_key_waits_five_seconds_between_calls_and_rested_key_goes_first(monkeypatch):
    def behavior(key, request):
        if request.method == "POST":
            return httpx.Response(200, json={"status": "pending", "requestId": REQUEST})
        return httpx.Response(200, json={"requestId": REQUEST, "status": "Complete", "betSlips": []})

    calls, sleeps = two_keys(monkeypatch, behavior)
    asyncio.run(unabated.find_sportsbooks(["first", "second"], [TOTAL], START))
    assert calls[0][0] == "first" and sleeps and 4 < sleeps[0] <= 5
    # first was just used, so the next lookup starts on the key that has rested.
    asyncio.run(unabated.find_sportsbooks(["first", "second"], [TOTAL], START))
    assert calls[2][0] == "second"
