# Contributing

Thanks for helping. This project reads private chat data, so most of the rules below are about keeping that data private. The project's scope is set by the decisions in `docs/adr/`: the readers are read-only and local-first, so a change that sends messages or uploads chat data elsewhere will not be accepted. Words such as *archive*, *refresh* and *conversation* have fixed meanings, defined in `GLOSSARY.md`.

## Privacy rule

This repository is public. Issues, pull requests, commits, tests and fixtures carry **fictional data only**: no real conversations, names, account IDs (wxid, Teams or LINE IDs) or machine paths. Use values such as `wxid_example` or `C:\Users\example`.

The maintainer's commit blocklist hook (see `AGENTS.md` > Commit blocklist) runs only on the maintainer's machine, because the blocklist itself is private. It does not run on your commits or in CI, so check your own diff before pushing. The maintainer scans every external pull request with it before merging.

## Set up

You need Windows, [uv](https://docs.astral.sh/uv/) and Git. The readers read Windows data locations and use DPAPI, so development and CI run on Windows only.

```powershell
git clone https://github.com/sean3808/local-message-readers
cd local-message-readers
uv sync
```

`uv sync` installs a matching Python (3.13 or later) if needed, and the pinned dependencies from `uv.lock`. Do not use `pip`.

## Run the checks

These are the same checks CI runs on every pull request:

```powershell
uv run ruff check .
uv run pytest -q
```

Tests never read your real settings file, archive or chat data: they pass a temporary `--settings` file (see `tests/conftest.py`). Keep it that way in new tests, and follow `CODING_STANDARDS.md`, which the review checks against. The real-data smoke tests skip themselves unless `[smoke]` is set in your settings file.

## Make a change

1. For anything beyond a small fix, open or comment on an issue first, so the approach is agreed before the code is written.
2. Work on a branch in your fork and open a pull request against `main`. A draft pull request does not run CI; mark it ready for review when it is.
3. Fill in the pull request template, link the issue (`Closes #123`), and add one label for the release notes: `bug`, `enhancement`, `documentation`, `breaking-change` or `skip-changelog`.
4. If you change one README, change all three (`README.md`, `README.zh-TW.md`, `README.zh-CN.md`): same sections in the same order.
5. If the change is visible to users, add a line under `## [Unreleased]` in `CHANGELOG.md`.

Pull requests are squash-merged, so the pull request title becomes the commit message on `main`. Write it as a [Conventional Commit](https://www.conventionalcommits.org/): `type(scope): description`, where type is one of `feat`, `fix`, `docs`, `style`, `refactor`, `test` or `chore`, with `!` for a breaking change.

On your first pull request, CI waits until the maintainer approves the run; this is a GitHub setting for first-time contributors. `main` accepts a merge only when the `test` and `package` checks pass.

## Dependencies

Upstream readers are pinned to exact commits in `[tool.uv.sources]` in `pyproject.toml`, each with a comment on why. Do not move a pin to an upstream branch: read the new upstream code first, because an upstream may add capabilities this project must not have (for example sending messages, ADR-0002). Update `uv.lock` with `uv lock` in the same pull request.

## Security issues

Do not open a public issue for a vulnerability. Follow `SECURITY.md`.
