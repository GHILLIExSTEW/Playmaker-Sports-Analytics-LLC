import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import src.research_rules as module
from tests.test_research_chat import CAPPER, CHANNEL, OWNER_ROLE, THREAD, cog, desk_result, message


class MemoryRules:
    def __init__(self):
        self.rows = []

    def shared(self, status="active"):
        return [r for r in self.rows if r["shared"] and r["status"] == status]

    def personal(self, thread_id):
        return [r for r in self.rows if r["thread_id"] == thread_id and r["status"] == "active"]

    def get(self, rule_id):
        return next((r for r in self.rows if r["id"] == rule_id), None)

    def add(self, *, thread_id, author_id, name, content, status):
        row = {"id": len(self.rows) + 1, "shared": thread_id is None, "thread_id": thread_id,
               "author_id": author_id, "name": name, "content": content, "status": status}
        self.rows.append(row)
        return row

    def set_status(self, rule_id, status, by, expected):
        row = self.get(rule_id)
        if row["status"] != expected:
            return False
        row["status"] = status
        return True


def interaction(user_id=CAPPER, roles=(), thread_id=THREAD):
    return SimpleNamespace(
        guild_id=123, channel_id=thread_id,
        channel=SimpleNamespace(id=thread_id, parent_id=CHANNEL, send=AsyncMock()),
        user=SimpleNamespace(id=user_id, roles=[SimpleNamespace(id=r) for r in roles]),
        response=SimpleNamespace(defer=AsyncMock()), followup=SimpleNamespace(send=AsyncMock()),
        message=SimpleNamespace(edit=AsyncMock()),
    )


def markdown(text="Always check injuries.", filename="injuries.md"):
    data = text.encode()
    return SimpleNamespace(filename=filename, size=len(data), read=AsyncMock(return_value=data))


def setup(monkeypatch, **kwargs):
    monkeypatch.setattr(module, "GUILD_ID", 123)
    chat, http, alert = cog(monkeypatch, **kwargs)
    rules = module.ResearchRules(chat, MemoryRules())
    chat.rules_for = rules.rules_for
    return chat, rules, http, alert


def add(rules, who, file=None, share=False):
    asyncio.run(module.ResearchRules.add.callback(rules, who, file or markdown(), share))
    return who.followup.send.await_args.args[0]


def test_personal_rules_append_and_stay_in_their_thread(monkeypatch):
    _, rules, _, _ = setup(monkeypatch)
    add(rules, interaction())
    add(rules, interaction(), markdown("Show home splits.", "splits.md"))

    assert [r["name"] for r in asyncio.run(rules.rules_for(THREAD))] == ["injuries", "splits"]
    assert asyncio.run(rules.rules_for(THREAD + 1)) == []


def test_capper_shared_rule_applies_only_after_an_owner_approves(monkeypatch):
    _, rules, _, _ = setup(monkeypatch)
    proposer = interaction()
    add(rules, proposer, share=True)
    proposer.channel.send.assert_awaited_once()
    assert asyncio.run(rules.rules_for(THREAD)) == []

    asyncio.run(rules.decide(interaction(), "approve", 1))  # the proposer is not an Owner
    assert rules.service.get(1)["status"] == "pending"

    owner = interaction(user_id=7, roles=[OWNER_ROLE])
    asyncio.run(rules.decide(owner, "approve", 1))
    assert len(asyncio.run(rules.rules_for(THREAD + 1))) == 1
    owner.message.edit.assert_awaited_once()


def test_other_members_cannot_add_or_read_a_threads_rules(monkeypatch):
    _, rules, _, _ = setup(monkeypatch)
    add(rules, interaction())
    stranger = interaction(user_id=43)

    assert "your own research thread" in add(rules, stranger)
    asyncio.run(module.ResearchRules.show.callback(rules, stranger, 1))

    assert "file" not in stranger.followup.send.await_args.kwargs
    assert len(rules.service.rows) == 1


def test_bad_or_oversized_uploads_are_not_saved(monkeypatch):
    _, rules, _, _ = setup(monkeypatch)
    assert ".md" in add(rules, interaction(), markdown(filename="rules.txt"))
    assert "too long" in add(rules, interaction(), markdown("x" * 4001))
    add(rules, interaction(), markdown("x" * 3000))
    assert "1,000 are free" in add(rules, interaction(), markdown("x" * 1001))
    assert len(rules.service.rows) == 1


def test_question_sends_rules_and_warns_when_the_desk_ignores_them(monkeypatch):
    chat, rules, http, _ = setup(monkeypatch, result=desk_result(rules_applied=1))
    add(rules, interaction())
    msg = message()
    asyncio.run(chat.on_message(msg))
    assert http.post.await_args.kwargs["json"]["rules"] == [
        {"name": "injuries", "content": "Always check injuries."}]
    assert msg.reply.await_args.kwargs["content"] is None

    chat, rules, _, alert = setup(monkeypatch)  # an old desk does not report rules_applied
    add(rules, interaction())
    msg = message()
    asyncio.run(chat.on_message(msg))
    assert "did not apply" in msg.reply.await_args.kwargs["content"]
    alert.assert_awaited_once()
