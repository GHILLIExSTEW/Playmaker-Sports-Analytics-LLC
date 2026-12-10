from __future__ import annotations

import re

from src.services.supabase_service import supabase_service

POLICY_VERSION = "roster-v1"
SLIP_POLICY_VERSION = "slip-v1"
TAIL_POLICY_VERSION = "slip-v2"
OBJECTIVE_POLICY_VERSION = "slip-v3"
MAX_OFFICIAL_LEGS = 2
MAX_PARLAY_UNITS = 1


def slip_rating(yes: int, no: int, roster_size: int) -> tuple[int, int] | None:
    if roster_size < 2 or min(yes, no) < 0 or yes + no > roster_size:
        raise ValueError("Invalid slip review counts or eligible roster.")
    if yes < 2 or yes <= no:
        return None
    units = min(yes - 1, 3)
    return units + 2, units


def tail_rating(tails: int, roster_size: int, legs: int) -> tuple[int, int] | None:
    """Tails include the author's confirmation; one more capper makes 2u, two make 3u, parlays stay 1u."""
    if roster_size < 2 or not 0 <= tails <= roster_size or legs < 1:
        raise ValueError("Invalid tail count, eligible roster, or leg count.")
    if tails < 2 or legs > MAX_OFFICIAL_LEGS:
        return None
    units = MAX_PARLAY_UNITS if legs >= 2 else min(tails, 3)
    return units + 2, units


def ballot_rating(yes: int, no: int, roster_size: int) -> tuple[int, int] | None:
    if roster_size not in {3, 4, 5}:
        raise ValueError("Official ballots require a verified roster of 3-5 cappers.")
    if min(yes, no) < 0 or yes + no > roster_size:
        raise ValueError("Vote counts exceed the ballot's eligible roster.")
    if yes <= roster_size // 2:
        return None
    units = yes if roster_size == 3 else yes - roster_size + 3
    return units + 2, units


def infer_vote(text: str) -> str | None:
    """Recognize explicit statements only; confirmation supplies the final authority."""
    text = re.sub(r"https://(?:www\.)?discord(?:app)?\.com/channels/\d+/\d+/\d+", "", text)
    text = re.sub(r"<[@#][!&]?\d+>", "", text).strip().casefold()
    text = text.replace("\u2019", "'")
    text = re.sub(r"[.!]+$", "", text).strip()
    patterns = {
        "yes": r"(?:yes|agreed|agree|i agree|i'm good with that|im good with that|i am good with that|"
               r"i like (?:that|it)|(?:i would like|i'?m on|i am on) "
               r"(?:(?:that|this|it)|(?:the )?(?:over|under)\s*\d+(?:\.\d+)?|[ou]\d+(?:\.\d+)?|"
               r".+ (?:ml|moneyline|[+-]\d+(?:\.\d+)?)))",
        "no": r"(?:no|disagree|i disagree|i'?m not good(?: with that)?|i am not good(?: with that)?|i don'?t like (?:that|it))",
        "pass": r"(?:pass|i pass|i'?ll pass|i will pass|i'?m passing|i am passing)",
    }
    return next((vote for vote, pattern in patterns.items() if re.fullmatch(pattern, text)), None)


def statement_matches_ballot(text: str, question: str) -> bool:
    text = re.sub(r"https://(?:www\.)?discord(?:app)?\.com/channels/\d+/\d+/\d+", "", text)
    match = re.match(r"^(?:i would like|i'?m on|i am on)\s+(.+)", text.strip().casefold().replace("\u2019", "'"))
    if match is None or match[1].rstrip(".! ") in {"that", "this", "it"}:
        return True

    def tokens(value: str) -> set[str]:
        value = re.sub(r"\bo(?=\d)", "over ", value.casefold())
        value = re.sub(r"\bu(?=\d)", "under ", value)
        return set(re.findall(r"[a-z]+|\d+(?:\.\d+)?", value)) - {"the"}

    return tokens(match[1]) <= tokens(question)


def approval_text(approval: dict | None, units: float) -> str | None:
    if not approval:
        return None
    if approval.get("policy_version") == TAIL_POLICY_VERSION:
        tails, size = approval["counts"]["yes"], approval["roster_size"]
        unanimity = " | Every capper tailed" if tails == size else ""
        return (
            f"{tails} of {size} cappers tailed (author included) | {size - tails} did not tail"
            f" | Official stake: {float(units):g}u{unanimity}"
        )
    if approval.get("policy_version") == SLIP_POLICY_VERSION:
        counts = approval["counts"]
        missing = approval["roster_size"] - sum(counts.values())
        unanimity = (
            " | Unanimous team approval" if counts["yes"] == approval["roster_size"] else
            " | Unanimous among respondents" if counts["no"] == counts["pass"] == 0 else ""
        )
        return (
            f"{counts['yes']} supported | {counts['no']} opposed | {counts['pass']} passed"
            f" | {missing} did not respond | Official stake: {float(units):g}u{unanimity}"
        )
    return (
        f"Team approval: {approval['yes']} of {approval['roster_size']} cappers"
        f" | Official stake: {float(units):g}u"
    )


class ChatVoteStore:
    def requests(self, ballot_id: int) -> list[dict]:
        return supabase_service.select(
            "capper_chat_votes", "*", {"ballot_message_id": str(ballot_id)},
        ).data or []

    def get(self, source_id: str) -> dict:
        rows = supabase_service.select("capper_chat_votes", "*", {"source_message_id": source_id}).data or []
        if not rows:
            raise ValueError("This vote verification request no longer exists.")
        return rows[0]

    def remember(self, payload: dict) -> None:
        supabase_service._execute(lambda: supabase_service._ensure_client().table("capper_chat_votes").upsert(
            payload, on_conflict="ballot_message_id,voter_id", ignore_duplicates=True,
        ).execute())

    def update(self, source_id: str, **values) -> None:
        result = supabase_service.update("capper_chat_votes", values, {"source_message_id": source_id})
        if not result.data:
            raise RuntimeError("Chat vote verification state was not saved.")

    def approve(self, source_id: str, actor_id: str, reject: bool) -> str:
        result = supabase_service._execute(lambda: supabase_service._ensure_client().rpc(
            "verify_capper_chat_vote",
            {"p_source_id": source_id, "p_actor_id": actor_id, "p_reject": reject},
        ).execute())
        if result.data not in {"confirmed", "rejected", "awaiting-second-capper"}:
            raise RuntimeError("The database returned an unknown vote verification state.")
        return result.data
