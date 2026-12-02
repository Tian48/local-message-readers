"""LINE database refresh and throttle integration."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from readers.archive import Archive
from readers.line.db import open_line_snapshot, read_conversations, resolve_line_db_path
from readers.line.keycache import get_line_key_cache_path
from readers.line.messages import read_messages
from readers.refresh import RefreshOutcome, profile_key, run_refresh

CHANNEL = "line"
CHANNEL_LABEL = "LINE"


def _now() -> datetime:
    return datetime.now(UTC)


def ingest_line(archive: Archive, db_path: Path) -> RefreshOutcome:
    """Read conversations and messages from a LINE database snapshot and merge them into the archive."""
    cache_path = get_line_key_cache_path(archive.db_path)
    with open_line_snapshot(db_path, cache_path=cache_path) as conn:
        conversations = read_conversations(conn)
        messages, msg_failures = read_messages(conn)
    archive.ingest_conversations(CHANNEL, conversations, source="local")
    archive.ingest_messages(CHANNEL, messages, source="local")
    archive.record_sync(channel=CHANNEL, source="cache", status="partial" if msg_failures else "ok")
    return RefreshOutcome(success=True, failures=msg_failures)


def refresh_line(
    archive: Archive,
    *,
    db_path: str | Path | None = None,
    force_refresh: bool = False,
    no_refresh: bool = False,
    now: Callable[[], datetime] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Maybe refresh the LINE archive from the local LINE database, returning (refresh_outcome, failures)."""
    resolved_db_path = None if no_refresh else resolve_line_db_path(db_path)
    key = "" if resolved_db_path is None else profile_key(resolved_db_path)
    clock = _now if now is None else now

    def _do_refresh() -> RefreshOutcome:
        assert resolved_db_path is not None
        return ingest_line(archive, resolved_db_path)

    return run_refresh(
        channel=CHANNEL,
        profile_key=key,
        archive=archive,
        refresh_fn=_do_refresh,
        force_refresh=force_refresh,
        no_refresh=no_refresh,
        now=clock,
        channel_label=CHANNEL_LABEL,
    )
