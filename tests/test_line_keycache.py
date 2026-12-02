"""Tests for LINE DPAPI key caching and single-rescan fallback (issue #29)."""

from __future__ import annotations

import json
from pathlib import Path

from conftest import write_settings
from test_line_conversations import TEST_PASSPHRASE, _create_encrypted_line_db

import key_extractor
from readers.archive import get_default_data_dir
from readers.line.cli import main as line_main
from readers.line.keycache import (
    CACHE_FILENAME,
    get_line_key_cache_path,
    load_cached_key,
    protect_bytes,
    save_cached_key,
    unprotect_bytes,
)


def test_get_line_key_cache_path_uses_archive_parent_or_default_data_dir(tmp_path, monkeypatch):
    archive_path = tmp_path / "custom" / "archive.db"
    assert get_line_key_cache_path(archive_path) == tmp_path / "custom" / CACHE_FILENAME

    localappdata = tmp_path / "localappdata"
    monkeypatch.setenv("LOCALAPPDATA", str(localappdata))
    assert get_line_key_cache_path() == get_default_data_dir() / CACHE_FILENAME
    assert get_line_key_cache_path() == localappdata / "local-message-readers" / CACHE_FILENAME


def test_first_run_scans_and_caches_second_run_skips_scan(tmp_path, monkeypatch, capsys):
    db_file = tmp_path / "line_fictional.edb"
    _create_encrypted_line_db(db_file)
    archive_path = tmp_path / "data" / "archive.db"
    settings_file = write_settings(tmp_path, archive_path=archive_path, line_db_path=db_file)
    cache_path = archive_path.parent / CACHE_FILENAME

    scan_calls = 0

    def counting_scan(*_args, **_kwargs):
        nonlocal scan_calls
        scan_calls += 1
        return TEST_PASSPHRASE

    monkeypatch.setattr(key_extractor, "extract_key", counting_scan)

    # First run: scans once and writes DPAPI cache next to archive
    assert not cache_path.exists()
    code1 = line_main(["--settings", str(settings_file), "conversations"])
    out1 = capsys.readouterr()
    assert code1 == 0
    assert scan_calls == 1
    assert cache_path.is_file()
    payload1 = json.loads(out1.out)
    assert len(payload1["conversations"]) == 5
    assert TEST_PASSPHRASE not in out1.out
    assert TEST_PASSPHRASE not in out1.err

    # Second run: opens DB using cached key with zero scans
    code2 = line_main(["--settings", str(settings_file), "conversations"])
    out2 = capsys.readouterr()
    assert code2 == 0
    assert scan_calls == 1
    payload2 = json.loads(out2.out)
    assert len(payload2["conversations"]) == 5
    assert TEST_PASSPHRASE not in out2.out
    assert TEST_PASSPHRASE not in out2.err


def test_stale_cached_key_rescans_once_and_replaces_cache(tmp_path, monkeypatch, capsys):
    db_file = tmp_path / "line_fictional.edb"
    _create_encrypted_line_db(db_file, passphrase=TEST_PASSPHRASE)
    archive_path = tmp_path / "data" / "archive.db"
    settings_file = write_settings(tmp_path, archive_path=archive_path, line_db_path=db_file)
    cache_path = archive_path.parent / CACHE_FILENAME

    stale_key = "f" * 32
    save_cached_key(cache_path, stale_key)
    assert load_cached_key(cache_path) == stale_key

    scan_calls = 0

    def counting_scan(*_args, **_kwargs):
        nonlocal scan_calls
        scan_calls += 1
        return TEST_PASSPHRASE

    monkeypatch.setattr(key_extractor, "extract_key", counting_scan)

    code = line_main(["--settings", str(settings_file), "conversations"])
    out = capsys.readouterr()
    assert code == 0
    assert scan_calls == 1
    assert load_cached_key(cache_path) == TEST_PASSPHRASE
    assert len(json.loads(out.out)["conversations"]) == 5
    assert TEST_PASSPHRASE not in out.out
    assert stale_key not in out.out
    assert TEST_PASSPHRASE not in out.err
    assert stale_key not in out.err

    # Subsequent run uses the replaced cache without scanning
    assert line_main(["--settings", str(settings_file), "conversations"]) == 0
    capsys.readouterr()
    assert scan_calls == 1


def test_corrupt_cache_file_rescans_once_and_replaces_cache(tmp_path, monkeypatch, capsys):
    db_file = tmp_path / "line_fictional.edb"
    _create_encrypted_line_db(db_file, passphrase=TEST_PASSPHRASE)
    archive_path = tmp_path / "data" / "archive.db"
    settings_file = write_settings(tmp_path, archive_path=archive_path, line_db_path=db_file)
    cache_path = archive_path.parent / CACHE_FILENAME

    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_bytes(b"not-a-valid-dpapi-blob")
    assert load_cached_key(cache_path) is None

    scan_calls = 0

    def counting_scan(*_args, **_kwargs):
        nonlocal scan_calls
        scan_calls += 1
        return TEST_PASSPHRASE

    monkeypatch.setattr(key_extractor, "extract_key", counting_scan)

    code = line_main(["--settings", str(settings_file), "conversations"])
    capsys.readouterr()
    assert code == 0
    assert scan_calls == 1
    assert load_cached_key(cache_path) == TEST_PASSPHRASE


def test_line_not_running_with_no_working_cache_returns_json_error(tmp_path, monkeypatch, capsys):
    db_file = tmp_path / "line_fictional.edb"
    _create_encrypted_line_db(db_file)
    archive_path = tmp_path / "data" / "archive.db"
    settings_file = write_settings(tmp_path, archive_path=archive_path, line_db_path=db_file)
    cache_path = archive_path.parent / CACHE_FILENAME

    monkeypatch.setattr(key_extractor, "extract_key", lambda *_args, **_kwargs: None)

    # Case 1: no cache file at all
    code = line_main(["--settings", str(settings_file), "conversations"])
    out = capsys.readouterr()
    assert code == 1
    payload = json.loads(out.out)
    assert "error" in payload
    assert "running" in payload["error"].lower()
    assert not cache_path.exists()

    # Case 2: stale cache file + LINE not running
    stale_key = "f" * 32
    save_cached_key(cache_path, stale_key)
    code2 = line_main(["--settings", str(settings_file), "conversations"])
    out2 = capsys.readouterr()
    assert code2 == 1
    payload2 = json.loads(out2.out)
    assert "error" in payload2
    assert "running" in payload2["error"].lower()
    assert stale_key not in out2.out
    assert stale_key not in out2.err


def test_cache_file_is_not_plaintext_and_key_never_leaks_in_errors(tmp_path, monkeypatch, capsys):
    secret_key = "secret_fictional_key_9876543210ab"
    cache_path = Path(tmp_path) / CACHE_FILENAME
    save_cached_key(cache_path, secret_key)

    raw = cache_path.read_bytes()
    assert secret_key.encode("utf-8") not in raw
    assert secret_key.encode("utf-16-le") not in raw
    assert unprotect_bytes(protect_bytes(secret_key.encode("utf-8"))).decode("utf-8") == secret_key
    assert load_cached_key(cache_path) == secret_key

    # Also verify a wrong scanned key never leaks in error output or gets cached
    db_file = tmp_path / "line_fictional.edb"
    _create_encrypted_line_db(db_file)
    archive_path = tmp_path / "data" / "archive.db"
    settings_file = write_settings(tmp_path, archive_path=archive_path, line_db_path=db_file)
    fresh_cache = archive_path.parent / CACHE_FILENAME

    monkeypatch.setattr(key_extractor, "extract_key", lambda *_args, **_kwargs: secret_key)
    code = line_main(["--settings", str(settings_file), "conversations"])
    out = capsys.readouterr()
    assert code == 1
    payload = json.loads(out.out)
    assert "error" in payload
    assert secret_key not in out.out
    assert secret_key not in out.err
    assert not fresh_cache.exists()
