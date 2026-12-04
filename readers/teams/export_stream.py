"""Shared streaming session and 1:1 identity-resolution seam for official Teams exports (.tar or messages.json)."""

from __future__ import annotations

import re
import tarfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

import ijson

from readers.archive import Archive
from readers.teams.identity import resolve_self_id
from readers.teams.normalizer import normalize_teams_export_message

HEAD_BYTES = 64 * 1024
LEGACY_ONE_TO_ONE_PREFIX = "8:"
UNIFIED_ONE_TO_ONE_PREFIX = "19:uni01_"

_USER_ID_RE = re.compile(rb'"userId"\s*:\s*"([^"]+)"')

OverlapCounter = Callable[[list[str], str], dict[str, int]]


class _PrefixedStream:
    """Splice the already-read leading bytes back onto a non-seekable stream so ijson can read from the start."""

    def __init__(self, head: bytes, rest: BinaryIO):
        self._head = head
        self._pos = 0
        self._rest = rest

    def read(self, size: int = -1) -> bytes:
        if self._pos < len(self._head):
            if size is None or size < 0:
                chunk = self._head[self._pos :]
                self._pos = len(self._head)
                return chunk + self._rest.read()
            chunk = self._head[self._pos : self._pos + size]
            self._pos += len(chunk)
            if len(chunk) < size:
                chunk += self._rest.read(size - len(chunk))
            return chunk
        return self._rest.read(size)


def prepare_stream(stream: BinaryIO) -> tuple[str | None, Any]:
    """Read the export's userId and return a stream ijson can parse from the start.

    Seekable streams (.json files, tar members) are simply rewound; for non-seekable streams the leading chunk is spliced back.
    If userId is not in the leading chunk, a seekable stream falls back to using ijson to find the first top-level userId.
    """
    seekable = stream.seekable()
    start = stream.tell() if seekable else 0
    head = stream.read(HEAD_BYTES)
    match = _USER_ID_RE.search(head)
    # The export itself is UTF-8 JSON (not a V8 one-byte string, so the normalizer's _v8_str is not used)
    user_id = match.group(1).decode("utf-8", errors="replace") if match else None

    if not seekable:
        return user_id, _PrefixedStream(head, stream)

    if user_id is None:
        stream.seek(start)
        user_id = next(iter(ijson.items(stream, "userId")), None)
        user_id = str(user_id) if user_id else None
    stream.seek(start)
    return user_id, stream


@contextmanager
def open_export_stream(export_path: Path) -> Iterator[BinaryIO]:
    """Context manager: open the export file stream. Accepts only .tar or .json files."""
    if not export_path.exists():
        raise FileNotFoundError(f"Export path not found: '{export_path}'")
    if not export_path.is_file():
        raise ValueError(f"The export path must be a .tar or .json file; directories are not accepted: '{export_path}'")

    suffix = export_path.suffix.lower()
    if suffix == ".tar":
        with tarfile.open(export_path, "r") as tar:
            member = next(
                (m for m in tar if m.isfile() and m.name.endswith("messages.json")),
                None,
            )
            if member is None:
                raise FileNotFoundError(f"messages.json not found in the tar archive: '{export_path}'")
            stream = tar.extractfile(member)
            if stream is None:
                raise RuntimeError(f"Cannot read messages.json in the tar: '{export_path}'")
            yield stream
        return

    if suffix == ".json":
        with open(export_path, "rb") as f:
            yield f
        return

    raise ValueError(f"The export path must be a .tar or .json file: '{export_path}'")


def _build_one_to_one_candidates(archive: Archive, user_id: str | None) -> dict[str, list[str]]:
    """Build {counterpart mri (lowercase) -> list of candidate cache conversation ids} from archived cache members."""
    if not user_id:
        return {}
    self_mri = user_id.lower()
    candidates: dict[str, list[str]] = {}
    for cid, members in archive.list_conversation_members("teams").items():
        lowered = {x.lower() for x in members}
        others = lowered - {self_mri}
        if self_mri not in lowered or len(others) != 1:
            continue
        candidates.setdefault(next(iter(others)), []).append(cid)
    return candidates


def _count_overlaps(
    archive: Archive,
    export_id: str,
    message_ids: list[str],
    count_overlaps: OverlapCounter | None,
) -> dict[str, int]:
    if count_overlaps is None:
        return archive.count_cache_conversation_overlaps("teams", message_ids, exclude_conversation_id=export_id)
    return count_overlaps(message_ids, export_id)


def _pick_target(
    archive: Archive,
    export_id: str,
    candidates: list[str],
    message_ids: list[str],
    failures: list[str],
    count_overlaps: OverlapCounter | None = None,
) -> str | None:
    if len(candidates) == 1:
        return candidates[0]
    overlaps = _count_overlaps(archive, export_id, message_ids, count_overlaps)
    with_overlap = [cid for cid in candidates if overlaps.get(cid, 0) > 0]
    if len(with_overlap) == 1:
        return with_overlap[0]
    failures.append(
        f"The 1:1 conversation mapping is not unique; not merging: export_id='{export_id}', candidates={len(candidates)}, candidates with shared messages={len(with_overlap)}"
    )
    return None


def _pick_by_message_overlap(
    archive: Archive,
    export_id: str,
    message_ids: list[str],
    count_overlaps: OverlapCounter | None = None,
) -> str | None:
    overlaps = _count_overlaps(archive, export_id, message_ids, count_overlaps)
    hits = [cid for cid, n in overlaps.items() if n > 0]
    return hits[0] if len(hits) == 1 else None


def _resolve_one_to_one(
    archive: Archive,
    export_id: str,
    candidates: list[str],
    raw_msgs: list[Any],
    failures: list[str],
    count_overlaps: OverlapCounter | None = None,
) -> str | None:
    message_ids = [str(m["id"]) for m in raw_msgs if isinstance(m, dict) and m.get("id") is not None]
    if candidates:
        return _pick_target(archive, export_id, candidates, message_ids, failures, count_overlaps)
    if message_ids:
        return _pick_by_message_overlap(archive, export_id, message_ids, count_overlaps)
    return None


@dataclass
class ExportConversation:
    """One streamed Teams export conversation with lazy message normalization and 8: target resolution."""

    position: int
    export_id: str
    raw: dict[str, Any]
    _raw_msgs: list[Any]
    _archive: Archive
    _user_id: str | None
    _candidates: dict[str, list[str]]
    _failures: list[str]
    _overlap_counter: OverlapCounter | None

    @property
    def raw_message_count(self) -> int:
        return len(self._raw_msgs)

    @property
    def is_legacy_one_to_one(self) -> bool:
        return self.export_id.startswith(LEGACY_ONE_TO_ONE_PREFIX)

    @property
    def is_one_to_one(self) -> bool:
        return self.is_legacy_one_to_one or self.export_id.startswith(UNIFIED_ONE_TO_ONE_PREFIX)

    def resolve_target(self) -> tuple[str, bool]:
        """Resolve legacy 8: 1:1 export ids via alias -> member candidates -> overlap counter.

        Returns (target_id, mapped). Non-8: ids return (export_id, False).
        """
        if not self.is_legacy_one_to_one:
            return self.export_id, False
        alias_target = self._archive.get_alias_target("teams", self.export_id)
        if alias_target:
            return alias_target, True
        candidates = self._candidates.get(self.export_id.lower(), [])
        merged = _resolve_one_to_one(
            self._archive,
            self.export_id,
            candidates,
            self._raw_msgs,
            self._failures,
            self._overlap_counter,
        )
        return (merged, True) if merged else (self.export_id, False)

    def iter_messages(self, target_id: str) -> Iterator[dict[str, Any]]:
        """Lazily normalize MessageList for target_id, recording degraded fields and parse errors into failures."""
        for pos, m in enumerate(self._raw_msgs):
            try:
                msg_degraded: list[str] = []
                normalized = normalize_teams_export_message(m, target_id, user_id=self._user_id, degraded=msg_degraded)
                for fld in msg_degraded:
                    self._failures.append(
                        f"Export message field could not be parsed (rest of the content kept): conv='{target_id}', position={pos}, "
                        f"id='{m.get('id', 'unknown')}': field {fld}"
                    )
                yield normalized
            except Exception as e:  # noqa: BLE001
                mid = m.get("id", "unknown") if isinstance(m, dict) else "unknown"
                self._failures.append(
                    f"Could not parse export message: conv='{target_id}', position={pos}, id='{mid}': {type(e).__name__}"
                )


class ExportSession:
    """Streaming Teams official-export session holding resolved self identity and 1:1 candidate index."""

    def __init__(
        self,
        stream: Any,
        archive: Archive,
        user_id: str | None,
        failures: list[str],
        overlap_counter: OverlapCounter | None,
    ) -> None:
        self._stream = stream
        self._archive = archive
        self.user_id = user_id
        self.failures = failures
        self._overlap_counter = overlap_counter
        self._candidates = _build_one_to_one_candidates(archive, user_id)

    def conversations(self) -> Iterator[ExportConversation]:
        """Stream conversations from the export one at a time without loading the full JSON."""
        for pos, conv_dict in enumerate(ijson.items(self._stream, "conversations.item")):
            raw_msgs = conv_dict.pop("MessageList", None) or [] if isinstance(conv_dict, dict) else []
            export_id = str(conv_dict.get("id") or "") if isinstance(conv_dict, dict) else ""
            yield ExportConversation(
                position=pos,
                export_id=export_id,
                raw=conv_dict,
                _raw_msgs=raw_msgs,
                _archive=self._archive,
                _user_id=self.user_id,
                _candidates=self._candidates,
                _failures=self.failures,
                _overlap_counter=self._overlap_counter,
            )


@contextmanager
def open_export_session(
    export_path: Path,
    archive: Archive,
    failures: list[str],
    *,
    overlap_counter: OverlapCounter | None = None,
) -> Iterator[ExportSession]:
    """Open .tar/.json export stream, resolve self userId, and yield an ExportSession."""
    with open_export_stream(export_path) as raw_stream:
        raw_user_id, stream = prepare_stream(raw_stream)
        user_id = resolve_self_id(raw_user_id)
        if not user_id:
            failures.append(
                "Export is missing userId: cannot determine is_self; 1:1 conversations can only be matched by shared message id"
            )
        yield ExportSession(stream, archive, user_id, failures, overlap_counter)
