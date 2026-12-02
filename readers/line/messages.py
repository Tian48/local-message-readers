"""Read and normalize LINE 26.6 messages from an open decrypted database connection."""

from __future__ import annotations

import json
from typing import Any

from readers.line.db import _existing_tables, _ts_ms_to_iso_and_sec

_CONTENT_TYPE_NAMES: dict[int, str] = {
    0: "text",
    1: "image",
    2: "video",
    3: "audio",
    6: "call",
    7: "sticker",
    13: "contact",
    14: "file",
    15: "location",
    16: "link",
    18: "system",
}


def _read_self_id(conn: Any, tables: set[str]) -> str | None:
    if "_profile" not in tables:
        return None
    row = next(iter(conn.execute("SELECT _mid FROM _profile LIMIT 1")), None)
    if not row:
        return None
    mid = row["_mid"]
    return str(mid) if mid else None


def _load_sender_names(conn: Any, tables: set[str]) -> dict[str, str]:
    names: dict[str, str] = {}
    if "_contact" in tables:
        for r in conn.execute("SELECT _mid, _displayName, _displayNameOverridden FROM _contact"):
            mid = r["_mid"]
            display = r["_displayNameOverridden"] or r["_displayName"]
            if mid and display:
                names[str(mid)] = str(display)
    if "_squareMember" in tables:
        for r in conn.execute("SELECT _squareMemberMid, _displayName FROM _squareMember"):
            mid = r["_squareMemberMid"]
            display = r["_displayName"]
            if mid and display:
                names.setdefault(str(mid), str(display))
    if "_profile" in tables:
        for r in conn.execute("SELECT _mid, _displayName FROM _profile"):
            mid = r["_mid"]
            display = r["_displayName"]
            if mid and display:
                names.setdefault(str(mid), str(display))
    return names


def _read_thread_parents(conn: Any, tables: set[str]) -> dict[str, str]:
    if "_squareThread" not in tables:
        return {}
    parents = {}
    for row in conn.execute("SELECT _threadMid, _chatMid FROM _squareThread"):
        thread_id, parent_id = row["_threadMid"], row["_chatMid"]
        if not thread_id or not parent_id:
            raise ValueError("LINE thread row is missing its thread or parent conversation id")
        parents[str(thread_id)] = str(parent_id)
    return parents


def _parse_metadata(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, TypeError) as exc:
        raise ValueError(f"invalid JSON metadata ({exc})") from exc
    if not isinstance(parsed, dict):
        raise ValueError(f"expected JSON object metadata, got {type(parsed).__name__}")
    return parsed


def _normalize_content(
    content_type: int,
    raw_text: str | None,
    raw_metadata: str | None,
) -> tuple[str, str, list[str]]:
    msg_type = _CONTENT_TYPE_NAMES.get(content_type, f"type_{content_type}")
    raw = raw_text or ""
    if msg_type == "text":
        return "text", raw, []
    if msg_type == "file":
        meta = _parse_metadata(raw_metadata)
        filename = meta.get("FILE_NAME") or meta.get("fileName")
        text = f"[file: {filename}]" if filename else "[file]"
        files = [str(filename)] if filename else []
        return "file", text, files
    if msg_type == "link" and not raw:
        meta = _parse_metadata(raw_metadata)
        text = str(meta.get("title") or meta.get("url") or meta.get("linkUrl") or "[link]")
        return "link", text, []
    return msg_type, raw or f"[{msg_type}]", []


def read_messages(conn: Any) -> tuple[list[dict[str, Any]], list[str], set[str]]:
    """Read and normalize LINE 26.6 messages, attaching OpenChat thread replies to their parent conversation."""
    tables = _existing_tables(conn)
    if "_message" not in tables:
        raise ValueError("LINE database is missing the _message table")

    self_id = _read_self_id(conn, tables)
    sender_names = _load_sender_names(conn, tables)
    thread_parents = _read_thread_parents(conn, tables)

    messages: list[dict[str, Any]] = []
    failures: list[str] = []
    unavailable_conversations: set[str] = set()
    for r in conn.execute(
        "SELECT _id, _chatId, _from, _createdTime, _text, _contentType, _contentMetadata "
        "FROM _message ORDER BY _createdTime ASC, _id ASC"
    ):
        mid = r["_id"]
        chat_id = r["_chatId"]
        if not chat_id:
            raise ValueError(f"LINE message {mid!r} is missing a conversation id")

        chat_id_str = str(chat_id)
        thread_id = chat_id_str if chat_id_str in thread_parents else None
        conversation_id = thread_parents[chat_id_str] if thread_id is not None else chat_id_str
        if not mid:
            failures.append(f"LINE conversation {conversation_id} contains a message without an id")
            unavailable_conversations.add(conversation_id)
            continue

        sender_id = str(r["_from"]) if r["_from"] else ""
        sender = sender_names.get(sender_id) or sender_id
        is_self = bool(self_id and sender_id == self_id)

        ct_raw = r["_contentType"]
        try:
            ct = int(ct_raw) if ct_raw is not None else 0
            msg_type, text, files = _normalize_content(ct, r["_text"], r["_contentMetadata"])
            created_ms = r["_createdTime"]
            if not isinstance(created_ms, (int, float)) or created_ms <= 0 or int(created_ms) != created_ms:
                raise ValueError("expected a positive whole number of creation milliseconds")
            time_iso, ts_sec = _ts_ms_to_iso_and_sec(created_ms)
        except (TypeError, ValueError, OverflowError, OSError) as exc:
            failures.append(f"LINE message {mid} in conversation {conversation_id}: {exc}")
            unavailable_conversations.add(conversation_id)
            continue

        msg: dict[str, Any] = {
            "id": str(mid),
            "conversation_id": conversation_id,
            "time": time_iso,
            "timestamp": ts_sec,
            "sender_id": sender_id,
            "sender": sender,
            "is_self": is_self,
            "type": msg_type,
            "text": text,
            "version": ts_sec,
            "edited": False,
            "deleted": False,
            "files": files,
            "attachments": [],
            "quoted": None,
        }
        if thread_id is not None:
            msg["thread_id"] = thread_id
        messages.append(msg)
    return messages, failures, unavailable_conversations
