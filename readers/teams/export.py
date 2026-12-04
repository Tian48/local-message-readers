"""Streaming import module for official Teams export files (.tar or messages.json).

Parses with ijson streaming so that a JSON file of hundreds of MB is never loaded into memory in full.
Reads .tar member streams directly, without extracting to disk.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

from readers.archive import Archive
from readers.teams.export_stream import (
    open_export_session,
    prepare_stream as prepare_stream,
)
from readers.teams.normalizer import normalize_teams_export_conversation

CHUNK_SIZE = 1000


def import_export(
    archive: Archive,
    export_path: str | Path,
    failures: list[str] | None = None,
) -> dict[str, Any]:
    """Stream-import an official Teams export file into the archive.

    Follows the principle of not loading everything into memory: conversations are parsed one at a time and written in batches.
    A `8:<user>` 1:1 conversation in the export is replaced with the cached conversation id in the archive whose members are {self, `8:<user>`};
    the old id and name are kept as aliases; conversations that cannot be mapped keep the `8:` id and are counted.
    """
    path = Path(export_path)
    if failures is None:
        failures = []

    convs_before = len(archive.query_conversations("teams"))
    msgs_before = archive.count_messages("teams")

    stats: Counter[str] = Counter(
        {
            "conversations_new": 0,
            "conversations_overlapping": 0,
            "messages_new": 0,
            "messages_overlapping": 0,
            "unorderable_conflicts": 0,
        }
    )
    mapped_convs = 0
    unmapped_convs = 0
    msgs_in_mapped = 0
    msgs_moved = 0
    one_to_one_sender_unknown = 0
    seen_this_import: set[tuple[str, str]] = set()

    def flush(chunk: list[dict[str, Any]]) -> None:
        archive.ingest_messages(
            channel="teams",
            messages=chunk,
            source="export",
            failures=failures,
            stats=stats,
            seen_this_import=seen_this_import,
        )

    with open_export_session(path, archive, failures) as session:
        for conv in session.conversations():
            try:
                conv_degraded: list[str] = []
                norm_conv = normalize_teams_export_conversation(conv.raw, conv_degraded)
                export_id = norm_conv["id"]
                for fld in conv_degraded:
                    failures.append(
                        f"Export conversation field could not be parsed (rest of the content kept): id='{export_id}': field {fld}"
                    )

                target_id, mapped = conv.resolve_target()
                if conv.is_legacy_one_to_one:
                    if mapped:
                        mapped_convs += 1
                    else:
                        unmapped_convs += 1

                norm_conv["id"] = target_id
                archive.ingest_conversations("teams", [norm_conv], source="export", stats=stats)
                if target_id != export_id:
                    # Merge messages previously stored under the `8:` id (late-arriving mapping) into the target to avoid duplicates
                    msgs_moved += archive.merge_conversation_into(
                        "teams", export_id, target_id, failures=failures, stats=stats
                    )
                    archive.add_conversation_alias(
                        "teams", export_id, target_id, alias_name=norm_conv["name"]
                    )

                chunk: list[dict[str, Any]] = []
                for normalized in conv.iter_messages(target_id):
                    chunk.append(normalized)
                    if conv.is_one_to_one and not normalized["sender_id"]:
                        one_to_one_sender_unknown += 1
                    if target_id != export_id:
                        msgs_in_mapped += 1
                    if len(chunk) >= CHUNK_SIZE:
                        flush(chunk)
                        chunk = []
                if chunk:
                    flush(chunk)

            except Exception as e:  # noqa: BLE001
                cid = conv.raw.get("id", "unknown") if isinstance(conv.raw, dict) else "unknown"
                failures.append(f"Could not parse export conversation: id='{cid}': {e}")

    convs_after = len(archive.query_conversations("teams"))
    msgs_after = archive.count_messages("teams")

    archive.record_sync("teams", source="export", status="ok")

    return {
        "conversations_before": convs_before,
        "conversations_after": convs_after,
        "conversations_new": stats["conversations_new"],
        "messages_before": msgs_before,
        "messages_after": msgs_after,
        "messages_new": stats["messages_new"],
        "messages_overlapping": stats["messages_overlapping"],
        "unorderable_conflicts": stats["unorderable_conflicts"],
        "one_to_one_mapped": mapped_convs,
        "one_to_one_unmapped": unmapped_convs,
        "messages_in_mapped_conversations": msgs_in_mapped,
        "messages_moved_from_legacy_ids": msgs_moved,
        "one_to_one_sender_unknown": one_to_one_sender_unknown,
        "failures": failures,
    }
