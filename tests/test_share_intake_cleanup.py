import asyncio
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, create_autospec

import discord
import pytest

import src.share_intake_cleanup as cleanup


def snowflake(when):
    return str(((int(datetime.fromisoformat(when.replace("Z", "+00:00")).timestamp() * 1000)
                 - 1420070400000) << 22) + 1)


def entry(message_id, submitted="2024-01-02T03:00:00Z", state="created", kind="official",
          target="100", play_id=None, prompt_id=None):
    return dict(message_id=str(message_id), thread_id="50", submitted_at=submitted,
                state=state, dispatch_state="done", kind=kind, target_thread_id=target,
                play_id=play_id, prompt_id=prompt_id, source_kind="share")


def play(play_id=1, created="2024-01-02T03:00:00Z", status="win", scope="official",
         message_id=None, free_thread=None, ballot="100"):
    if message_id is None:
        message_id = snowflake("2024-01-02T03:00:00Z")
    return dict(id=play_id, created_at=created, status=status, settled_at="2024-01-03T03:00:00Z", tracking_scope=scope,
                message_id=message_id, free_play_thread_id=free_thread, ballot_message_id=ballot)


class Query:
    def __init__(self, db, table):
        self.db, self.table, self.filters = db, table, []
        self.payload = None

    def select(self, columns):
        return self

    def eq(self, column, value):
        self.filters.append(("eq", column, value))
        return self

    def is_(self, column, value):
        assert value == "null"
        self.filters.append(("eq", column, None))
        return self

    def update(self, payload):
        self.payload = payload
        return self

    def order(self, column):
        self.order_by = column
        return self

    def range(self, start, end):
        self.start, self.end = start, end
        return self

    def execute(self):
        if self.payload is None:
            self.db.queries.append((self.table, self.filters, self.start, self.end))
        elif self.db.update_failure:
            raise RuntimeError("update failed")
        if self.db.failure == self.table:
            raise RuntimeError("database unavailable")
        rows = self.db.tables[self.table]
        for op, column, value in self.filters:
            assert op == "eq"
            rows = [r for r in rows if r.get(column) == value]
        if self.payload is not None:
            for row in rows:
                row.update(self.payload)
            return SimpleNamespace(data=[r.copy() for r in rows])
        return SimpleNamespace(data=[r.copy() for r in sorted(rows, key=lambda r: r[self.order_by])[
            self.start:self.end + 1
        ]])


class Store:
    def __init__(self, entries, plays):
        self.tables = {"capper_share_entries": entries, "plays": plays}
        self.queries = []
        self.failure = None
        self.update_failure = False

    def _ensure_client(self):
        return self

    def table(self, name):
        return Query(self, name)

    def _execute(self, operation):
        return operation()

def setup(monkeypatch, entries, plays):
    store = Store(entries, plays)
    monkeypatch.setattr(cleanup, "supabase_service", store)
    message = create_autospec(discord.PartialMessage, instance=True)
    channel = Mock(id=50)
    channel.get_partial_message.return_value = message
    bot = Mock()
    bot.get_channel.return_value = channel
    bot.fetch_channel = AsyncMock(return_value=channel)
    alert = AsyncMock()
    return store, bot, channel, message, alert


def run(bot, alert):
    return asyncio.run(cleanup.cleanup_ready_days(bot, alert))


def test_cleanup_never_deletes_direct_ballot_sources(monkeypatch):
    ballot = entry(1, state="cancelled", kind=None, target=None)
    ballot["source_kind"] = "ballot"
    _, bot, channel, message, alert = setup(monkeypatch, [ballot], [])

    assert run(bot, alert) == 0
    message.delete.assert_not_awaited()


def test_day_gate_includes_all_official_and_free_plays_and_unconfirmed(monkeypatch):
    rows = [entry(1), entry(2, state="awaiting", kind=None, target=None),
            entry(3, submitted="2024-01-03T03:00:00Z", state="cancelled", kind=None, target=None)]
    plays = [play(), play(2, status="open", scope="capper", ballot="101",
                          free_thread=snowflake("2024-01-02T03:00:00Z"))]
    store, bot, channel, message, alert = setup(monkeypatch, rows, plays)
    assert run(bot, alert) == 1
    assert rows[2]["state"] == "cleaned"
    assert rows[0]["state"] == "created"
    rows[1]["state"] = "cancelled"
    assert run(bot, alert) == 0
    plays[1]["status"] = "void"
    assert run(bot, alert) == 2
    assert [r["state"] for r in rows] == ["cleaned"] * 3
    assert message.delete.await_count == 3
    alert.assert_not_awaited()


def test_today_and_eastern_boundary_and_late_link(monkeypatch):
    now = cleanup.datetime.now(cleanup.timezone.utc).astimezone(cleanup.EASTERN)
    rows = [
        entry(1, submitted=now.isoformat(), state="cancelled"),
        entry(2, submitted="2024-01-02T04:59:59Z", target="100"),
        entry(3, submitted="2024-01-02T05:00:00Z", state="cancelled"),
    ]
    # The linked play was created on the next Eastern date, and must still settle.
    plays = [play(created="2024-01-02T05:00:00Z", status="open",
                  message_id=snowflake("2024-01-02T05:00:00Z"))]
    store, bot, channel, message, alert = setup(monkeypatch, rows, plays)
    assert run(bot, alert) == 0
    plays[0]["status"] = "loss"
    assert run(bot, alert) == 2
    assert rows[0]["state"] == "cancelled"
    assert rows[1]["state"] == rows[2]["state"] == "cleaned"


def test_snowflake_day_uses_eastern_midnights_and_dst():
    assert cleanup._publication_day(play(message_id=snowflake("2024-03-10T04:59:59Z"))) == date(2024, 3, 9)
    assert cleanup._publication_day(play(message_id=snowflake("2024-03-10T05:00:00Z"))) == date(2024, 3, 10)
    assert cleanup._publication_day(play(message_id=snowflake("2024-03-11T03:59:59Z"))) == date(2024, 3, 10)
    assert cleanup._publication_day(play(message_id=snowflake("2024-03-11T04:00:00Z"))) == date(2024, 3, 11)


def test_missing_link_unknown_states_and_database_error_surface(monkeypatch):
    rows = [entry(1)]
    store, bot, channel, message, alert = setup(monkeypatch, rows, [])
    assert run(bot, alert) == 0
    message.delete.assert_not_awaited()
    rows[0]["state"] = "unexpected"
    with pytest.raises(RuntimeError, match="Unknown intake state"):
        run(bot, alert)
    rows[0]["state"] = "created"
    store.failure = "capper_share_entries"
    with pytest.raises(RuntimeError, match="database unavailable"):
        run(bot, alert)
    assert alert.await_count == 2


def test_unknown_date_blocks_everything(monkeypatch):
    rows = [entry(1, state="cancelled"), entry(2, submitted="2024-01-02T03:00:00", state="cancelled")]
    store, bot, channel, message, alert = setup(monkeypatch, rows, [])
    with pytest.raises(ValueError, match="timezone"):
        run(bot, alert)
    message.delete.assert_not_awaited()
    alert.assert_awaited_once()


def test_discord_and_update_failure_are_reported_and_retryable(monkeypatch):
    rows = [entry(1, state="cancelled")]
    store, bot, channel, message, alert = setup(monkeypatch, rows, [])
    message.delete.side_effect = RuntimeError("no permissions")
    with pytest.raises(RuntimeError, match="no permissions"):
        run(bot, alert)
    assert rows[0]["state"] == "cancelled"
    message.delete.side_effect = None
    store.update_failure = True
    with pytest.raises(RuntimeError, match="update failed"):
        run(bot, alert)
    assert rows[0]["state"] == "cancelled"
    store.update_failure = False
    response = Mock(status=404, reason="Not Found")
    message.delete.side_effect = discord.NotFound(response, {"code": 10008, "message": "Unknown Message"})
    assert run(bot, alert) == 0
    assert rows[0]["state"] == "cleaned"
    assert rows[0]["kind"] is rows[0]["target_thread_id"] is None


def test_unknown_channel_is_not_unknown_message(monkeypatch):
    rows = [entry(1, state="cancelled")]
    store, bot, channel, message, alert = setup(monkeypatch, rows, [])
    response = Mock(status=404, reason="Not Found")
    message.delete.side_effect = discord.NotFound(response, {"code": 10003, "message": "Unknown Channel"})
    with pytest.raises(RuntimeError):
        run(bot, alert)
    assert rows[0]["state"] == "cancelled"


def test_pagination_finds_later_unsettled_play_and_unconfirmed_entry(monkeypatch):
    rows = [entry(i, state="cancelled") for i in range(1, 101)]
    rows.append(entry(999, state="awaiting"))
    plays = [play(i) for i in range(1, 101)]
    plays.append(play(101, status="open"))
    store, bot, channel, message, alert = setup(monkeypatch, rows, plays)
    assert run(bot, alert) == 0
    rows[-1]["state"] = "cancelled"
    assert run(bot, alert) == 0
    message.delete.assert_not_awaited()
    assert any(table == "plays" and start == 100 for table, _, start, _ in store.queries)


@pytest.mark.parametrize("dispatch_state", ["pending", "sending", None, "unexpected"])
def test_created_requires_completed_dispatch(monkeypatch, dispatch_state):
    rows = [entry(1), entry(2, state="cancelled")]
    rows[0]["dispatch_state"] = dispatch_state
    store, bot, channel, message, alert = setup(monkeypatch, rows, [play()])
    assert run(bot, alert) == 0
    message.delete.assert_not_awaited()
    rows[0]["dispatch_state"] = "done"
    assert run(bot, alert) == 2


def test_free_play_target_and_archived_thread_lookup(monkeypatch):
    rows = [entry(1, kind="free", target="200", play_id=1)]
    plays = [play(scope="capper", free_thread=snowflake("2024-01-02T03:00:00Z"), status="partial")]
    store, bot, channel, message, alert = setup(monkeypatch, rows, plays)
    bot.get_channel.return_value = None
    assert run(bot, alert) == 1
    bot.fetch_channel.assert_awaited_once_with(50)
    channel.get_partial_message.assert_called_once_with(1)
    assert rows[0]["kind"] == "free"
    assert rows[0]["target_thread_id"] == "200"


def test_failure_for_one_day_does_not_prevent_other_day(monkeypatch):
    rows = [entry(1, target="100"), entry(2, submitted="2024-01-03T03:00:00Z", state="cancelled")]
    store, bot, channel, message, alert = setup(monkeypatch, rows, [])
    assert run(bot, alert) == 1
    assert rows[0]["state"] == "created"
    assert rows[1]["state"] == "cleaned"
    message.delete.assert_awaited_once()


def test_official_links_ballot_not_publication_and_free_links_play_id(monkeypatch):
    rows = [entry(1, target="321"), entry(2, kind="free", target="999", play_id=42)]
    plays = [
        play(ballot="321", message_id=snowflake("2024-01-02T03:00:00Z")),
        play(42, scope="capper", ballot=None, free_thread=snowflake("2024-01-02T03:01:00Z")),
    ]
    store, bot, channel, message, alert = setup(monkeypatch, rows, plays)
    assert run(bot, alert) == 2
    assert ("plays", [("eq", "ballot_message_id", "321")], 0, 99) in store.queries
    assert ("plays", [("eq", "id", 42)], 0, 99) in store.queries


@pytest.mark.parametrize("play_id", [0, "42"])
def test_free_without_valid_play_id_blocks(monkeypatch, play_id):
    rows = [entry(1, kind="free", play_id=play_id)]
    store, bot, channel, message, alert = setup(monkeypatch, rows, [play(scope="capper")])
    with pytest.raises(RuntimeError, match="no verifiable target"):
        run(bot, alert)
    message.delete.assert_not_awaited()


def test_unconfirmed_free_play_waits_without_alerting(monkeypatch):
    rows = [entry(1, kind="free", play_id=None)]
    _, bot, _, message, alert = setup(monkeypatch, rows, [])
    assert run(bot, alert) == 0
    message.delete.assert_not_awaited()
    alert.assert_not_awaited()


def test_result_without_settlement_timestamp_remains_protected(monkeypatch):
    rows = [entry(1)]
    record = play()
    record["settled_at"] = None
    _, bot, _, message, alert = setup(monkeypatch, rows, [record])
    assert run(bot, alert) == 0
    message.delete.assert_not_awaited()
    alert.assert_not_awaited()


def test_publication_date_not_created_date_and_free_thread_takes_priority(monkeypatch):
    rows = [entry(1, state="cancelled")]
    plays = [play(status="open", created="2023-12-01T00:00:00Z",
                  message_id=snowflake("2024-01-02T03:00:00Z"))]
    store, bot, channel, message, alert = setup(monkeypatch, rows, plays)
    assert run(bot, alert) == 0
    plays[0].update(tracking_scope="capper", ballot=None,
                    free_play_thread_id=snowflake("2024-01-03T03:00:00Z"))
    assert run(bot, alert) == 1


@pytest.mark.parametrize("invalid", [None, "", "not-an-id", "-1", str(2**64), snowflake("2099-01-01T00:00:00Z")])
def test_unknown_publication_blocks_and_alerts(monkeypatch, invalid):
    rows = [entry(1, state="cancelled")]
    plays = [play()]
    plays[0]["message_id"] = invalid
    store, bot, channel, message, alert = setup(monkeypatch, rows, plays)
    with pytest.raises(RuntimeError, match="publication snowflake"):
        run(bot, alert)
    message.delete.assert_not_awaited()
    alert.assert_awaited_once()


def test_rechecks_after_channel_resolution_for_new_intake_and_regrade(monkeypatch):
    rows = [entry(1)]
    plays = [play()]
    store, bot, channel, message, alert = setup(monkeypatch, rows, plays)

    def add_unconfirmed(_):
        rows.append(entry(2, state="awaiting"))
        return channel

    bot.get_channel.side_effect = add_unconfirmed
    assert run(bot, alert) == 0
    message.delete.assert_not_awaited()
    rows.pop()

    def regrade(_):
        plays[0]["status"] = "regraded"
        return channel

    bot.get_channel.side_effect = regrade
    assert run(bot, alert) == 0
    message.delete.assert_not_awaited()


def test_rechecks_between_deletions(monkeypatch):
    rows = [entry(1, state="cancelled"), entry(2, state="cancelled")]
    plays = [play()]
    store, bot, channel, message, alert = setup(monkeypatch, rows, plays)

    async def delete(**_):
        plays[0]["status"] = "open"

    message.delete.side_effect = delete
    assert run(bot, alert) == 1
    assert [row["state"] for row in rows] == ["cleaned", "cancelled"]


def test_recheck_detects_new_play_or_database_failure(monkeypatch):
    rows = [entry(1, state="cancelled")]
    plays = []
    store, bot, channel, message, alert = setup(monkeypatch, rows, plays)

    def new_play(_):
        plays.append(play(status="open"))
        return channel

    bot.get_channel.side_effect = new_play
    assert run(bot, alert) == 0
    message.delete.assert_not_awaited()
    plays.clear()

    def database_failure(_):
        store.failure = "plays"
        return channel

    bot.get_channel.side_effect = database_failure
    with pytest.raises(RuntimeError, match="database unavailable"):
        run(bot, alert)
    message.delete.assert_not_awaited()


def test_dispatch_change_during_delete_surfaces_failed_update(monkeypatch):
    rows = [entry(1)]
    store, bot, channel, message, alert = setup(monkeypatch, rows, [play()])

    async def delete(**_):
        rows[0]["dispatch_state"] = "sending"

    message.delete.side_effect = delete
    with pytest.raises(RuntimeError, match="Could not mark"):
        run(bot, alert)
    assert rows[0]["state"] == "created"


def test_official_ballot_fallback_free_play_must_settle(monkeypatch):
    rows = [entry(1, target="321")]
    plays = [play(scope="capper", ballot="321", status="open")]
    store, bot, channel, message, alert = setup(monkeypatch, rows, plays)
    assert run(bot, alert) == 0
    message.delete.assert_not_awaited()
    plays[0]["status"] = "win"
    assert run(bot, alert) == 1
    assert rows[0]["state"] == "cleaned"


def test_prompt_deleted_after_original_before_marking_cleaned(monkeypatch):
    rows = [entry(1, state="cancelled", prompt_id="2")]
    store, bot, channel, original, alert = setup(monkeypatch, rows, [])
    prompt = Mock(delete=AsyncMock())
    channel.get_partial_message.side_effect = lambda value: {1: original, 2: prompt}[value]
    order = []

    async def delete_original(**kwargs):
        order.append(("original", rows[0]["state"]))

    async def delete_prompt(**kwargs):
        order.append(("prompt", rows[0]["state"]))

    original.delete.side_effect = delete_original
    prompt.delete.side_effect = delete_prompt
    assert run(bot, alert) == 1
    assert order == [("original", "cancelled"), ("prompt", "cancelled")]
    assert rows[0]["state"] == "cleaned"


def test_prompt_failure_alerts_and_retry_handles_already_missing(monkeypatch):
    rows = [entry(1, state="cancelled", prompt_id="2")]
    store, bot, channel, original, alert = setup(monkeypatch, rows, [])
    prompt = Mock(delete=AsyncMock(side_effect=RuntimeError("prompt forbidden")))
    channel.get_partial_message.side_effect = lambda value: {1: original, 2: prompt}[value]
    with pytest.raises(RuntimeError, match="prompt forbidden"):
        run(bot, alert)
    assert rows[0]["state"] == "cancelled"
    alert.assert_awaited_once()

    response = Mock(status=404, reason="Not Found")
    missing = discord.NotFound(response, {"code": 10008, "message": "Unknown Message"})
    original.delete.side_effect = missing
    prompt.delete.side_effect = missing
    assert run(bot, alert) == 0
    assert rows[0]["state"] == "cleaned"


def test_prompt_unknown_channel_is_reported(monkeypatch):
    rows = [entry(1, state="cancelled", prompt_id="2")]
    store, bot, channel, original, alert = setup(monkeypatch, rows, [])
    response = Mock(status=404, reason="Not Found")
    prompt = Mock(delete=AsyncMock(side_effect=discord.NotFound(
        response, {"code": 10003, "message": "Unknown Channel"},
    )))
    channel.get_partial_message.side_effect = lambda value: {1: original, 2: prompt}[value]
    with pytest.raises(RuntimeError):
        run(bot, alert)
    assert rows[0]["state"] == "cancelled"
    alert.assert_awaited_once()


@pytest.mark.parametrize("invalid", ["", "abc", "-1", "0", "1"])
def test_invalid_prompt_blocks_original_deletion(monkeypatch, invalid):
    rows = [entry(1, state="cancelled", prompt_id=invalid)]
    store, bot, channel, original, alert = setup(monkeypatch, rows, [])
    with pytest.raises(RuntimeError, match="invalid prompt"):
        run(bot, alert)
    original.delete.assert_not_awaited()
    assert rows[0]["state"] == "cancelled"


def test_recheck_before_prompt_and_prompt_change_guard(monkeypatch):
    rows = [entry(1, prompt_id="2")]
    plays = [play()]
    store, bot, channel, original, alert = setup(monkeypatch, rows, plays)
    prompt = Mock(delete=AsyncMock())
    channel.get_partial_message.side_effect = lambda value: {1: original, 2: prompt}[value]

    async def regrade(**kwargs):
        plays[0]["status"] = "open"

    original.delete.side_effect = regrade
    assert run(bot, alert) == 1
    prompt.delete.assert_not_awaited()
    assert rows[0]["state"] == "created"

    plays[0]["status"] = "win"

    async def change_prompt(**kwargs):
        rows[0]["prompt_id"] = "3"

    original.delete.side_effect = change_prompt
    with pytest.raises(RuntimeError, match="prompt changed"):
        run(bot, alert)
    prompt.delete.assert_not_awaited()
    assert rows[0]["state"] == "created"


@pytest.mark.parametrize("initial", [None, "2"])
def test_prompt_changed_during_deletion_prevents_cleaned_marker(monkeypatch, initial):
    rows = [entry(1, state="cancelled", prompt_id=initial)]
    store, bot, channel, original, alert = setup(monkeypatch, rows, [])
    prompt = Mock(delete=AsyncMock())
    channel.get_partial_message.side_effect = lambda value: {1: original, 2: prompt}[value]

    async def change_prompt(**kwargs):
        rows[0]["prompt_id"] = "3"

    (original if initial is None else prompt).delete.side_effect = change_prompt
    with pytest.raises(RuntimeError, match="Could not mark"):
        run(bot, alert)
    assert rows[0]["state"] == "cancelled"
