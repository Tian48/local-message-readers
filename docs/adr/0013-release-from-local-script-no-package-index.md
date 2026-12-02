# Releases are cut by a local script and published as GitHub Releases, not to a package index

A version is released by running `scripts/release.ps1` on the maintainer's machine from a clean `main`: it waits for CI to pass on the release commit, reinstalls the global tool from that commit (ADR-0011), and then pushes the version tag. The tag triggers `.github/workflows/release.yml`, which runs the tests again and publishes a GitHub Release whose notes are that version's section of `CHANGELOG.md`. Versions follow semver: the minor version for a change callers or the settings file must adapt to, the patch version otherwise. Nothing is published to PyPI or any other package index, and merging to `main` does not release anything by itself.

The release is driven from the maintainer's machine because the snapshot that other local projects call lives there (ADR-0011). Reinstalling it is part of releasing, and a hosted pipeline cannot do it. Pushing the tag only after the reinstall means a published version always matches the snapshot in use.

## Considered Options

- **Publish to PyPI** — rejected. The readers depend on upstreams pinned by git commit (`wechat-cli`, `line-summary`, `ccl_chromium_reader`, `ccl_simplesnappy`; see `[tool.uv.sources]`), and PyPI does not accept packages whose dependencies are direct git references. The only way around it would be to vendor or republish those upstreams, which ADR-0012 rules out for the unlicensed LINE upstream and which would mean maintaining copies of the others.
- **Release automatically on every merge to `main` (continuous deployment)** — rejected. It would publish versions that were never installed as the local snapshot, and it would publish without the maintainer choosing the version number and writing the changelog section first.

## Consequences

- Other people install a released version straight from the repository, for example `uv tool install git+https://github.com/sean3808/local-message-readers@v0.3.0`.
- `CHANGELOG.md` must have a section for the version before releasing; `release.ps1` refuses otherwise.
- A pull request being merged, including one from Dependabot, does not reach other projects until the next release.
