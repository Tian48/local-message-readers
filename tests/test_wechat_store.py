"""Direct interface tests for readers.wechat_store and unified wechat_media path safety."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

import pytest

from readers import wechat
from readers.wechat_media import _is_inside_root, norm_compare_path, validate_dest_dir
from readers.wechat_store import PlaintextCleanupError, WeChatCliStore


def test_wechat_cli_store_restores_db_cache_globals(tmp_path: Path) -> None:
    class _DummyCache:
        CACHE_DIR = "orig-cache"
        MTIME_FILE = "orig-mtime"

    class _DummyApp:
        db_dir = str(tmp_path)

    with WeChatCliStore.open(app_factory=_DummyApp, db_cache_cls=_DummyCache) as store:
        assert store.db_dir == str(tmp_path)
        assert _DummyCache.CACHE_DIR != "orig-cache"
        assert _DummyCache.MTIME_FILE.endswith("_mtimes.json")

    assert _DummyCache.CACHE_DIR == "orig-cache"
    assert _DummyCache.MTIME_FILE == "orig-mtime"


def test_wechat_main_exits_3_on_plaintext_cleanup_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    @contextmanager
    def _failing_store():
        raise PlaintextCleanupError("C:\\fake\\temp-dir")
        yield  # pragma: no cover

    code = wechat.main(["conversations"], store_factory=_failing_store)
    out = json.loads(capsys.readouterr().out)
    assert code == 3
    assert "could not be deleted" in out["error"]


def test_wechat_main_accepts_injected_store_without_monkeypatching(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    session_db = tmp_path / "session.db"
    with sqlite3.connect(session_db) as conn:
        conn.execute(
            """
            CREATE TABLE SessionTable (
                username TEXT,
                unread_count INTEGER,
                summary TEXT,
                last_timestamp INTEGER,
                last_msg_type INTEGER,
                last_msg_sender TEXT
            )
            """
        )
        conn.execute(
            "INSERT INTO SessionTable VALUES (?, ?, ?, ?, ?, ?)",
            ("wxid_alex", 1, "Hello there", 1794276000, 1, "wxid_alex"),
        )

    class _FakeStore:
        @property
        def db_dir(self) -> str:
            return str(tmp_path)

        def session_db_path(self) -> str | None:
            return str(session_db)

        def hardlink_db_path(self) -> str | None:
            return None

        def contact_names(self) -> dict[str, str]:
            return {"wxid_alex": "Alex"}

        def self_username(self) -> str:
            return "wxid_self"

        def display_name(self, user_id: str, names: dict[str, str]) -> str:
            return names.get(user_id, user_id)

        def resolve_table_contexts(self, conversation: str):
            raise AssertionError("not used")

        def all_table_contexts(self, *, exclude_official):
            return [], []

        def open_message_shards(self):
            return [], []

    @contextmanager
    def _store_factory():
        yield _FakeStore()

    code = wechat.main(["conversations", "--limit", "5"], store_factory=_store_factory)
    out = json.loads(capsys.readouterr().out)
    assert code == 0
    assert [c["id"] for c in out["conversations"]] == ["wxid_alex"]
    assert out["conversations"][0]["name"] == "Alex"


def test_wechat_media_norm_compare_path_and_validate_dest_dir(tmp_path: Path) -> None:
    account = tmp_path / "wxid_demo"
    db_dir = account / "db_storage"
    msg_dir = account / "msg"
    dest_ok = tmp_path / "exports"
    db_dir.mkdir(parents=True)
    msg_dir.mkdir()
    dest_ok.mkdir()

    assert norm_compare_path("\\\\?\\" + str(dest_ok)) == norm_compare_path(str(dest_ok))
    assert _is_inside_root("\\\\?\\" + str(msg_dir / "file.txt"), str(msg_dir)) is True

    returned_msg_root = validate_dest_dir(str(db_dir), str(dest_ok))
    assert norm_compare_path(returned_msg_root) == norm_compare_path(str(msg_dir))

    with pytest.raises(ValueError, match="WeChat account folder"):
        validate_dest_dir(str(db_dir), str(msg_dir))
