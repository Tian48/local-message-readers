"""LINE reader smoke: runs against the real local LINE Desktop database and running process.

Asserts structure only, never private content (issue #34).
Skipped unless `[smoke] line = true` is set in %LOCALAPPDATA%\\local-message-readers\\settings.toml.
"""

from __future__ import annotations

import glob
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest
from conftest import real_smoke_settings, settings_args

from readers.line.db import TEMP_PREFIX

SMOKE_SETTINGS = real_smoke_settings()
pytestmark = pytest.mark.skipif(
    SMOKE_SETTINGS.get("line") is not True,
    reason="Set line = true under [smoke] in settings.toml and ensure LINE Desktop is logged in",
)

REQUIRED_CONVERSATION_KEYS = {"id", "name", "is_group", "unread", "last_time", "last_timestamp"}
REQUIRED_MESSAGE_KEYS = {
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


def _run_cli(archive_path: Path, *args: str) -> tuple[int, dict[str, Any]]:
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    with tempfile.TemporaryDirectory(prefix="line-smoke-settings-") as folder:
        settings = settings_args(folder, archive_path=archive_path, profile_dir=None, backup_dest=None)
        proc = subprocess.run(
            [sys.executable, "-m", "readers.line", *settings, *args],
            capture_output=True,
            encoding="utf-8",
            env=env,
            check=False,
        )
    return proc.returncode, json.loads(proc.stdout)


def _assert_messages(messages: list[dict[str, Any]]) -> None:
    for msg in messages:
        assert REQUIRED_MESSAGE_KEYS <= msg.keys()
        assert msg["conversation_id"]
    stamps = [msg["timestamp"] for msg in messages]
    assert stamps == sorted(stamps)


def test_conversations_messages_search_recent(tmp_path: Path) -> None:
    archive_path = tmp_path / "line-smoke-archive.db"

    code, out = _run_cli(archive_path, "conversations", "--limit", "10")
    assert code == 0, out
    assert out["refresh"]["status"] in {"ok", "skipped"}
    convs = out["conversations"]
    assert convs
    for conv in convs:
        assert REQUIRED_CONVERSATION_KEYS <= conv.keys()
        assert conv["id"]

    reference = SMOKE_SETTINGS.get("line_conversation_id")
    assert reference, "Set line_conversation_id under [smoke] to a conversation with known messages"
    code, out = _run_cli(archive_path, "messages", reference, "--limit", "20")
    assert code == 0, out
    assert out["conversation"]["id"] == reference
    assert out["refresh"]["status"] in {"ok", "skipped"}
    assert out["messages"], "The reference conversation must return messages"
    _assert_messages(out["messages"])

    # U+7684, a very common Chinese character, so a search over real data is likely to hit
    code, out = _run_cli(archive_path, "search", "\u7684", "--limit", "5")
    assert code == 0, out
    assert out["refresh"]["status"] in {"ok", "skipped"}
    _assert_messages(out["messages"])

    code, out = _run_cli(archive_path, "recent", "--since", "2000-01-01", "--limit", "5")
    assert code == 0, out
    assert "excluded_messages" in out
    assert out["refresh"]["status"] in {"ok", "skipped"}
    _assert_messages(out["messages"])

    leftovers = glob.glob(os.path.join(tempfile.gettempdir(), TEMP_PREFIX + "*"))
    assert not leftovers, f"temporary LINE snapshot directory should be deleted after every run: {leftovers}"


def test_unknown_conversation_is_an_error(tmp_path: Path) -> None:
    archive_path = tmp_path / "line-smoke-archive.db"

    code, out = _run_cli(archive_path, "messages", "nonexistent-conversation-zzz")
    assert code == 1 and "error" in out
