"""WeChat upstream-tool seam: isolates wechat-cli AppContext, DBCache temp lifecycle, and shard access."""

from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from typing import Any, Protocol, runtime_checkable

from wechat_cli.core.contacts import get_contact_names as _default_get_contact_names
from wechat_cli.core.contacts import get_self_username as _default_get_self_username
from wechat_cli.core.context import AppContext as _DefaultAppContext
from wechat_cli.core.db_cache import DBCache as _DefaultDBCache
from wechat_cli.core.messages import (
    _iter_table_contexts as _default_iter_table_contexts,
    _load_search_contexts_from_db as _default_load_search_contexts_from_db,
    resolve_chat_context as _default_resolve_chat_context,
)

TEMP_PREFIX = "wechat-reader-"


class PlaintextCleanupError(RuntimeError):
    """Raised when temporary decrypted WeChat plaintext files cannot be removed on exit."""

    def __init__(self, cache_dir: str):
        super().__init__(f"Decrypted plaintext could not be deleted; delete it manually: {cache_dir}")
        self.cache_dir = cache_dir


@runtime_checkable
class WeChatStore(Protocol):
    """Interface hiding the upstream wechat-cli AppContext and decrypted SQLite cache."""

    @property
    def db_dir(self) -> str: ...

    def session_db_path(self) -> str | None: ...

    def hardlink_db_path(self) -> str | None: ...

    def contact_names(self) -> dict[str, str]: ...

    def self_username(self) -> str: ...

    def display_name(self, user_id: str, names: dict[str, str]) -> str: ...

    def resolve_table_contexts(self, conversation: str) -> tuple[dict[str, Any], list[dict[str, Any]]]: ...

    def all_table_contexts(self, *, exclude_official: Callable[[str], bool]) -> tuple[list[dict[str, Any]], list[str]]: ...

    def open_message_shards(self) -> tuple[list[tuple[str, str]], list[str]]: ...


class AppContextStore:
    """Adapter wrapping a wechat-cli AppContext (or test fake) behind the WeChatStore interface."""

    def __init__(
        self,
        app: Any,
        *,
        get_contact_names: Callable[[Any, Any], dict[str, str]] = _default_get_contact_names,
        get_self_username: Callable[[Any, Any, Any], str] = _default_get_self_username,
        resolve_chat_context: Callable[[str, Any, Any, Any], dict[str, Any] | None] = _default_resolve_chat_context,
        iter_table_contexts: Callable[[dict[str, Any]], Iterator[dict[str, Any]]] = _default_iter_table_contexts,
        load_search_contexts_from_db: Callable[[sqlite3.Connection, str, dict[str, str]], list[dict[str, Any]]] = (
            _default_load_search_contexts_from_db
        ),
    ) -> None:
        self._app = app
        self._get_contact_names = get_contact_names
        self._get_self_username = get_self_username
        self._resolve_chat_context = resolve_chat_context
        self._iter_table_contexts = iter_table_contexts
        self._load_search_contexts_from_db = load_search_contexts_from_db

    @property
    def db_dir(self) -> str:
        return self._app.db_dir

    def session_db_path(self) -> str | None:
        return self._app.cache.get(os.path.join("session", "session.db"))

    def hardlink_db_path(self) -> str | None:
        try:
            return self._app.cache.get(os.path.join("hardlink", "hardlink.db"))
        except Exception:  # noqa: BLE001
            return None

    def contact_names(self) -> dict[str, str]:
        return self._get_contact_names(self._app.cache, self._app.decrypted_dir)

    def self_username(self) -> str:
        return self._get_self_username(self._app.db_dir, self._app.cache, self._app.decrypted_dir)

    def display_name(self, user_id: str, names: dict[str, str]) -> str:
        return self._app.display_name_fn(user_id, names)

    def resolve_table_contexts(self, conversation: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        ctx = self._resolve_chat_context(
            conversation, self._app.msg_db_keys, self._app.cache, self._app.decrypted_dir
        )
        if not ctx:
            raise ValueError(f"conversation not found: {conversation}")
        return ctx, list(self._iter_table_contexts(ctx))

    def all_table_contexts(self, *, exclude_official: Callable[[str], bool]) -> tuple[list[dict[str, Any]], list[str]]:
        names = self.contact_names()
        contexts: list[dict[str, Any]] = []
        failures: list[str] = []
        for rel_key in self._app.msg_db_keys:
            path = self._app.cache.get(rel_key)
            if not path:
                continue
            try:
                with closing(sqlite3.connect(path)) as conn:
                    # For a table that cannot be mapped to a conversation id, the results cannot be attributed; skip it
                    contexts.extend(
                        c
                        for c in self._load_search_contexts_from_db(conn, path, names)
                        if c["username"] and not exclude_official(c["username"])
                    )
            except Exception as e:  # noqa: BLE001
                failures.append(f"{rel_key}: {e}")
        return contexts, failures

    def open_message_shards(self) -> tuple[list[tuple[str, str]], list[str]]:
        shards: list[tuple[str, str]] = []
        failures: list[str] = []
        for rel_key in self._app.msg_db_keys:
            shard_disk_path = os.path.join(self._app.db_dir, rel_key)
            try:
                os.stat(shard_disk_path)
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError as e:
                failures.append(f"{rel_key}: {e}")
                continue
            try:
                db_path = self._app.cache.get(rel_key)
            except Exception:  # noqa: BLE001
                db_path = None
            if not db_path:
                failures.append(f"{rel_key}: could not be opened")
                continue
            shards.append((rel_key, db_path))
        return shards, failures


class WeChatCliStore(AppContextStore):
    """Production WeChatStore managing per-run decrypted temp directory and DBCache globals."""

    @classmethod
    @contextmanager
    def open(
        cls,
        *,
        app_factory: Callable[[], Any] = _DefaultAppContext,
        db_cache_cls: Any = _DefaultDBCache,
        temp_prefix: str = TEMP_PREFIX,
        mkdtemp_fn: Callable[..., str] | None = None,
        **hooks: Any,
    ) -> Iterator[WeChatCliStore]:
        mkdtemp = tempfile.mkdtemp if mkdtemp_fn is None else mkdtemp_fn
        cache_dir = mkdtemp(prefix=temp_prefix)
        # The upstream cache directory is a class attribute; point it at this run's dedicated temp directory and delete the
        # whole thing at exit, leaving the upstream shared cache untouched. Never restore the old values: upstream registers
        # an atexit cleanup that writes MTIME_FILE, and restoring would make it overwrite the shared cache at process exit.
        db_cache_cls.CACHE_DIR = cache_dir
        db_cache_cls.MTIME_FILE = os.path.join(cache_dir, "_mtimes.json")
        try:
            yield cls(app_factory(), **hooks)
        finally:
            shutil.rmtree(cache_dir, ignore_errors=True)
            if os.path.exists(cache_dir):
                raise PlaintextCleanupError(cache_dir)


def as_store(app_or_store: Any, **hooks: Any) -> WeChatStore:
    """Wrap a raw AppContext or test fake in AppContextStore if it is not already a WeChatStore."""
    if isinstance(app_or_store, WeChatStore):
        return app_or_store
    return AppContextStore(app_or_store, **hooks)
