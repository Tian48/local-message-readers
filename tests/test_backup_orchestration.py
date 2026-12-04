"""Direct interface tests for readers.backup log status and in-process execute_backup orchestration."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from readers import backup


def _create_archive(path: Path) -> Path:
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE t (x INT)")
        conn.execute("INSERT INTO t VALUES (1)")
    return path


def test_read_backup_status_handles_fresh_stale_and_corrupt_lines(tmp_path: Path) -> None:
    log_path = tmp_path / "backup-log.jsonl"
    now = datetime(2026, 11, 20, 12, 0, 0, tzinfo=UTC)

    # Missing log file -> stale=True, no failure
    status_missing, failures_missing = backup.read_backup_status(log_path, now=lambda: now)
    assert status_missing == {"last_success": None, "stale": True}
    assert failures_missing == []

    # Corrupt bytes + bad JSON + offset-less timestamp + valid fresh entry
    fresh_ts = (now - timedelta(days=2)).isoformat()
    log_path.write_bytes(
        b"\xff\xfeinvalid-utf8\n"
        b"{bad json\n"
        + json.dumps({"backup": {"ok": True}, "finished": "2026-11-19T00:00:00"}).encode("utf-8")
        + b"\n"
        + json.dumps({"backup": {"ok": True}, "finished": fresh_ts}).encode("utf-8")
        + b"\n"
    )
    status_fresh, failures_fresh = backup.read_backup_status(log_path, now=lambda: now)
    assert status_fresh == {"last_success": fresh_ts, "stale": False}
    assert failures_fresh == []

    # Beyond 8 days -> stale=True
    later = now + timedelta(days=9)
    status_stale, _ = backup.read_backup_status(log_path, now=lambda: later)
    assert status_stale == {"last_success": fresh_ts, "stale": True}


def test_read_backup_status_records_unreadable_log_failure(tmp_path: Path) -> None:
    # Passing a directory triggers OSError (IsADirectoryError / PermissionError on Windows)
    status, failures = backup.read_backup_status(tmp_path)
    assert status == {"last_success": None, "stale": True}
    assert failures == ["Cannot read the backup log"]


def test_execute_backup_in_process_success_and_partial_exit_codes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    arc_path = _create_archive(tmp_path / "archive.db")
    dest_dir = tmp_path / "backups"
    dest_dir.mkdir()

    def _fake_7z_step(*, seven_zip, args, password, step_name, cwd=None):
        if step_name == "encryption":
            Path(args[5]).write_bytes(b"fake-7z")

    monkeypatch.setattr(backup, "_run_7z_step", _fake_7z_step)

    def _ok_collect(_root: Path, _key: Path, dst: Path) -> tuple[int, list[str]]:
        dst.mkdir(parents=True, exist_ok=True)
        (dst / "msg_0.db").write_bytes(b"db")
        return 1, ["wxid_demo"]

    adapters_ok = backup.BackupAdapters(
        refresh=lambda _arc: (True, "ok"),
        read_password=lambda: "StrongPass123!",
        find_7z=lambda: Path("7z.exe"),
        collect_wechat=_ok_collect,
    )
    cfg = backup.BackupConfig(archive_path=arc_path, dest_dir=dest_dir, wechat_root=tmp_path / "wx", wechat_key=tmp_path / "keys.json", keep=4)
    report, code = backup.execute_backup(cfg, adapters_ok)

    assert code == 0
    assert report["backup"]["ok"] is True
    assert report["wechat"] == {"ok": True, "error": None, "file_count": 1, "folders": ["wxid_demo"]}
    assert Path(report["backup"]["path"]).is_file()
    # execute_backup produces zero stdout/stderr side effects
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""

    # WeChat failure still produces a verified Teams backup with exit code 2
    dest_partial = tmp_path / "backups_partial"
    dest_partial.mkdir()
    cfg_partial = backup.BackupConfig(archive_path=arc_path, dest_dir=dest_partial, wechat_root=tmp_path / "wx", wechat_key=tmp_path / "keys.json", keep=4)

    def _fail_collect(_root: Path, _key: Path, _dst: Path) -> tuple[int, list[str]]:
        raise RuntimeError("wechat locked")

    adapters_partial = backup.BackupAdapters(
        refresh=lambda _arc: (True, "ok"),
        read_password=lambda: "StrongPass123!",
        find_7z=lambda: Path("7z.exe"),
        collect_wechat=_fail_collect,
    )
    report_partial, code_partial = backup.execute_backup(cfg_partial, adapters_partial)
    assert code_partial == 2
    assert report_partial["backup"]["ok"] is True
    assert report_partial["wechat"]["ok"] is False
    assert "wechat locked" in report_partial["wechat"]["error"]
