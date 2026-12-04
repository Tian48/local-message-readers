# local-message-readers

[English](README.md) | [Traditional Chinese (zh-TW)](README.zh-TW.md) | [Simplified Chinese (zh-CN)](README.zh-CN.md)

[![CI](https://github.com/sean3808/local-message-readers/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/sean3808/local-message-readers/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/sean3808/local-message-readers)](https://github.com/sean3808/local-message-readers/releases/latest)
[![License: MIT](https://img.shields.io/github/license/sean3808/local-message-readers)](LICENSE)
![Python 3.13+](https://img.shields.io/badge/python-3.13%2B-3776AB)
![Platform: Windows](https://img.shields.io/badge/platform-Windows-0078D6)

local-message-readers lets an AI agent on your own Windows PC read your WeChat, Microsoft Teams, and LINE chats directly, instead of you copying and pasting messages into the conversation. It has three command-line tools, `wechat-reader`, `teams-reader`, and `line-reader`, that print conversations as JSON, plus a ready-made agent skill (`message-reader`) that tells an agent how to use them.

## What it is and why

Work chatter often lives in WeChat, Teams, and LINE, and the only way to hand it to an agent used to be to copy it out by hand. These readers open the data that the desktop apps already keep on your computer and answer four questions: which conversations exist, what is in one conversation, which messages contain a keyword, and what is new since a given time.

Teams keeps only a rolling window of recent messages in its cache, and LINE Desktop does not guarantee that history comes back after a computer replacement. So `teams-reader` and `line-reader` also share a local archive: every query first merges the local data into a SQLite file, and messages stay there afterwards. Older Teams history can be added by importing the official Teams export.

## Limits

- **Windows only.** The data locations, the credential encryption (DPAPI) and the weekly backup (Task Scheduler) are all Windows features.
- **Read only.** There is no function that sends, edits or deletes a message.
- **Teams personal accounts only.** Messages of a company or school work account cannot be read.
- **Only what is already on this computer.** If the desktop app was closed or logged out for a while, the messages from that time are not fetched for you. Sync the chat history between your phone and the desktop app first. The readers cannot tell whether the data is complete, so compare the newest message with your phone when it matters.
- **Not supported:** some WeChat call states, encrypted WeChat 4.x `.dat` images (`wechat-reader download` reports `encrypted_unsupported` rather than decrypting them), and LINE media/file download.

## Install (for non-developers)

You need a Windows 11 PC, WeChat, Teams, and/or LINE Desktop signed in at least once, and an internet connection for the install (the dependencies are downloaded from GitHub). You do not need to install Python: uv installs the right version by itself.

All commands below are typed into PowerShell (open the Start menu, type `PowerShell`, press Enter).

### 1. Install uv and get the code

1. Install [uv](https://docs.astral.sh/uv/), the tool that sets up Python and the dependencies:

   ```powershell
   winget install --id=astral-sh.uv -e
   ```

   Close and reopen PowerShell afterwards so that `uv` is found.
2. Get the code. Either install [Git](https://git-scm.com/) and run `git clone <repository URL>` with the address shown on this page's green **Code** button, or choose **Code > Download ZIP** on the repository page and unzip it. The folder you end up with is called `<repo>` below.
3. Install the dependencies:

   ```powershell
   cd <repo>
   uv sync
   ```

4. Check that it works: `uv run wechat-reader --help`, `uv run teams-reader --help`, and `uv run line-reader --help` should each print a usage text.
5. Install the readers as commands that work from any folder: `uv tool install <repo>`. Then `wechat-reader --help`, `teams-reader --help`, and `line-reader --help` work anywhere. After you update the code, run `uv tool install --reinstall <repo>` so the commands pick up the change.

Optional: copy `settings.example.toml` to `%LOCALAPPDATA%\local-message-readers\settings.toml` and fill in only the values you need (if you already have a `settings.toml` in `<repo>`, move it there; the copy in `<repo>` is no longer read). Every key is optional, and the file explains each key. A misspelled key stops the command with an error that names the key. Every command also accepts `--settings <file>` to read another file.

### 2. WeChat: get the key

WeChat stores its chat database encrypted. Once, with WeChat desktop open and logged in, extract the key:

```powershell
cd <repo>
uv run wechat-cli init --db-dir "$env:USERPROFILE\Documents\xwechat_files\<your account folder>\db_storage"
```

`<your account folder>` is the folder under `xwechat_files` that contains `db_storage`. The key is saved outside the repository, at `%USERPROFILE%\.wechat-cli\all_keys.json`. After a WeChat upgrade that changes its database, run this step again. The pinned version of the underlying tool is tested with WeChat 4.1.x.

Then try it:

```powershell
uv run wechat-reader conversations
uv run wechat-reader recent --since "2026-01-01 09:00:00"
uv run wechat-reader download <message-id> --conversation <conversation> --to <target folder> --time <time>
```

`download` copies locally cached files, videos/thumbnails, and plaintext images to `<target folder>` (which must be outside the WeChat account folder) without overwriting existing files (adding ` (1)` if needed), and returns `time` and `timestamp` alongside `items` so you can verify the matched message. Encrypted WeChat 4.x `.dat` images are reported as `encrypted_unsupported` and are not copied. Take `<message-id>` (`id`) and `<time>` (`time`) from the same message in `messages`, `search`, or `recent` output (`local_id` restarts per sharded database, so `--time` is the standard way to disambiguate; if omitted and multiple messages share the `id`, it returns an error with `alternatives`).

The reader does not remember what it has already shown you; whoever calls `recent` keeps the `--since` time. The safest value is the `time` of the last message read, passed back unchanged: it carries its time zone offset, so it still points to the same moment after the computer's time zone changes. A time typed without an offset means this computer's local time. Official accounts (subscription and service accounts) are left out of `conversations`, `search` and `recent`. To skip noisy conversations in `recent` (for example a game group), list their IDs in `wechat_exclude_conversations` in `settings.toml`; exclusion runs before `--limit`, and `recent` reports `excluded_messages` for the whole range (`conversations`, `messages` and `search` still return them).

### 3. Teams: first sync

No key and no sign-in are needed, and Teams does not have to be running. The first query copies what is in the Teams cache into the local archive (default `%LOCALAPPDATA%\local-message-readers\archive.db`):

```powershell
cd <repo>
uv run teams-reader conversations
```

Look at `refresh.status` and `refresh.current_up_to` in the JSON: they say whether the sync worked and how far the data reaches. When a query runs within `refresh_min_interval_seconds` (default `120`, configured in `%LOCALAPPDATA%\local-message-readers\settings.toml`; `0` disables throttling) of the last clean refresh of the same Teams profile (one that succeeded with no `failures`), the refresh is skipped (`refresh.status` is `"skipped"` with `refresh.reason`). Pass `--refresh` to force a refresh, or `--no-refresh` to always skip (passing both together is an error); for multi-step investigations, you can pass multiple keywords to `search` in one call, or refresh once with `--refresh` and pass `--no-refresh` for follow-up queries. Both `messages` and `search` keep the newest `--limit` results (returned oldest to newest) and report `truncated`. If you have the official Teams export for older history, add it with `uv run teams-reader import-export <export file>` (take a backup first, see step 6). Querying never changes the unread state in Teams. If you also open a conversation in Teams itself, Teams marks it as read.

If the profile folder is not in the standard place, set `profile_dir` in `%LOCALAPPDATA%\local-message-readers\settings.toml` or pass `--profile-dir`. To skip noisy conversations in `recent`, list their IDs in `teams_exclude_conversations` in `settings.toml`; exclusion runs before `--limit`, and `recent` reports `excluded_messages` for the whole range (`conversations`, `messages` and `search` still return them).

When looking up a conversation by display name, if multiple 1:1 conversations share that name with distinct `last_time` values, `teams-reader` picks the newest one and lists the others under `alternatives` (`[{id, last_time}]`); if any candidate is a group or two tie on `last_time`, it returns an error listing each `id` so you can pick one.

### 4. LINE: first sync

With LINE Desktop open and logged in once, run:

```powershell
cd <repo>
uv run line-reader conversations
```

`line-reader` copies LINE's encrypted local `.edb` database (plus WAL/SHM) to a temporary directory, extracts the database key from the running LINE process memory (read-only), and caches that key encrypted with Windows DPAPI in `%LOCALAPPDATA%\local-message-readers\line-key-cache.bin`. Later runs reuse the cached key without scanning memory unless the key stops working, in which case it rescans once. If the `.edb` path cannot be auto-detected unambiguously, set `line_db_path` in `settings.toml` or pass `--db-path`.

1:1 chats, groups, multi-person rooms, OpenChat rooms, and OpenChat sub-talks appear as conversations; OpenChat threads are not listed as conversations, and their replies are attached to the parent OpenChat room with `thread_id`. Official accounts are archived normally and excluded from `conversations`, `search`, and `recent` unless listed in `line_include_official_conversations` (`messages <official>` still reads them without the allow list). Pass `--folder <name>` to `conversations`, `search`, or `recent` to limit output to one LINE Desktop custom chat folder (this overrides the official-account exclusion for members of that folder). To exclude noisy conversations from `recent`, list their IDs in `line_exclude_conversations` (applied before `--limit`, with `excluded_messages` reported). Refresh throttling uses the same settings as Teams. A partial LINE refresh reports `partial` and retains the last successful `current_up_to`.

LINE `recent` returns the oldest messages strictly after `--since` and keeps all messages tied at the page boundary. To continue, pass the last `time` unchanged. If a refresh is partial or failed, keep the previous cursor until a successful refresh. Use `--no-refresh` to inspect saved history after a refresh error. `recent` uses send times, so messages added to the archive at or before the cursor require a read from an earlier time. If a name matches multiple conversations, use an ID from the error's `alternatives` list.

### 5. Teams: download attachments (first sign-in)

Message JSON lists each attachment's `name` and `url`. To download files, run:

```powershell
uv run teams-reader download <message-id> --to <target folder>
```

Add `--name <file name>` to pick one file. Existing files are never overwritten; a suffix such as ` (1)` is added instead.

The first download asks you to sign in with a **device code**: PowerShell shows a Microsoft web address and a short code. Open the address in a browser, enter the code and sign in with your personal Microsoft account. Details:

- The sign-in uses Microsoft Graph Command Line Tools and the `Files.Read.All` permission. That permission can read your entire personal OneDrive, which is why attachments can be fetched.
- The credential is stored in `%LOCALAPPDATA%\local-message-readers\graph-token-cache.bin`, encrypted with DPAPI and tied to your Windows user.
- **To remove it from this computer**, delete that file. **To revoke the grant itself**, open your Microsoft account's privacy page, go to Apps and services, and remove Microsoft Graph Command Line Tools.

### 6. Weekly backup

Teams purges old cache, so the archive is worth backing up. The weekly job refreshes Teams and writes an encrypted 7-Zip backup of the shared archive (covering both Teams and LINE history; the raw LINE database is not backed up separately) and the raw WeChat data (including the key). You need to provide:

1. **7-Zip**, installed (for example `winget install 7zip.7zip`).
2. **PowerShell 7** (`pwsh`), installed (`winget install Microsoft.PowerShell`).
3. **A backup password** kept in Windows Credential Manager. Run this in Command Prompt and type the password when asked:

   ```cmd
   cmdkey /generic:local-message-readers/archive-backup /user:backup /pass
   ```

   Use only English letters, digits and keyboard symbols; no double quote `"`, no non-English characters, and do not end it with a backslash. Write the password down in your password manager: restoring on a new computer needs it.
4. **A destination folder** that already exists (for example a folder inside OneDrive). Set `backup_dest` in `%LOCALAPPDATA%\local-message-readers\settings.toml`, or pass `--dest`.
5. **The schedule**, registered once from the main project folder:

   ```powershell
   pwsh -File scripts/register-backup-task.ps1 -Destination "<existing folder>"
   ```

   It runs every Sunday at 12:00 while you are logged on, and runs after the next logon if the computer was off. The newest 8 backups are kept.

To run a backup right now: `uv run python -m readers.backup --dest "<existing folder>"`. Check `wechat.ok` in the result; when it is false, that backup holds Teams only. Restore steps, the exit codes and the known limits are in [`docs/teams-archive-backup.md`](docs/teams-archive-backup.md). Every Teams query also reports `backup.stale`; it is true when there has been no successful backup for more than 8 days.

## Using it with an agent

The skill in `skills/message-reader/` teaches an agent to query WeChat, Teams, and LINE, check how fresh the data is, handle duplicate conversation names, and report where the data may be incomplete. Make the folder visible to your agent:

- **Claude Code:** create a link to it in the skills folder of the project or user profile where you want to use it:

  ```powershell
  New-Item -ItemType Junction -Path "<project or %USERPROFILE%>\.claude\skills\message-reader" -Target "<repo>\skills\message-reader"
  ```

- **Other agents:** point the agent at `skills/message-reader/SKILL.md`, or paste it into the agent's instructions.

From any other folder, the agent runs the installed commands `wechat-reader ...`, `teams-reader ...`, and `line-reader ...` (step 1.5). Tell it where `<repo>` is anyway. Query output is written to `<repo>/fixtures/local/`, which git ignores. `AGENTS.md` describes every command and option in full.

## Privacy

- All data stays on your computer: the readers, the archive, the key and the backups are local files. If you choose a backup destination inside a cloud-synced folder (such as OneDrive), the encrypted backup file is synced by that service.
- The only network connection the readers make is to Microsoft Graph, and only when you download a Teams attachment. (`uv sync` downloads the dependencies once at install time; that is not message data.)
- Message content is never sent anywhere by this project. What an agent does with it afterwards depends on the agent you connect.
- Do not commit chat content, keys or your `settings.toml`; the repository ignores them by default.

## Credits

- [wechat-cli](https://github.com/huohuoer/wechat-cli) (Apache-2.0) reads the WeChat database and extracts its key. This project installs it from a pinned fork so that installs keep working if the upstream disappears.
- [line-summary](https://github.com/yung13yubabie/line-summary) (pinned at `52bbec9` via fork packaging) extracts the LINE database key from memory and opens the encrypted wxSQLite3 database read-only.
- [ccl_chrome_indexeddb](https://github.com/cclgroupltd/ccl_chrome_indexeddb) and [ccl_simplesnappy](https://github.com/cclgroupltd/ccl_simplesnappy) (MIT) by CCL Forensics read the browser-style database where Teams keeps its cache.
- [uv](https://docs.astral.sh/uv/) and [MSAL for Python](https://github.com/AzureAD/microsoft-authentication-library-for-python) handle environments and the Microsoft sign-in.

## License

[MIT](LICENSE).
