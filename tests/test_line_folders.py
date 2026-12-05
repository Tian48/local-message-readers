"""Tests for line-reader --folder filtering, official-account override, and malformed #chat.folder handling."""

from __future__ import annotations

import json
from pathlib import Path

import apsw
import key_extractor
import pytest
from conftest import write_settings

from readers.line.cli import main as line_main

TEST_KEY = "line-folder-fictional-key"


def _create_line_db(
    db_path: Path,
    *,
    include_setting_table: bool = True,
    folder_setting_value: str | None = None,
    omit_folder_key: bool = False,
) -> Path:
    conn = apsw.Connection(str(db_path))
    try:
        conn.execute("PRAGMA cipher='aes128cbc';")
        conn.execute(f"PRAGMA key='{TEST_KEY}';")
        conn.execute(
            """
            CREATE TABLE _profile (_mid TEXT, _displayName TEXT);
            CREATE TABLE _contact (_mid TEXT, _displayName TEXT, _displayNameOverridden TEXT, _userType INTEGER);
            CREATE TABLE _groupChat (_chatMid TEXT, _chatName TEXT);
            CREATE TABLE _chat (_id TEXT, _lastUpdatedTime INTEGER);
            CREATE TABLE _message (
                _id TEXT,
                _chatId TEXT,
                _from TEXT,
                _createdTime INTEGER,
                _text TEXT,
                _contentType INTEGER,
                _contentMetadata TEXT
            );
            """
        )
        conn.execute("INSERT INTO _profile VALUES ('u_self', 'Self Demo')")
        conn.execute("INSERT INTO _contact VALUES ('u_work', 'Pat Work', NULL, 0)")
        conn.execute("INSERT INTO _contact VALUES ('u_personal', 'Sam Friend', NULL, 0)")
        conn.execute("INSERT INTO _contact VALUES ('u_official_work', 'Carrier Notice', NULL, 2)")
        conn.execute("INSERT INTO _groupChat VALUES ('c_work_grp', 'Work Ops')")
        conn.execute("INSERT INTO _chat VALUES ('u_work', 1761297245000)")
        conn.execute("INSERT INTO _chat VALUES ('u_personal', 1761297246000)")
        conn.execute("INSERT INTO _chat VALUES ('u_official_work', 1761297247000)")
        conn.execute("INSERT INTO _chat VALUES ('c_work_grp', 1761297248000)")

        conn.execute(
            "INSERT INTO _message VALUES ('m_work_1', 'u_work', 'u_work', 1761297245000, 'Dispatch invoice ready', 0, NULL)"
        )
        conn.execute(
            "INSERT INTO _message VALUES ('m_pers_1', 'u_personal', 'u_personal', 1761297246000, 'Weekend invoice split', 0, NULL)"
        )
        conn.execute(
            "INSERT INTO _message VALUES ('m_off_1', 'u_official_work', 'u_official_work', 1761297247000, 'Carrier invoice update', 0, NULL)"
        )
        conn.execute(
            "INSERT INTO _message VALUES ('m_grp_1', 'c_work_grp', 'u_work', 1761297248000, 'Group invoice check', 0, NULL)"
        )

        if include_setting_table:
            conn.execute("CREATE TABLE _setting (_key TEXT PRIMARY KEY, _value TEXT)")
            if not omit_folder_key:
                if folder_setting_value is None:
                    inner = json.dumps(
                        {
                            "revision": 3,
                            "lastAddedChatTabId": 102,
                            "00": json.dumps({"id": 0, "name": "All", "chatIdArr": []}),
                            "01": json.dumps(
                                {
                                    "id": 101,
                                    "name": "Work",
                                    "chatIdArr": ["u_work", "c_work_grp", "u_official_work", "u_not_synced"],
                                }
                            ),
                            "02": json.dumps(
                                {
                                    "id": 102,
                                    "name": "Pending",
                                    "chatIdArr": ["u_not_in_archive"],
                                }
                            ),
                        }
                    )
                    folder_setting_value = json.dumps({"value": inner})
                conn.execute("INSERT INTO _setting VALUES ('#chat.folder', ?)", (folder_setting_value,))
    finally:
        conn.close()
    return db_path


def _run_line(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    db_file: Path,
    arc_file: Path,
    *cli_args: str,
    exclude_conversations: list[str] | None = None,
) -> tuple[int, dict]:
    monkeypatch.setattr(key_extractor, "extract_key", lambda *_a, **_kw: TEST_KEY)
    settings_path = write_settings(
        tmp_path,
        archive_path=arc_file,
        line_db_path=db_file,
        line_exclude_conversations=exclude_conversations,
    )
    code = line_main(["--settings", str(settings_path), *cli_args])
    out = json.loads(capsys.readouterr().out)
    return code, out


def test_folder_filters_conversations_search_recent_and_overrides_official(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db_file = _create_line_db(tmp_path / "line.edb")
    arc_file = tmp_path / "archive.db"

    # 1. conversations --folder Work includes official account in folder and excludes non-folder chats
    code_c, out_c = _run_line(tmp_path, monkeypatch, capsys, db_file, arc_file, "conversations", "--folder", "Work")
    assert code_c == 0
    assert out_c["folder"] == {"name": "Work", "conversations": 4, "in_archive": 3}
    assert {c["id"] for c in out_c["conversations"]} == {"u_work", "c_work_grp", "u_official_work"}

    # 2. search --folder Work works with --no-refresh using stored folder snapshot
    code_s, out_s = _run_line(
        tmp_path, monkeypatch, capsys, db_file, arc_file, "search", "invoice", "--folder", "Work", "--no-refresh"
    )
    assert code_s == 0
    assert out_s["folder"] == {"name": "Work", "conversations": 4, "in_archive": 3}
    assert [m["id"] for m in out_s["messages"]] == ["m_work_1", "m_off_1", "m_grp_1"]

    # 3. recent --folder Work combined with line_exclude_conversations and --limit
    code_r, out_r = _run_line(
        tmp_path,
        monkeypatch,
        capsys,
        db_file,
        arc_file,
        "recent",
        "--since",
        "2000-01-01",
        "--folder",
        "Work",
        "--limit",
        "5",
        "--no-refresh",
        exclude_conversations=["c_work_grp"],
    )
    assert code_r == 0
    assert out_r["folder"] == {"name": "Work", "conversations": 4, "in_archive": 3}
    assert out_r["excluded_messages"] == 1
    assert [m["id"] for m in out_r["messages"]] == ["m_work_1", "m_off_1"]

    # 4. messages <conversation> remains unfiltered and rejects --folder
    with pytest.raises(SystemExit):
        _run_line(tmp_path, monkeypatch, capsys, db_file, arc_file, "messages", "u_personal", "--folder", "Work")
    capsys.readouterr()
    code_m, out_m = _run_line(tmp_path, monkeypatch, capsys, db_file, arc_file, "messages", "u_personal", "--no-refresh")
    assert code_m == 0
    assert [m["id"] for m in out_m["messages"]] == ["m_pers_1"]


def test_folder_unknown_name_and_unarchived_ids(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db_file = _create_line_db(tmp_path / "line.edb")
    arc_file = tmp_path / "archive.db"

    # Unknown folder returns error listing available user folders (excluding built-in "All")
    code_unk, out_unk = _run_line(
        tmp_path, monkeypatch, capsys, db_file, arc_file, "conversations", "--folder", "Missing"
    )
    assert code_unk == 1
    assert "Missing" in out_unk["error"]
    assert "Pending" in out_unk["error"]
    assert "Work" in out_unk["error"]
    assert "All" not in out_unk["error"]

    # Folder with chat IDs not in Archive yet returns empty results + folder metadata
    code_pend, out_pend = _run_line(
        tmp_path, monkeypatch, capsys, db_file, arc_file, "conversations", "--folder", "Pending", "--no-refresh"
    )
    assert code_pend == 0
    assert out_pend["conversations"] == []
    assert out_pend["folder"] == {"name": "Pending", "conversations": 1, "in_archive": 0}


@pytest.mark.parametrize(
    ("kwargs", "expected_fragment"),
    [
        ({"include_setting_table": False}, "_setting"),
        ({"omit_folder_key": True}, "#chat.folder"),
        ({"folder_setting_value": "not-json"}, "#chat.folder"),
        ({"folder_setting_value": json.dumps({"value": "{bad-inner"})}, "#chat.folder"),
        ({"folder_setting_value": json.dumps({"value": json.dumps({"01": "{bad-entry"})})}, "#chat.folder"),
    ],
)
def test_folder_missing_or_malformed_setting_fails_cleanly_without_breaking_unfiltered_queries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    kwargs: dict,
    expected_fragment: str,
) -> None:
    db_file = _create_line_db(tmp_path / "line.edb", **kwargs)
    arc_file = tmp_path / "archive.db"

    code_err, out_err = _run_line(tmp_path, monkeypatch, capsys, db_file, arc_file, "conversations", "--folder", "Work")
    assert code_err == 1
    assert expected_fragment in out_err["error"]

    # Queries without --folder still succeed normally
    code_ok, out_ok = _run_line(tmp_path, monkeypatch, capsys, db_file, arc_file, "conversations", "--no-refresh")
    assert code_ok == 0
    assert len(out_ok["conversations"]) == 3
