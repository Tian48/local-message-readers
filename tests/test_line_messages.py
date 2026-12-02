"""Tests for line-reader messages and OpenChat thread replies (issue #30)."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import apsw
from conftest import write_settings

import key_extractor
from readers.line.cli import main as line_main

TEST_PASSPHRASE = "0123456789abcdef0123456789abcdef"


def _open_encrypted_rw(path: Path, passphrase: str = TEST_PASSPHRASE) -> apsw.Connection:
    conn = apsw.Connection(str(path))
    conn.execute("PRAGMA cipher='aes128cbc';")
    conn.execute(f"PRAGMA key='{passphrase}';")
    return conn


def _create_line_messages_db(path: Path, *, include_profile: bool = True) -> None:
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
        if include_profile:
            conn.execute("INSERT INTO _profile VALUES ('u_self_fictional', 'Fictional Self');")
        conn.execute("""
            INSERT INTO _contact VALUES
                ('u_alice_1', 'Alice Fictional', NULL, 0, 0),
                ('u_alice_2', 'Alice Fictional', NULL, 0, 0),
                ('u_bob_fictional', 'Bob Original', 'Bob Custom', 0, 0);
        """)
        conn.execute("""
            INSERT INTO _groupChat VALUES
                ('c_group_dup_1', 'Duplicate Group'),
                ('c_group_dup_2', 'Duplicate Group');
        """)
        conn.execute("""
            INSERT INTO _squareChat VALUES
                ('s_open_main', 'sq_fictional', 'Fictional OpenChat'),
                ('s_open_subtalk', 'sq_fictional', 'Fictional Sub-Talk');
        """)
        conn.execute("""
            INSERT INTO _squareMember VALUES
                ('m_sq_1', 'OpenChat Member One'),
                ('m_sq_self', 'Fictional Self');
        """)
        conn.execute("""
            INSERT INTO _squareThread VALUES
                ('t_thread_1', 's_open_main', 'msg_open_root');
        """)
        conn.execute("""
            INSERT INTO _chat VALUES
                ('u_alice_1', 1761297100000, 0),
                ('u_alice_2', 1761297200000, 0),
                ('u_bob_fictional', 1761297300000, 0),
                ('c_group_dup_1', 1761297110000, 0),
                ('c_group_dup_2', 1761297120000, 0),
                ('s_open_main', 1761297200000, 0),
                ('s_open_subtalk', 1761297210000, 0),
                ('t_thread_1', 1761297250000, 0);
        """)
        conn.execute("""
            INSERT INTO _message VALUES
                ('msg_open_root', 's_open_main', 'm_sq_1', 1761297200000, 'Root post', 0, NULL),
                ('msg_open_reply', 't_thread_1', 'm_sq_1', 1761297250000, 'Thread reply text', 0, NULL),
                ('msg_open_sub', 's_open_subtalk', 'm_sq_1', 1761297260000, 'Subtalk message', 0, NULL),
                ('msg_bob_1', 'u_bob_fictional', 'u_self_fictional', 1761297000000, 'From self', 0, NULL),
                ('msg_bob_2', 'u_bob_fictional', 'u_bob_fictional', 1761297010000, NULL, 7, '{"STKID": "1"}'),
                ('msg_bob_3', 'u_bob_fictional', 'u_bob_fictional', 1761297020000, NULL, 1, NULL),
                ('msg_bob_4', 'u_bob_fictional', 'u_bob_fictional', 1761297030000, NULL, 14, '{"FILE_NAME": "spec.pdf"}'),
                ('msg_bob_5', 'u_bob_fictional', 'u_bob_fictional', 1761297040000, NULL, 6, NULL),
                ('msg_bob_6', 'u_bob_fictional', '', 1761297050000, NULL, 18, NULL),
                ('msg_alice_1', 'u_alice_1', 'u_alice_1', 1761297100000, 'Older Alice', 0, NULL),
                ('msg_alice_2', 'u_alice_2', 'u_alice_2', 1761297200000, 'Newer Alice', 0, NULL);
        """)
    finally:
        conn.close()


def test_openchat_thread_replies_attached_to_parent_and_main_timeline_has_no_thread_id(
    tmp_path, monkeypatch, capsys
):
    db_file = tmp_path / "line_fictional.edb"
    _create_line_messages_db(db_file)
    settings_file = write_settings(tmp_path, archive_path=tmp_path / "archive.db", line_db_path=db_file)
    monkeypatch.setattr(key_extractor, "extract_key", lambda *_args, **_kwargs: TEST_PASSPHRASE)

    code = line_main(["--settings", str(settings_file), "messages", "Fictional OpenChat"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)

    assert payload["conversation"]["id"] == "s_open_main"
    assert payload["truncated"] is False
    msgs = payload["messages"]
    assert [m["id"] for m in msgs] == ["msg_open_root", "msg_open_reply"]

    # Main-timeline message has no thread_id key
    assert "thread_id" not in msgs[0]
    assert msgs[0]["sender"] == "OpenChat Member One"
    assert msgs[0]["text"] == "Root post"

    # Thread reply is attached to parent conversation with thread_id
    assert msgs[1]["conversation_id"] == "s_open_main"
    assert msgs[1]["thread_id"] == "t_thread_1"
    assert msgs[1]["text"] == "Thread reply text"

    # Sub-talk remains a separate conversation
    code = line_main(["--settings", str(settings_file), "messages", "s_open_subtalk"])
    assert code == 0
    sub_payload = json.loads(capsys.readouterr().out)
    assert [m["id"] for m in sub_payload["messages"]] == ["msg_open_sub"]
    assert "thread_id" not in sub_payload["messages"][0]


def test_is_self_types_placeholders_and_adr0010_time_formatting(tmp_path, monkeypatch, capsys):
    db_file = tmp_path / "line_fictional.edb"
    _create_line_messages_db(db_file)
    settings_file = write_settings(tmp_path, archive_path=tmp_path / "archive.db", line_db_path=db_file)
    monkeypatch.setattr(key_extractor, "extract_key", lambda *_args, **_kwargs: TEST_PASSPHRASE)

    code = line_main(["--settings", str(settings_file), "messages", "u_bob_fictional"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    msgs = payload["messages"]

    assert len(msgs) == 6
    # Self message
    assert msgs[0]["is_self"] is True
    assert msgs[0]["sender"] == "Fictional Self"
    assert msgs[0]["type"] == "text"
    assert msgs[0]["text"] == "From self"

    # Overridden contact display name & placeholders
    assert msgs[1]["is_self"] is False
    assert msgs[1]["sender"] == "Bob Custom"
    assert msgs[1]["type"] == "sticker"
    assert msgs[1]["text"] == "[sticker]"

    assert msgs[2]["type"] == "image"
    assert msgs[2]["text"] == "[image]"

    assert msgs[3]["type"] == "file"
    assert msgs[3]["text"] == "[file: spec.pdf]"
    assert msgs[3]["files"] == ["spec.pdf"]

    assert msgs[4]["type"] == "call"
    assert msgs[4]["text"] == "[call]"

    assert msgs[5]["type"] == "system"
    assert msgs[5]["text"] == "[system]"
    assert msgs[5]["is_self"] is False

    # ADR-0010: ISO 8601 with local offset and epoch seconds timestamp
    dt = datetime.fromisoformat(msgs[0]["time"])
    assert dt.tzinfo is not None
    assert msgs[0]["timestamp"] == 1761297000
    assert int(dt.timestamp()) == msgs[0]["timestamp"]


def test_is_self_false_when_profile_missing(tmp_path, monkeypatch, capsys):
    db_file = tmp_path / "line_no_profile.edb"
    _create_line_messages_db(db_file, include_profile=False)
    settings_file = write_settings(tmp_path, archive_path=tmp_path / "archive.db", line_db_path=db_file)
    monkeypatch.setattr(key_extractor, "extract_key", lambda *_args, **_kwargs: TEST_PASSPHRASE)

    code = line_main(["--settings", str(settings_file), "messages", "u_bob_fictional"])
    assert code == 0
    msgs = json.loads(capsys.readouterr().out)["messages"]
    assert all(m["is_self"] is False for m in msgs)


def test_removed_message_stays_in_archive_and_reread_does_not_duplicate(tmp_path, monkeypatch, capsys):
    db_file = tmp_path / "line_fictional.edb"
    _create_line_messages_db(db_file)
    settings_file = write_settings(tmp_path, archive_path=tmp_path / "archive.db", line_db_path=db_file)
    monkeypatch.setattr(key_extractor, "extract_key", lambda *_args, **_kwargs: TEST_PASSPHRASE)

    # First read ingests all 6 messages
    assert line_main(["--settings", str(settings_file), "messages", "u_bob_fictional"]) == 0
    first_msgs = json.loads(capsys.readouterr().out)["messages"]
    assert len(first_msgs) == 6

    # Re-read without changes: no duplicates, no errors
    assert line_main(["--settings", str(settings_file), "--refresh", "messages", "u_bob_fictional"]) == 0
    second_msgs = json.loads(capsys.readouterr().out)["messages"]
    assert len(second_msgs) == 6
    assert [m["id"] for m in second_msgs] == [m["id"] for m in first_msgs]

    # Remove a message from the synthetic LINE database
    conn = _open_encrypted_rw(db_file)
    try:
        conn.execute("DELETE FROM _message WHERE _id = 'msg_bob_2'")
    finally:
        conn.close()

    # Running again keeps the removed message in the archive output
    assert line_main(["--settings", str(settings_file), "--refresh", "messages", "u_bob_fictional"]) == 0
    third_msgs = json.loads(capsys.readouterr().out)["messages"]
    assert len(third_msgs) == 6
    assert any(m["id"] == "msg_bob_2" and m["text"] == "[sticker]" for m in third_msgs)


def test_limit_truncated_unknown_and_ambiguous_name_resolution(tmp_path, monkeypatch, capsys):
    db_file = tmp_path / "line_fictional.edb"
    _create_line_messages_db(db_file)
    settings_file = write_settings(tmp_path, archive_path=tmp_path / "archive.db", line_db_path=db_file)
    monkeypatch.setattr(key_extractor, "extract_key", lambda *_args, **_kwargs: TEST_PASSPHRASE)

    # --limit keeps newest N messages ordered oldest to newest, and sets truncated=True
    assert line_main(["--settings", str(settings_file), "messages", "u_bob_fictional", "--limit", "2"]) == 0
    limited = json.loads(capsys.readouterr().out)
    assert limited["truncated"] is True
    assert [m["id"] for m in limited["messages"]] == ["msg_bob_5", "msg_bob_6"]

    # An ambiguous 1:1 name requires an explicit id even when last_time differs.
    assert line_main(["--settings", str(settings_file), "messages", "Alice Fictional"]) == 1
    ambig_1to1 = json.loads(capsys.readouterr().out)
    assert {a["id"] for a in ambig_1to1["alternatives"]} == {"u_alice_1", "u_alice_2"}
    assert "messages" not in ambig_1to1

    # Ambiguous group name returns JSON error (exit 1)
    assert line_main(["--settings", str(settings_file), "messages", "Duplicate Group"]) == 1
    group_err = json.loads(capsys.readouterr().out)
    assert "c_group_dup_1" in group_err["error"]
    assert "c_group_dup_2" in group_err["error"]
    assert {a["id"] for a in group_err["alternatives"]} == {"c_group_dup_1", "c_group_dup_2"}

    # Unknown conversation returns JSON error (exit 1)
    assert line_main(["--settings", str(settings_file), "messages", "No Such Conversation"]) == 1
    unknown_err = json.loads(capsys.readouterr().out)
    assert "Conversation not found" in unknown_err["error"]


def test_malformed_metadata_records_failure_and_skips_clean_refresh_token(tmp_path, monkeypatch, capsys):
    from readers.archive import Archive

    db_file = tmp_path / "line_fictional.edb"
    _create_line_messages_db(db_file)
    archive_path = tmp_path / "archive.db"
    settings_file = write_settings(tmp_path, archive_path=archive_path, line_db_path=db_file)
    monkeypatch.setattr(key_extractor, "extract_key", lambda *_args, **_kwargs: TEST_PASSPHRASE)
    args = ["--settings", str(settings_file)]
    assert line_main([*args, "messages", "u_bob_fictional"]) == 0
    previous = json.loads(capsys.readouterr().out)
    assert previous["refresh"]["status"] == "ok"
    assert previous["messages"]
    conn = _open_encrypted_rw(db_file)
    try:
        conn.execute(
            "INSERT INTO _message VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("msg_bob_bad_json", "u_bob_fictional", "u_bob_fictional", 1761297060000, None, 14, "{broken"),
        )
        conn.execute(
            "INSERT INTO _message VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("msg_bob_non_obj", "u_bob_fictional", "u_bob_fictional", 1761297070000, None, 14, "[1, 2]"),
        )
        conn.execute(
            "INSERT INTO _message VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("msg_alice_text", "u_alice_2", "u_alice_2", 1761297071000, "Readable text", 0, "{broken"),
        )
    finally:
        conn.close()

    code = line_main([*args, "--refresh", "messages", "u_bob_fictional"])
    assert code == 1
    payload = json.loads(capsys.readouterr().out)
    assert len(payload["failures"]) == 2
    assert any("msg_bob_bad_json" in f for f in payload["failures"])
    assert any("msg_bob_non_obj" in f for f in payload["failures"])
    assert "u_bob_fictional" in payload["error"]
    assert payload["refresh"]["status"] == "partial"
    assert payload["refresh"]["current_up_to"] == previous["refresh"]["current_up_to"]
    assert line_main([*args, "--no-refresh", "messages", "u_bob_fictional"]) == 0
    archived = json.loads(capsys.readouterr().out)
    assert archived["messages"] == previous["messages"]
    assert line_main([*args, "recent", "--since", "0"]) == 0
    recent = json.loads(capsys.readouterr().out)
    assert all(m["conversation_id"] != "u_bob_fictional" for m in recent["messages"])
    assert any(m["id"] == "msg_alice_text" for m in recent["messages"])
    # Rule A2: refresh with failures must not leave a clean-refresh token
    assert Archive(archive_path).get_clean_refresh("line") is None


def test_subsecond_timestamp_preserves_milliseconds_for_end_round_trip(tmp_path, monkeypatch, capsys):
    db_file = tmp_path / "line_fictional.edb"
    _create_line_messages_db(db_file)
    conn = _open_encrypted_rw(db_file)
    try:
        conn.execute(
            "INSERT INTO _message VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("msg_alice_ms", "u_alice_2", "u_alice_2", 1761297000123, "Subsecond Alice", 0, None),
        )
    finally:
        conn.close()

    settings_file = write_settings(tmp_path, archive_path=tmp_path / "archive.db", line_db_path=db_file)
    monkeypatch.setattr(key_extractor, "extract_key", lambda *_args, **_kwargs: TEST_PASSPHRASE)

    assert line_main(["--settings", str(settings_file), "messages", "u_alice_2"]) == 0
    msgs = json.loads(capsys.readouterr().out)["messages"]
    ms_msg = next(m for m in msgs if m["id"] == "msg_alice_ms")
    assert ms_msg["timestamp"] == 1761297000.123
    assert ".123" in ms_msg["time"]

    # Passing the exact emitted `time` back as --end must still include the message
    assert line_main(["--settings", str(settings_file), "--no-refresh", "messages", "u_alice_2", "--end", ms_msg["time"]]) == 0
    bounded = json.loads(capsys.readouterr().out)["messages"]
    assert [m["id"] for m in bounded] == ["msg_alice_ms"]


def test_malformed_message_time_and_unknown_conversation_are_refresh_failures(tmp_path, monkeypatch, capsys):
    db_file = tmp_path / "line_fictional.edb"
    _create_line_messages_db(db_file)
    settings = write_settings(tmp_path, line_db_path=db_file)
    monkeypatch.setattr(key_extractor, "extract_key", lambda *_args, **_kwargs: TEST_PASSPHRASE)
    args = ["--settings", str(settings), "--refresh", "recent", "--since", "-1"]
    assert line_main(args) == 0
    before = json.loads(capsys.readouterr().out)
    assert before["refresh"]["status"] == "ok"

    conn = _open_encrypted_rw(db_file)
    try:
        conn.execute(
            "INSERT INTO _message VALUES ('msg_no_time', 'u_bob_fictional', 'u_bob_fictional', NULL, 'Text', 0, NULL)"
        )
        conn.execute(
            "INSERT INTO _message VALUES ('msg_fraction_ms', 'u_bob_fictional', 'u_bob_fictional', "
            "1761297000123.125, 'Text', 0, NULL)"
        )
    finally:
        conn.close()
    assert line_main(args) == 0
    partial = json.loads(capsys.readouterr().out)
    assert partial["refresh"]["status"] == "partial"
    assert any("msg_no_time" in failure for failure in partial["failures"])
    assert any("msg_fraction_ms" in failure for failure in partial["failures"])
    assert all(m["conversation_id"] != "u_bob_fictional" for m in partial["messages"])

    conn = _open_encrypted_rw(db_file)
    try:
        conn.execute(
            "INSERT INTO _message VALUES ('msg_no_chat', '', 'u_bob_fictional', 1761297000000, 'Text', 0, NULL)"
        )
    finally:
        conn.close()
    assert line_main(args) == 1
    failed = json.loads(capsys.readouterr().out)
    assert failed["refresh"]["status"] == "failed"
    assert failed["refresh"]["current_up_to"] == before["refresh"]["current_up_to"]
    assert "msg_no_chat" in failed["error"]
    assert "messages" not in failed

    conn = _open_encrypted_rw(db_file)
    try:
        conn.execute("DELETE FROM _message WHERE _id = 'msg_no_chat'")
        conn.execute("INSERT INTO _squareThread (_threadMid, _chatMid) VALUES ('t_invalid_parent', NULL)")
    finally:
        conn.close()
    assert line_main(args) == 1
    failed_thread = json.loads(capsys.readouterr().out)
    assert failed_thread["refresh"]["status"] == "failed"
    assert "parent conversation id" in failed_thread["error"]
