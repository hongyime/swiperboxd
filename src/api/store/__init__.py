"""Store implementations: protocol + in-memory + Supabase (split in T11).

Public import path stays `src.api.store` for all existing callers/tests.
"""

from ..database import get_supabase_client
from .memory import InMemoryStore
from .protocol import Store, _movie_needs_backfill, normalize_movie_record
from .supabase import SupabaseStore

__all__ = [
    "InMemoryStore",
    "Store",
    "SupabaseStore",
    "_movie_needs_backfill",
    "get_supabase_client",
    "normalize_movie_record",
]
