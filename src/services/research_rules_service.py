"""Stored research desk rulesets (table research_rulesets)."""
from __future__ import annotations

from datetime import datetime, timezone

from src.services.supabase_service import supabase_service

TABLE = "research_rulesets"


class ResearchRulesService:
    def __init__(self, database=supabase_service):
        self.database = database

    def _rows(self, **filters) -> list[dict]:
        return sorted(self.database.select(TABLE, filters=filters).data or [], key=lambda row: row["id"])

    def shared(self, status: str = "active") -> list[dict]:
        return self._rows(shared=True, status=status)

    def personal(self, thread_id: int) -> list[dict]:
        return self._rows(thread_id=thread_id, status="active")

    def get(self, rule_id: int) -> dict | None:
        rows = self._rows(id=rule_id)
        return rows[0] if rows else None

    def add(self, *, thread_id: int | None, author_id: int, name: str, content: str, status: str) -> dict:
        return self.database.insert(TABLE, {
            "shared": thread_id is None, "thread_id": thread_id, "author_id": author_id,
            "name": name, "content": content, "status": status,
        }).data[0]

    def set_status(self, rule_id: int, status: str, by: int, expected: str) -> bool:
        """Changes the status only if it is still ``expected``, so two decisions cannot both win."""
        changed = self.database.update(
            TABLE, {"status": status, "decided_by": by, "decided_at": datetime.now(timezone.utc).isoformat()},
            {"id": rule_id}, allowed={"status": [expected]},
        )
        return bool(changed.data)
