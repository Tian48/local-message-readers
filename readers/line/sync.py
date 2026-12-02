"""LINE database refresh and throttle integration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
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


@dataclass
class LineIngestOutcome(RefreshOutcome):
    unavailable_conversations: set[str] = field(default_factory=set)


class LineRefreshError(RuntimeError):
    def __init__(self, refresh: dict[str, Any], failures: list[str]):
        super().__init__(refresh["error"])
        self.refresh = refresh
        self.failures = failures


def ingest_line(archive: Archive, db_path: Path) -> LineIngestOutcome:
    """Read conversations and messages from a LINE database snapshot and merge them into the archive."""
    cache_path = get_line_key_cache_path(archive.db_path)
    with open_line_snapshot(db_path, cache_path=cache_path) as conn:
        messages, failures, unavailable_conversations = read_messages(conn)
        conversations = read_conversations(conn, failures)
    archive.ingest_conversations(CHANNEL, conversations, source="local")
    archive.ingest_messages(CHANNEL, messages, source="local")
    if not failures:
        archive.record_sync(channel=CHANNEL, source="cache")
    return LineIngestOutcome(success=True, failures=failures, unavailable_conversations=unavailable_conversations)


def refresh_line(
    archive: Archive,
    *,
    db_path: str | Path | None = None,
    force_refresh: bool = False,
    no_refresh: bool = False,
    now: Callable[[], datetime] | None = None,
) -> tuple[dict[str, Any], list[str], set[str]]:
    """Refresh the LINE archive and report freshness, failures and unavailable conversations."""
    resolved_db_path = None
    source_error = None
    key = ""
    if not no_refresh:
        try:
            resolved_db_path = resolve_line_db_path(db_path)
            key = profile_key(resolved_db_path)
        except (OSError, RuntimeError) as exc:
            source_error = str(exc)
    clock = _now if now is None else now
    unavailable_conversations: set[str] = set()

    def _do_refresh() -> RefreshOutcome:
        nonlocal source_error
        if source_error is not None:
            return RefreshOutcome(success=False, failures=[source_error], error=source_error)
        assert resolved_db_path is not None
        try:
            outcome = ingest_line(archive, resolved_db_path)
        except Exception as exc:  # noqa: BLE001 - treat source and merge errors as failed refreshes
            source_error = str(exc)
            return RefreshOutcome(success=False, failures=[source_error], error=source_error)
        unavailable_conversations.update(outcome.unavailable_conversations)
        return outcome

    status, failures = run_refresh(
        channel=CHANNEL,
        profile_key=key,
        archive=archive,
        refresh_fn=_do_refresh,
        force_refresh=force_refresh or source_error is not None,
        no_refresh=no_refresh,
        now=clock,
        channel_label=CHANNEL_LABEL,
    )
    if status["status"] == "ok" and failures:
        status["status"] = "partial"
    if source_error is not None:
        raise LineRefreshError(status, failures)
    return status, failures, unavailable_conversations
