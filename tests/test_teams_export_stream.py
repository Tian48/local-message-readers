"""Direct interface tests for readers.teams.export_stream."""

from __future__ import annotations

import json
from pathlib import Path

from readers.archive import Archive
from readers.teams.export_stream import open_export_session


def _write_export(path: Path, payload: dict) -> Path:
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_open_export_session_resolves_alias_and_custom_overlap_counter(tmp_path: Path) -> None:
    archive = Archive(db_path=tmp_path / "archive.db")
    archive.add_conversation_alias("teams", "8:alex", "19:uni01_alex", alias_name="Alex")
    archive.ingest_conversations(
        "teams",
        [
            {
                "id": "19:uni01_pat_a",
                "name": "Pat",
                "is_group": False,
                "unread": False,
                "last_time": "2026-11-10T10:00:00+08:00",
                "last_timestamp": 1794276000.0,
                "version": 1.0,
                "members": ["8:self", "8:pat"],
            },
            {
                "id": "19:uni01_pat_b",
                "name": "Pat",
                "is_group": False,
                "unread": False,
                "last_time": "2026-11-10T10:01:00+08:00",
                "last_timestamp": 1794276060.0,
                "version": 1.0,
                "members": ["8:self", "8:pat"],
            },
        ],
        source="cache",
    )

    export_file = _write_export(
        tmp_path / "messages.json",
        {
            "userId": "8:self",
            "conversations": [
                {
                    "id": "8:alex",
                    "MessageList": [{"id": "m1", "originalarrivaltime": "2026-11-10T02:00:00Z", "from": "8:alex", "content": "hi"}],
                },
                {
                    "id": "8:pat",
                    "MessageList": [{"id": "m2", "originalarrivaltime": "2026-11-10T02:01:00Z", "from": "8:pat", "content": "hey"}],
                },
            ],
        },
    )

    failures: list[str] = []
    seen_overlap_calls: list[tuple[list[str], str]] = []

    def _custom_counter(message_ids: list[str], export_id: str) -> dict[str, int]:
        seen_overlap_calls.append((list(message_ids), export_id))
        return {"19:uni01_pat_b": 1}

    with open_export_session(export_file, archive, failures, overlap_counter=_custom_counter) as session:
        assert session.user_id == "8:self"
        convs = list(session.conversations())
        assert len(convs) == 2

        assert convs[0].resolve_target() == ("19:uni01_alex", True)
        assert convs[1].resolve_target() == ("19:uni01_pat_b", True)
        assert seen_overlap_calls == [(["m2"], "8:pat")]

        msgs = list(convs[1].iter_messages("19:uni01_pat_b"))
        assert len(msgs) == 1
        assert msgs[0]["id"] == "m2"
        assert msgs[0]["conversation_id"] == "19:uni01_pat_b"

    assert failures == []


def test_open_export_session_reports_missing_user_id_and_bad_message(tmp_path: Path) -> None:
    archive = Archive(db_path=tmp_path / "archive.db")
    export_file = _write_export(
        tmp_path / "messages.json",
        {
            "conversations": [
                {
                    "id": "19:grp@thread.v2",
                    "MessageList": [
                        "not-a-dict",
                        {"id": "ok_1", "originalarrivaltime": "2026-11-10T02:00:00Z", "from": "8:sam", "content": "ok"},
                    ],
                }
            ]
        },
    )

    failures: list[str] = []
    with open_export_session(export_file, archive, failures) as session:
        assert session.user_id is None
        convs = list(session.conversations())
        assert len(convs) == 1
        assert convs[0].raw_message_count == 2
        assert convs[0].resolve_target() == ("19:grp@thread.v2", False)
        msgs = list(convs[0].iter_messages("19:grp@thread.v2"))
        assert [m["id"] for m in msgs] == ["ok_1"]

    assert any("missing userId" in f for f in failures)
    assert any("Could not parse export message" in f and "position=0" in f for f in failures)
