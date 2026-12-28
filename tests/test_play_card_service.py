import asyncio
import base64
from datetime import datetime, timezone
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

from PIL import Image, ImageDraw, ImageOps
import pytest
import requests

from src.services.play_card_service import (
    PlayCardService, download_artwork, download_capper_frame, player_artwork, render_matchup_badge,
    render_play_card, wrap_card_text,
)
from src.services.tracker_image_service import _font


def png(size=(600, 250), color="#ffffff"):
    output = BytesIO()
    Image.new("RGB", size, color).save(output, format="PNG")
    return output.getvalue()


def frame_png():
    image = Image.new("RGBA", (120, 100), (0, 0, 0, 0))
    ImageDraw.Draw(image).rectangle((0, 0, 119, 99), outline="#ff00ff", width=10)
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def play(**changes):
    return {
        "id": 232, "status": "open", "tracking_scope": "official", "units": 1, "odds": -138,
        "stars": 3, "play_text": "Leg 1: Purdue -2.5 (-138)", **changes,
    }


@pytest.mark.parametrize("size", [(600, 250), (400, 1000), (1600, 200)])
def test_generated_card_preserves_whole_slip_above_details_and_badge(size):
    slip = Image.new("RGB", size, "#ffffff")
    slip.putpixel((0, 0), (255, 0, 0))
    original = BytesIO()
    slip.save(original, format="PNG")
    result = render_play_card(play(), original.getvalue(), png((120, 120), "#ff00ff"), "Server")
    with Image.open(result) as card:
        slip_height = round(size[1] * 1200 / size[0])
        assert card.width == 1200
        assert card.height > slip_height + 360
        assert card.getpixel((600, slip_height - 3)) == (255, 255, 255)
        assert card.getpixel((1040, slip_height + 160)) == (255, 0, 255)
        # Text and badge occupy the lower panel, not the original slip area.
        assert card.getpixel((600, 10)) == (255, 255, 255)
        assert card.crop((30, slip_height + 25, 850, card.height - 64)).getextrema()[0][0] < 30


@pytest.mark.parametrize("status,message_id", [("open", "501"), ("regraded", "501"), ("win", "501")])
def test_direct_free_play_reply_omits_repeated_slip_but_keeps_details(status, message_id):
    data = play(tracking_scope="capper", free_play_thread_id="500", status=status, message_id=message_id)
    slip = png((600, 250))
    with Image.open(render_play_card(data, slip, None, "Server")) as reply, Image.open(
        render_play_card({**data, "message_id": "500"}, slip, None, "Server")
    ) as starter:
        assert reply.size == (starter.width, starter.height - 500)
        assert reply.tobytes() == starter.crop((0, 500, starter.width, starter.height)).tobytes()


def test_capper_frame_overlays_generated_card_without_changing_default_cards():
    frame = frame_png()
    standard = render_play_card(play(), png(), png((120, 120), "#663399"), "Server")
    branded = render_play_card(play(tracking_scope="capper", stars=None), png(), png((120, 120), "#663399"), "Server", frame)
    with Image.open(standard) as standard_image, Image.open(branded) as branded_image:
        assert standard_image.size == branded_image.size
        assert branded_image.getpixel((600, 0)) == (255, 0, 255)
        assert branded_image.getpixel((600, 500)) != (255, 0, 255)


@pytest.mark.parametrize("status", ["open", "win", "loss", "void", "partial", "regraded", "not_official"])
def test_every_result_renders_and_keeps_details_on_one_width(status):
    output = render_play_card(play(status=status), png(), png((100, 100)), "Playmaker Picks")
    with Image.open(output) as image:
        assert image.width == 1200 and image.height > 800


def test_long_multileg_selections_expand_card_instead_of_truncating():
    short = render_play_card(play(), None, png(), "Server")
    long = render_play_card(play(play_text="\n".join(f"Leg {index}: " + "Very long selection name " * 8 for index in range(1, 11))), None, png(), "Server")
    assert Image.open(long).height > Image.open(short).height + 1000


def test_stylized_server_name_renders_like_supported_plain_letters():
    stylized = "".join(chr(0x1D400 + ord(character) - ord("A")) if character != " " else " "
                       for character in "PLAYMAKER PICKS")
    plain = render_play_card(play(), png(), png(), "PLAYMAKER PICKS")
    normalized = render_play_card(play(), png(), png(), stylized)
    assert normalized.getvalue() == plain.getvalue()


def test_capper_card_branding_never_claims_official_team_tracking(monkeypatch):
    original = ImageDraw.ImageDraw.text
    drawn = []

    def capture(self, xy, text, *args, **kwargs):
        drawn.append(text)
        return original(self, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", capture)
    render_play_card(play(tracking_scope="capper", stars=None), png(), png(), "Server")
    assert "CAPPER PLAYS  |  CAPPER TRACKING" in drawn
    assert not any("OFFICIAL TEAM" in text or "Team rating" in text for text in drawn)


@pytest.mark.parametrize("stars", [3, 4, 5])
def test_rating_is_rendered_as_gold_stars(monkeypatch, stars):
    original = ImageDraw.ImageDraw.polygon
    drawn = []

    def capture(self, xy, *args, **kwargs):
        drawn.append((xy, kwargs.get("fill")))
        return original(self, xy, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "polygon", capture)
    render_play_card(play(stars=stars), png(), png(), "Server")
    assert len(drawn) == stars
    assert all(len(points) == 10 and color == "#fbbf24" for points, color in drawn)


def test_official_approval_and_personal_slip_disclaimer_are_drawn(monkeypatch):
    original = ImageDraw.ImageDraw.text
    drawn = []

    def capture(self, xy, text, *args, **kwargs):
        drawn.append(text)
        return original(self, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", capture)
    render_play_card(
        play(units=2, stars=4, team_approval={"yes": 2, "roster_size": 3}),
        png(), png(), "Server",
    )
    text = " ".join(drawn)
    assert "Team approval" not in text and "Official stake" not in text
    assert "capper's personal wager, not the official team stake" in text


def test_very_long_words_never_overflow_details_or_badge_panel():
    draw = ImageDraw.Draw(Image.new("RGB", (1200, 1)))
    font = _font(28)
    for width in (240, 790):
        lines = wrap_card_text(draw, "x" * 500, font, width)
        assert all(draw.textlength(line, font=font) <= width for line in lines)
        assert "".join(lines) == "x" * 500


def test_player_matching_requires_full_unambiguous_name_and_keeps_missing_photo_fallback():
    payload = [{"players": [
        {"player": {"name": "John Smith", "photo": "https://media.api-sports.io/john.png"}},
        {"player": {"name": "Jane Smith", "photo": None}},
    ]}]
    assert player_artwork(payload, "John Smith over 20.5 points") == {"john smith": "https://media.api-sports.io/john.png"}
    assert player_artwork(payload, "Smith over 20.5 points") == {}
    assert player_artwork(payload, "Jane Smith over 20.5 points") == {"jane smith": ""}


@pytest.mark.parametrize("url", [
    "http://media.api-sports.io/logo.png", "https://localhost/logo.png",
    "https://media.api-sports.io.evil.example/logo.png",
    "https://user:password@media.api-sports.io/logo.png", "https://media.api-sports.io:8443/logo.png",
])
def test_artwork_downloads_reject_non_provider_hosts_before_network(monkeypatch, url):
    get = Mock()
    monkeypatch.setattr("src.services.play_card_service.requests.get", get)
    with pytest.raises(ValueError, match="CDN"):
        download_artwork(url)
    get.assert_not_called()


def test_capper_frame_download_is_limited_to_the_configured_storage_path(monkeypatch):
    data = png((20, 20))
    response = MagicMock(status_code=200)
    response.__enter__.return_value = response
    response.iter_content.return_value = [data]
    monkeypatch.setattr("src.services.play_card_service.SUPABASE_URL", "https://project.supabase.co")
    get = Mock(return_value=response)
    monkeypatch.setattr("src.services.play_card_service.requests.get", get)
    path = "capper-frames/11111111-1111-1111-1111-111111111111/aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa.webp"

    assert download_capper_frame(path) == data
    get.assert_called_once_with(
        "https://project.supabase.co/storage/v1/object/public/website-assets/" + path,
        stream=True, timeout=(5, 15), allow_redirects=False,
    )
    with pytest.raises(ValueError, match="path is invalid"):
        download_capper_frame("https://evil.example/frame.webp")
    get.assert_called_once()


@pytest.fixture
def cards():
    saved = {}
    db = Mock()
    db.select.side_effect = lambda table, columns, filters: SimpleNamespace(data=[saved[filters["play_id"]]] if filters["play_id"] in saved else [])
    db.upsert.side_effect = lambda table, record, keys: saved.update({record["play_id"]: record})
    service = PlayCardService(db)
    service.artwork = Mock(return_value=(None, "Server icon"))
    icon_bytes = png((120, 120), "#663399")
    guild = SimpleNamespace(name="Playmaker Server", icon=SimpleNamespace(read=AsyncMock(return_value=icon_bytes)), filesize_limit=10 * 1024 * 1024)
    return SimpleNamespace(service=service, saved=saved, guild=guild, icon_bytes=icon_bytes)


def test_original_slip_and_icon_are_saved_privately_and_reused_without_nesting(cards):
    original = png((600, 250))
    first = asyncio.run(cards.service.file(play(), cards.guild, slip=original))
    assert first.filename == "playmaker-card-232.png"
    first_bytes = first.fp.getvalue()
    first.close()
    assert base64.b64decode(cards.saved[232]["slip_base64"]) == original
    assert base64.b64decode(cards.saved[232]["badge_base64"]) == cards.icon_bytes
    assert cards.saved[232]["badge_label"] == "Playmaker Server"
    second = asyncio.run(cards.service.file(play(status="win"), cards.guild))
    assert second.fp.getvalue() != first_bytes
    assert Image.open(BytesIO(second.fp.getvalue())).size == Image.open(BytesIO(first_bytes)).size
    cards.guild.icon.read.assert_awaited_once()
    second.close()


def test_saved_capper_frame_is_applied_when_card_is_generated_and_refreshed(cards, monkeypatch):
    path = "capper-frames/11111111-1111-1111-1111-111111111111/aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa.webp"
    monkeypatch.setattr("src.services.play_card_service.download_capper_frame", Mock(return_value=frame_png()))
    branded_play = play(tracking_scope="capper", capper_frame_path=path, stars=None)
    first = asyncio.run(cards.service.file(branded_play, cards.guild, slip=png()))
    with Image.open(BytesIO(first.fp.getvalue())) as image:
        assert image.getpixel((600, 0)) == (255, 0, 255)
    first.close()
    settled = asyncio.run(cards.service.file({**branded_play, "status": "win"}, cards.guild))
    with Image.open(BytesIO(settled.fp.getvalue())) as image:
        assert image.getpixel((600, 0)) == (255, 0, 255)
    settled.close()


def test_player_photo_failure_explicitly_logs_and_uses_server_icon(cards, monkeypatch, caplog):
    cards.service.artwork.return_value = ("https://media.api-sports.io/photo.png", "Jane Smith")
    monkeypatch.setattr("src.services.play_card_service.download_artwork", Mock(side_effect=requests.ConnectionError("Unavailable")))
    file = asyncio.run(cards.service.file(play(), cards.guild, slip=png()))
    assert cards.saved[232]["badge_label"] == "Playmaker Server"
    assert "using server icon" in caplog.text
    file.close()


def test_api_player_artwork_is_used_when_available(cards, monkeypatch):
    badge = png((120, 120), "#22ff22")
    cards.service.artwork.return_value = ("https://media.api-sports.io/photo.png", "Jane Smith")
    monkeypatch.setattr("src.services.play_card_service.download_artwork", Mock(return_value=badge))
    file = asyncio.run(cards.service.file(play(), cards.guild, slip=png()))
    assert base64.b64decode(cards.saved[232]["badge_base64"]) == badge
    assert cards.saved[232]["badge_label"] == "Jane Smith"
    cards.guild.icon.read.assert_not_awaited()
    file.close()


def test_legacy_original_attachment_can_be_migrated_into_generated_card(cards):
    source = SimpleNamespace(attachments=[SimpleNamespace(
        content_type="image/png", filename="slip.png", read=AsyncMock(return_value=png()),
    )], embeds=[])
    file = asyncio.run(cards.service.file(play(), cards.guild, source=source))
    assert cards.saved[232]["slip_base64"]
    source.attachments[0].read.assert_awaited_once()
    file.close()


def test_missing_original_assets_never_render_generated_card_as_an_original_slip(cards):
    source = SimpleNamespace(attachments=[SimpleNamespace(content_type="image/png", filename="playmaker-card-232.png")], embeds=[])
    with pytest.raises(ValueError, match="Original slip artwork is missing"):
        asyncio.run(cards.service.file(play(), cards.guild, source=source))
    cards.service.db.upsert.assert_not_called()


def test_embed_only_generated_card_cannot_be_used_as_original_slip(cards, monkeypatch):
    download = Mock()
    monkeypatch.setattr("src.services.play_card_service.download_artwork", download)
    source = SimpleNamespace(attachments=[], embeds=[SimpleNamespace(image=SimpleNamespace(
        url="https://cdn.discordapp.com/attachments/1/2/playmaker-card-232-stars.png?ex=123",
    ))])
    with pytest.raises(ValueError, match="Original slip artwork is missing"):
        asyncio.run(cards.service.file(play(), cards.guild, source=source))
    download.assert_not_called()
    cards.service.db.upsert.assert_not_called()


def test_missing_server_icon_and_oversized_cards_fail_explicitly(cards):
    cards.guild.icon = None
    with pytest.raises(ValueError, match="server has no icon"):
        asyncio.run(cards.service.file(play(), cards.guild, slip=png()))
    cards.guild.icon = SimpleNamespace(read=AsyncMock(return_value=cards.icon_bytes))
    cards.guild.filesize_limit = 100
    with pytest.raises(ValueError, match="upload limit"):
        asyncio.run(cards.service.file(play(), cards.guild, slip=png()))


@pytest.mark.parametrize("sport,flipped", [("basketball", False), ("basketball", True), ("nfl", False)])
def test_team_artwork_uses_matched_event_and_selected_side(sport, flipped):
    db = Mock()
    service = PlayCardService(db)
    service.features.find_event = Mock(return_value=({"id": "15", "home_name": "Purdue", "away_name": "Washington"}, flipped))
    db.select.side_effect = lambda table, columns, filters: SimpleNamespace(
        data=[] if table == "api_sports_player_game_stats" else [{columns: "https://media.api-sports.io/logo.png"}],
    )
    leg = {
        "selection": "Purdue -2.5", "details": {
            "sport": sport, "home_name": "Purdue", "away_name": "Washington", "side": "home",
            "market": "spread", "event_date": "2026-10-16",
        },
    }
    url, label = service.artwork(play(), [leg])
    assert url == "https://media.api-sports.io/logo.png"
    assert label == ("Washington" if flipped else "Purdue")
    assert db.select.call_args.args[1] == ("home_team_logo" if sport == "nfl" else "away_logo" if flipped else "home_logo")


def test_api_player_without_photo_uses_matchup_logos_instead_of_one_team_logo():
    db = Mock()
    service = PlayCardService(db)
    service.features.find_event = Mock(return_value=({"id": "15", "home_name": "A", "away_name": "B"}, False))
    db.select.side_effect = lambda table, columns, filters: SimpleNamespace(data=(
        [{"payload": [{"player": {"name": "Jane Smith", "photo": None}}]}] if table == "api_sports_player_game_stats"
        else [{"away_logo": "https://media.api-sports.io/b.png", "home_logo": "https://media.api-sports.io/a.png"}]
    ))
    leg = {"selection": "Jane Smith over 20.5 points", "details": {
        "sport": "basketball", "home_name": "A", "away_name": "B", "event_date": "2026-10-16",
    }}
    assert service.artwork(play(), [leg]) == (
        ("https://media.api-sports.io/b.png", "https://media.api-sports.io/a.png"), "B @ A",
    )


@pytest.mark.parametrize("market,side", [("total", "under"), ("other", "over")])
def test_totals_and_props_use_both_team_logos_from_matched_nfl_game(market, side):
    db = Mock()
    service = PlayCardService(db)
    service.features.find_event = Mock(return_value=({"id": "21602", "home_name": "Kansas City Chiefs", "away_name": "Los Angeles Chargers"}, False))
    db.select.side_effect = lambda table, columns, filters: SimpleNamespace(data=(
        [] if table == "api_sports_player_game_stats"
        else [{"away_team_logo": "https://media.api-sports.io/lac.png", "home_team_logo": "https://media.api-sports.io/kc.png"}]
    ))
    leg = {"selection": "Under 41.5", "details": {
        "sport": "nfl", "home_name": "Kansas City Chiefs", "away_name": "Los Angeles Chargers",
        "market": market, "side": side, "event_date": "2026-10-18",
    }}
    assert service.artwork(play(), [leg]) == (
        ("https://media.api-sports.io/lac.png", "https://media.api-sports.io/kc.png"),
        "Los Angeles Chargers @ Kansas City Chiefs",
    )


def test_unmatched_total_uses_cached_logos_for_both_teams():
    db = Mock()
    service = PlayCardService(db)
    service.features.find_event = Mock(return_value=None)
    db.select.side_effect = lambda table, columns, filters: SimpleNamespace(data=[{
        columns: f"https://media.api-sports.io/{filters[next(iter(filters))].split()[0].lower()}.png",
    }] if "name" in next(iter(filters)) else [])
    leg = {"selection": "Over 8.5", "details": {
        "sport": "baseball", "market": "total", "side": "over",
        "home_name": "Cleveland Guardians", "away_name": "Tampa Bay Rays",
    }}
    assert service.artwork(play(), [leg]) == (
        ("https://media.api-sports.io/tampa.png", "https://media.api-sports.io/cleveland.png"),
        "Tampa Bay Rays @ Cleveland Guardians",
    )


def test_matchup_badge_places_away_top_left_home_bottom_right_and_fades_at_slash():
    output = render_matchup_badge(png((200, 200), "#ff0000"), png((200, 200), "#0000ff"))
    with Image.open(BytesIO(output)) as image:
        image = image.convert("RGBA")
        assert image.size == (480, 480)
        assert image.getpixel((110, 110))[:3] == (255, 0, 0) and image.getpixel((110, 110))[3] == 255
        assert image.getpixel((370, 370))[:3] == (0, 0, 255) and image.getpixel((370, 370))[3] == 255
        # Logos fade out as they approach the slash instead of ending abruptly.
        assert 0 < image.getpixel((200, 200))[3] < 255
        assert image.getpixel((5, 470))[3] == 0


def test_matchup_artwork_is_composited_into_one_badge(cards, monkeypatch):
    cards.service.artwork.return_value = (("https://media.api-sports.io/a.png", "https://media.api-sports.io/b.png"), "B @ A")
    download = Mock(return_value=png((100, 100)))
    monkeypatch.setattr("src.services.play_card_service.download_artwork", download)
    badge, label = asyncio.run(cards.service.badge(play(), [{"selection": "Over 41.5"}]))
    assert label == "B @ A"
    assert download.call_count == 2
    assert Image.open(BytesIO(badge)).size == (480, 480)


def test_free_play_starter_uses_matchup_thumbnail_and_full_saved_slip(cards, monkeypatch):
    service = cards.service
    del service.artwork
    service.features.find_event = Mock(return_value=({"id": "15", "home_name": "Home", "away_name": "Away"}, False))
    service.matchup_artwork = Mock(return_value=(("away-logo", "home-logo"), "Away @ Home"))
    monkeypatch.setattr("src.services.play_card_service.download_artwork", lambda url: png(
        (200, 200), "#ff0000" if url == "away-logo" else "#0000ff",
    ))
    leg = {"selection": "Home ML", "details": {
        "sport": "basketball", "home_name": "Home", "away_name": "Away", "side": "home",
        "market": "moneyline", "event_date": "2026-10-16",
    }}
    data = play(tracking_scope="capper", free_play_thread_id="500", message_id="501", stars=None)
    original = png((600, 250), "#00ff00")
    for status in ("open", "win"):
        files = asyncio.run(service.forum_files(
            {**data, "status": status}, cards.guild, legs=[leg], slip=original if status == "open" else None,
        ))
        thumb, card = files
        assert thumb.filename == "playmaker-matchup-232.png" and card.filename == "playmaker-card-232.png"
        with Image.open(thumb.fp) as image:
            assert image.size == (128, 128)
            assert image.getpixel((32, 80))[:3] == (255, 0, 0)
            assert image.getpixel((96, 25))[:3] == (0, 0, 255)
            assert image.crop((0, 108, 128, 122)).getextrema()[0][1] > 150
        with Image.open(card.fp) as image:
            assert image.getpixel((600, 499)) == (0, 255, 0)
            assert image.height > 860
        thumb.close()
        card.close()
    assert base64.b64decode(cards.saved[232]["slip_base64"]) == original


@pytest.mark.parametrize("away,home,thread_id", [
    ("Witold Stechly", "Miroslaw Warzecha", "500"),
    ("Arkadiusz Skupinski", "Andriej Fomin", None),
])
def test_free_play_thumbnail_matches_full_card_panel_including_wrapped_names(cards, away, home, thread_id):
    leg = {"selection": f"Over 59.5 total points in {away} v {home}", "details": {"sport": "other"}}
    data = play(tracking_scope="capper", free_play_thread_id=thread_id, stars=None, status="win")
    thumb, card = asyncio.run(cards.service.forum_files(data, cards.guild, legs=[leg], slip=png()))
    assert thumb.description == f"{away} @ {home}"
    with Image.open(thumb.fp) as preview, Image.open(card.fp) as full:
        # The 500px slip and the 64px branding strip are outside the matchup panel.
        panel = full.crop((900, 510, 1180, full.height - 74))
        expected = ImageOps.pad(panel, (128, 128), Image.Resampling.LANCZOS, color=panel.getpixel((0, 0)))
        assert preview.convert("RGB").tobytes() == expected.tobytes()
    thumb.close()
    card.close()


@pytest.mark.parametrize("slip", [None, png()])
def test_official_forum_preview_keeps_full_card_and_saved_team_artwork(cards, monkeypatch, slip):
    def artwork(data, legs):
        if data.get("forum_preview"):
            return ("away", "home"), "Away @ Home"
        return "home", "Home"

    cards.service.artwork = artwork
    monkeypatch.setattr("src.services.play_card_service.download_artwork", lambda url: png(
        (200, 200), "#ff0000" if url == "away" else "#0000ff",
    ))
    thumb, card = asyncio.run(cards.service.forum_files(play(), cards.guild, legs=[{"selection": "Home ML"}], slip=slip))
    assert thumb.description == "Away @ Home"
    with Image.open(thumb.fp) as preview:
        assert preview.size == (128, 128)
        assert preview.getpixel((32, 80)) == (255, 0, 0)
        assert preview.getpixel((96, 25)) == (0, 0, 255)
    assert cards.saved[232]["badge_label"] == "Home"
    assert card.fp.getvalue() == render_play_card(play(), slip, png((200, 200), "#0000ff"), "Home").getvalue()
    thumb.close()
    card.close()


@pytest.mark.parametrize("download_fails", [False, True])
def test_free_play_uses_matchup_initials_when_logos_are_unavailable(cards, monkeypatch, download_fails):
    if download_fails:
        cards.service.artwork.return_value = (("away", "home"), "Away Player @ Home Player")
        monkeypatch.setattr("src.services.play_card_service.download_artwork", Mock(side_effect=requests.Timeout()))
    leg = {"details": {"sport": "other", "away_name": "Away Player", "home_name": "Home Player"}}
    data = play(tracking_scope="capper", free_play_thread_id="500", stars=None)
    thumb, card = asyncio.run(cards.service.forum_files(data, cards.guild, legs=[leg], slip=png()))
    assert thumb.description == "Away Player @ Home Player"
    with Image.open(thumb.fp) as image:
        assert image.convert("RGBA").getchannel("A").getextrema() == (255, 255)
    cards.guild.icon.read.assert_not_awaited()
    thumb.close()
    card.close()


def test_free_play_without_starter_or_saved_slip_never_creates_placeholder_assets(cards):
    data = play(tracking_scope="capper", free_play_thread_id="500", message_id="501")
    with pytest.raises(ValueError, match="saved slip"):
        asyncio.run(cards.service.forum_files(data, cards.guild, legs=[]))
    cards.service.db.upsert.assert_not_called()


def test_link_only_free_play_can_be_regenerated_without_masking_missing_slips(cards):
    from src.services.sportsbook_share import SportsbookShare

    data = play(tracking_scope="capper", free_play_thread_id="500",
                link_only=True, sportsbook_share=SportsbookShare("BetMGM", "https://example.com/share"))
    files = asyncio.run(cards.service.forum_files(data, cards.guild, legs=[]))
    for file in files:
        file.close()
    assert cards.saved[232]["link_only"] is True
    files = asyncio.run(cards.service.forum_files(
        play(tracking_scope="capper", free_play_thread_id="500", message_id="501"),
        cards.guild, legs=[],
    ))
    for file in files:
        file.close()


def test_free_play_player_total_uses_names_in_selection_for_artwork_only(cards):
    leg = {"selection": "Over 70.5 total points in Alex Smith v Blake Jones",
           "details": {"sport": "other", "market": "total", "away_name": None, "home_name": None}}
    data = play(tracking_scope="capper", free_play_thread_id="500", stars=None)
    badge, label = asyncio.run(cards.service.badge(data, [leg]))
    assert label == "Alex Smith @ Blake Jones"
    with Image.open(BytesIO(badge)) as image:
        assert image.getpixel((110, 110))[3] == 255
    assert leg["details"]["away_name"] is None and leg["details"]["home_name"] is None
    assert asyncio.run(cards.service.badge(play(), [leg])) == (None, "Server icon")


def test_team_logo_can_resolve_without_a_current_matching_game():
    db = Mock()
    service = PlayCardService(db)
    service.features.find_event = Mock(return_value=None)
    db.select.return_value = SimpleNamespace(data=[{"home_logo": "https://media.api-sports.io/guardians.png",
                                                   "away_logo": "https://media.api-sports.io/guardians.png"}])
    leg = {"selection": "Cleveland Guardians moneyline", "details": {
        "sport": "baseball", "market": "moneyline", "side": "home", "home_name": "Cleveland Guardians",
    }}
    assert service.artwork(play(), [leg]) == ("https://media.api-sports.io/guardians.png", "Cleveland Guardians")
    assert all(call.args[2]["sport_slug"] == "baseball" for call in db.select.call_args_list)


def test_conflicting_cached_logos_are_not_guessed():
    db = Mock()
    service = PlayCardService(db)
    db.select.return_value = SimpleNamespace(data=[{"home_logo": "https://media.api-sports.io/a.png",
                                                   "away_logo": "https://media.api-sports.io/b.png"}])
    assert service.cached_team_artwork("baseball", "Team") == (None, "Server icon")


def test_artwork_recovers_ocr_sport_only_from_unique_full_matchup_without_changing_leg():
    db = Mock()
    service = PlayCardService(db)
    service.features.find_event = Mock(side_effect=lambda details, created: (
        ({"id": "15", "home_name": "Coastal Carolina", "away_name": "Appalachian State"}, False)
        if details["sport"] == "ncaa" else None
    ))
    db.select.side_effect = lambda table, columns, filters: SimpleNamespace(
        data=[] if table == "api_sports_player_game_stats" else [{"home_logo": "https://media.api-sports.io/logo.png"}],
    )
    leg = {"selection": "Coastal Carolina +7.5", "details": {
        "sport": "other", "home_name": "Coastal Carolina", "away_name": "Appalachian State",
        "side": "home", "market": "spread", "event_date": "2026-10-16",
    }}
    assert service.artwork(play(), [leg]) == ("https://media.api-sports.io/logo.png", "Coastal Carolina")
    assert leg["details"]["sport"] == "other"
    assert db.select.call_args.args[2]["sport_slug"] == "ncaa"


def test_card_rendered_while_publishing_finds_game_without_saved_created_at():
    db = Mock()
    service = PlayCardService(db)
    service.features.find_event = Mock(return_value=({"id": "515712", "home_name": "Oklahoma", "away_name": "Jackson State"}, False))
    db.select.return_value = SimpleNamespace(data=[{
        "away_logo": "https://media.api-sports.io/jsu.png", "home_logo": "https://media.api-sports.io/ou.png",
    }])
    leg = {"selection": "Under 143.5", "details": {
        "sport": "basketball", "market": "total", "side": "under", "line": 143.5,
        "home_name": "Oklahoma", "away_name": "Jackson St",
    }}
    before = datetime.now(timezone.utc)
    assert service.artwork(play(tracking_scope="capper", forum_preview=True), [leg]) == (
        ("https://media.api-sports.io/jsu.png", "https://media.api-sports.io/ou.png"), "Jackson State @ Oklahoma",
    )
    assert before <= datetime.fromisoformat(service.features.find_event.call_args.args[1]) <= datetime.now(timezone.utc)


def test_multileg_badge_includes_each_unique_available_logo(cards, monkeypatch):
    cards.service.artwork.side_effect = [
        ("https://media.api-sports.io/a.png", "A"), ("https://media.api-sports.io/b.png", "B"),
    ]
    monkeypatch.setattr("src.services.play_card_service.download_artwork", Mock(return_value=png()))
    badge, label = asyncio.run(cards.service.badge(play(), [{"selection": "A"}, {"selection": "B"}]))
    assert label == "A / B"
    assert Image.open(BytesIO(badge)).size == (480, 240)


def test_stored_server_fallback_upgrades_without_losing_original_slip(cards, monkeypatch):
    original = png()
    file = asyncio.run(cards.service.file(play(), cards.guild, slip=original))
    file.close()
    cards.service.artwork.return_value = ("https://media.api-sports.io/a.png", "Team")
    monkeypatch.setattr("src.services.play_card_service.download_artwork", Mock(return_value=png(color="#00ff00")))
    file = asyncio.run(cards.service.file(play(), cards.guild, legs=[{"selection": "Team"}]))
    assert cards.saved[232]["badge_label"] == "Team"
    assert base64.b64decode(cards.saved[232]["slip_base64"]) == original
    file.close()
