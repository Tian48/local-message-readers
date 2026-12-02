"""Read-only LINE Desktop local database snapshot, key scan, and conversation classification."""

from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import db_reader
import key_extractor

from readers.line.extract import format_line_time as format_line_time
from readers.line.extract import read_line_data
from readers.line.keycache import get_line_key_cache_path, load_cached_key, save_cached_key
from readers.settings import get_path_setting

TEMP_PREFIX = "line-reader-"
_EXCLUDE_PREFIXES = ("album_", "keep_", "chatstats_")


def get_default_line_db_dir() -> Path:
    """Return LINE Desktop's default local database directory."""
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return Path(base) / "LINE" / "Data" / "db"


def resolve_line_db_path(db_path: str | Path | None = None) -> Path:
    """Resolve the LINE .edb database path from CLI flag, settings, or auto-detection."""
    configured = db_path if db_path is not None else get_path_setting("line_db_path")
    if configured is not None:
        path = Path(configured)
        if not path.is_file():
            raise FileNotFoundError(f"LINE database not found: {path}")
        return path

    data_dir = get_default_line_db_dir()
    if not data_dir.is_dir():
        raise FileNotFoundError(
            f"LINE database directory not found: {data_dir}; set line_db_path in settings or pass --db-path"
        )

    candidates = sorted(
        p
        for p in data_dir.iterdir()
        if p.is_file()
        and p.suffix.lower() == ".edb"
        and not p.name.lower().startswith(_EXCLUDE_PREFIXES)
    )
    if not candidates:
        raise FileNotFoundError(
            f"No LINE database (.edb) found in {data_dir}; set line_db_path in settings or pass --db-path"
        )
    if len(candidates) > 1:
        raise RuntimeError(
            f"Multiple LINE databases ({len(candidates)}) found in {data_dir}; "
            "set line_db_path in settings or pass --db-path"
        )
    return candidates[0]


def _open_and_validate(snapshot_path: Path, key: str) -> Any:
    """Open the encrypted snapshot and run a real query to verify the key."""
    conn = db_reader._open_encrypted(str(snapshot_path), key)
    try:
        conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchall()
    except Exception:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass
        raise
    return conn


@contextmanager
def open_line_snapshot(db_path: Path, cache_path: Path | None = None) -> Iterator[Any]:
    """Copy the .edb and its WAL/SHM to a per-run temp directory, try cached key or scan once, and open read-only."""
    temp_dir = Path(tempfile.mkdtemp(prefix=TEMP_PREFIX))
    conn = None
    try:
        snapshot_path = temp_dir / db_path.name
        shutil.copy2(db_path, snapshot_path)
        for suffix in ("-wal", "-shm"):
            sidecar = Path(f"{db_path}{suffix}")
            if sidecar.is_file():
                shutil.copy2(sidecar, temp_dir / sidecar.name)

        resolved_cache_path = cache_path if cache_path is not None else get_line_key_cache_path()
        cached_key = load_cached_key(resolved_cache_path)
        if cached_key:
            try:
                conn = _open_and_validate(snapshot_path, cached_key)
            except Exception:  # noqa: BLE001
                conn = None

        if conn is None:
            key = key_extractor.extract_key(str(snapshot_path), require_consent=False)
            if not key:
                raise RuntimeError("LINE must be running once so the database key can be read")
            conn = _open_and_validate(snapshot_path, key)
            save_cached_key(resolved_cache_path, key)

        yield conn
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
        shutil.rmtree(temp_dir, ignore_errors=True)
        if temp_dir.exists():
            raise RuntimeError(
                f"LINE snapshot directory could not be deleted; delete it manually: {temp_dir}"
            )


def read_conversations(conn: Any) -> list[dict[str, Any]]:
    """Read and classify LINE 26.6 conversations from an open decrypted connection."""
    return read_line_data(conn).conversations
