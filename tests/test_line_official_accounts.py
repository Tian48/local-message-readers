"""Tests for LINE official-account detection, exclusion, and allow-listing (issue #32)."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import apsw
import db_reader
import pytest
from conftest import write_settings

import key_extractor
from readers.archive import Archive
from readers.line.cli import main as line_main
from readers.line.db import read_conversations

TEST_PASSPHRASE = "0123456789abcdef0123456789abcdef"


def _create_official_accounts_db(path: Path, passphrase: str = TEST_PASSPHRASE) -> None:
    """Create a synthetic encrypted LINE 26.6 .edb with regular, official, and legacy-_type contacts."""
    conn = apsw.Connection(str(path))
    try:
        conn.execute("PRAGMA cipher='aes128cbc';")
        conn.execute(f"PRAGMA key='{passphrase}';")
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
                ('u_legacy_type_fictional', 'Bob Legacy Type', NULL, 0, 1),
                ('u_nonzero_nonofficial_fictional', 'Carol NonOfficial Type1', NULL, 1, 0),
                ('u_bot_one_fictional', 'Fictional Bank Bot', NULL, 2, 0),
                ('u_bot_two_fictional', 'Fictional Shop Bot', NULL, 2, 0);
        """)
        conn.execute("""
            INSERT INTO _chat VALUES
                ('u_alice_fictional', 1761297240000, 0),
                ('u_legacy_type_fictional', 1761297235000, 0),
                ('u_nonzero_nonofficial_fictional', 1761297232000, 0),
                ('u_bot_one_fictional', 1761297230000, 1),
                ('u_bot_two_fictional', 1761297220000, 1);
        """)
        conn.execute("""
            INSERT INTO _message VALUES
                ('msg_alice_1', 'u_alice_fictional', 'u_alice_fictional', 1761297240000, 'Promo from Alice', 0, NULL),
                ('msg_bob_1', 'u_legacy_type_fictional', 'u_legacy_type_fictional', 1761297235000, 'Promo from Bob', 0, NULL),
                ('msg_carol_1', 'u_nonzero_nonofficial_fictional', 'u_nonzero_nonofficial_fictional', 1761297232000, 'Promo from Carol', 0, NULL),
                ('msg_bot1_1', 'u_bot_one_fictional', 'u_bot_one_fictional', 1761297230000, 'Promo from Bank Bot', 0, NULL),
                ('msg_bot2_1', 'u_bot_two_fictional', 'u_bot_two_fictional', 1761297220000, 'Promo from Shop Bot', 0, NULL);
        """)
    finally:
        conn.close()


def test_detection_uses_user_type_not_outdated_contact_type(tmp_path):
    db_file = tmp_path / "line_official.edb"
    _create_official_accounts_db(db_file)

    conn = db_reader._open_encrypted(str(db_file), TEST_PASSPHRASE)
    try:
        convs = {c["id"]: c for c in read_conversations(conn)}
    finally:
        conn.close()

    assert convs["u_alice_fictional"]["is_official"] is False
    # _type=1 with _userType=0 must NOT be treated as official
    assert convs["u_legacy_type_fictional"]["is_official"] is False
    # _userType=1 (non-zero, non-2) must NOT be treated as official; only _userType == 2 marks official accounts
    assert convs["u_nonzero_nonofficial_fictional"]["is_official"] is False
    assert convs["u_bot_one_fictional"]["is_official"] is True
    assert convs["u_bot_two_fictional"]["is_official"] is True


def test_official_accounts_excluded_from_conversations_unless_allow_listed(tmp_path, monkeypatch, capsys):
    db_file = tmp_path / "line_official.edb"
    _create_official_accounts_db(db_file)
    archive_path = tmp_path / "archive.db"
    monkeypatch.setattr(key_extractor, "extract_key", lambda *_args, **_kwargs: TEST_PASSPHRASE)

    # Default: no allow list -> official accounts excluded from conversations
    settings_default = write_settings(tmp_path, archive_path=archive_path, line_db_path=db_file)
    code = line_main(["--settings", str(settings_default), "conversations"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert {c["id"] for c in payload["conversations"]} == {
        "u_alice_fictional",
        "u_legacy_type_fictional",
        "u_nonzero_nonofficial_fictional",
    }

    # Official-account conversations and messages are still persisted in archive.db
    with closing(sqlite3.connect(archive_path)) as conn:
        conn.row_factory = sqlite3.Row
        conv_rows = {
            r["id"]: r["is_official"]
            for r in conn.execute("SELECT id, is_official FROM conversations WHERE channel = 'line'")
        }
        msg_conv_ids = {
            r["conversation_id"]
            for r in conn.execute("SELECT DISTINCT conversation_id FROM messages WHERE channel = 'line'")
        }
    assert conv_rows == {
        "u_alice_fictional": 0,
        "u_legacy_type_fictional": 0,
        "u_nonzero_nonofficial_fictional": 0,
        "u_bot_one_fictional": 1,
        "u_bot_two_fictional": 1,
    }
    assert msg_conv_ids == {
        "u_alice_fictional",
        "u_legacy_type_fictional",
        "u_nonzero_nonofficial_fictional",
        "u_bot_one_fictional",
        "u_bot_two_fictional",
    }

    # Allow-listed: u_bot_one_fictional appears, u_bot_two_fictional stays excluded
    settings_allowed = write_settings(
        tmp_path,
        archive_path=archive_path,
        line_db_path=db_file,
        line_include_official_conversations=["u_bot_one_fictional"],
    )
    code = line_main(["--settings", str(settings_allowed), "--no-refresh", "conversations"])
    assert code == 0
    payload_allowed = json.loads(capsys.readouterr().out)
    assert {c["id"] for c in payload_allowed["conversations"]} == {
        "u_alice_fictional",
        "u_legacy_type_fictional",
        "u_nonzero_nonofficial_fictional",
        "u_bot_one_fictional",
    }


@pytest.mark.parametrize("target", ["u_bot_one_fictional", "Fictional Bank Bot"])
def test_messages_reads_official_account_by_id_or_name_without_allow_list(
    tmp_path, monkeypatch, capsys, target
):
    db_file = tmp_path / "line_official.edb"
    _create_official_accounts_db(db_file)
    archive_path = tmp_path / "archive.db"
    settings_file = write_settings(tmp_path, archive_path=archive_path, line_db_path=db_file)
    monkeypatch.setattr(key_extractor, "extract_key", lambda *_args, **_kwargs: TEST_PASSPHRASE)

    code = line_main(["--settings", str(settings_file), "messages", target])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["conversation"]["id"] == "u_bot_one_fictional"
    assert payload["conversation"]["name"] == "Fictional Bank Bot"
    assert [m["text"] for m in payload["messages"]] == ["Promo from Bank Bot"]


def test_archive_search_and_recent_support_official_account_filter(tmp_path, monkeypatch, capsys):
    db_file = tmp_path / "line_official.edb"
    _create_official_accounts_db(db_file)
    archive_path = tmp_path / "archive.db"
    settings_file = write_settings(tmp_path, archive_path=archive_path, line_db_path=db_file)
    monkeypatch.setattr(key_extractor, "extract_key", lambda *_args, **_kwargs: TEST_PASSPHRASE)

    assert line_main(["--settings", str(settings_file), "conversations"]) == 0
    capsys.readouterr()

    archive = Archive(archive_path)

    # Search excludes official accounts when requested, unless allow-listed
    hits, _ = archive.search_messages("line", "Promo", exclude_official=True)
    assert {m["conversation_id"] for m in hits} == {
        "u_alice_fictional",
        "u_legacy_type_fictional",
        "u_nonzero_nonofficial_fictional",
    }
    hits_allowed, _ = archive.search_messages(
        "line",
        "Promo",
        exclude_official=True,
        include_official_ids=["u_bot_two_fictional"],
    )
    assert {m["conversation_id"] for m in hits_allowed} == {
        "u_alice_fictional",
        "u_legacy_type_fictional",
        "u_nonzero_nonofficial_fictional",
        "u_bot_two_fictional",
    }

    # Recent excludes official accounts when requested, unless allow-listed, and does not count them as excluded_messages
    recent, _, excluded = archive.query_recent_messages("line", since=0.0, exclude_official=True)
    assert {m["conversation_id"] for m in recent} == {
        "u_alice_fictional",
        "u_legacy_type_fictional",
        "u_nonzero_nonofficial_fictional",
    }
    assert excluded == 0

    recent_allowed, _, excluded_allowed = archive.query_recent_messages(
        "line",
        since=0.0,
        exclude_official=True,
        include_official_ids=["u_bot_one_fictional"],
    )
    assert {m["conversation_id"] for m in recent_allowed} == {
        "u_alice_fictional",
        "u_legacy_type_fictional",
        "u_nonzero_nonofficial_fictional",
        "u_bot_one_fictional",
    }
    assert excluded_allowed == 0

    # Explicit exclude_conversations still counts in excluded_messages
    recent_ex, _, excluded_ex = archive.query_recent_messages(
        "line",
        since=0.0,
        exclude_conversations=["u_alice_fictional"],
        exclude_official=True,
    )
    assert {m["conversation_id"] for m in recent_ex} == {
        "u_legacy_type_fictional",
        "u_nonzero_nonofficial_fictional",
    }
    assert excluded_ex == 1
