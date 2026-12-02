"""Backward-compatible wrapper around single-pass LINE 26.6 schema extraction."""

from __future__ import annotations

from typing import Any

from readers.line.extract import read_line_data


def read_messages(conn: Any) -> tuple[list[dict[str, Any]], list[str], set[str]]:
    """Read and normalize LINE 26.6 messages, attaching OpenChat thread replies to their parent conversation."""
    snapshot = read_line_data(conn)
    return snapshot.messages, snapshot.failures, snapshot.unavailable_conversations
