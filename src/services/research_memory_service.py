"""Opt-in, member-approved research memories with optimistic concurrency."""
from __future__ import annotations

from uuid import uuid4

from src.services.supabase_service import supabase_service

TABLE = "research_memories"
MAX_MEMORIES = 20
MAX_SUGGESTIONS = 5
MAX_CONTENT = 300


class ResearchMemoryService:
    def __init__(self, database=supabase_service):
        self.database = database

    def get(self, thread_id: int, user_id: int) -> dict | None:
        rows = self.database.select(TABLE, filters={"thread_id": thread_id, "user_id": user_id}).data or []
        return rows[0] if rows else None

    def enable(self, thread_id: int, user_id: int) -> dict:
        row = self.get(thread_id, user_id)
        if row is None:
            return self.database.insert(TABLE, {"thread_id": thread_id, "user_id": user_id,
                                                "enabled": True}).data[0]
        if not row["enabled"]:
            self.change(row, enabled=True)
            row["enabled"] = True
            row["version"] += 1
        return row

    def change(self, row: dict, **values) -> None:
        updated = self.database.update(TABLE, {**values, "version": row["version"] + 1},
                                       {"thread_id": row["thread_id"], "user_id": row["user_id"],
                                        "version": row["version"]})
        if not updated.data:
            raise RuntimeError("Memory changed concurrently; check /memory list and try again.")

    def propose(self, row: dict, content: str) -> bool:
        content = " ".join(content.split())
        if not row["enabled"] or not content:
            return False
        if len(content) > MAX_CONTENT:
            raise ValueError("Memory suggestion is too long.")
        current = row["memories"] + row["suggestions"]
        if len(row["suggestions"]) >= MAX_SUGGESTIONS or any(
            item["content"].casefold() == content.casefold() for item in current
        ):
            return False
        self.change(row, suggestions=[*row["suggestions"], {"id": uuid4().hex[:12], "content": content}])
        return True
