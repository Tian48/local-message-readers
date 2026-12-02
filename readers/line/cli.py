"""LINE reader CLI."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from readers.archive import Archive
from readers.line.sync import refresh_line
from readers.refresh import add_refresh_flags, validate_refresh_flags
from readers.settings import SETTINGS_HELP
from readers.settings import configure as configure_settings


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
    return p


def _run(args: argparse.Namespace) -> dict[str, Any]:
    if args.cmd == "conversations":
        if args.limit <= 0:
            raise ValueError("--limit must be positive")
        archive = Archive(args.archive_path)
        refresh_outcome, _refresh_failures = refresh_line(
            archive,
            db_path=args.db_path,
            force_refresh=getattr(args, "refresh", False),
            no_refresh=getattr(args, "no_refresh", False),
        )
        if refresh_outcome["status"] == "failed" and not archive.query_conversations("line"):
            raise RuntimeError(
                f"LINE database source error: {refresh_outcome.get('error')} (no conversations in the archive)"
            )
        convs = archive.query_conversations("line", limit=args.limit)
        return {"conversations": convs, "refresh": refresh_outcome}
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
