from __future__ import annotations

from src.services.supabase_service import supabase_service


class SharedSource:
    """A bot-created copy with the submitting member as its verified author."""

    def __init__(self, message, author):
        self.message = message
        self.author = author

    def __getattr__(self, name):
        return getattr(self.message, name)


def shared_entry(thread_id: int) -> dict | None:
    rows = supabase_service.select(
        "capper_share_entries", "*", {"target_thread_id": str(thread_id), "state": "created"},
    ).data or []
    if len(rows) > 1:
        raise RuntimeError(f"Multiple shared submissions identify thread {thread_id}.")
    return rows[0] if rows else None


def routed_ballot_entry(thread_id: int) -> dict | None:
    rows = supabase_service.select(
        "capper_share_entries", "message_id", {"message_id": str(thread_id), "source_kind": "ballot"},
    ).data or []
    return rows[0] if rows else None


def bind_shared_free_play(thread_id: int, author_id: int, play_id: int) -> bool:
    result = supabase_service._execute(
        lambda: supabase_service._ensure_client().rpc("bind_shared_free_play", {
            "p_thread_id": str(thread_id), "p_author_id": str(author_id), "p_play_id": play_id,
        }).execute()
    )
    return result.data is True


def cancel_shared_slip(thread_id: int, author_id: int) -> bool:
    result = supabase_service._execute(
        lambda: supabase_service._ensure_client().rpc("cancel_shared_slip", {
            "p_thread_id": str(thread_id), "p_author_id": str(author_id),
        }).execute()
    )
    return result.data is True
