"""Tests for line-reader tracer bullet (issue #28)."""

from __future__ import annotations

import json
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime
from pathlib import Path

import apsw
import pytest
from conftest import settings_args, write_settings

import key_extractor
from readers.archive import Archive
from readers.line.cli import main as line_main
from readers.settings import load_settings

TEST_PASSPHRASE = "0123456789abcdef0123456789abcdef"


def _create_encrypted_line_db(path: Path, passphrase: str = TEST_PASSPHRASE, *, wal: bool = False) -> None:
    """Create a really encrypted synthetic LINE 26.6 .edb fixture with fictional data."""
    conn = apsw.Connection(str(path))
    try:
        conn.execute("PRAGMA cipher='aes128cbc';")
        conn.execute(f"PRAGMA key='{passphrase}';")
        if wal:
            conn.execute("PRAGMA journal_mode=WAL;")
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
                ('u_alice_fictional', 'Alice Fictional', NULL, 0, 0),
                ('u_official_fictional', 'Fictional Bank Bot', NULL, 1, 0);
        """)
        conn.execute("INSERT INTO _groupChat VALUES ('c_group_fictional', 'Fictional Team');")
        conn.execute("INSERT INTO _room VALUES ('r_room_fictional');")
        conn.execute("""
            INSERT INTO _squareChat VALUES
                ('s_open_main', 'sq_fictional', 'Fictional OpenChat'),
                ('s_open_subtalk', 'sq_fictional', 'Fictional Sub-Talk');
        """)
        conn.execute("INSERT INTO _squareMember VALUES ('m_sq_1', 'OpenChat Member');")
        conn.execute("INSERT INTO _squareThread VALUES ('t_thread_fictional', 's_open_main', 'msg_root_1');")
        conn.execute("""
            INSERT INTO _chat VALUES
                ('u_alice_fictional', 1761297240000, 1),
                ('u_official_fictional', 1761297230000, 2),
                ('c_group_fictional', 1761297220000, 0),
                ('r_room_fictional', 1761297210000, 0),
                ('s_open_main', 1761297200000, 3),
                ('s_open_subtalk', 1761297190000, 0),
                ('t_thread_fictional', 1761297250000, 1);
        """)
        conn.execute("""
            INSERT INTO _message VALUES
                ('msg_1', 'u_alice_fictional', 'u_alice_fictional', 1761297240000, 'Hello', 0, NULL),
                ('msg_root_1', 's_open_main', 'm_sq_1', 1761297200000, 'Root', 0, NULL),
                ('msg_reply_1', 't_thread_fictional', 'm_sq_1', 1761297250000, 'Reply', 0, NULL);
        """)
    finally:
        conn.close()


def test_conversations_classifies_26_6_schema_and_archives(tmp_path, monkeypatch, capsys):
    db_file = tmp_path / "line_fictional.edb"
    _create_encrypted_line_db(db_file)
    archive_path = tmp_path / "archive.db"
    settings_file = write_settings(tmp_path, archive_path=archive_path, line_db_path=db_file)

    monkeypatch.setattr(key_extractor, "extract_key", lambda *_args, **_kwargs: TEST_PASSPHRASE)

    code = line_main(["--settings", str(settings_file), "conversations"])
    assert code == 0

    payload = json.loads(capsys.readouterr().out)
    convs = {c["id"]: c for c in payload["conversations"]}

    # OpenChat thread must not appear as a conversation
    assert "t_thread_fictional" not in convs

    # All 6 real conversation kinds appear: 1:1, official 1:1, group, room, OpenChat main, OpenChat sub-talk
    assert set(convs) == {
        "u_alice_fictional",
        "u_official_fictional",
        "c_group_fictional",
        "r_room_fictional",
        "s_open_main",
        "s_open_subtalk",
    }

    assert convs["u_alice_fictional"]["is_group"] is False
    assert convs["u_alice_fictional"]["name"] == "Alice Fictional"
    assert convs["u_official_fictional"]["is_group"] is False
    assert convs["u_official_fictional"]["name"] == "Fictional Bank Bot"
    assert convs["c_group_fictional"]["is_group"] is True
    assert convs["r_room_fictional"]["is_group"] is True
    assert convs["s_open_main"]["is_group"] is True
    assert convs["s_open_subtalk"]["is_group"] is True
    assert convs["s_open_subtalk"]["name"] == "Fictional Sub-Talk"

    # Absolute ISO time with local offset (ADR-0010)
    parsed_dt = datetime.fromisoformat(convs["u_alice_fictional"]["last_time"])
    assert parsed_dt.tzinfo is not None

    # Verify archive rows: channel="line", source="local", and is_official recorded
    with closing(sqlite3.connect(archive_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = {
            r["id"]: dict(r)
            for r in conn.execute("SELECT id, is_group, is_official, sources FROM conversations WHERE channel = 'line'")
        }
    assert "t_thread_fictional" not in rows
    assert rows["u_alice_fictional"]["is_official"] == 0
    assert rows["u_official_fictional"]["is_official"] == 1
    assert rows["c_group_fictional"]["is_official"] == 0
    assert json.loads(rows["u_alice_fictional"]["sources"]) == ["local"]


def test_auto_detect_db_ignores_non_main_prefixes_and_autosuggest(tmp_path, monkeypatch, capsys):
    localappdata = tmp_path / "localappdata"
    db_dir = localappdata / "LINE" / "Data" / "db"
    db_dir.mkdir(parents=True)
    (db_dir / "AutoSuggest").mkdir()
    (db_dir / "AutoSuggest" / "suggest.edb").write_text("ignored", encoding="utf-8")
    (db_dir / "album_123.edb").write_text("ignored", encoding="utf-8")
    (db_dir / "keep_123.edb").write_text("ignored", encoding="utf-8")
    (db_dir / "chatStats_123.edb").write_text("ignored", encoding="utf-8")

    main_db = db_dir / "u_fictional_main.edb"
    _create_encrypted_line_db(main_db, wal=True)

    monkeypatch.setenv("LOCALAPPDATA", str(localappdata))
    monkeypatch.setattr(key_extractor, "extract_key", lambda *_args, **_kwargs: TEST_PASSPHRASE)

    code = line_main([*settings_args(tmp_path), "conversations"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert len(payload["conversations"]) == 6


def test_auto_detect_zero_or_multiple_candidates_returns_json_error(tmp_path, monkeypatch, capsys):
    localappdata = tmp_path / "localappdata"
    db_dir = localappdata / "LINE" / "Data" / "db"
    db_dir.mkdir(parents=True)
    monkeypatch.setenv("LOCALAPPDATA", str(localappdata))

    # Zero candidates
    code = line_main([*settings_args(tmp_path), "conversations"])
    assert code == 1
    err = json.loads(capsys.readouterr().out)["error"]
    assert "line_db_path" in err

    # Multiple candidates
    (db_dir / "first.edb").write_text("a", encoding="utf-8")
    (db_dir / "second.edb").write_text("b", encoding="utf-8")
    code = line_main([*settings_args(tmp_path), "conversations"])
    assert code == 1
    err = json.loads(capsys.readouterr().out)["error"]
    assert "line_db_path" in err


def test_db_path_flag_wins_over_line_db_path_setting(tmp_path, monkeypatch, capsys):
    settings_db = tmp_path / "from_settings.edb"
    flag_db = tmp_path / "from_flag.edb"
    _create_encrypted_line_db(flag_db)
    settings_file = write_settings(tmp_path, line_db_path=settings_db)

    monkeypatch.setattr(key_extractor, "extract_key", lambda *_args, **_kwargs: TEST_PASSPHRASE)

    # settings_db does not exist; --db-path wins so this succeeds
    code = line_main(["--settings", str(settings_file), "--db-path", str(flag_db), "conversations"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert len(payload["conversations"]) == 6


@pytest.mark.parametrize(
    ("text", "key"),
    [
        ('line_db_pth = "x.edb"\n', "line_db_pth"),
        ("line_db_path = 123\n", "line_db_path"),
    ],
)
def test_invalid_line_settings_fails_naming_file_and_key(tmp_path, capsys, text, key):
    bad = tmp_path / "bad.toml"
    bad.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError) as exc:
        load_settings(bad)
    assert str(bad) in str(exc.value) and key in str(exc.value)

    code = line_main(["--settings", str(bad), "conversations"])
    assert code == 1
    err = json.loads(capsys.readouterr().out)["error"]
    assert str(bad) in err and key in err


def test_snapshot_temp_dir_removed_on_success_and_failure(tmp_path, monkeypatch, capsys):
    db_file = tmp_path / "line_fictional.edb"
    _create_encrypted_line_db(db_file)
    settings_file = write_settings(tmp_path, line_db_path=db_file)

    created_dirs: list[Path] = []
    real_mkdtemp = tempfile.mkdtemp

    def tracking_mkdtemp(*args, **kwargs):
        d = Path(real_mkdtemp(*args, **kwargs))
        created_dirs.append(d)
        return str(d)

    monkeypatch.setattr("readers.line.db.tempfile.mkdtemp", tracking_mkdtemp)

    # Success run
    monkeypatch.setattr(key_extractor, "extract_key", lambda *_args, **_kwargs: TEST_PASSPHRASE)
    assert line_main(["--settings", str(settings_file), "conversations"]) == 0
    capsys.readouterr()
    assert len(created_dirs) == 1
    assert not created_dirs[0].exists()

    # Failure run (key extraction fails; use fresh archive dir so no cached key is present)
    fail_settings = write_settings(tmp_path / "fail", line_db_path=db_file)

    def failing_scan(*_args, **_kwargs):
        raise RuntimeError("LINE is not running")

    monkeypatch.setattr(key_extractor, "extract_key", failing_scan)
    assert line_main(["--settings", str(fail_settings), "conversations"]) == 1
    err = json.loads(capsys.readouterr().out)["error"]
    assert "LINE is not running" in err
    assert len(created_dirs) == 2
    assert not created_dirs[1].exists()


def test_archive_migrates_existing_conversations_table_for_is_official(tmp_path):
    archive_path = tmp_path / "legacy.db"
    with closing(sqlite3.connect(archive_path)) as conn:
        conn.execute("""
            CREATE TABLE conversations (
                channel TEXT NOT NULL,
                id TEXT NOT NULL,
                name TEXT NOT NULL,
                is_group INTEGER NOT NULL,
                unread INTEGER,
                last_message_time TEXT,
                last_message_timestamp REAL DEFAULT 0,
                version REAL DEFAULT 0,
                last_seen TEXT,
                sources TEXT,
                PRIMARY KEY (channel, id)
            )
        """)
        conn.commit()

    Archive(archive_path)
    with closing(sqlite3.connect(archive_path)) as conn:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(conversations)")}
    assert "is_official" in cols


def test_wrong_passphrase_fails_closed_with_json_error(tmp_path, monkeypatch, capsys):
    db_file = tmp_path / "line_fictional.edb"
    _create_encrypted_line_db(db_file)
    settings_file = write_settings(tmp_path, line_db_path=db_file)

    wrong_passphrase = "f" * 32
    monkeypatch.setattr(key_extractor, "extract_key", lambda *_args, **_kwargs: wrong_passphrase)

    code = line_main(["--settings", str(settings_file), "conversations"])
    assert code == 1
    payload = json.loads(capsys.readouterr().out)
    assert "error" in payload
    assert "conversations" not in payload
