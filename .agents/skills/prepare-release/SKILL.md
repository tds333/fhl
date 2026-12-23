---
name: prepare-release
description: Prepare an fhl release by verifying and dating docs/changelog.md, running the full test matrix, lint, type check, and docs build, then showing git tag and push commands. Use whenever the user asks to prepare, cut, or create a release or new version of fhl, or asks to run release checks, even if they only mention the changelog or tagging.
---

# Prepare a Release

fhl gets its package version from git tags through `uv-dynamic-versioning`,
so there is no version field to bump in `pyproject.toml`. A release is ready
when the changelog is current, all checks pass, and the user has the tagging
commands.

## 1. Check and update the changelog

- Determine the target version (`X.Y.Z`) and the previous release tag:
  ```bash
  git describe --tags --abbrev=0
  git log <previous-tag>..HEAD --oneline
  ```
  The new version must be higher than the previous tag and match the version
  format used in `docs/changelog.md`.
- Open `docs/changelog.md`. Ensure the top section is
  `## X.Y.Z - YYYY-MM-DD` with the release date (today unless the user gave a
  date); rename an `Unreleased` heading if one exists. Keep entries concise and
  categorized under `### Added`, `### Changed`, `### Fixed`, or `### Removed`,
  covering user-visible changes since the previous tag.
- Do not add a version to `pyproject.toml`; packaging reads the tag.

## 2. Run all release checks

Run these from the repository root and require all of them to pass:

```bash
make test-all
make lint
make type-check
make docs
```

- `make test-all` runs tests across all supported Python versions, including
  free-threaded builds. Use `make test` only for a quick local check, and say
  clearly if the full matrix was not run.
- Fix failures before continuing; do not present a release as ready with failing
  checks. If a check cannot run in this environment, report the blocker and the
  checks that did pass.
- Confirm the working tree contains only intended release changes (for example
  `docs/changelog.md`). Leave changes uncommitted unless the user explicitly
  asks for a commit.

## 3. Show the tag and push commands

Once the checks pass, show these commands to the user, substituting the actual
version (the `v` prefix and three-part version match existing tags and the
`v*.*.*` publish trigger). Do not run them unless the user explicitly asks:

```bash
git tag -a vX.Y.Z -m "Release vX.Y.Z"
git push origin tag vX.Y.Z
```

Remind the user that the changelog change must be committed first so the tag
points at the release commit. Pushing the tag triggers the GitHub release
workflow, which runs CI, verifies the tag matches the package version, builds
the distribution, and publishes to PyPI.
