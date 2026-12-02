"""Tests for line-reader search, recent, and line_exclude_conversations (issue #31)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import apsw
import pytest
from conftest import write_settings

import key_extractor
from readers.archive import Archive
from readers.line.cli import main as line_main

TEST_PASSPHRASE = "0123456789abcdef0123456789abcdef"


def _open_encrypted_rw(path: Path, passphrase: str = TEST_PASSPHRASE) -> apsw.Connection:
    conn = apsw.Connection(str(path))
    conn.execute("PRAGMA cipher='aes128cbc';")
    conn.execute(f"PRAGMA key='{passphrase}';")
    return conn


def _create_line_db(path: Path) -> None:
    """Create a synthetic encrypted LINE 26.6 .edb fixture with fictional data."""
    conn = _open_encrypted_rw(path)
    try:
        conn.execute("""
            CREATE TABLE _chat (
                _id TEXT PRIMARY KEY,
                _lastUpdatedTime INTEGER,
                _unreadCount INTEGER
            );
            CREATE TABLE _contact (
                _mid TEXT PRIMARY KEY,
                _displayName TEXT,
                _displayNameOverridden TEXT,
                _userType INTEGER,
                _type INTEGER
            );
            CREATE TABLE _groupChat (
                _chatMid TEXT PRIMARY KEY,
                _chatName TEXT
            );
            CREATE TABLE _room (
                _mid TEXT PRIMARY KEY
            );
            CREATE TABLE _squareChat (
                _squareChatMid TEXT PRIMARY KEY,
                _squareMid TEXT,
                _name TEXT
            );
            CREATE TABLE _squareMember (
                _squareMemberMid TEXT PRIMARY KEY,
                _displayName TEXT
            );
            CREATE TABLE _squareThread (
                _threadMid TEXT PRIMARY KEY,
                _chatMid TEXT,
                _messageId TEXT
            );
            CREATE TABLE _message (
                _id TEXT PRIMARY KEY,
                _chatId TEXT,
                _from TEXT,
                _createdTime INTEGER,
                _text TEXT,
                _contentType INTEGER,
                _contentMetadata TEXT
            );
            CREATE TABLE _profile (
                _mid TEXT PRIMARY KEY,
                _displayName TEXT
            );
        """)
        conn.execute("INSERT INTO _profile VALUES ('u_self_fictional', 'Fictional Self');")
        conn.execute("""
            INSERT INTO _contact VALUES
                ('u_alice_fictional', 'Alice Fictional', NULL, 0, 0);
        """)
        conn.execute("""
            INSERT INTO _groupChat VALUES
                ('c_logistics_fictional', 'Fictional Logistics Group'),
                ('c_noisy_fictional', 'Noisy Fictional Group');
        """)
        conn.execute("""
            INSERT INTO _squareChat VALUES
                ('s_open_fictional', 'sq_fictional', 'Fictional OpenChat');
        """)
        conn.execute("""
            INSERT INTO _squareMember VALUES
                ('m_sq_1', 'OpenChat Member One');
        """)
        conn.execute("""
            INSERT INTO _squareThread VALUES
                ('t_thread_fictional', 's_open_fictional', 'msg_open_root');
        """)
        # Base epoch ms: 1761297000000 (2025-10-24T17:10:00+08:00)
        conn.execute("""
            INSERT INTO _chat VALUES
                ('u_alice_fictional', 1761297300000, 0),
                ('c_logistics_fictional', 1761297200000, 0),
                ('c_noisy_fictional', 1761297350000, 0),
                ('s_open_fictional', 1761297250000, 0),
                ('t_thread_fictional', 1761297250500, 0);
        """)
        conn.execute("""
            INSERT INTO _message VALUES
                ('msg_old_excluded', 'c_noisy_fictional', 'u_alice_fictional', 1761293400000, 'Before since excluded', 0, NULL),
                ('msg_dm_1', 'u_alice_fictional', 'u_alice_fictional', 1761297060000, '海運提單已寄出', 0, NULL),
                ('msg_ex_1', 'c_noisy_fictional', 'u_alice_fictional', 1761297120000, 'Excluded 1 電放', 0, NULL),
                ('msg_grp_1', 'c_logistics_fictional', 'u_alice_fictional', 1761297180000, '請確認電放單號與提單草稿', 0, NULL),
                ('msg_ex_2', 'c_noisy_fictional', 'u_alice_fictional', 1761297240000, 'Excluded 2', 0, NULL),
                ('msg_open_root', 's_open_fictional', 'm_sq_1', 1761297245000, '公告：本週船期更新', 0, NULL),
                ('msg_open_reply', 't_thread_fictional', 'm_sq_1', 1761297250500, '討論串回覆：提單附件已補齊', 0, NULL),
                ('msg_ex_3', 'c_noisy_fictional', 'u_alice_fictional', 1761297350000, 'Excluded 3', 0, NULL);
        """)
    finally:
        conn.close()


def _run_line(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    db_file: Path,
    arc_file: Path,
    *cli_args: str,
    exclude: list[str] | None = None,
) -> tuple[int, dict[str, Any]]:
    extra = {"line_exclude_conversations": exclude} if exclude is not None else {}
    settings_file = write_settings(tmp_path, archive_path=arc_file, line_db_path=db_file, **extra)
    monkeypatch.setattr(key_extractor, "extract_key", lambda *_args, **_kwargs: TEST_PASSPHRASE)
    code = line_main(["--settings", str(settings_file), *cli_args])
    out = json.loads(capsys.readouterr().out)
    return code, out


def test_line_search_chinese_and_thread_replies(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    db_file = tmp_path / "line.edb"
    arc_file = tmp_path / "archive.db"
    _create_line_db(db_file)

    code, out = _run_line(tmp_path, monkeypatch, capsys, db_file, arc_file, "search", "提單")
    assert code == 0
    assert out["keyword"] == "提單"
    assert out["keywords"] == ["提單"]
    assert out["truncated"] is False
    assert out["refresh"]["status"] == "ok"
    assert [m["id"] for m in out["messages"]] == ["msg_dm_1", "msg_grp_1", "msg_open_reply"]

    dm_hit, grp_hit, thread_hit = out["messages"]
    assert dm_hit["conversation_name"] == "Alice Fictional"
    assert dm_hit["is_group"] is False
    assert dm_hit["matched_keywords"] == ["提單"]
    assert "thread_id" not in dm_hit

    assert grp_hit["conversation_name"] == "Fictional Logistics Group"
    assert grp_hit["is_group"] is True
    assert grp_hit["matched_keywords"] == ["提單"]
    assert "thread_id" not in grp_hit

    assert thread_hit["conversation_id"] == "s_open_fictional"
    assert thread_hit["conversation_name"] == "Fictional OpenChat"
    assert thread_hit["is_group"] is True
    assert thread_hit["matched_keywords"] == ["提單"]
    assert thread_hit["thread_id"] == "t_thread_fictional"


def test_line_search_multi_keyword_or_dedup_truncated_and_validation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db_file = tmp_path / "line.edb"
    arc_file = tmp_path / "archive.db"
    _create_line_db(db_file)

    code, out = _run_line(
        tmp_path,
        monkeypatch,
        capsys,
        db_file,
        arc_file,
        "search",
        "電放",
        "提單",
        "電放",
        "--limit",
        "2",
    )
    assert code == 0
    assert out["keywords"] == ["電放", "提單"]
    assert "keyword" not in out
    assert out["truncated"] is True
    # 4 total hits (msg_dm_1, msg_ex_1, msg_grp_1, msg_open_reply) -> newest 2 oldest-to-newest
    assert [m["id"] for m in out["messages"]] == ["msg_grp_1", "msg_open_reply"]
    assert out["messages"][0]["matched_keywords"] == ["電放", "提單"]
    assert out["messages"][1]["matched_keywords"] == ["提單"]

    # Conversation filter
    code_conv, out_conv = _run_line(
        tmp_path,
        monkeypatch,
        capsys,
        db_file,
        arc_file,
        "search",
        "提單",
        "--conversation",
        "Fictional OpenChat",
        "--no-refresh",
    )
    assert code_conv == 0
    assert [m["id"] for m in out_conv["messages"]] == ["msg_open_reply"]

    # Blank keyword and non-positive limit rejected
    for bad_args in (("search", ""), ("search", "   "), ("search", "提單", "--limit", "0")):
        bad_code, bad_out = _run_line(tmp_path, monkeypatch, capsys, db_file, arc_file, *bad_args, "--no-refresh")
        assert bad_code != 0
        assert set(bad_out) == {"error"}


def test_line_recent_round_trips_last_time_without_gaps_or_repeats(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db_file = tmp_path / "line.edb"
    arc_file = tmp_path / "archive.db"
    _create_line_db(db_file)

    # First read starting just before msg_open_root (1761297245000 ms = 1761297245 s)
    code1, out1 = _run_line(
        tmp_path,
        monkeypatch,
        capsys,
        db_file,
        arc_file,
        "recent",
        "--since",
        "1761297244.999",
        exclude=["c_noisy_fictional"],
    )
    assert code1 == 0
    assert out1["refresh"]["status"] == "ok"
    assert [m["id"] for m in out1["messages"]] == ["msg_open_root", "msg_open_reply"]
    assert out1["messages"][1]["thread_id"] == "t_thread_fictional"

    # Append a new message in the SAME second as msg_open_reply (1761297250500 -> 1761297250800)
    # and another in a later second (1761297260000)
    conn = _open_encrypted_rw(db_file)
    try:
        conn.execute("""
            INSERT INTO _message VALUES
                ('msg_same_sec', 'u_alice_fictional', 'u_alice_fictional', 1761297250800, '同秒續傳訊息', 0, NULL),
                ('msg_later', 'u_alice_fictional', 'u_alice_fictional', 1761297260000, '後續新訊息', 0, NULL);
        """)
    finally:
        conn.close()

    # Round-trip last message's `time` unchanged
    last_time = out1["messages"][-1]["time"]
    code2, out2 = _run_line(
        tmp_path,
        monkeypatch,
        capsys,
        db_file,
        arc_file,
        "recent",
        "--since",
        last_time,
        "--refresh",
        exclude=["c_noisy_fictional"],
    )
    assert code2 == 0
    assert [m["id"] for m in out2["messages"]] == ["msg_same_sec", "msg_later"]


def test_line_recent_exclude_and_other_commands_ignore_exclude(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db_file = tmp_path / "line.edb"
    arc_file = tmp_path / "archive.db"
    _create_line_db(db_file)

    # Unset and empty exclude -> excluded_messages is 0
    for exclude in (None, []):
        code, out = _run_line(
            tmp_path,
            monkeypatch,
            capsys,
            db_file,
            arc_file,
            "recent",
            "--since",
            "1761297000",
            exclude=exclude,
        )
        assert code == 0
        assert out["excluded_messages"] == 0
        assert out["truncated"] is False
        assert [m["id"] for m in out["messages"]] == [
            "msg_dm_1",
            "msg_ex_1",
            "msg_grp_1",
            "msg_ex_2",
            "msg_open_root",
            "msg_open_reply",
            "msg_ex_3",
        ]

    # Exclude c_noisy_fictional (1 before since, 3 in range) with --limit 4 -> 4 kept, truncated=False, excluded_messages=3
    code_ex, out_ex = _run_line(
        tmp_path,
        monkeypatch,
        capsys,
        db_file,
        arc_file,
        "recent",
        "--since",
        "1761297000",
        "--limit",
        "4",
        "--no-refresh",
        exclude=["c_noisy_fictional"],
    )
    assert code_ex == 0
    assert out_ex["excluded_messages"] == 3
    assert out_ex["truncated"] is False
    assert [m["id"] for m in out_ex["messages"]] == ["msg_dm_1", "msg_grp_1", "msg_open_root", "msg_open_reply"]

    # Truncated kept messages (--limit 2) still reports all 3 excluded in range
    code_trunc, out_trunc = _run_line(
        tmp_path,
        monkeypatch,
        capsys,
        db_file,
        arc_file,
        "recent",
        "--since",
        "1761297000",
        "--limit",
        "2",
        "--no-refresh",
        exclude=["c_noisy_fictional"],
    )
    assert code_trunc == 0
    assert out_trunc["excluded_messages"] == 3
    assert out_trunc["truncated"] is True
    assert [m["id"] for m in out_trunc["messages"]] == ["msg_dm_1", "msg_grp_1"]

    # Unknown excluded conversation id is not an error
    code_unk, out_unk = _run_line(
        tmp_path,
        monkeypatch,
        capsys,
        db_file,
        arc_file,
        "recent",
        "--since",
        "1761297000",
        "--no-refresh",
        exclude=["c_does_not_exist"],
    )
    assert code_unk == 0
    assert out_unk["excluded_messages"] == 0
    assert len(out_unk["messages"]) == 7

    # conversations, messages, and search ignore line_exclude_conversations
    excluded = ["c_noisy_fictional"]
    code_c, out_c = _run_line(tmp_path, monkeypatch, capsys, db_file, arc_file, "conversations", "--no-refresh", exclude=excluded)
    assert code_c == 0
    assert any(c["id"] == "c_noisy_fictional" for c in out_c["conversations"])

    code_m, out_m = _run_line(
        tmp_path, monkeypatch, capsys, db_file, arc_file, "messages", "c_noisy_fictional", "--no-refresh", exclude=excluded
    )
    assert code_m == 0
    assert [m["id"] for m in out_m["messages"]] == ["msg_old_excluded", "msg_ex_1", "msg_ex_2", "msg_ex_3"]

    code_s, out_s = _run_line(
        tmp_path, monkeypatch, capsys, db_file, arc_file, "search", "Excluded", "--no-refresh", exclude=excluded
    )
    assert code_s == 0
    assert [m["id"] for m in out_s["messages"]] == ["msg_old_excluded", "msg_ex_1", "msg_ex_2", "msg_ex_3"]


def test_recent_subsecond_round_trip_excludes_earlier_same_second_message(tmp_path, monkeypatch, capsys):
    db_file = tmp_path / "line_ms.edb"
    _create_line_db(db_file)
    conn = _open_encrypted_rw(db_file)
    try:
        conn.execute(
            "INSERT INTO _message VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("msg_ms_1", "u_alice_fictional", "u_alice_fictional", 1761297000123, "First ms", 0, None),
        )
        conn.execute(
            "INSERT INTO _message VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("msg_ms_2", "u_alice_fictional", "u_alice_fictional", 1761297000456, "Second ms", 0, None),
        )
        conn.execute(
            "INSERT INTO _message VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("msg_ms_3", "u_alice_fictional", "u_alice_fictional", 1761297000789, "Third ms", 0, None),
        )
        conn.execute(
            "INSERT INTO _message VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("msg_ms_3_tied", "u_alice_fictional", "u_alice_fictional", 1761297000789, "Same ms", 0, None),
        )
    finally:
        conn.close()

    arc_file = tmp_path / "archive.db"
    code1, out1 = _run_line(
        tmp_path, monkeypatch, capsys, db_file, arc_file, "messages", "u_alice_fictional"
    )
    assert code1 == 0
    by_id = {m["id"]: m for m in out1["messages"]}
    assert ".123" in by_id["msg_ms_1"]["time"]
    assert ".456" in by_id["msg_ms_2"]["time"]
    assert ".789" in by_id["msg_ms_3"]["time"]

    # Round-tripping msg_ms_2's `time` into `recent --since` must NOT include msg_ms_1 (same second, earlier ms)
    code2, out2 = _run_line(
        tmp_path,
        monkeypatch,
        capsys,
        db_file,
        arc_file,
        "recent",
        "--since",
        by_id["msg_ms_2"]["time"],
        "--limit",
        "1",
        "--no-refresh",
    )
    assert code2 == 0
    assert out2["truncated"] is True
    assert [m["id"] for m in out2["messages"]] == ["msg_ms_3", "msg_ms_3_tied"]
    code3, out3 = _run_line(
        tmp_path, monkeypatch, capsys, db_file, arc_file,
        "recent", "--since", out2["messages"][-1]["time"], "--limit", "1", "--no-refresh",
    )
    assert code3 == 0
    assert [m["id"] for m in out3["messages"]] == ["msg_dm_1"]


def test_recent_repairs_cursor_for_older_archived_message_time(tmp_path, monkeypatch, capsys):
    archive_path = tmp_path / "archive.db"
    db_path = tmp_path / "unused.edb"
    Archive(archive_path).ingest_messages(
        "line",
        [{
            "id": "old_line_message",
            "conversation_id": "u_fictional",
            "time": "2025-10-24T17:10:00+08:00",
            "timestamp": 1761297000.123,
        }],
        source="local",
    )
    code, page = _run_line(
        tmp_path, monkeypatch, capsys, db_path, archive_path,
        "recent", "--since", "1761297000", "--no-refresh",
    )
    assert code == 0
    assert [row["id"] for row in page["messages"]] == ["old_line_message"]
    cursor = page["messages"][-1]["time"]
    assert ".123" in cursor
    code, next_page = _run_line(
        tmp_path, monkeypatch, capsys, db_path, archive_path,
        "recent", "--since", cursor, "--no-refresh",
    )
    assert code == 0
    assert next_page["messages"] == []
