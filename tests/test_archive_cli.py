"""Direct interface tests for readers.archive_cli and shared Archive-backed Reader CLI behavior."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from readers.archive import Archive
from readers.archive_cli import (
    add_archive_common_flags,
    add_archive_query_subcommands,
    execute_archive_query,
    format_archive_message,
    validate_pagination,
    validate_query_args,
)
from readers.teams.cli import main as teams_main


def _build_test_parser() -> argparse.ArgumentParser:
    sub_common = argparse.ArgumentParser(add_help=False)
    add_archive_common_flags(sub_common, suppress_defaults=True)
    p = argparse.ArgumentParser(prog="test-reader")
    add_archive_common_flags(p, suppress_defaults=False)
    sub = p.add_subparsers(dest="cmd", required=True)
    add_archive_query_subcommands(sub, parents=[sub_common])
    return p


def _seed_archive(db_path: Path) -> Archive:
    archive = Archive(db_path=db_path)
    archive.ingest_conversations(
        "demo",
        [
            {
                "id": "conv_a",
                "name": "Project Alpha",
                "is_group": True,
                "unread": False,
                "last_time": "2026-11-10T10:02:00+08:00",
                "last_timestamp": 1794276120.0,
                "version": 1.0,
                "is_official": False,
            },
            {
                "id": "conv_b",
                "name": "Alex Rivera",
                "is_group": False,
                "unread": False,
                "last_time": "2026-11-10T10:03:00+08:00",
                "last_timestamp": 1794276180.0,
                "version": 1.0,
                "is_official": False,
            },
            {
                "id": "conv_official",
                "name": "Official Notice",
                "is_group": False,
                "unread": False,
                "last_time": "2026-11-10T10:04:00+08:00",
                "last_timestamp": 1794276240.0,
                "version": 1.0,
                "is_official": True,
            },
        ],
        source="local",
    )
    archive.ingest_messages(
        "demo",
        [
            {
                "id": "m1",
                "conversation_id": "conv_a",
                "time": "2026-11-10T10:00:00+08:00",
                "timestamp": 1794276000.0,
                "sender_id": "u_pat",
                "sender": "Pat",
                "is_self": False,
                "type": "text",
                "text": "Invoice ready for dispatch",
                "edited": False,
                "deleted": False,
                "files": [],
                "attachments": [],
                "quoted": None,
                "thread_id": "thread_1",
                "version": 1.0,
            },
            {
                "id": "m2",
                "conversation_id": "conv_a",
                "time": "2026-11-10T10:01:00+08:00",
                "timestamp": 1794276060.0,
                "sender_id": "u_sam",
                "sender": "Sam",
                "is_self": True,
                "type": "text",
                "text": "Confirmed",
                "edited": False,
                "deleted": False,
                "files": [],
                "attachments": [],
                "quoted": {"sender": "Pat", "text": "shipment manifest"},
                "version": 1.0,
            },
            {
                "id": "m3",
                "conversation_id": "conv_b",
                "time": "2026-11-10T10:03:00+08:00",
                "timestamp": 1794276180.0,
                "sender_id": "u_alex",
                "sender": "Alex Rivera",
                "is_self": False,
                "type": "text",
                "text": "Invoice approved",
                "edited": False,
                "deleted": False,
                "files": [],
                "attachments": [],
                "quoted": None,
                "version": 1.0,
            },
            {
                "id": "m_off",
                "conversation_id": "conv_official",
                "time": "2026-11-10T10:04:00+08:00",
                "timestamp": 1794276240.0,
                "sender_id": "u_off",
                "sender": "Official Notice",
                "is_self": False,
                "type": "text",
                "text": "Invoice digest",
                "edited": False,
                "deleted": False,
                "files": [],
                "attachments": [],
                "quoted": None,
                "version": 1.0,
            },
        ],
        source="local",
    )
    return archive


def test_parser_flags_and_subcommand_defaults() -> None:
    parser = _build_test_parser()

    c_args = parser.parse_args(["--no-refresh", "conversations"])
    assert c_args.cmd == "conversations"
    assert c_args.limit == 20
    assert c_args.no_refresh is True
    assert c_args.refresh is False

    m_args = parser.parse_args(["messages", "Project Alpha", "--refresh", "--start", "2026-11-01"])
    assert m_args.cmd == "messages"
    assert m_args.limit == 50
    assert m_args.offset == 0
    assert m_args.start == "2026-11-01"
    assert m_args.end == ""
    assert m_args.refresh is True

    s_args = parser.parse_args(["search", "invoice", "manifest", "--archive-path", "a.db"])
    assert s_args.cmd == "search"
    assert s_args.keywords == ["invoice", "manifest"]
    assert s_args.limit == 20
    assert s_args.archive_path == "a.db"

    r_args = parser.parse_args(["recent", "--since", "2026-11-10T10:00:00+08:00"])
    assert r_args.cmd == "recent"
    assert r_args.limit == 100


def test_validate_pagination_and_query_args() -> None:
    validate_pagination(1, 0)
    with pytest.raises(ValueError, match="limit must be greater than 0"):
        validate_pagination(0)
    with pytest.raises(ValueError, match="offset must not be less than 0"):
        validate_pagination(10, -1)

    validate_query_args(argparse.Namespace(cmd="download", limit=0, offset=-1))
    validate_query_args(argparse.Namespace(cmd="search", limit=5, keywords=["invoice"]))

    with pytest.raises(ValueError, match="limit must be greater than 0"):
        validate_query_args(argparse.Namespace(cmd="conversations", limit=0))
    with pytest.raises(ValueError, match="offset must not be less than 0"):
        validate_query_args(argparse.Namespace(cmd="messages", limit=5, offset=-1))
    with pytest.raises(ValueError, match="Search keyword must not be blank"):
        validate_query_args(argparse.Namespace(cmd="search", limit=5, keywords=["invoice", "   "]))


def test_format_archive_message_fields_time_and_thread_id() -> None:
    base = {
        "id": "m1",
        "conversation_id": "conv_a",
        "time": "2026-11-10T10:00:00+08:00",
        "timestamp": 1794276000.0,
        "sender_id": "u_pat",
        "sender": "Pat",
        "is_self": False,
        "type": "text",
        "text": "hello",
        "edited": False,
        "deleted": False,
        "files": [],
        "attachments": [],
        "quoted": None,
        "sources": ["local"],
        "thread_id": "thread_1",
    }

    plain = format_archive_message(base)
    assert set(plain) == {
        "id",
        "conversation_id",
        "time",
        "timestamp",
        "sender_id",
        "sender",
        "is_self",
        "type",
        "text",
        "edited",
        "deleted",
        "files",
        "attachments",
        "quoted",
        "sources",
    }
    assert isinstance(plain["timestamp"], int)
    assert "thread_id" not in plain

    with_thread = format_archive_message(
        {**base, "timestamp": 1794276000.25},
        format_time=lambda ts: f"fmt:{ts}",
        include_thread_id=True,
    )
    assert with_thread["time"] == "fmt:1794276000.25"
    assert with_thread["timestamp"] == 1794276000.25
    assert with_thread["thread_id"] == "thread_1"

    zero_ts = format_archive_message({**base, "timestamp": 0}, format_time=lambda ts: f"fmt:{ts}")
    assert zero_ts["time"] == "2026-11-10T10:00:00+08:00"


def test_execute_archive_query_covers_all_subcommands(tmp_path: Path) -> None:
    archive = _seed_archive(tmp_path / "archive.db")
    parser = _build_test_parser()

    def _resolve(arg: str) -> tuple[dict, list[dict]]:
        conv = archive.get_conversation("demo", arg)
        assert conv is not None
        return conv, [{"id": "conv_alt", "last_time": "2026-11-09T09:00:00+08:00"}]

    # conversations with official filtering + omit_conversations
    convs_out = execute_archive_query(
        parser.parse_args(["conversations", "--limit", "10"]),
        archive,
        channel="demo",
        resolve_conversation=_resolve,
        exclude_official=True,
        omit_conversations={"conv_b"},
    )
    assert [c["id"] for c in convs_out["conversations"]] == ["conv_a"]

    # messages with alternatives and thread_id
    msgs_out = execute_archive_query(
        parser.parse_args(["messages", "conv_a", "--limit", "10"]),
        archive,
        channel="demo",
        resolve_conversation=_resolve,
        include_thread_id=True,
    )
    assert msgs_out["conversation"]["id"] == "conv_a"
    assert msgs_out["truncated"] is False
    assert [m["id"] for m in msgs_out["messages"]] == ["m1", "m2"]
    assert msgs_out["messages"][0]["thread_id"] == "thread_1"
    assert msgs_out["alternatives"] == [{"id": "conv_alt", "last_time": "2026-11-09T09:00:00+08:00"}]

    # search single keyword emits backward-compat 'keyword' and optional 'hit_in_quote'
    search_single = execute_archive_query(
        parser.parse_args(["search", "manifest"]),
        archive,
        channel="demo",
        resolve_conversation=_resolve,
        exclude_official=True,
        include_hit_in_quote=True,
    )
    assert search_single["keyword"] == "manifest"
    assert search_single["keywords"] == ["manifest"]
    assert [m["id"] for m in search_single["messages"]] == ["m2"]
    assert search_single["messages"][0]["hit_in_quote"] is True

    # search multi-keyword deduplicates and omits 'keyword'
    search_multi = execute_archive_query(
        parser.parse_args(["search", "Invoice", "Invoice", "manifest"]),
        archive,
        channel="demo",
        resolve_conversation=_resolve,
        exclude_official=True,
        include_official_ids=["conv_official"],
        include_hit_in_quote=False,
    )
    assert "keyword" not in search_multi
    assert search_multi["keywords"] == ["Invoice", "manifest"]
    assert [m["id"] for m in search_multi["messages"]] == ["m1", "m2", "m3", "m_off"]
    assert "hit_in_quote" not in search_multi["messages"][0]

    # recent with exclude_conversations and incremental_recent=True
    recent_out = execute_archive_query(
        parser.parse_args(["recent", "--since", "2026-11-10T10:00:00+08:00", "--limit", "10"]),
        archive,
        channel="demo",
        resolve_conversation=_resolve,
        exclude_conversations=["conv_b"],
        exclude_official=True,
        incremental_recent=True,
    )
    assert recent_out["excluded_messages"] == 1
    assert [m["id"] for m in recent_out["messages"]] == ["m2"]

    with pytest.raises(ValueError, match="Unsupported command"):
        execute_archive_query(
            argparse.Namespace(cmd="unknown"),
            archive,
            channel="demo",
            resolve_conversation=_resolve,
        )


def test_teams_blank_search_fails_before_refresh(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    called = False

    def _fail_if_called(*_args, **_kwargs):
        nonlocal called
        called = True
        raise AssertionError("ingest_cache should not run for blank search keywords")

    monkeypatch.setattr("readers.teams.cli.ingest_cache", _fail_if_called)
    arc_path = tmp_path / "archive.db"
    profile_dir = tmp_path / "profile"
    profile_dir.mkdir()

    code = teams_main(
        [
            "--archive-path",
            str(arc_path),
            "--profile-dir",
            str(profile_dir),
            "--refresh",
            "search",
            "   ",
        ]
    )
    out = json.loads(capsys.readouterr().out)
    assert code == 1
    assert set(out) == {"error"}
    assert "blank" in out["error"].lower()
    assert called is False


@pytest.mark.parametrize(
    ("argv_main", "since_word", "limit_word"),
    [("line", "Exclusive", "tied at the page boundary"), ("teams", "Inclusive", "Maximum number of results")],
)
def test_recent_help_matches_each_readers_since_contract(
    argv_main: str, since_word: str, limit_word: str, capsys: pytest.CaptureFixture[str]
) -> None:
    # LINE's recent is incremental (strictly after --since); Teams' recent includes --since
    from readers.line.cli import main as line_main

    entry = line_main if argv_main == "line" else teams_main
    with pytest.raises(SystemExit):
        entry(["recent", "--help"])
    help_text = " ".join(capsys.readouterr().out.split())
    assert since_word in help_text
    assert limit_word in help_text
