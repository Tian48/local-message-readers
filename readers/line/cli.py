"""LINE reader CLI."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from typing import Any

from readers.archive import Archive
from readers.line.sync import refresh_line
from readers.refresh import add_refresh_flags, validate_refresh_flags
from readers.settings import SETTINGS_HELP, get_setting
from readers.settings import configure as configure_settings
from readers.timeparse import FORMATS_HELP


def _last_time_sort_key(conv: dict[str, Any]) -> tuple[bool, float]:
    """Order by last_time as known instant or unknown (unknown sorts oldest and ties)."""
    raw = conv.get("last_time")
    try:
        dt = datetime.fromisoformat(raw.strip()) if isinstance(raw, str) else None
    except ValueError:
        dt = None
    if dt is None or dt.tzinfo is None:
        return (False, 0.0)
    return (True, dt.timestamp())


def resolve_conversation_with_alternatives(
    archive: Archive, conversation_arg: str
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Resolve a LINE conversation by id or display name, returning (chosen, alternatives)."""
    conv = archive.get_conversation("line", conversation_arg)
    if conv:
        return conv, []

    convs = archive.find_conversations_by_name("line", conversation_arg)
    if not convs:
        raise ValueError(f"Conversation not found: '{conversation_arg}'")

    if len(convs) == 1:
        return convs[0], []

    if all(not c["is_group"] and c["name"] == conversation_arg for c in convs):
        keyed = sorted(((_last_time_sort_key(c), c) for c in convs), key=lambda kc: kc[0], reverse=True)
        if len({k for k, _ in keyed}) == len(keyed):
            alternatives = [
                {"id": c["id"], "last_time": c.get("last_time") or None}
                for _, c in keyed[1:]
            ]
            return keyed[0][1], alternatives

    details = [
        f"- id={c['id']}, last_time={c['last_time'] or 'unknown'}, is_group={c['is_group']}"
        for c in convs
    ]
    msg = f"Conversation name '{conversation_arg}' matches multiple conversations; specify one by id:\n" + "\n".join(details)
    raise ValueError(msg)


def _format_message(m: dict[str, Any]) -> dict[str, Any]:
    ts = m["timestamp"]
    out: dict[str, Any] = {
        "id": m["id"],
        "conversation_id": m["conversation_id"],
        "time": m["time"],
        "timestamp": int(ts) if ts == int(ts) else ts,
        "sender_id": m["sender_id"],
        "sender": m["sender"],
        "is_self": m["is_self"],
        "type": m["type"],
        "text": m["text"],
        "edited": m["edited"],
        "deleted": m["deleted"],
        "files": m["files"],
        "attachments": m["attachments"],
        "quoted": m["quoted"],
        "sources": m["sources"],
    }
    if m.get("thread_id") is not None:
        out["thread_id"] = m["thread_id"]
    return out


def _parser() -> argparse.ArgumentParser:
    sub_common = argparse.ArgumentParser(add_help=False)
    sub_common.add_argument("--archive-path", default=argparse.SUPPRESS, help="Path of the archive SQLite file")
    add_refresh_flags(sub_common, suppress_defaults=True)
    sub_common.add_argument("--db-path", default=argparse.SUPPRESS, help="LINE .edb database path (takes precedence over settings)")
    sub_common.add_argument("--settings", default=argparse.SUPPRESS, help=SETTINGS_HELP)

    p = argparse.ArgumentParser(
        prog="line-reader",
        description="Read the local LINE Desktop database read-only; JSON output goes to stdout",
    )
    p.add_argument("--archive-path", default=None, help="Path of the archive SQLite file")
    add_refresh_flags(p, suppress_defaults=False)
    p.add_argument("--db-path", default=None, help="LINE .edb database path (takes precedence over settings)")
    p.add_argument("--settings", default=None, help=SETTINGS_HELP)

    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser(
        "conversations",
        parents=[sub_common],
        help="List conversations by last message time",
    )
    c.add_argument("--limit", type=int, default=20, help="Maximum number of results (default 20)")

    m = sub.add_parser(
        "messages",
        parents=[sub_common],
        help="Get messages of a conversation (oldest to newest)",
    )
    m.add_argument("conversation", help="Conversation name or id")
    m.add_argument("--limit", type=int, default=50, help="Maximum number of messages (default 50)")
    m.add_argument("--offset", type=int, default=0, help="Number of newest messages to skip (default 0)")
    m.add_argument("--start", default=None, help="Start time (ISO 8601, epoch seconds, or local YYYY-MM-DD [HH:MM[:SS]])")
    m.add_argument("--end", default=None, help="End time (ISO 8601, epoch seconds, or local YYYY-MM-DD [HH:MM[:SS]])")

    s = sub.add_parser(
        "search",
        parents=[sub_common],
        help="Search message content by one or more keywords (OR; newest N results, returned oldest to newest)",
    )
    s.add_argument("keywords", nargs="+", metavar="keyword", help="One or more search keywords (OR)")
    s.add_argument("--conversation", default="", help="Search only this conversation (display name or id)")
    s.add_argument(
        "--limit",
        type=int,
        default=20,
        help="Maximum number of newest results to keep, returned oldest to newest (default 20)",
    )
    s.add_argument("--start", default=None, help=f"Start time: {FORMATS_HELP}")
    s.add_argument("--end", default=None, help=f"End time: {FORMATS_HELP}")

    r = sub.add_parser(
        "recent",
        parents=[sub_common],
        help="Messages from all conversations after a given time (oldest first)",
    )
    r.add_argument(
        "--since",
        required=True,
        help=(
            f"The time you last read up to: {FORMATS_HELP}; passing back the last message's `time` "
            "is immune to time zone changes. Inclusive"
        ),
    )
    r.add_argument("--limit", type=int, default=100, help="Maximum number of results (default 100)")
    return p


def _open_and_refresh(args: argparse.Namespace) -> tuple[Archive, dict[str, Any], list[str]]:
    archive = Archive(args.archive_path)
    refresh_outcome, refresh_failures = refresh_line(
        archive,
        db_path=args.db_path,
        force_refresh=getattr(args, "refresh", False),
        no_refresh=getattr(args, "no_refresh", False),
    )
    if refresh_outcome["status"] == "failed" and not archive.query_conversations("line"):
        raise RuntimeError(
            f"LINE database source error: {refresh_outcome.get('error')} (no conversations in the archive)"
        )
    return archive, refresh_outcome, refresh_failures


def _run(args: argparse.Namespace) -> dict[str, Any]:
    if args.cmd == "conversations":
        if args.limit <= 0:
            raise ValueError("--limit must be positive")
        archive, refresh_outcome, refresh_failures = _open_and_refresh(args)
        include_official = get_setting("line_include_official_conversations") or []
        convs = archive.query_conversations(
            "line",
            limit=args.limit,
            exclude_official=True,
            include_official_ids=include_official,
        )
        return {"conversations": convs, "refresh": refresh_outcome, "failures": refresh_failures}
    if args.cmd == "messages":
        if args.limit <= 0:
            raise ValueError("--limit must be positive")
        if args.offset < 0:
            raise ValueError("--offset must not be negative")
        archive, refresh_outcome, refresh_failures = _open_and_refresh(args)
        conv, alternatives = resolve_conversation_with_alternatives(archive, args.conversation)
        msgs, truncated = archive.query_messages(
            channel="line",
            conversation_id=conv["id"],
            limit=args.limit,
            offset=args.offset,
            start=args.start,
            end=args.end,
        )
        out: dict[str, Any] = {
            "conversation": {
                "id": conv["id"],
                "name": conv["name"],
                "is_group": conv["is_group"],
            },
            "truncated": truncated,
            "messages": [_format_message(m) for m in msgs],
            "refresh": refresh_outcome,
            "failures": refresh_failures,
        }
        if alternatives:
            out["alternatives"] = alternatives
        return out
    if args.cmd == "search":
        if args.limit <= 0:
            raise ValueError("--limit must be positive")
        if any(not kw.strip() for kw in args.keywords):
            raise ValueError("Search keyword must not be blank")
        keywords = list(dict.fromkeys(args.keywords))
        archive, refresh_outcome, refresh_failures = _open_and_refresh(args)

        conv_id = None
        alternatives: list[dict[str, Any]] = []
        if args.conversation:
            conv, alternatives = resolve_conversation_with_alternatives(archive, args.conversation)
            conv_id = conv["id"]

        include_official = get_setting("line_include_official_conversations") or []
        msgs, truncated = archive.search_messages(
            channel="line",
            keyword=keywords,
            conversation_id=conv_id,
            limit=args.limit,
            start=args.start,
            end=args.end,
            exclude_official=True,
            include_official_ids=include_official,
        )
        out_messages = []
        for m in msgs:
            fmt = _format_message(m)
            fmt["conversation_name"] = m["conversation_name"]
            fmt["is_group"] = m["is_group"]
            fmt["matched_keywords"] = m["matched_keywords"]
            out_messages.append(fmt)

        out: dict[str, Any] = {
            "keywords": keywords,
            "truncated": truncated,
            "messages": out_messages,
            "refresh": refresh_outcome,
            "failures": refresh_failures,
        }
        if len(keywords) == 1:
            out["keyword"] = keywords[0]
        if alternatives:
            out["alternatives"] = alternatives
        return out
    if args.cmd == "recent":
        if args.limit <= 0:
            raise ValueError("--limit must be positive")
        archive, refresh_outcome, refresh_failures = _open_and_refresh(args)
        excluded = get_setting("line_exclude_conversations") or []
        include_official = get_setting("line_include_official_conversations") or []
        msgs, truncated, excluded_messages = archive.query_recent_messages(
            channel="line",
            since=args.since,
            limit=args.limit,
            exclude_conversations=excluded,
            exclude_official=True,
            include_official_ids=include_official,
        )
        return {
            "since": args.since,
            "truncated": truncated,
            "excluded_messages": excluded_messages,
            "messages": [_format_message(m) for m in msgs],
            "refresh": refresh_outcome,
            "failures": refresh_failures,
        }
    raise ValueError(f"Unsupported command: {args.cmd}")


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = _parser()
    args = parser.parse_args(argv)
    validate_refresh_flags(parser, args)
    try:
        configure_settings(args.settings)
        result = _run(args)
        code = 0
    except Exception as e:  # noqa: BLE001
        result = {"error": str(e)}
        code = 1

    print(json.dumps(result, ensure_ascii=False, indent=None if code else 2))
    return code


if __name__ == "__main__":
    sys.exit(main())
