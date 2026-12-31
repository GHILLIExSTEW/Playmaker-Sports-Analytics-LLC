import asyncio
from copy import deepcopy
from types import SimpleNamespace

import src.research_memory as module
from src.services.research_memory_service import ResearchMemoryService
from tests.test_research_chat import CAPPER, OWNER_ROLE, THREAD, cog, desk_result, message
from tests.test_research_rules import interaction


class Database:
    def __init__(self):
        self.row = None

    def select(self, table, filters):
        match = self.row and all(self.row.get(key) == value for key, value in filters.items())
        return SimpleNamespace(data=[deepcopy(self.row)] if match else [])

    def insert(self, table, payload):
        self.row = {"version": 0, "memories": [], "suggestions": [], **payload}
        return SimpleNamespace(data=[deepcopy(self.row)])

    def update(self, table, payload, match):
        if self.row and all(self.row.get(key) == value for key, value in match.items()):
            self.row.update(deepcopy(payload))
            return SimpleNamespace(data=[deepcopy(self.row)])
        return SimpleNamespace(data=[])


def setup(monkeypatch):
    monkeypatch.setattr(module, "GUILD_ID", 123)
    chat, http, alert = cog(monkeypatch)
    service = ResearchMemoryService(Database())
    chat.memory = service
    return chat, module.ResearchMemory(chat, service), service, http, alert


def command(group, name, who, *args):
    asyncio.run(getattr(module.ResearchMemory, name).callback(group, who, *args))
    return who.followup.send.await_args


def test_suggestions_require_opt_in_and_explicit_approval(monkeypatch):
    chat, group, service, http, _ = setup(monkeypatch)
    result = desk_result(memory_suggestion="Prefers hockey research.", memories_applied=0)
    http.post.return_value.json.return_value = result
    asyncio.run(chat.on_message(message("I prefer hockey.")))
    assert service.get(THREAD, CAPPER) is None
    assert "suggest_memory" not in http.post.await_args.kwargs["json"]

    command(group, "enable", interaction())
    msg = message("I prefer hockey.")
    asyncio.run(chat.on_message(msg))
    row = service.get(THREAD, CAPPER)
    assert row["memories"] == []
    assert row["suggestions"][0]["content"] == "Prefers hockey research."
    assert "memory suggestion" in msg.reply.await_args.kwargs["content"]

    identifier = row["suggestions"][0]["id"]
    command(group, "approve", interaction(), identifier)
    http.post.return_value.json.return_value = desk_result(memory_suggestion="", memories_applied=1)
    asyncio.run(chat.on_message(message()))
    assert http.post.await_args.kwargs["json"]["memories"] == ["Prefers hockey research."]
    assert service.get(THREAD, CAPPER)["suggestions"] == []


def test_controls_and_owner_isolation(monkeypatch):
    chat, group, service, http, _ = setup(monkeypatch)
    command(group, "enable", interaction())
    service.propose(service.get(THREAD, CAPPER), "Prefers hockey.")
    identifier = service.get(THREAD, CAPPER)["suggestions"][0]["id"]
    response = command(group, "approve", interaction(user_id=43), identifier)
    assert "Only the thread owner" in response.args[0]
    command(group, "edit", interaction(), identifier, "Prefers basketball.")
    command(group, "approve", interaction(), identifier)
    assert service.get(THREAD, CAPPER)["memories"][0]["content"] == "Prefers basketball."

    asyncio.run(chat.on_message(message(author_id=43, roles=[OWNER_ROLE])))
    assert "memories" not in http.post.await_args.kwargs["json"]
    assert "suggest_memory" not in http.post.await_args.kwargs["json"]

    command(group, "disable", interaction())
    assert not service.get(THREAD, CAPPER)["enabled"]
    asyncio.run(chat.on_message(message()))
    assert "memories" not in http.post.await_args.kwargs["json"]
    command(group, "clear", interaction())
    row = service.get(THREAD, CAPPER)
    assert row["memories"] == [] and row["suggestions"] == [] and not row["enabled"]


def test_stale_suggestion_cannot_restore_disabled_memory(monkeypatch):
    _, group, service, _, _ = setup(monkeypatch)
    command(group, "enable", interaction())
    stale = service.get(THREAD, CAPPER)
    command(group, "disable", interaction())
    try:
        service.propose(stale, "Prefers hockey.")
    except RuntimeError as exc:
        assert "concurrently" in str(exc)
    else:
        raise AssertionError("A stale suggestion must not overwrite opt-out.")
    assert service.get(THREAD, CAPPER)["suggestions"] == []


def test_opt_out_during_request_discards_answer(monkeypatch):
    chat, group, service, http, _ = setup(monkeypatch)
    command(group, "enable", interaction())
    service.propose(service.get(THREAD, CAPPER), "Prefers hockey.")
    identifier = service.get(THREAD, CAPPER)["suggestions"][0]["id"]
    command(group, "approve", interaction(), identifier)

    async def disable_during_request(*args, **kwargs):
        row = service.get(THREAD, CAPPER)
        service.change(row, enabled=False, suggestions=[])
        return SimpleNamespace(raise_for_status=lambda: None,
                               json=lambda: desk_result(memory_suggestion="", memories_applied=1))

    http.post.side_effect = disable_during_request
    msg = message()
    asyncio.run(chat.on_message(msg))
    assert "memory changed" in msg.reply.await_args.kwargs["content"]
    assert msg.reply.await_args.kwargs["embed"] is None
