# Changelog

Each release's notes on GitHub are this file's section for that version. `scripts/release.ps1` refuses to release a version that has no section here, so write the section before releasing.

## [Unreleased]

## [0.4.1] - 2026-12-04

### Fixes

- **A minute-only end bound covers the whole minute.** `--end "2026-01-01 09:30"` now includes 09:30:00 through 09:30:59, as a date-only end bound covers the whole day. Before, it stopped at 09:30:00. Non-zero-padded input such as `2026-1-1 9:30`, which was never a documented format, is now rejected (ADR-0010, #49).
- **WeChat no longer touches the upstream wechat-cli shared cache at exit.** The reader now leaves wechat-cli's cache settings pointing at its own deleted temp folder, so the atexit write that wechat-cli registers no longer overwrites `%TEMP%\wechat_cli_cache\_mtimes.json` (#43).
- **`line-reader recent --help` describes `--since` correctly again.** It is exclusive (strictly after `--since`), and `--limit` is a page size that keeps messages tied at the page boundary (#37).

### Internal

- Restructured with no change to command output or archive contents: one shared Archive query CLI for Teams and LINE (`readers/archive_cli.py`, #37); archive merge-conflict rules, where a differing `thread_id` now also counts as a conflict (#39); Teams official-export streaming and 1:1 resolution (`readers/teams/export_stream.py`, #41); a WeChat store seam with unified download path safety (`readers/wechat_store.py`, #43); single-pass LINE schema extraction (`readers/line/extract.py`, #45); and backup orchestration that reads no environment variables (#47).

## [0.4.0] - 2026-12-02

- **LINE reader (`line-reader`)**: added `conversations`, `messages`, `search`, and `recent` over LINE Desktop 26.6's encrypted local `.edb` database into the shared cumulative archive (`channel="line"`, `source="local"`), with per-run temp snapshot cleanup, DPAPI-encrypted key caching and single-rescan fallback, OpenChat sub-talks as conversations and OpenChat thread replies attached to their parent room with `thread_id`, official-account filtering (`line_include_official_conversations` allow list), `recent` exclusion (`line_exclude_conversations`, `excluded_messages`), and `[smoke] line` real-data smoke test (#25, #28, #29, #30, #31, #32, #33, #34).
- **Shared refresh & throttle module (`readers/refresh.py`)**: extracted channel-agnostic refresh throttling (`refresh_min_interval_seconds`, `--refresh`, `--no-refresh`, pessimistic Rule A2 token bookkeeping per `(channel, profile)`) out of `readers/teams/cli.py` so Teams and LINE share one refresh contract (#27, #33).

## [0.3.0] - 2026-11-26

- **WeChat: `wechat-reader download` exports locally cached files, videos and images** with `wechat-reader download <message-id> --conversation <conversation> --to <dir> --time <time>`. It resolves media through `hardlink.db` and copies it out without writing anything in the WeChat folder. Each item gets an explicit `status` (`resolved`, `not_found`, `ambiguous`, `encrypted_unsupported`, `unsupported`) and a `reason`. Encrypted WeChat 4.x `.dat` images report `encrypted_unsupported`, and no bytes are written for them. Pass the message's `time` as `--time`: one conversation spans several message databases whose `local_id` values collide, and without `--time` a colliding id returns `alternatives` instead of guessing. Existing files in `--to` are never overwritten (#15).
- **WeChat backup stores WAL-consistent standalone `.db` snapshots.** Each encrypted database under `db_storage` is read together with its `-wal` file and merged without decrypting, keeping only committed transactions. The pair is retried up to 3 times if it changes mid-read. Paired `-wal`/`-shm` files are no longer included in the backup. When restoring, move the existing account folder aside first, so stale sidecars are not left next to the restored databases (#14).
- **Exclude chosen conversations from `recent` output** across both `wechat-reader` and `teams-reader`: new optional settings keys `wechat_exclude_conversations` and `teams_exclude_conversations` (`list[str]` of exact conversation IDs) exclude matching conversations from `recent` before `--limit` is applied so they do not consume page slots or trigger `truncated`. `recent` now always emits `excluded_messages` counting messages in the `--since`..now range belonging to excluded conversations (`0` when unset or empty); `conversations`, `messages`, `search`, and `download` still include them (#10).

- **Multi-keyword OR search, enriched search hits, and `truncated` reporting** across both `teams-reader` and `wechat-reader`: `search` now accepts one or more keywords (`nargs="+"`, deduplicated, rejecting blank keywords), emits `keywords` (keeping `keyword` when one keyword is given), and attaches `conversation_name`, `is_group`, and `matched_keywords` to each hit. Both `search` and `messages` now report `truncated` (`true` when older matching rows were cut by `--limit`, keeping the newest `N` results returned oldest to newest), and `skills/message-reader/SKILL.md` documents the single-refresh `--no-refresh` investigation pattern and non-`recent` watermark rule (#13).
- **Teams: `ingest_cache` excludes conversations whose replychain key failed to parse**, matching `read_cache_messages` so stale versions are not imported when a newer record fails; aborts message import on unidentifiable key failures (#19).
- **`message-reader` skill: add feedback note** near the end of `skills/message-reader/SKILL.md` instructing Local Agents to file GitHub issues for workflow friction or improvement ideas using only fictional/anonymized examples (#16).

## [0.2.0] - 2026-11-19

### Breaking changes

- **The settings file moved** from `settings.toml` in the repository folder to `%LOCALAPPDATA%\local-message-readers\settings.toml`, next to the archive. The copy in the repository folder is no longer read: move yours to the new location, or every setting falls back to unset. `--settings <file>` still overrides the location (ADR-0011, #7).

### New

- **Install once, call from anywhere**: `uv tool install <repo>` installs `teams-reader` and `wechat-reader` as commands that work from any folder. The installed copy is a snapshot; it changes only when a new version is released, so work in progress never runs against your archive from another project (ADR-0011, #4).
- **Teams: same-name 1:1 chats resolve by themselves.** When a name matches several 1:1 chats with that same name, the reader uses the most recent one and lists the others in `alternatives` (also on a `download` error), so the caller can rerun with an older chat's `id`. Group chats, chats matched only through an old name, and ties still return an error listing each `id` (#2).
- **Teams: back-to-back queries skip the cache refresh.** A query within `refresh_min_interval_seconds` (default 120, `0` turns it off) of the last clean refresh of the same Teams profile answers from the archive and says so in `refresh.status` / `refresh.reason`. A refresh that failed or reported `failures` never counts. `--refresh` forces one; the weekly backup always does (#3).

### Project

- CI also installs the commit as a tool and starts both readers. Releases are made with `scripts/release.ps1`, which waits for CI, reinstalls the global tool from the release commit, and pushes the tag; the Release workflow then publishes the release with these notes.

## [0.1.0] - 2026-11-16

First public release. Read-only, local-first readers that let a local agent read WeChat and Teams chats on Windows, with JSON output.

### Readers

- **WeChat** (`wechat-reader`): `conversations`, `messages`, `search`, `recent`. Official accounts (subscription and service accounts) are left out of listings, search and `recent`.
- **Teams** (`teams-reader`): the same four commands over a local cumulative archive that survives Teams cache purges, plus attachment download through Microsoft Graph, import of the official Teams export, and an encrypted weekly backup.

### Time values

Every message carries `time` (local ISO 8601 with its offset) and `timestamp` (epoch seconds). Time inputs in both readers accept ISO 8601 with an offset or `Z` as well as `YYYY-MM-DD [HH:MM[:SS]]` in machine-local time, so the `time` of the last message read can be passed back to `recent --since` unchanged (ADR-0010, #1).

### Project

Issue and pull request templates, a security policy with private vulnerability reporting, Dependabot updates, and a tag-driven release workflow.
