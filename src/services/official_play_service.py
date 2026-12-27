from __future__ import annotations

import re
from datetime import datetime, timezone
from uuid import uuid4
from zoneinfo import ZoneInfo

from src.config import CAPPER_CHANNEL_ID, FREE_PLAYS_CHANNEL_ID
from src.services.play_features_service import clean_leg_details, play_features_service, play_sport_slug
from src.services.play_service import PlayService
from src.services.ballot_vote_service import (
    OBJECTIVE_POLICY_VERSION, POLICY_VERSION, SLIP_POLICY_VERSION, TAIL_POLICY_VERSION,
    ballot_rating, slip_rating, tail_rating,
)
from src.services.settlement_service import SettlementService
from src.services.supabase_service import supabase_service


EASTERN = ZoneInfo("America/New_York")
SETTLEABLE_STATUSES = frozenset({"open", "regraded"})


class PlayAlreadySettled(ValueError):
    """Another settlement won the race; the play is no longer open."""

    def __init__(self, play_id: int, status) -> None:
        super().__init__(f"Play #{play_id} is already settled as {str(status).upper()}.")
        self.play_id, self.status = play_id, status


class OfficialPlayService:
    def __init__(self) -> None:
        self.play_service = PlayService()
        self.settlement_service = SettlementService()

    def _ensure_sport(self, slug: str) -> int:
        return play_features_service.ensure_sport(slug)

    def _ensure_default_sport(self) -> int:
        result = supabase_service.select("sports", "id", {"api_slug": "official"})
        if result.data:
            return int(result.data[0]["id"])

        inserted = supabase_service.insert("sports", {"name": "Official", "api_slug": "official", "is_active": True})
        return int(inserted.data[0]["id"])

    def _ensure_user(self, discord_user_id: str, username: str) -> int:
        existing = supabase_service.select("users", "id", {"discord_user_id": discord_user_id})
        if existing.data:
            return int(existing.data[0]["id"])

        inserted = supabase_service.insert("users", {
            "discord_user_id": discord_user_id,
            "username": username,
            "display_name": username,
            "role": "official",
            "is_active": True,
        })
        return int(inserted.data[0]["id"])

    def save_draft_leg(self, draft_id: str, discord_user_id: str, units: float, expected_legs: int, leg_number: int, selection: str, odds: int, team_name: str | None = None) -> None:
        supabase_service.upsert("play_draft_legs", {
            "draft_id": draft_id,
            "discord_user_id": discord_user_id,
            "units": units,
            "expected_legs": expected_legs,
            "leg_number": leg_number,
            "selection": selection,
            "odds": odds,
            "team_name": team_name or None,
        }, ["draft_id", "leg_number"])

    def get_draft_legs(self, draft_id: str, discord_user_id: str) -> list[dict]:
        result = supabase_service.select("play_draft_legs", "*", {
            "draft_id": draft_id,
            "discord_user_id": discord_user_id,
        })
        return sorted(result.data or [], key=lambda item: item["leg_number"])

    def clear_draft_legs(self, draft_id: str, discord_user_id: str) -> None:
        supabase_service.delete("play_draft_legs", {
            "draft_id": draft_id,
            "discord_user_id": discord_user_id,
        })

    @staticmethod
    def _normalized_selection(value) -> str:
        return " ".join(str(value or "").casefold().split())

    def free_play_conflict(self, discord_user_id: str, leg_records: list[dict]) -> str | None:
        """Free Plays may not reuse open official legs or legs the author cancelled from team review today."""
        selections = {self._normalized_selection(leg.get("selection")) for leg in leg_records} - {""}
        if not selections:
            return None
        client = supabase_service._ensure_client()
        officials = supabase_service._execute(lambda: client.table("plays").select("id").eq(
            "tracking_scope", "official").in_("status", sorted(SETTLEABLE_STATUSES)).execute()).data or []
        play_ids = [int(play["id"]) for play in officials]
        for offset in range(0, len(play_ids), 100):
            batch = play_ids[offset:offset + 100]
            legs = supabase_service._execute(lambda chunk=batch: client.table("play_legs").select(
                "play_id,selection").in_("play_id", chunk).execute()).data or []
            for leg in legs:
                if self._normalized_selection(leg.get("selection")) in selections:
                    return (
                        f"'{leg['selection']}' is already part of open official play #{leg['play_id']}. "
                        "Official plays cannot be reposted in Free Plays, singly or inside a parlay, by any capper."
                    )
        today_start = datetime.now(EASTERN).replace(hour=0, minute=0, second=0, microsecond=0)
        cancelled = supabase_service._execute(lambda: client.table("capper_ballots").select(
            "message_id,review").eq("state", "rejected").eq("error", "Cancelled by author.")
            .eq("review->>author_id", str(discord_user_id))
            .gte("cancelled_at", today_start.isoformat()).execute()).data or []
        for row in cancelled:
            for leg in (((row.get("review") or {}).get("parsed") or {}).get("legs") or []):
                if self._normalized_selection(leg.get("selection")) in selections:
                    return (
                        f"You cancelled a team review containing '{leg['selection']}' today. "
                        "Cancelled review plays cannot be reposted as Free Plays the same day."
                    )
        return None

    def create_play_record(
        self,
        discord_user_id: str,
        username: str,
        units: float,
        legs: int,
        odds: str,
        play_text: str = "",
        team_name: str | None = None,
        leg_records: list[dict] | None = None,
        tracking_scope: str = "official",
        stars: int | None = None,
        ballot_message_id: str | None = None,
        team_approval: dict | None = None,
        entry_payout: dict | None = None,
        free_play_policy_version: str | None = None,
        free_play_thread_id: str | None = None,
    ) -> dict:
        if tracking_scope not in {"official", "capper", "test"}:
            raise ValueError("Unsupported play tracking scope.")
        if stars is not None and (tracking_scope != "official" or stars not in {3, 4, 5}):
            raise ValueError("Only official plays can have 3, 4, or 5 stars.")
        if tracking_scope == "capper":
            capper_units_error = self.play_service.validate_capper_units(units)
            if capper_units_error:
                return {"error": capper_units_error}
            if ballot_message_id or free_play_thread_id:
                free_play_units_error = self.play_service.validate_free_play_units(units)
                if free_play_units_error:
                    return {"error": free_play_units_error}
            try:
                if (
                    int(legs) >= 2 and float(units) > 1
                    and not (ballot_message_id or free_play_thread_id)
                    and free_play_policy_version != OBJECTIVE_POLICY_VERSION
                ):
                    return {"error": "Personal capper parlays cannot be staked above 1 unit."}
            except (TypeError, ValueError):
                pass  # validate_play reports malformed values below.
            conflict = self.free_play_conflict(discord_user_id, leg_records or [])
            if conflict:
                return {"error": conflict}
        if team_approval is not None:
            if tracking_scope != "official" or not ballot_message_id:
                raise ValueError("Team approval requires an official ballot.")
            version = team_approval.get("policy_version", POLICY_VERSION)
            if version not in {POLICY_VERSION, SLIP_POLICY_VERSION, TAIL_POLICY_VERSION, OBJECTIVE_POLICY_VERSION}:
                raise ValueError("Unknown official approval policy.")
            if version in {SLIP_POLICY_VERSION, TAIL_POLICY_VERSION, OBJECTIVE_POLICY_VERSION} and (
                team_approval.get("voter_choices", {}).get(team_approval.get("author_id")) != "yes"
            ):
                raise ValueError("Slip approval requires the author's confirmed support.")
            if version == OBJECTIVE_POLICY_VERSION:
                approval_required = team_approval.get("approval_required") is True
                peer_approver = team_approval.get("peer_approver_id")
                if (
                    team_approval.get("units") != units
                    or team_approval.get("stars") != stars
                    or team_approval.get("peer_approval_count") != int(approval_required)
                    or len(team_approval.get("voter_choices", {})) != 1
                    or peer_approver == team_approval.get("author_id")
                    or (approval_required and not str(peer_approver or "").isdigit())
                    or (not approval_required and peer_approver is not None)
                ):
                    raise ValueError("Author-selected stake and peer approval must match the saved play.")
            elif version == TAIL_POLICY_VERSION:
                rating = tail_rating(team_approval["yes"], team_approval["roster_size"], int(legs))
                if rating != (stars, units):
                    raise ValueError("Official units and stars must match the saved team approval.")
            else:
                rating = (slip_rating if version == SLIP_POLICY_VERSION else ballot_rating)(
                    team_approval["yes"], team_approval["counts"]["no"], team_approval["roster_size"],
                )
                if rating != (stars, units) or team_approval["units"] != units or team_approval["stars"] != stars:
                    raise ValueError("Official units and stars must match the saved team approval.")
        validation_error = self.play_service.validate_play(units, legs, odds)
        if validation_error:
            return {"error": validation_error["message"]}

        try:
            odds_value = self.play_service.normalize_odds(odds)
        except ValueError as exc:
            return {"error": str(exc)}
        if entry_payout is not None:
            if (
                not isinstance(entry_payout, dict)
                or entry_payout.get("type") != "fixed"
                or not isinstance(entry_payout.get("multiplier"), str)
                or not isinstance(entry_payout.get("american_odds"), int)
                or odds_value != entry_payout["american_odds"]
                or any(leg.get("odds") is not None for leg in leg_records or [])
            ):
                return {"error": "A fixed whole-entry payout must be recorded separately from per-leg odds."}
            try:
                multiplier = self.play_service.normalize_odds(f"{entry_payout['multiplier']}x")
            except ValueError:
                return {"error": "The fixed whole-entry payout multiplier is invalid."}
            if multiplier != odds_value:
                return {"error": "The saved whole-entry payout does not match the recorded odds."}
        elif any(leg.get("odds") is None for leg in leg_records or []):
            return {"error": "Every leg needs odds unless a fixed whole-entry payout is saved."}

        to_win = self.play_service.calculate_to_win(float(units), odds_value)
        leg_rows = [
            {
                "selection": leg["selection"],
                "odds": int(leg["odds"]) if leg.get("odds") is not None else None,
                "details": clean_leg_details(leg["details"] if isinstance(leg.get("details"), dict) else leg),
            }
            for leg in leg_records or []
        ]
        sport_slug = play_sport_slug(leg_rows)
        sport_id = self._ensure_sport(sport_slug) if sport_slug else self._ensure_default_sport()
        user_id = self._ensure_user(discord_user_id, username)
        capper_frame_path = None
        if tracking_scope == "capper":
            settings = supabase_service.select(
                "capper_page_settings", "play_card_frame_path", {"user_id": user_id},
            ).data or []
            capper_frame_path = settings[0].get("play_card_frame_path") if settings else None
            if capper_frame_path is not None and (
                not isinstance(capper_frame_path, str)
                or not re.fullmatch(r"capper-frames/[0-9a-f-]{36}/[0-9a-f-]{36}\.webp", capper_frame_path)
            ):
                raise ValueError("The saved capper play-card frame path is invalid.")

        payload = {
            "user_id": user_id,
            "team_id": None,
            "sport_id": sport_id,
            "league_id": None,
            "team_name": " ".join((team_name or "").strip().split()) or None,
            "units": float(units),
            "legs": int(legs),
            "odds": odds_value,
            "status": "open",
            "play_text": play_text or "",
            "message_id": None,
            "tracking_scope": tracking_scope,
            "stars": stars,
            "ballot_message_id": ballot_message_id,
            "team_approval": team_approval,
            "entry_payout": entry_payout,
            "capper_frame_path": capper_frame_path,
        }
        if free_play_thread_id:
            payload["free_play_thread_id"] = free_play_thread_id

        existing = (
            supabase_service.select("plays", "*", {"ballot_message_id": ballot_message_id}).data
            if ballot_message_id else []
        )
        if existing:
            saved = existing[0]
            if saved.get("message_id") or saved["status"] != "open":
                raise ValueError("This ballot already has a published or settled play. Reconcile it before retrying.")
            for field in (
                "user_id", "sport_id", "team_name", "units", "legs", "odds", "play_text",
                "tracking_scope", "stars", "entry_payout",
            ):
                if saved.get(field) != payload[field]:
                    raise ValueError(f"The ballot's saved {field} differs from its current bet. Staff reconciliation is required.")
            if saved.get("team_approval") != team_approval:
                raise ValueError("The ballot's saved team approval differs. Staff reconciliation is required.")
            play_id = int(saved["id"])
        else:
            # A unique key per submission lets a dropped connection be resolved by reading the
            # row back instead of replaying the insert and recording the play twice.
            inserted = supabase_service.insert(
                "plays", {**payload, "submission_key": str(uuid4())}, idempotency_column="submission_key",
            )
            play_id = int(inserted.data[0]["id"])
        if leg_rows:
            records = [
                {
                    "play_id": play_id,
                    "leg_number": index,
                    "selection": leg["selection"],
                    "odds": leg["odds"],
                    "details": leg["details"],
                }
                for index, leg in enumerate(leg_rows, start=1)
            ]
            # (play_id, leg_number) is unique, so an upsert is safe to replay after a dropped connection.
            supabase_service.upsert("play_legs", records, ["play_id", "leg_number"])

        return {
            "play_id": play_id,
            "tracking_scope": tracking_scope,
            "stars": stars,
            "team_approval": team_approval,
            "user_id": user_id,
            "units": float(units),
            "legs": int(legs),
            "odds": odds_value,
            "odds_text": str(odds_value),
            "leg_records": leg_rows,
            "to_win": to_win,
            "user_name": username,
            "team_name": payload["team_name"],
            "play_text": play_text or "",
            "summary": f"{float(units):g}u • {int(legs)}-leg • {odds_value:+d}",
            "capper_frame_path": capper_frame_path,
        }

    def attach_message_id(self, play_id: int, message_id: int) -> dict:
        return supabase_service.update("plays", {"message_id": str(message_id)}, {"id": int(play_id)})

    def free_play_card_ids(self, thread_ids: list[int]) -> dict[int, int]:
        cards = {}
        for start in range(0, len(thread_ids), 100):
            batch = [str(value) for value in thread_ids[start:start + 100]]
            rows = supabase_service._execute(
                lambda: supabase_service._ensure_client().table("plays").select("free_play_thread_id,message_id")
                .eq("tracking_scope", "capper").in_("free_play_thread_id", batch).execute()
            ).data
            for row in rows:
                if row["message_id"]:
                    cards[int(row["free_play_thread_id"])] = int(row["message_id"])
        return cards

    def move_free_play_card(self, play: dict, thread_id: int, message_id: int) -> None:
        """Move the existing play and its grading target together, without changing capper credit."""
        match = {key: play[key] for key in ("id", "user_id", "free_play_thread_id", "tracking_scope")}
        if play.get("message_id"):
            match["message_id"] = play["message_id"]
        target = {"free_play_thread_id": str(thread_id), "message_id": str(message_id)}
        updated = supabase_service.update("plays", target, match)
        # A transport retry can find no match if the first write already committed.
        if not updated.data:
            current = self._fetch_play(play["id"])
            if any(current[key] != value for key, value in target.items()):
                raise RuntimeError(f"Play #{play['id']} could not be linked to its new Free Plays post.")

    def edit_play_record(self, play_id: int, units: float, team_name: str, selections: list[str], odds: list[int], note: str = "") -> dict:
        play = self._fetch_play(play_id)
        if play.get("entry_payout"):
            raise ValueError("Fixed whole-entry payout plays cannot be edited as per-leg odds.")
        if play.get("team_approval") and float(units) != float(play["units"]):
            raise ValueError("Ballot-assigned units cannot be edited. Reconcile the ballot instead.")
        if (
            play.get("tracking_scope") == "capper"
            and (play.get("ballot_message_id") or play.get("free_play_thread_id") or CAPPER_CHANNEL_ID == FREE_PLAYS_CHANNEL_ID)
            and float(units) != float(play["units"])
        ):
            if error := self.play_service.validate_free_play_units(units):
                raise ValueError(error)
        if (play.get("team_approval") or {}).get("policy_version") in {
            SLIP_POLICY_VERSION, TAIL_POLICY_VERSION, OBJECTIVE_POLICY_VERSION,
        }:
            saved_legs = self.get_play_legs(play_id)
            if (
                selections != [leg["selection"] for leg in saved_legs]
                or odds != [leg["odds"] for leg in saved_legs]
                or (" ".join((team_name or "").strip().split()) or None) != play.get("team_name")
            ):
                raise ValueError("Approved slip selections and odds are locked. Submit a fresh slip review for changes.")
        if len(selections) != len(odds) or not selections:
            raise ValueError("Selections and odds must contain the same number of legs.")
        combined_odds = self.play_service.combine_american_odds(odds)
        validation_error = self.play_service.validate_play(units, len(selections), combined_odds)
        if validation_error:
            raise ValueError(validation_error["message"])
        supabase_service.update("plays", {
            "units": float(units),
            "legs": len(selections),
            "odds": combined_odds,
            "team_name": " ".join((team_name or "").strip().split()) or None,
            "play_text": note or "\n".join(
                f"Leg {index}: {selection} ({leg_odds:+d})"
                for index, (selection, leg_odds) in enumerate(zip(selections, odds), start=1)
            ),
        }, {"id": int(play_id)})
        # Keep auto-settle game details for legs whose selection text did not change.
        previous = {leg["selection"]: leg.get("details") for leg in self.get_play_legs(play_id)}
        # Overwrite legs in place, then trim any surplus. The old delete-then-insert left the
        # play with no legs at all if the insert failed after the delete committed.
        supabase_service.upsert("play_legs", [
            {
                "play_id": int(play_id), "leg_number": index, "selection": selection, "odds": int(leg_odds),
                "details": previous.get(selection),
            }
            for index, (selection, leg_odds) in enumerate(zip(selections, odds), start=1)
        ], ["play_id", "leg_number"])
        supabase_service._execute(
            lambda: supabase_service._ensure_client().table("play_legs").delete()
            .eq("play_id", int(play_id)).gt("leg_number", len(selections)).execute()
        )
        return {"play_id": play_id, "units": float(units), "legs": len(selections), "odds": combined_odds, "team_name": team_name}

    def get_play_legs(self, play_id: int) -> list[dict]:
        result = supabase_service.select("play_legs", "*", {"play_id": int(play_id)})
        return sorted(result.data or [], key=lambda leg: leg["leg_number"])

    def get_play_for_message(self, message_id: int) -> dict | None:
        result = supabase_service.select("plays", "*", {"message_id": str(message_id)})
        if not result.data:
            return None
        play = result.data[0]
        user = supabase_service.select("users", "discord_user_id", {"id": play["user_id"]})
        play["discord_user_id"] = user.data[0]["discord_user_id"] if user.data else None
        return play

    def settle_play(self, play_id: int, result: str) -> dict:
        if result not in {"win", "loss", "void", "partial", "regraded"}:
            raise ValueError(f"Unsupported result: {result}")

        play = self._fetch_play(play_id)
        tally = self.settlement_service.tally_for_result(result, float(play["units"]), play.get("odds"))
        # Compare-and-set: only a still-open play can be settled. Two near-simultaneous
        # reactions (e.g. a win then a loss) used to both pass the caller's status check, and
        # the later write silently replaced a result whose BANG had already been announced.
        updated = supabase_service.update(
            "plays",
            {"status": result, "settled_at": datetime.now(timezone.utc).isoformat()},
            {"id": int(play_id)},
            allowed={"status": sorted(SETTLEABLE_STATUSES)},
        )
        if not getattr(updated, "data", None):
            current = self._fetch_play(play_id).get("status")
            # A replayed request whose first attempt already committed this same result is a success.
            if current != result:
                raise PlayAlreadySettled(play_id, current)
        return {"result": result, "tally": tally}

    def unsettle_play(self, play_id: int) -> dict:
        play = self._fetch_play(play_id)
        if play.get("status") not in {"win", "loss", "void", "partial"}:
            raise ValueError(f"Play {play_id} is not settled.")
        supabase_service.update("plays", {"status": "open", "settled_at": None, "settled_by": None}, {"id": int(play_id)})
        return {"previous": play["status"]}

    def regrade_play(self, play_id: int, legs_left: int, odds: int, note: str = "") -> dict:
        validated = self.settlement_service.validate_regrade(legs_left, odds)
        supabase_service.update(
            "plays",
            {
                "status": "regraded",
                "legs": validated["legs_left"],
                "odds": validated["odds"],
                "play_text": note,
                "entry_payout": None,
            },
            {"id": int(play_id)},
        )
        return {"result": "regraded", **validated}

    def list_plays(
        self,
        page: int = 0,
        page_size: int = 10,
        statuses: list[str] | None = None,
        since: datetime | None = None,
        since_column: str = "created_at",
    ) -> tuple[list[dict], bool]:
        """Return one newest-first page of plays and whether another page exists."""
        client = supabase_service._ensure_client()
        start = max(0, int(page)) * page_size

        def operation():
            query = client.table("plays").select(
                "id,user_id,units,legs,odds,status,team_name,play_text,message_id,created_at,settled_at,"
                "entry_payout,team_approval",
            )
            if statuses:
                query = query.in_("status", statuses)
            if since is not None:
                query = query.gte(since_column, since.isoformat())
            # Fetch one extra row to learn whether a next page exists.
            return query.order(since_column, desc=True).order("id", desc=True).range(start, start + page_size).execute()

        rows = supabase_service._execute(operation).data or []
        plays, has_more = rows[:page_size], len(rows) > page_size

        user_ids = sorted({play["user_id"] for play in plays if play.get("user_id") is not None})
        names = {}
        if user_ids:
            users = supabase_service._execute(lambda: client.table("users").select(
                "id,display_name,username"
            ).in_("id", user_ids).execute()).data or []
            names = {user["id"]: user.get("display_name") or user.get("username") or "" for user in users}
        for play in plays:
            play["user_name"] = names.get(play.get("user_id"), "")
        return plays, has_more

    @staticmethod
    def open_play_label(play: dict) -> str:
        try:
            odds = f"{int(play.get('odds')):+d}"
        except (TypeError, ValueError):
            odds = str(play.get("odds") or "?")
        parts = [f"#{play['id']}"]
        if play.get("status") and play["status"] != "open":
            parts[0] += f" [{str(play['status']).upper()}]"
        if play.get("user_name"):
            parts.append(str(play["user_name"]))
        parts.append(f"{float(play.get('units') or 0):g}u {play.get('legs') or '?'}-leg {odds}")
        detail = play.get("team_name") or " ".join(str(play.get("play_text") or "").split())
        if detail:
            parts.append(detail)
        label = " • ".join(parts)
        return label if len(label) <= 100 else label[:99] + "…"

    def _fetch_play(self, play_id: int) -> dict:
        result = supabase_service.select("plays", "*", {"id": int(play_id)})
        if not result.data:
            raise ValueError(f"Play {play_id} not found.")
        return result.data[0]


official_play_service = OfficialPlayService()
