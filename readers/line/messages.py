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
    return {
        str(r["_threadMid"]): str(r["_chatMid"])
        for r in conn.execute("SELECT _threadMid, _chatMid FROM _squareThread")
        if r["_threadMid"] and r["_chatMid"]
    }


def _parse_metadata(raw: str | None) -> tuple[dict[str, Any], str | None]:
    if not raw:
        return {}, None
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, TypeError) as exc:
        return {}, f"invalid JSON metadata ({exc})"
    if not isinstance(parsed, dict):
        return {}, f"expected JSON object metadata, got {type(parsed).__name__}"
    return parsed, None


def _normalize_content(
    content_type: int,
    raw_text: str | None,
    meta: dict[str, Any],
) -> tuple[str, str, list[str]]:
    msg_type = _CONTENT_TYPE_NAMES.get(content_type, f"type_{content_type}")
    raw = raw_text or ""
    if msg_type == "text":
        return "text", raw, []
    if msg_type == "file":
        filename = meta.get("FILE_NAME") or meta.get("fileName")
        text = f"[file: {filename}]" if filename else "[file]"
        files = [str(filename)] if filename else []
        return "file", text, files
    if msg_type == "link":
        text = raw or str(meta.get("title") or meta.get("url") or meta.get("linkUrl") or "[link]")
        return "link", text, []
    return msg_type, raw or f"[{msg_type}]", []


def read_messages(conn: Any) -> tuple[list[dict[str, Any]], list[str]]:
    """Read and normalize LINE 26.6 messages, attaching OpenChat thread replies to their parent conversation."""
    tables = _existing_tables(conn)
    if "_message" not in tables:
        return [], []

    self_id = _read_self_id(conn, tables)
    sender_names = _load_sender_names(conn, tables)
    thread_parents = _read_thread_parents(conn, tables)

    messages: list[dict[str, Any]] = []
    failures: list[str] = []
    for r in conn.execute(
        "SELECT _id, _chatId, _from, _createdTime, _text, _contentType, _contentMetadata "
        "FROM _message ORDER BY _createdTime ASC, _id ASC"
    ):
        mid = r["_id"]
        chat_id = r["_chatId"]
        if not mid or not chat_id:
            continue

        chat_id_str = str(chat_id)
        thread_id = chat_id_str if chat_id_str in thread_parents else None
        conversation_id = thread_parents[chat_id_str] if thread_id is not None else chat_id_str

        sender_id = str(r["_from"]) if r["_from"] else ""
        sender = sender_names.get(sender_id) or sender_id
        is_self = bool(self_id and sender_id == self_id)

        ct_raw = r["_contentType"]
        ct = int(ct_raw) if ct_raw is not None else 0
        meta, meta_err = _parse_metadata(r["_contentMetadata"])
        if meta_err is not None:
            failures.append(
                f"LINE message {mid} in conversation {conversation_id}: {meta_err}"
            )
            continue
        msg_type, text, files = _normalize_content(ct, r["_text"], meta)

        time_iso, ts_sec = _ts_ms_to_iso_and_sec(r["_createdTime"])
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
    return messages, failures
