import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "research_desk", Path(__file__).resolve().parents[1] / "research_desk" / "research_desk.py")
desk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(desk)


def test_rulesets_reach_both_prompts_and_shrink_the_passage_budget(monkeypatch):
    calls, budgets = [], []

    def chat(messages, schema=None, **kwargs):
        calls.append(messages[0]["content"])
        if schema:
            return '{"is_research_question": true, "queries": ["oilers goalie tonight"]}'
        return "Flag anything over 57.5 percent [1]."

    def read_sources(question, queries, candidates, words_total):
        budgets.append(words_total)
        return [{"n": 1, "title": "Goalies", "url": "https://example.com", "site": "example.com",
                 "published": "", "text": "Skinner starts."}]

    monkeypatch.setattr(desk, "chat", chat)
    monkeypatch.setattr(desk, "gather_candidates", lambda *args: [])
    monkeypatch.setattr(desk, "read_sources", read_sources)
    rules = desk.parse_rules([{"name": "Goalies", "content": "Flag save rates over 57.5 percent."}])

    result = desk.research("Who starts in goal?", [], rules)

    assert all("Flag save rates over 57.5 percent." in system for system in calls)
    assert len(calls) == 2  # a number quoted from a ruleset is not treated as invented
    assert "57.5" in result["answer"]
    assert result["rules_applied"] == 1
    assert budgets == [desk.WORDS_TOTAL - 6]


def test_oversized_or_malformed_rules_are_rejected_not_cut():
    with pytest.raises(ValueError):
        desk.parse_rules([{"name": "a", "content": "x" * (desk.MAX_RULES_CHARS + 1)}])
    with pytest.raises(ValueError):
        desk.parse_rules("always do this")
    assert desk.parse_rules(None) == []


def test_research_uses_approved_memory_and_requests_suggestion_only_when_enabled(monkeypatch):
    calls = []

    def chat(messages, schema=None, **kwargs):
        calls.append(messages)
        if schema and "is_research_question" in schema["properties"]:
            return '{"is_research_question": true, "queries": ["oilers goalie"]}'
        if schema:
            return '{"suggestion": "Prefers hockey research."}'
        return "The source reports a starter [1]."

    monkeypatch.setattr(desk, "chat", chat)
    monkeypatch.setattr(desk, "gather_candidates", lambda *args: [])
    monkeypatch.setattr(desk, "read_sources", lambda *args: [
        {"n": 1, "title": "Goalies", "url": "https://example.com", "site": "example.com",
         "published": "", "text": "A starter is reported."}])
    result = desk.research("Who starts?", [], memories=["Prefers concise summaries."], suggest=True)
    assert result["memory_suggestion"] == "Prefers hockey research."
    assert result["memories_applied"] == 1
    assert "Prefers concise summaries." in calls[0][0]["content"]
    assert "Prefers concise summaries." in calls[1][0]["content"]
    assert len(calls) == 3


def test_non_research_message_gets_a_conversational_answer(monkeypatch):
    def chat(messages, schema=None, **kwargs):
        if schema:
            return '{"is_research_question": false, "queries": []}'
        return "Hello! What would you like to research?"
    monkeypatch.setattr(desk, "chat", chat)
    result = desk.research("Hello", [])
    assert result["answer"].startswith("Hello!")
    assert not result["is_research_question"]
