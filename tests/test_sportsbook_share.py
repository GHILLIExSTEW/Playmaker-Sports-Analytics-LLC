import asyncio
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

import src.services.sportsbook_share as module
from src.services.image_play_service import BallotUnreadable
from src.services.sportsbook_share import extract_shared_play, sportsbook_share

DK = "https://sportsbook.draftkings.com/social/post/12345678-1234-4567-89ab-123456789abc?slipAdd"


@pytest.mark.parametrize(("book", "url"), [
    ("DraftKings", DK),
    ("FanDuel", "https://account.sportsbook.fanduel.com/sportsbook/addToBetslip?marketId[0]=42.1&selectionId[0]=12"),
    ("Fanatics", "https://fanatics.onelink.me/5kut/abc12345"),
    ("BetMGM", "https://sports.nj.betmgm.com/en/sports?options=123-456-789"),
    ("BetMGM", "https://www.ma.betmgm.com/en/sports/share-my-bet/f24c1d3f1"),
    ("BetMGM", "https://ma.betmgm.com/en/sports/share-my-bet/f24c1d3f1"),
    ("ESPN BET", "https://espnbet.com/share-bet/abc123"),
    ("BetRivers", "https://pa.betrivers.com/?page=sportsbook&shareBet=abc123"),
    ("Betway", "https://www.betway.com/book-a-bet/ABC123"),
    ("PointsBet", "https://pointsbet.com.au/?source=shareabet"),
    ("Unibet", "https://www.unibet.com/share-bet/abc123"),
    ("Borgata", "https://sports.nj.borgataonline.com/en/sports?options=123-456-789"),
    ("Bally Bet", "https://ballybet.com/share-bet/abc123"),
    ("betPARX", "https://betparx.com/betslip/abc123"),
])
def test_share_keeps_the_original_deep_link(book, url):
    share = sportsbook_share(f"Check out my bet!\n<{url}>")
    assert share is not None and (share.book, share.url) == (book, url)


def test_share_link_can_come_from_discord_embed_url_without_message_text():
    assert sportsbook_share("", [None]) is None
    share = sportsbook_share("", [None, DK])
    assert share is not None and share.url == DK


def test_link_only_share_reads_public_page_without_an_image(monkeypatch):
    monkeypatch.setattr(
        module, "_public_slip_text",
        Mock(return_value="Lakers ML +110\nCeltics -3.5 -110"),
    )
    reader = Mock()
    reader.extract_text_play.return_value = {
        "stated_leg_count": 2,
        "legs": [
            {"selection": "Lakers ML", "odds": 110},
            {"selection": "Celtics -3.5", "odds": -110},
        ],
    }
    share = sportsbook_share("https://www.ma.betmgm.com/en/sports/share-my-bet/f24c1d3f1")
    assert share

    parsed = extract_shared_play(reader, "", share, allow_missing_odds=True)

    assert len(parsed["legs"]) == 2
    reader.extract_text_play.assert_called_once()


@pytest.mark.parametrize("text", [
    DK.replace("https:", "http:"),
    DK.replace(".com/", ".com.example.org/"),
    DK.replace(".com/", ".com@example.org/"),
    "https://sportsbook.draftkings.com/login",
    "https://espnbet.com/login",
    "https://pa.betrivers.com/?page=sportsbook",
    "https://www.betway.com/login",
    "https://www.unibet.com/login",
    "https://ballybet.com/login",
    "https://betparx.com/login",
    "https://fanatics.onelink.me/5kut",
    "https://fanatics.onelink.me/other/abc12345",
    "https://fanatics.onelink.me/5kut/abc12345?next=https://example.com",
    "https://fanatics.onelink.me.example.com/5kut/abc12345",
    f"{DK}\n{DK}2",
    DK + "x" * 512,
])
def test_invalid_or_ambiguous_links_never_become_buttons(text):
    with pytest.raises(ValueError):
        sportsbook_share(text)


def test_fanatics_short_link_without_a_slip_image_fails_before_preview():
    share = sportsbook_share("https://fanatics.onelink.me/5kut/abc12345")
    with pytest.raises(ValueError, match="Fanatics.*full slip image"):
        asyncio.run(module.slip_image(Mock(), [], share))


def test_shared_link_without_preview_can_fall_back_to_public_text(monkeypatch):
    monkeypatch.setattr(module, "_preview_image", AsyncMock(return_value=None))
    assert asyncio.run(module.slip_image(Mock(), [], sportsbook_share(DK))) is None


def test_shared_link_accepts_and_normalizes_large_attachment(monkeypatch):
    image = SimpleNamespace(
        content_type="image/png", size=module.MAX_PHOTO_BYTES + 1,
        read=AsyncMock(return_value=b"large image"),
    )
    normalize = Mock(return_value=b"normalized")
    monkeypatch.setattr(module, "sanitize_shared_photo", normalize)
    assert asyncio.run(module.slip_image(Mock(), [image], sportsbook_share(DK))) == b"normalized"
    normalize.assert_called_once_with(b"large image")


def test_partial_ticket_checks_public_page_without_sending_link_or_scripts_to_vision(monkeypatch):
    page = httpx.Response(200, headers={"Content-Type": "text/html"}, text=(
        '<meta property="og:description" content="Wolves +3.5 &amp; Suns ML">'
        '<script>irrelevant()</script><p>2 picks</p>'
    ))
    fetch = Mock(return_value=nullcontext(page))
    monkeypatch.setattr(module.httpx, "stream", fetch)
    reader = Mock()
    legs = [{"selection": "Wolves +3.5", "odds": -110}, {"selection": "Suns ML", "odds": +120}]
    reader.extract_play.side_effect = [
        {"stated_leg_count": 2, "legs": legs[:1]},
        {"stated_leg_count": 2, "legs": legs},
    ]
    share = sportsbook_share(DK)
    assert share
    assert extract_shared_play(reader, "image", share, allow_missing_odds=True)["legs"] == legs
    fetch.assert_called_once_with("GET", DK, follow_redirects=False, timeout=5)
    retry = reader.extract_play.call_args
    assert "Wolves +3.5 & Suns ML" in retry.args[1] and "2 picks" in retry.args[1]
    assert "irrelevant()" not in retry.args[1] and DK not in retry.args[1]
    assert retry.kwargs["require_readable"] is True


def test_private_page_requires_a_full_slip_instead_of_following_redirects(monkeypatch):
    page = httpx.Response(302, headers={"Location": "https://example.org/login"})
    fetch = Mock(return_value=nullcontext(page))
    monkeypatch.setattr(module.httpx, "stream", fetch)
    reader = Mock()
    reader.extract_play.side_effect = BallotUnreadable("Summary only")
    share = sportsbook_share(DK)
    assert share
    with pytest.raises(BallotUnreadable, match="full slip"):
        extract_shared_play(reader, "image", share, allow_missing_odds=False)
    fetch.assert_called_once_with("GET", DK, follow_redirects=False, timeout=5)
    reader.extract_play.assert_called_once()


def test_page_cannot_turn_a_cropped_four_pick_summary_into_a_single(monkeypatch):
    monkeypatch.setattr(module, "_public_slip_text", Mock(return_value="Wolves ML +130"))
    reader = Mock()
    leg = {"selection": "Wolves ML", "odds": 130}
    reader.extract_play.side_effect = [{"stated_leg_count": 4, "legs": [leg]}, {"legs": [leg]}]
    share = sportsbook_share(DK)
    assert share
    with pytest.raises(BallotUnreadable, match="full slip"):
        extract_shared_play(reader, "image", share, allow_missing_odds=True)
