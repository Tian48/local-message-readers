"""Tests for line-reader refresh throttle, --refresh, --no-refresh, and current_up_to (issue #33)."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest
from conftest import settings_args, write_settings

import key_extractor
from readers.archive import Archive
from readers.line.cli import main as line_main
from readers.line.sync import LineIngestOutcome
from readers.refresh import profile_key
from tests.test_line_conversations import TEST_PASSPHRASE, _create_encrypted_line_db

TZ = timezone(timedelta(hours=8))


def _run_line(
    *argv: str,
    settings_file: Path,
    archive_path: Path,
    db_path: Path | None = None,
    capsys: pytest.CaptureFixture[str],
) -> tuple[int, dict]:
    full_argv = [
        "--settings",
        str(settings_file),
        "--archive-path",
        str(archive_path),
    ]
    if db_path is not None:
        full_argv.extend(["--db-path", str(db_path)])
    full_argv.extend(argv)
    code = line_main(full_argv)
    out = capsys.readouterr().out
    return code, json.loads(out)


def _seed_line_archive(
    tmp_path: Path, interval: int, sync_time: datetime
) -> tuple[Path, Path, Path]:
    arc_path = tmp_path / "arc.db"
    db_file = tmp_path / "line_fictional.edb"
    _create_encrypted_line_db(db_file)
    settings = write_settings(
        tmp_path,
        archive_path=arc_path,
        line_db_path=db_file,
        refresh_min_interval_seconds=interval,
    )
    arc = Archive(db_path=arc_path)
    arc.ingest_conversations(
        "line",
        [{"id": "u_alice_fictional", "name": "Alice Fictional", "is_group": False, "last_time": "", "last_timestamp": 0}],
        source="local",
    )
    arc.record_sync("line", source="cache", status="ok", sync_time=sync_time.isoformat(timespec="seconds"))
    arc.set_clean_refresh("line", sync_time.timestamp(), profile_key(db_file))
    return arc_path, db_file, settings


def test_second_query_within_interval_skips_without_opening_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    arc_path = tmp_path / "arc.db"
    db_file = tmp_path / "line_fictional.edb"
    _create_encrypted_line_db(db_file)
    settings = write_settings(
        tmp_path,
        archive_path=arc_path,
        line_db_path=db_file,
        refresh_min_interval_seconds=120,
    )
    monkeypatch.setattr(key_extractor, "extract_key", lambda *_args, **_kwargs: TEST_PASSPHRASE)

    t0 = datetime(2026, 11, 20, 9, 0, 0, tzinfo=TZ)
    t1 = t0 + timedelta(seconds=60)

    with patch("readers.line.sync._now", return_value=t0):
        code1, out1 = _run_line("conversations", settings_file=settings, archive_path=arc_path, capsys=capsys)

    assert code1 == 0
    assert out1["refresh"]["status"] == "ok"
    assert out1["refresh"]["current_up_to"] is not None
    assert "current_up_to_reason" not in out1["refresh"]
    assert len(out1["conversations"]) == 5

    with (
        patch("readers.line.sync.open_line_snapshot", side_effect=AssertionError("should not open LINE snapshot")),
        patch("readers.line.sync._now", return_value=t1),
    ):
        code2, out2 = _run_line("conversations", settings_file=settings, archive_path=arc_path, capsys=capsys)

    assert code2 == 0
    assert out2["refresh"]["status"] == "skipped"
    assert "within 120s interval" in out2["refresh"]["reason"]
    assert out2["refresh"]["current_up_to"] == out1["refresh"]["current_up_to"]
    assert len(out2["conversations"]) == 5


def test_query_after_interval_refreshes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    t0 = datetime(2026, 11, 20, 9, 0, 0, tzinfo=TZ)
    arc_path, _db_file, settings = _seed_line_archive(tmp_path, 120, t0)
    monkeypatch.setattr(key_extractor, "extract_key", lambda *_args, **_kwargs: TEST_PASSPHRASE)

    with (
        patch("readers.line.sync.open_line_snapshot", side_effect=AssertionError("should be throttled at 119s")),
        patch("readers.line.sync._now", return_value=t0 + timedelta(seconds=119)),
    ):
        code_skip, out_skip = _run_line("conversations", settings_file=settings, archive_path=arc_path, capsys=capsys)
    assert code_skip == 0
    assert out_skip["refresh"]["status"] == "skipped"

    with patch("readers.line.sync._now", return_value=t0 + timedelta(seconds=120)):
        code, out = _run_line("conversations", settings_file=settings, archive_path=arc_path, capsys=capsys)

    assert code == 0
    assert out["refresh"]["status"] == "ok"
    assert len(out["conversations"]) == 5


@pytest.mark.parametrize("flag_position", ["before", "after"])
def test_refresh_flag_forces_refresh_within_interval(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    flag_position: str,
) -> None:
    t0 = datetime(2026, 11, 20, 9, 0, 0, tzinfo=TZ)
    arc_path, _db_file, settings = _seed_line_archive(tmp_path, 120, t0)
    monkeypatch.setattr(key_extractor, "extract_key", lambda *_args, **_kwargs: TEST_PASSPHRASE)

    # Confirm the same timestamp without --refresh is genuinely throttled
    with (
        patch("readers.line.sync.open_line_snapshot", side_effect=AssertionError("should be throttled without --refresh")),
        patch("readers.line.sync._now", return_value=t0 + timedelta(seconds=10)),
    ):
        code_skip, out_skip = _run_line("conversations", settings_file=settings, archive_path=arc_path, capsys=capsys)
    assert code_skip == 0
    assert out_skip["refresh"]["status"] == "skipped"
    assert "within 120s interval" in out_skip["refresh"]["reason"]

    argv = ("--refresh", "conversations") if flag_position == "before" else ("conversations", "--refresh")
    with patch("readers.line.sync._now", return_value=t0 + timedelta(seconds=10)):
        code, out = _run_line(*argv, settings_file=settings, archive_path=arc_path, capsys=capsys)

    assert code == 0
    assert out["refresh"]["status"] == "ok"
    assert len(out["conversations"]) == 5


def test_no_refresh_skips_and_reports_never_synced_reason(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    arc_path = tmp_path / "arc.db"
    Archive(db_path=arc_path)
    settings = write_settings(tmp_path, archive_path=arc_path)

    with patch("readers.line.sync.open_line_snapshot", side_effect=AssertionError("should not open LINE snapshot")):
        code, out = _run_line(
            "conversations",
            "--no-refresh",
            settings_file=settings,
            archive_path=arc_path,
            db_path=tmp_path / "absent.edb",
            capsys=capsys,
        )

    assert code == 0
    assert out["conversations"] == []
    assert out["refresh"]["status"] == "skipped"
    assert "--no-refresh" in out["refresh"]["reason"]
    assert out["refresh"]["current_up_to"] is None
    assert "LINE" in out["refresh"]["current_up_to_reason"]


def test_no_refresh_preserves_existing_token(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    t0 = datetime(2026, 11, 20, 9, 0, 0, tzinfo=TZ)
    arc_path, db_file, settings = _seed_line_archive(tmp_path, 120, t0)

    with patch("readers.line.sync._now", return_value=t0 + timedelta(seconds=10)):
        code, out = _run_line(
            "--no-refresh",
            "conversations",
            settings_file=settings,
            archive_path=arc_path,
            capsys=capsys,
        )

    assert code == 0
    assert out["refresh"]["status"] == "skipped"
    assert "--no-refresh" in out["refresh"]["reason"]
    assert out["refresh"]["current_up_to"] == t0.isoformat(timespec="seconds")
    assert Archive(db_path=arc_path).get_clean_refresh("line") == (t0.timestamp(), profile_key(db_file))


@pytest.mark.parametrize(
    "flags",
    [
        ("--refresh", "--no-refresh", "conversations"),
        ("conversations", "--refresh", "--no-refresh"),
        ("--refresh", "conversations", "--no-refresh"),
        ("--no-refresh", "conversations", "--refresh"),
    ],
)
def test_refresh_and_no_refresh_together_is_usage_error(
    tmp_path: Path, flags: tuple[str, ...]
) -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "readers.line", *settings_args(tmp_path), *flags],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode != 0
    assert "--refresh" in proc.stderr and "--no-refresh" in proc.stderr


def test_failed_refresh_outcome_clears_token_and_next_run_refreshes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    t0 = datetime(2026, 11, 20, 9, 0, 0, tzinfo=TZ)
    earlier_ok = t0.isoformat(timespec="seconds")
    arc_path, _db_file, settings = _seed_line_archive(tmp_path, 120, t0)

    # First query forces a refresh that returns a failed outcome.
    with (
        patch(
            "readers.line.sync.ingest_line",
            return_value=LineIngestOutcome(success=False, failures=["db locked"], error="db locked"),
        ),
        patch("readers.line.sync._now", return_value=t0 + timedelta(seconds=10)),
    ):
        code1, out1 = _run_line(
            "conversations",
            "--refresh",
            settings_file=settings,
            archive_path=arc_path,
            capsys=capsys,
        )

    assert code1 == 0
    assert out1["refresh"]["status"] == "failed"
    assert out1["refresh"]["error"] == "db locked"
    assert out1["refresh"]["current_up_to"] == earlier_ok
    assert Archive(db_path=arc_path).get_clean_refresh("line") is None

    # Second query is within 120s of t0, but must refresh because the previous attempt failed
    monkeypatch.setattr(key_extractor, "extract_key", lambda *_args, **_kwargs: TEST_PASSPHRASE)
    with patch("readers.line.sync._now", return_value=t0 + timedelta(seconds=20)):
        code2, out2 = _run_line(
            "conversations",
            settings_file=settings,
            archive_path=arc_path,
            capsys=capsys,
        )

    assert code2 == 0
    assert out2["refresh"]["status"] == "ok"
    assert len(out2["conversations"]) == 5


def test_failed_refresh_exception_clears_token_and_next_run_refreshes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    t0 = datetime(2026, 11, 20, 9, 0, 0, tzinfo=TZ)
    earlier_ok = t0.isoformat(timespec="seconds")
    arc_path, _db_file, settings = _seed_line_archive(tmp_path, 120, t0)

    with (
        patch("readers.line.sync.open_line_snapshot", side_effect=RuntimeError("LINE is not running")),
        patch("readers.line.sync._now", return_value=t0 + timedelta(seconds=10)),
    ):
        code1, out1 = _run_line(
            "conversations",
            "--refresh",
            settings_file=settings,
            archive_path=arc_path,
            capsys=capsys,
        )

    assert code1 == 1
    assert "LINE is not running" in out1["error"]
    assert out1["refresh"]["status"] == "failed"
    assert out1["refresh"]["current_up_to"] == earlier_ok
    assert Archive(db_path=arc_path).get_clean_refresh("line") is None
    assert Archive(db_path=arc_path).get_data_current_up_to("line") == earlier_ok

    # Next run within 120s still refreshes instead of being throttled
    monkeypatch.setattr(key_extractor, "extract_key", lambda *_args, **_kwargs: TEST_PASSPHRASE)
    with patch("readers.line.sync._now", return_value=t0 + timedelta(seconds=20)):
        code2, out2 = _run_line(
            "conversations",
            settings_file=settings,
            archive_path=arc_path,
            capsys=capsys,
        )

    assert code2 == 0
    assert out2["refresh"]["status"] == "ok"
    assert len(out2["conversations"]) == 5


def test_missing_source_clears_token_before_database_returns(tmp_path, monkeypatch, capsys):
    t0 = datetime(2026, 11, 20, 9, 0, 0, tzinfo=TZ)
    archive_path, db_file, settings = _seed_line_archive(tmp_path, 120, t0)
    absent = db_file.with_suffix(".offline")
    db_file.rename(absent)
    with patch("readers.line.sync._now", return_value=t0 + timedelta(seconds=10)):
        assert Archive(archive_path).get_clean_refresh("line") is not None
        code, out = _run_line("conversations", "--refresh", settings_file=settings, archive_path=archive_path, capsys=capsys)
        assert code == 1
        assert out["refresh"]["status"] == "failed"
        assert Archive(archive_path).get_clean_refresh("line") is None
        absent.rename(db_file)
        monkeypatch.setattr(key_extractor, "extract_key", lambda *_args, **_kwargs: TEST_PASSPHRASE)
        code, out = _run_line("conversations", settings_file=settings, archive_path=archive_path, capsys=capsys)
    assert code == 0
    assert out["refresh"]["status"] == "ok"


def test_failed_refresh_with_empty_archive_returns_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    arc_path = tmp_path / "arc.db"
    db_file = tmp_path / "line_fictional.edb"
    _create_encrypted_line_db(db_file)
    settings = write_settings(tmp_path, archive_path=arc_path, line_db_path=db_file)

    with patch(
        "readers.line.sync.ingest_line",
        return_value=LineIngestOutcome(success=False, failures=["corrupt db"], error="corrupt db"),
    ):
        code, out = _run_line("conversations", settings_file=settings, archive_path=arc_path, capsys=capsys)

    assert code == 1
    assert "corrupt db" in out["error"]
    assert Archive(db_path=arc_path).get_clean_refresh("line") is None
    assert Archive(db_path=arc_path).get_data_current_up_to("line") is None


def test_different_db_path_is_not_throttled_by_first_db(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    arc_path = tmp_path / "arc.db"
    db_one = tmp_path / "line_one.edb"
    db_two = tmp_path / "line_two.edb"
    _create_encrypted_line_db(db_one)
    _create_encrypted_line_db(db_two)
    settings = write_settings(tmp_path, archive_path=arc_path, refresh_min_interval_seconds=120)
    monkeypatch.setattr(key_extractor, "extract_key", lambda *_args, **_kwargs: TEST_PASSPHRASE)

    t0 = datetime(2026, 11, 20, 9, 0, 0, tzinfo=TZ)
    with patch("readers.line.sync._now", return_value=t0):
        code1, out1 = _run_line(
            "conversations",
            settings_file=settings,
            archive_path=arc_path,
            db_path=db_one,
            capsys=capsys,
        )
    assert code1 == 0
    assert out1["refresh"]["status"] == "ok"

    # Second query targets a different LINE db_path within the interval -> must refresh
    with patch("readers.line.sync._now", return_value=t0 + timedelta(seconds=10)):
        code2, out2 = _run_line(
            "conversations",
            settings_file=settings,
            archive_path=arc_path,
            db_path=db_two,
            capsys=capsys,
        )
    assert code2 == 0
    assert out2["refresh"]["status"] == "ok"


def test_current_up_to_reflects_last_successful_line_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    arc_path = tmp_path / "arc.db"
    db_file = tmp_path / "line_fictional.edb"
    _create_encrypted_line_db(db_file)
    settings = write_settings(tmp_path, archive_path=arc_path, line_db_path=db_file)
    monkeypatch.setattr(key_extractor, "extract_key", lambda *_args, **_kwargs: TEST_PASSPHRASE)

    # First merge succeeds and sets current_up_to
    code1, out1 = _run_line("conversations", settings_file=settings, archive_path=arc_path, capsys=capsys)
    assert code1 == 0
    first_sync = out1["refresh"]["current_up_to"]
    assert first_sync is not None
    assert datetime.fromisoformat(first_sync).tzinfo is not None

    # Failed forced refresh must not alter current_up_to
    with patch(
        "readers.line.sync.ingest_line",
        return_value=LineIngestOutcome(success=False, error="decrypt failed"),
    ):
        code2, out2 = _run_line(
            "conversations",
            "--refresh",
            settings_file=settings,
            archive_path=arc_path,
            capsys=capsys,
        )
    assert code2 == 0
    assert out2["refresh"]["status"] == "failed"
    assert out2["refresh"]["current_up_to"] == first_sync
