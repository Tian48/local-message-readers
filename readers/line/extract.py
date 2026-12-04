"""Single-pass LINE 26.6 schema extraction and normalization."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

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


@dataclass
class LineSnapshotData:
    """Normalized conversations, messages, and per-item failures extracted from one LINE snapshot."""

    conversations: list[dict[str, Any]]
    messages: list[dict[str, Any]]
    failures: list[str]
    unavailable_conversations: set[str]
    folders: dict[str, list[str]] = field(default_factory=dict)
    folder_error: str | None = None


def format_line_time(timestamp: float) -> str:
    """Format an epoch-seconds timestamp as local ISO 8601 with millisecond precision."""
    return datetime.fromtimestamp(timestamp).astimezone().isoformat(timespec="milliseconds")


def ts_ms_to_iso_and_sec(ts_ms: int | float | None) -> tuple[str, float]:
    """Convert millisecond epoch time to (local ISO 8601 string, seconds float)."""
    if ts_ms is None or ts_ms <= 0:
        return "", 0.0
    ts_sec = float(ts_ms) / 1000.0
    return format_line_time(ts_sec), ts_sec


def _existing_tables(conn: Any) -> set[str]:
    return {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def _table_columns(conn: Any, table: str) -> set[str]:
    return {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}


def _read_self_id(conn: Any, tables: set[str]) -> str | None:
    if "_profile" not in tables:
        return None
    row = next(iter(conn.execute("SELECT _mid FROM _profile LIMIT 1")), None)
    if not row:
        return None
    mid = row["_mid"]
    return str(mid) if mid else None


def _load_contacts_and_senders(
    conn: Any,
    tables: set[str],
) -> tuple[dict[str, tuple[str | None, bool]], dict[str, str]]:
    """Query _contact once for both conversation classification and sender-name resolution."""
    contacts: dict[str, tuple[str | None, bool]] = {}
    sender_names: dict[str, str] = {}
    if "_contact" in tables:
        contact_cols = _table_columns(conn, "_contact")
        user_type_expr = "_userType" if "_userType" in contact_cols else "0 AS _userType"
        for r in conn.execute(
            f"SELECT _mid, _displayName, _displayNameOverridden, {user_type_expr} FROM _contact",
        ):
            mid = r["_mid"]
            display = r["_displayNameOverridden"] or r["_displayName"]
            is_official = r["_userType"] == 2
            contacts[mid] = (display, is_official)
            if mid and display:
                sender_names[str(mid)] = str(display)
    if "_squareMember" in tables:
        for r in conn.execute("SELECT _squareMemberMid, _displayName FROM _squareMember"):
            mid = r["_squareMemberMid"]
            display = r["_displayName"]
            if mid and display:
                sender_names.setdefault(str(mid), str(display))
    if "_profile" in tables:
        for r in conn.execute("SELECT _mid, _displayName FROM _profile"):
            mid = r["_mid"]
            display = r["_displayName"]
            if mid and display:
                sender_names.setdefault(str(mid), str(display))
    return contacts, sender_names


def _read_thread_parents(conn: Any, tables: set[str]) -> dict[str, str]:
    if "_squareThread" not in tables:
        return {}
    parents: dict[str, str] = {}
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


def _extract_messages(
    conn: Any,
    tables: set[str],
    self_id: str | None,
    sender_names: dict[str, str],
    thread_parents: dict[str, str],
) -> tuple[list[dict[str, Any]], list[str], set[str]]:
    if "_message" not in tables:
        raise ValueError("LINE database is missing the _message table")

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
            time_iso, ts_sec = ts_ms_to_iso_and_sec(created_ms)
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


def _extract_conversations(
    conn: Any,
    tables: set[str],
    contacts: dict[str, tuple[str | None, bool]],
    thread_ids: set[str],
) -> list[dict[str, Any]]:
    groups = (
        {r["_chatMid"]: r["_chatName"] for r in conn.execute("SELECT _chatMid, _chatName FROM _groupChat")}
        if "_groupChat" in tables
        else {}
    )
    squares = (
        {r["_squareChatMid"]: r["_name"] for r in conn.execute("SELECT _squareChatMid, _name FROM _squareChat")}
        if "_squareChat" in tables
        else {}
    )
    rooms = (
        {r["_mid"] for r in conn.execute("SELECT _mid FROM _room")}
        if "_room" in tables
        else set()
    )

    conversations: list[dict[str, Any]] = []
    for r in conn.execute("SELECT _id, _lastUpdatedTime FROM _chat"):
        cid = r["_id"]
        if not cid:
            raise ValueError("LINE chat row is missing its conversation id")
        if cid in thread_ids:
            continue

        if cid in groups:
            name = groups[cid] or cid
            is_group = True
            is_official = False
        elif cid in squares:
            name = squares[cid] or cid
            is_group = True
            is_official = False
        elif cid in rooms:
            name = "Multi-person chat"
            is_group = True
            is_official = False
        elif cid in contacts:
            cname, is_official = contacts[cid]
            name = cname or cid
            is_group = False
        else:
            name = cid
            is_group = True
            is_official = False

        last_time, last_ts = ts_ms_to_iso_and_sec(r["_lastUpdatedTime"])
        conversations.append(
            {
                "id": cid,
                "name": name,
                "is_group": is_group,
                "is_official": is_official,
                "unread": None,
                "last_time": last_time,
                "last_timestamp": last_ts,
            }
        )
    return conversations


_USER_FOLDER_MIN_ID = 101
_FOLDER_METADATA_KEYS = frozenset({"revision", "lastAddedChatTabId"})


def _extract_folders(conn: Any, tables: set[str]) -> tuple[dict[str, list[str]], str | None]:
    """Read custom chat folders from _setting ('#chat.folder'). Returns (folders, error)."""
    if "_setting" not in tables:
        return {}, "LINE database is missing the _setting table"
    cols = _table_columns(conn, "_setting")
    if "_key" in cols and "_value" in cols:
        key_col, val_col = "_key", "_value"
    elif "key" in cols and "value" in cols:
        key_col, val_col = "key", "value"
    else:
        return {}, "LINE _setting table has an unexpected schema"

    row = next(
        iter(conn.execute(f"SELECT {val_col} FROM _setting WHERE {key_col} = ? LIMIT 1", ("#chat.folder",))),
        None,
    )
    if row is None:
        return {}, "LINE _setting is missing the '#chat.folder' entry"

    raw_outer = row[val_col]
    if not isinstance(raw_outer, str):
        return {}, "Malformed LINE '#chat.folder' value: expected JSON string"
    try:
        outer = json.loads(raw_outer)
    except (json.JSONDecodeError, TypeError) as exc:
        return {}, f"Malformed LINE '#chat.folder' outer JSON: {exc}"
    if not isinstance(outer, dict) or not isinstance(outer.get("value"), str):
        return {}, "Malformed LINE '#chat.folder' outer object: missing string 'value'"

    try:
        inner = json.loads(outer["value"])
    except (json.JSONDecodeError, TypeError) as exc:
        return {}, f"Malformed LINE '#chat.folder' inner JSON: {exc}"
    if not isinstance(inner, dict):
        return {}, "Malformed LINE '#chat.folder' inner value: expected JSON object"

    folders: dict[str, list[str]] = {}
    for entry_key, entry_val in inner.items():
        if entry_key in _FOLDER_METADATA_KEYS:
            continue
        if not isinstance(entry_val, str):
            return {}, f"Malformed LINE '#chat.folder' entry '{entry_key}': expected JSON string"
        try:
            entry = json.loads(entry_val)
        except (json.JSONDecodeError, TypeError) as exc:
            return {}, f"Malformed LINE '#chat.folder' entry '{entry_key}': {exc}"
        if not isinstance(entry, dict):
            return {}, f"Malformed LINE '#chat.folder' entry '{entry_key}': expected JSON object"
        folder_id = entry.get("id")
        name = entry.get("name")
        chat_ids = entry.get("chatIdArr")
        if (
            isinstance(folder_id, bool)
            or not isinstance(folder_id, int)
            or not isinstance(name, str)
            or not isinstance(chat_ids, list)
            or not all(isinstance(cid, str) for cid in chat_ids)
        ):
            return {}, f"Malformed LINE '#chat.folder' entry '{entry_key}': invalid folder fields"
        if folder_id < _USER_FOLDER_MIN_ID or not name:
            continue
        folders[name] = list(dict.fromkeys(chat_ids))
    return folders, None


def read_line_data(conn: Any) -> LineSnapshotData:
    """Read and normalize LINE 26.6 conversations, messages, and chat folders in one consistent pass."""
    tables = _existing_tables(conn)
    thread_parents = _read_thread_parents(conn, tables)
    contacts, sender_names = _load_contacts_and_senders(conn, tables)
    self_id = _read_self_id(conn, tables)
    messages, failures, unavailable = _extract_messages(conn, tables, self_id, sender_names, thread_parents)
    conversations = _extract_conversations(conn, tables, contacts, set(thread_parents))
    folders, folder_error = _extract_folders(conn, tables)
    return LineSnapshotData(
        conversations=conversations,
        messages=messages,
        failures=failures,
        unavailable_conversations=unavailable,
        folders=folders,
        folder_error=folder_error,
    )
