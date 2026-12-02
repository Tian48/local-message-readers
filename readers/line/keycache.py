"""Windows DPAPI cache for the LINE Desktop database key."""

from __future__ import annotations

import ctypes
import os
import tempfile
from ctypes import wintypes
from pathlib import Path

from readers.archive import get_default_data_dir

CACHE_FILENAME = "line-key-cache.bin"
_CRYPTPROTECT_UI_FORBIDDEN = 0x1


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_byte)),
    ]


_crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

_crypt32.CryptProtectData.argtypes = [
    ctypes.POINTER(_DATA_BLOB),
    wintypes.LPCWSTR,
    ctypes.POINTER(_DATA_BLOB),
    ctypes.c_void_p,
    ctypes.c_void_p,
    wintypes.DWORD,
    ctypes.POINTER(_DATA_BLOB),
]
_crypt32.CryptProtectData.restype = wintypes.BOOL

_crypt32.CryptUnprotectData.argtypes = [
    ctypes.POINTER(_DATA_BLOB),
    ctypes.POINTER(wintypes.LPWSTR),
    ctypes.POINTER(_DATA_BLOB),
    ctypes.c_void_p,
    ctypes.c_void_p,
    wintypes.DWORD,
    ctypes.POINTER(_DATA_BLOB),
]
_crypt32.CryptUnprotectData.restype = wintypes.BOOL

_kernel32.LocalFree.argtypes = [ctypes.c_void_p]
_kernel32.LocalFree.restype = ctypes.c_void_p


def get_line_key_cache_path(archive_path: str | Path | None = None) -> Path:
    """Return the DPAPI key cache path next to archive_path, or in the default data dir."""
    if archive_path is not None:
        return Path(archive_path).parent / CACHE_FILENAME
    return get_default_data_dir() / CACHE_FILENAME


def _bytes_to_blob(data: bytes) -> tuple[_DATA_BLOB, ctypes.Array[ctypes.c_char] | None]:
    if not data:
        return _DATA_BLOB(0, None), None
    buf = ctypes.create_string_buffer(data, len(data))
    blob = _DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte)))
    return blob, buf


def protect_bytes(plaintext: bytes) -> bytes:
    """Encrypt bytes for the current Windows user via DPAPI."""
    blob_in, _buf = _bytes_to_blob(plaintext)
    blob_out = _DATA_BLOB()
    if not _crypt32.CryptProtectData(
        ctypes.byref(blob_in),
        None,
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(blob_out),
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        if blob_out.pbData:
            _kernel32.LocalFree(blob_out.pbData)


def unprotect_bytes(ciphertext: bytes) -> bytes:
    """Decrypt DPAPI-protected bytes for the current Windows user."""
    if not ciphertext:
        raise ValueError("Empty DPAPI payload")
    blob_in, _buf = _bytes_to_blob(ciphertext)
    blob_out = _DATA_BLOB()
    if not _crypt32.CryptUnprotectData(
        ctypes.byref(blob_in),
        None,
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(blob_out),
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        if blob_out.pbData:
            _kernel32.LocalFree(blob_out.pbData)


def load_cached_key(cache_path: Path) -> str | None:
    """Read and decrypt the cached LINE key, returning None when missing or corrupt."""
    try:
        ciphertext = cache_path.read_bytes()
    except OSError:
        return None
    if not ciphertext:
        return None
    try:
        key = unprotect_bytes(ciphertext).decode("utf-8")
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    return key or None


def save_cached_key(cache_path: Path, key: str) -> None:
    """Encrypt and atomically write the LINE database key to cache_path."""
    if not key:
        raise ValueError("Cannot cache an empty key")
    encrypted = protect_bytes(key.encode("utf-8"))
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=cache_path.parent, prefix=".line-key-cache-")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(encrypted)
        os.replace(tmp_path, cache_path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
