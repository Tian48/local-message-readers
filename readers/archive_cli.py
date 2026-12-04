"""Shared CLI parser, validation, formatting, and query execution for Archive-backed Readers."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Collection
from typing import Any

from readers.archive import Archive
from readers.refresh import add_refresh_flags
from readers.settings import SETTINGS_HELP
from readers.timeparse import FORMATS_HELP

ARCHIVE_QUERY_COMMANDS = ("conversations", "messages", "search", "recent")


def add_archive_common_flags(
    parser: argparse.ArgumentParser,
    *,
    suppress_defaults: bool = False,
) -> None:
    """Register --archive-path, refresh flags, and --settings on an argparse parser."""
    default: Any = argparse.SUPPRESS if suppress_defaults else None
    parser.add_argument(
        "--archive-path",
        default=default,
        help="Path of the archive SQLite file",
    )
    add_refresh_flags(parser, suppress_defaults=suppress_defaults)
    parser.add_argument(
        "--settings",
        default=default,
        help=SETTINGS_HELP,
    )


def add_archive_query_subcommands(
    sub: argparse._SubParsersAction[argparse.ArgumentParser],
    *,
    parents: list[argparse.ArgumentParser],
    incremental_recent: bool = False,
    include_folder_flag: bool = False,
) -> None:
    """Register the four standard Archive query subcommands (conversations, messages, search, recent).

    `incremental_recent` must match the value passed to `execute_archive_query`: it switches the `recent` help to the
    incremental contract (`--since` exclusive, `--limit` is a page size that keeps ties at the boundary).
    """
    c = sub.add_parser(
        "conversations",
        parents=parents,
        help="List conversations by last message time",
    )
    c.add_argument("--limit", type=int, default=20, help="Maximum number of results (default 20)")
    if include_folder_flag:
        c.add_argument("--folder", default=None, help="Limit output to Conversations in this custom chat folder")

    m = sub.add_parser(
        "messages",
        parents=parents,
        help="Get the messages of one conversation (newest N results, returned oldest to newest)",
    )
    m.add_argument("conversation", help="Display name or id")
    m.add_argument(
        "--limit",
        type=int,
        default=50,
        help="Maximum number of newest results to keep, returned oldest to newest (default 50)",
    )
    m.add_argument("--offset", type=int, default=0, help="Number of results to skip (default 0)")
    m.add_argument("--start", default="", help=f"Start time: {FORMATS_HELP}")
    m.add_argument("--end", default="", help=f"End time: {FORMATS_HELP}")

    s = sub.add_parser(
        "search",
        parents=parents,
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
    s.add_argument("--start", default="", help=f"Start time: {FORMATS_HELP}")
    s.add_argument("--end", default="", help=f"End time: {FORMATS_HELP}")
    if include_folder_flag:
        s.add_argument("--folder", default=None, help="Limit output to Conversations in this custom chat folder")

    r = sub.add_parser(
        "recent",
        parents=parents,
        help="Messages from all conversations after a given time (oldest first)",
    )
    r.add_argument(
        "--since",
        required=True,
        help=(
            f"The time you last read up to: {FORMATS_HELP}; "
            "passing back the last message's `time` is immune to time zone changes. "
            + ("Exclusive" if incremental_recent else "Inclusive")
        ),
    )
    r.add_argument(
        "--limit",
        type=int,
        default=100,
        help=(
            "Page size (default 100); includes all messages tied at the page boundary"
            if incremental_recent
            else "Maximum number of results (default 100)"
        ),
    )
    if include_folder_flag:
        r.add_argument("--folder", default=None, help="Limit output to Conversations in this custom chat folder")


def validate_pagination(limit: int, offset: int = 0) -> None:
    """Validate pagination parameters using the same rules as wechat-reader."""
    if limit <= 0:
        raise ValueError("limit must be greater than 0")
    if offset < 0:
        raise ValueError("offset must not be less than 0")


def validate_query_args(args: argparse.Namespace) -> None:
    """Validate shared Archive query arguments before any cache refresh runs."""
    if args.cmd in ARCHIVE_QUERY_COMMANDS:
        validate_pagination(args.limit, getattr(args, "offset", 0))
    if args.cmd == "search" and any(not kw.strip() for kw in args.keywords):
        raise ValueError("Search keyword must not be blank")


def format_archive_message(
    m: dict[str, Any],
    *,
    format_time: Callable[[float], str] | None = None,
    include_thread_id: bool = False,
) -> dict[str, Any]:
    """Format an Archive message row into the canonical Reader JSON message shape."""
    ts = m["timestamp"]
    out: dict[str, Any] = {
        "id": m["id"],
        "conversation_id": m["conversation_id"],
        "time": format_time(ts) if format_time is not None and ts > 0 else m["time"],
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
    if include_thread_id and m.get("thread_id") is not None:
        out["thread_id"] = m["thread_id"]
    return out


def execute_archive_query(
    args: argparse.Namespace,
    archive: Archive,
    *,
    channel: str,
    resolve_conversation: Callable[[str], tuple[dict[str, Any], list[dict[str, Any]]]],
    exclude_conversations: Collection[str] = (),
    exclude_official: bool = False,
    include_official_ids: Collection[str] | None = None,
    omit_conversations: Collection[str] = (),
    include_conversation_ids: Collection[str] | None = None,
    incremental_recent: bool = False,
    format_time: Callable[[float], str] | None = None,
    include_thread_id: bool = False,
    include_hit_in_quote: bool = False,
) -> dict[str, Any]:
    """Execute one of the four standard Archive query subcommands and return the payload dict."""
    if args.cmd == "conversations":
        convs = archive.query_conversations(
            channel,
            limit=args.limit,
            exclude_official=exclude_official,
            include_official_ids=include_official_ids,
            omit_conversations=omit_conversations,
            include_conversation_ids=include_conversation_ids,
        )
        return {"conversations": convs}

    if args.cmd == "messages":
        conv, alternatives = resolve_conversation(args.conversation)
        msgs, truncated = archive.query_messages(
            channel=channel,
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
            "messages": [
                format_archive_message(m, format_time=format_time, include_thread_id=include_thread_id)
                for m in msgs
            ],
        }
        if alternatives:
            out["alternatives"] = alternatives
        return out

    if args.cmd == "search":
        keywords = list(dict.fromkeys(args.keywords))
        conv_id: str | None = None
        alternatives: list[dict[str, Any]] = []
        if args.conversation:
            conv, alternatives = resolve_conversation(args.conversation)
            conv_id = conv["id"]

        msgs, truncated = archive.search_messages(
            channel=channel,
            keyword=keywords,
            conversation_id=conv_id,
            limit=args.limit,
            start=args.start,
            end=args.end,
            exclude_official=exclude_official,
            include_official_ids=include_official_ids,
            omit_conversations=omit_conversations,
            include_conversation_ids=include_conversation_ids,
        )
        out_messages = []
        for m in msgs:
            fmt = format_archive_message(m, format_time=format_time, include_thread_id=include_thread_id)
            fmt["conversation_name"] = m["conversation_name"]
            fmt["is_group"] = m["is_group"]
            if include_hit_in_quote:
                fmt["hit_in_quote"] = m["hit_in_quote"]
            fmt["matched_keywords"] = m["matched_keywords"]
            out_messages.append(fmt)

        out = {
            "keywords": keywords,
            "truncated": truncated,
            "messages": out_messages,
        }
        if len(keywords) == 1:
            out["keyword"] = keywords[0]
        if alternatives:
            out["alternatives"] = alternatives
        return out

    if args.cmd == "recent":
        msgs, truncated, excluded_messages = archive.query_recent_messages(
            channel=channel,
            since=args.since,
            limit=args.limit,
            exclude_conversations=exclude_conversations,
            exclude_official=exclude_official,
            include_official_ids=include_official_ids,
            omit_conversations=omit_conversations,
            include_conversation_ids=include_conversation_ids,
            incremental=incremental_recent,
        )
        return {
            "since": args.since,
            "truncated": truncated,
            "excluded_messages": excluded_messages,
            "messages": [
                format_archive_message(m, format_time=format_time, include_thread_id=include_thread_id)
                for m in msgs
            ],
        }

    raise ValueError(f"Unsupported command: {args.cmd}")
