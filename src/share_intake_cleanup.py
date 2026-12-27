"""Settlement-gated cleanup for the shared-slip coordinator.

Call ``await cleanup_ready_days(bot, staff_alert)`` from the coordinator's
own scheduler (not in testing mode). ``staff_alert`` is async and takes a
key and a message. State is rechecked immediately before each deletion, but
the database and Discord do not share a transaction: concurrent creation,
publication, regrades, intake changes or other cleanup workers can still race
the check. Absolute safety requires coordinator/database synchronization.

``message_id`` must uniquely identify an intake row. A created row must
retain its kind and linkage after cleaning. Official plays link by private
ballot thread ID (``plays.ballot_message_id``); Free Plays link by saved
``play_id``. A cleaned cancelled row retains no kind or linkage: cleaning
clears these fields. Created rows require ``dispatch_state == "done"``.
Play publication dates come from Discord snowflakes, not database creation.
Capper plays without a free thread or ballot are treated as personal, unless
the configured capper and free channels are the same. An unverifiable
publication date for any relevant play blocks cleanup, even for other days.
The selection prompt, when present, is a message in the intake thread.
The Supabase API must allow pages of at least 100 rows and return updated rows.
"""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import discord

from src.config import CAPPER_CHANNEL_ID, FREE_PLAYS_CHANNEL_ID
from src.datetime_utils import parse_iso_datetime
from src.services.supabase_service import supabase_service

logger = logging.getLogger("official_play_bot")
EASTERN = ZoneInfo("America/New_York")
SETTLED = frozenset({"win", "loss", "void", "partial"})
ENTRY_COLUMNS = "message_id,thread_id,submitted_at,state,dispatch_state,target_thread_id,kind,play_id,prompt_id"
PLAY_COLUMNS = "id,status,settled_at,tracking_scope,message_id,free_play_thread_id,ballot_message_id"
PAGE_SIZE = 100


def _pages(table, columns, order, filters):
    rows = []
    offset = 0
    while True:
        def fetch():
            query = supabase_service._ensure_client().table(table).select(columns)
            for method, column, value in filters:
                query = getattr(query, method)(column, value)
            return query.order(order).range(offset, offset + PAGE_SIZE - 1).execute()

        data = supabase_service._execute(fetch).data
        if not isinstance(data, list):
            raise RuntimeError(f"Could not verify {table} rows.")
        rows.extend(data)
        if len(data) < PAGE_SIZE:
            return rows
        offset += len(data)


def _day(value):
    parsed = parse_iso_datetime(value)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("A timestamp has no timezone.")
    return parsed.astimezone(EASTERN).date()


def _entries():
    return _pages("capper_share_entries", ENTRY_COLUMNS, "message_id", [("eq", "source_kind", "share")])


def _publication_day(play):
    value = play.get("free_play_thread_id")
    if value is None:
        value = play.get("message_id")
    if not isinstance(value, str) or not value.isascii() or not value.isdigit():
        raise ValueError(f"Play {play.get('id')} has no verifiable publication snowflake.")
    snowflake = int(value)
    if not 0 < snowflake < 2**64:
        raise ValueError(f"Play {play.get('id')} has an invalid publication snowflake.")
    published = discord.utils.snowflake_time(snowflake)
    if published > datetime.now(timezone.utc):
        raise ValueError(f"Play {play.get('id')} has a future publication snowflake.")
    return published.astimezone(EASTERN).date()


def _linked_plays(entry):
    if entry["kind"] == "official":
        column, value = "ballot_message_id", entry["target_thread_id"]
    else:
        column, value = "id", entry["play_id"]
    return _pages("plays", PLAY_COLUMNS, "id", [("eq", column, value)])


def _settled(play):
    if play.get("status") not in SETTLED or not play.get("settled_at"):
        return False
    _day(play["settled_at"])
    return True


def _relevant(play):
    scope = play.get("tracking_scope")
    if scope == "official":
        return True
    if scope == "capper":
        # A legacy shared capper/free channel cannot distinguish personal posts.
        return bool(play.get("free_play_thread_id") or play.get("ballot_message_id")
                    or CAPPER_CHANNEL_ID == FREE_PLAYS_CHANNEL_ID)
    if scope == "test":
        return False
    raise ValueError(f"Unknown play tracking scope: {scope!r}")


def _check_day(day, entries):
    for entry in entries:
        state = entry.get("state")
        if state in {"awaiting", "prompting", "ready", "sending"}:
            return False
        if state not in {"created", "cancelled", "cleaned"}:
            raise ValueError(f"Unknown intake state: {state!r}")
        if state == "created" and entry.get("dispatch_state") != "done":
            return False
        kind, target, play_id = entry.get("kind"), entry.get("target_thread_id"), entry.get("play_id")
        if state == "cancelled":
            continue
        if state == "cleaned" and kind is None and target is None and play_id is None:
            continue
        if kind == "free" and play_id is None:
            return False
        if (
            kind not in {"official", "free"}
            or kind == "official" and (not isinstance(target, str) or not target.isascii() or not target.isdigit())
            or kind == "free" and (not isinstance(play_id, int) or isinstance(play_id, bool) or play_id <= 0)
        ):
            raise ValueError(f"Intake {entry.get('message_id')} has no verifiable target.")
        linked = _linked_plays(entry)
        expected = {"official", "capper"} if kind == "official" else {"capper"}
        if not linked:
            return False
        if len(linked) != 1 or linked[0].get("tracking_scope") not in expected:
            raise ValueError(f"Intake {entry.get('message_id')} has no unique linked {kind} play.")
        if not _settled(linked[0]):
            return False
    ready = True
    for play in _pages("plays", PLAY_COLUMNS, "id", []):
        if _relevant(play) and _publication_day(play) == day and not _settled(play):
            ready = False
    return ready


def _recheck(day, original):
    rows = _entries()
    days = defaultdict(list)
    for row in rows:
        days[_day(row["submitted_at"])].append(row)
    matches = [row for row in days[day] if row.get("message_id") == original["message_id"]]
    if len(matches) != 1:
        raise RuntimeError(f"Intake {original['message_id']} is missing or not unique.")
    current = matches[0]
    if current.get("thread_id") != original.get("thread_id"):
        raise RuntimeError(f"Intake {original['message_id']} moved threads.")
    if current.get("state") == "cleaned":
        return None
    if not _check_day(day, days[day]):
        return None
    return current


def _mark_cleaned(entry):
    payload = {"state": "cleaned"}
    match = {"message_id": entry["message_id"], "thread_id": entry["thread_id"], "state": entry["state"]}
    if entry["state"] == "cancelled":
        payload.update(kind=None, target_thread_id=None, play_id=None)
    else:
        match.update(dispatch_state="done", kind=entry["kind"])
        if entry["kind"] == "official":
            match["target_thread_id"] = entry["target_thread_id"]
        else:
            match["play_id"] = entry["play_id"]
    def update():
        query = supabase_service._ensure_client().table("capper_share_entries").update(payload)
        for key, value in match.items():
            query = query.eq(key, value)
        prompt = entry.get("prompt_id")
        query = query.is_("prompt_id", "null") if prompt is None else query.eq("prompt_id", prompt)
        return query.execute()

    result = supabase_service._execute(update)
    if not isinstance(result.data, list) or len(result.data) != 1:
        raise RuntimeError(f"Could not mark intake {entry['message_id']} cleaned; reconcile it.")


async def cleanup_ready_days(bot, staff_alert):
    """Delete eligible intake messages and return the number of originals newly deleted.

    Failures are reported to staff and raised; unsuccessful rows remain
    retryable. Discord's unknown-message response is treated as already gone.
    """
    errors = []

    async def report(context, exc):
        logger.error("share_intake_cleanup_failed %s: %s", context, exc, exc_info=exc)
        errors.append(f"{context}: {exc}")
        await staff_alert("share_intake_cleanup", f"Shared-slip cleanup failed ({context}): {str(exc)[:1200]}")

    try:
        rows = await asyncio.to_thread(_entries)
        days = defaultdict(list)
        for row in rows:
            days[_day(row["submitted_at"])].append(row)
    except Exception as exc:
        await report("reading intake", exc)
        raise

    today = datetime.now(timezone.utc).astimezone(EASTERN).date()
    deleted = 0
    for day, entries in sorted(days.items()):
        if day >= today or all(row.get("state") == "cleaned" for row in entries):
            continue
        try:
            if not await asyncio.to_thread(_check_day, day, entries):
                continue
        except Exception as exc:
            await report(str(day), exc)
            continue
        for entry in entries:
            if entry["state"] == "cleaned":
                continue
            try:
                thread_id, message_id = int(entry["thread_id"]), int(entry["message_id"])
                if thread_id <= 0 or message_id <= 0:
                    raise ValueError("Invalid Discord IDs.")
                channel = bot.get_channel(thread_id) or await bot.fetch_channel(thread_id)
                if channel is None or channel.id != thread_id:
                    raise RuntimeError(f"Could not resolve intake thread {thread_id}.")
                current = await asyncio.to_thread(_recheck, day, entry)
                if current is None:
                    continue
                prompt = current.get("prompt_id")
                if prompt is not None and (
                    not isinstance(prompt, str) or not prompt.isascii() or not prompt.isdigit()
                    or int(prompt) <= 0 or int(prompt) == message_id
                ):
                    raise ValueError(f"Intake {message_id} has an invalid prompt ID.")
                if await _delete_message(channel, message_id):
                    deleted += 1
                if prompt is not None:
                    refreshed = await asyncio.to_thread(_recheck, day, current)
                    if refreshed is None:
                        continue
                    if refreshed.get("prompt_id") != prompt:
                        raise RuntimeError(f"Intake {message_id} prompt changed; reconcile it.")
                    current = refreshed
                    await _delete_message(channel, int(prompt))
                await asyncio.to_thread(_mark_cleaned, current)
            except Exception as exc:
                await report(f"intake {entry.get('message_id')}", exc)
    if errors:
        raise RuntimeError("Shared-slip cleanup failed: " + "; ".join(errors))
    return deleted


async def _delete_message(channel, message_id):
    try:
        await channel.get_partial_message(message_id).delete(
            reason="Shared-slip intake day ended and all plays settled"
        )
    except discord.NotFound as exc:
        if exc.code != 10008:
            raise
        return False
    return True
