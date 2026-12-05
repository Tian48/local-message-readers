"""Direct interface tests for readers.wechat_store and unified wechat_media path safety."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
from contextlib import contextmanager
from pathlib import Path

import pytest

from readers import wechat
from readers.wechat_media import _is_inside_root, norm_compare_path, validate_dest_dir
from readers.wechat_store import AppContextStore, PlaintextCleanupError, WeChatCliStore


def test_wechat_cli_store_keeps_db_cache_globals_on_the_deleted_run_dir(tmp_path: Path) -> None:
    # upstream's atexit cleanup writes MTIME_FILE; it must keep pointing into this run's (deleted) temp directory,
    # never back at the shared upstream cache
    class _DummyCache:
        CACHE_DIR = "orig-cache"
        MTIME_FILE = "orig-mtime"

    class _DummyApp:
        db_dir = str(tmp_path)

    with WeChatCliStore.open(
        app_factory=_DummyApp,
        db_cache_cls=_DummyCache,
        mkdtemp_fn=lambda prefix: tempfile.mkdtemp(prefix=prefix, dir=tmp_path),
    ) as store:
        assert store.db_dir == str(tmp_path)
        run_dir = _DummyCache.CACHE_DIR
        assert run_dir != "orig-cache"
        assert _DummyCache.MTIME_FILE == os.path.join(run_dir, "_mtimes.json")

    assert _DummyCache.CACHE_DIR == run_dir
    assert _DummyCache.MTIME_FILE == os.path.join(run_dir, "_mtimes.json")
    assert not os.path.exists(run_dir)


def test_wechat_cli_store_raises_when_plaintext_dir_survives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _DummyCache:
        CACHE_DIR = "orig-cache"
        MTIME_FILE = "orig-mtime"

    class _DummyApp:
        db_dir = str(tmp_path)

    monkeypatch.setattr("readers.wechat_store.shutil.rmtree", lambda *a, **k: None)
    with pytest.raises(PlaintextCleanupError):
        # the run dir must live under tmp_path: rmtree is disabled here, so a dir in the real temp folder would leak and
        # break the WeChat smoke test's no-leftovers check
        with WeChatCliStore.open(
            app_factory=_DummyApp,
            db_cache_cls=_DummyCache,
            mkdtemp_fn=lambda prefix: tempfile.mkdtemp(prefix=prefix, dir=tmp_path),
        ):
            pass


def test_app_context_store_open_message_shards_reports_unreadable_shards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Production coverage for the shard scan the download command relies on; the tests' FakeWeChatStore has its own copy.
    db_dir = tmp_path / "db_storage"
    (db_dir / "message").mkdir(parents=True)
    for name in ("message_0.db", "message_1.db", "message_2.db", "message_3.db"):
        (db_dir / "message" / name).write_bytes(b"")
    keys = [os.path.join("message", f"message_{i}.db") for i in range(5)]  # message_4.db does not exist on disk
    denied = os.path.join(str(db_dir), keys[1])
    decrypted = {keys[0]: str(tmp_path / "plain_0.db"), keys[2]: None}

    class _Cache:
        def get(self, key: str) -> str | None:
            if key == keys[3]:
                raise RuntimeError("decrypt failed")
            return decrypted.get(key)

    class _App:
        pass

    app = _App()
    app.db_dir = str(db_dir)
    app.msg_db_keys = keys
    app.cache = _Cache()

    real_stat = os.stat

    def _stat(path, *args, **kwargs):
        if os.fspath(path) == denied:
            raise PermissionError("access denied")
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr("readers.wechat_store.os.stat", _stat)
    shards, failures = AppContextStore(app).open_message_shards()

    assert shards == [(keys[0], str(tmp_path / "plain_0.db"))]
    assert failures == [
        f"{keys[1]}: access denied",
        f"{keys[2]}: could not be opened",
        f"{keys[3]}: could not be opened",
    ]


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


def test_wechat_main_validates_args_before_opening_store(capsys: pytest.CaptureFixture[str]) -> None:
    opened = False

    @contextmanager
    def _fail_if_opened():
        nonlocal opened
        opened = True
        raise AssertionError("store_factory must not be called on invalid args")
        yield  # pragma: no cover

    for bad_argv in (["conversations", "--limit", "0"], ["search", "   "]):
        code = wechat.main(bad_argv, store_factory=_fail_if_opened)
        out = json.loads(capsys.readouterr().out)
        assert code == 1
        assert "error" in out
        assert opened is False
