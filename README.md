# sg-tools

Common tools for working with **Autodesk Flow Production Tracking** (formerly ShotGrid /
Shotgun), the production tracking system used across VFX, animation and games.

`sg-tools` builds on the official [`shotgun_api3`](https://github.com/shotgunsoftware/python-api)
client and adds helpers for the things pipeline developers end up writing over and over,
including **threaded** and **`asyncio`-based** querying so you can run many requests at once
instead of waiting on them one by one.

> **Status:** early development (alpha). The API may change between minor releases until 1.0.

## Installation

```bash
pip install sg-tools
# or
uv add sg-tools
```

Requires Python 3.10+.

## Quick start

`sg-tools` works with a standard `shotgun_api3.Shotgun` connection:

```python
import shotgun_api3

sg = shotgun_api3.Shotgun(
    "https://yourstudio.shotgrid.autodesk.com",
    script_name="my_script",
    api_key="...",
)
```

Usage examples for each tool live in the [documentation](https://austinwitherspoon.github.io/sg-tools/).

## Documentation

Full documentation, including an API reference and examples, is hosted on
[GitHub Pages](https://austinwitherspoon.github.io/sg-tools/). To build it locally:

```bash
uv run sphinx-build -W -b html docs docs/_build/html
```

## Development

This project uses [uv](https://docs.astral.sh/uv/).

```bash
uv sync                      # create .venv and install all dev dependencies
uv run pytest                # unit tests + doctests, with coverage (must stay >= 90%)
uv run --python 3.13 --isolated pytest   # also test on a newer Python
uv run ruff check .          # lint (includes docstring and annotation checks)
uv run ruff format .         # format
uv run ty check              # type checking
```

Unit tests run against [fake-sg](https://github.com/austinwitherspoon/fake-sg), a local
Shotgun-compatible server; for now it is installed from a sibling checkout at `../fake-sg`.

### Pre-commit

[pre-commit](https://pre-commit.com/) runs ruff, ty and other checks on every commit: file
hygiene, `uv.lock` freshness, `pyproject.toml` validation, GitHub Actions linting (actionlint)
and security auditing (zizmor), and spell checking (typos). CI runs the same hooks.

```bash
uv tool install pre-commit --with pre-commit-uv   # once per machine
pre-commit install                                # once per clone
pre-commit run --all-files                        # check everything by hand
pre-commit autoupdate                             # bump hook versions
```

### Integration tests

Integration tests talk to a real Flow Production Tracking site and are skipped unless these
environment variables are set:

| Variable         | Description                         |
| ---------------- | ----------------------------------- |
| `SG_URL`         | Site URL                            |
| `SG_SCRIPT_NAME` | API script name                     |
| `SG_API_KEY`     | API script key                      |

```bash
uv run pytest -m integration
```

Use a test or sandbox site: never point integration tests at production. In CI, they run
only when the repository has `SG_URL`, `SG_SCRIPT_NAME` and `SG_API_KEY` secrets.

See [AGENTS.md](AGENTS.md) for the code-quality standards every change must meet.

## Continuous integration

GitHub Actions workflows in [`.github/workflows/`](.github/workflows):

| Workflow      | Runs on                         | What it does                                                         |
| ------------- | ------------------------------- | -------------------------------------------------------------------- |
| `ci.yml`      | pushes to `main`, pull requests | Pre-commit hooks, tests on Python 3.10–3.14 (plus Windows/macOS), integration tests |
| `docs.yml`    | pushes to `main`, pull requests | Builds the docs (warnings fail); deploys to GitHub Pages from `main` |
| `release.yml` | pushing a `v*` tag              | CI, build, publish to PyPI, create or update the GitHub release      |

## Releasing

1. Bump the version and commit it: `uv version --bump minor` (or `patch`, `major`, or an
   exact version such as `uv version 1.2.0rc1`), and add a section to `docs/changelog.md`.
2. Tag that commit `v<version>` and push the tag, **or** publish a GitHub release that creates
   the tag. Either way `release.yml` runs.

The release workflow fails if the tag doesn't match the version in `pyproject.toml`. If the
GitHub release already exists (you created it in the UI), the workflow attaches the built
files to it instead of creating a new one. Versions with `a`, `b`, `rc` or `dev` suffixes
are marked as pre-releases.

### One-time setup

- **PyPI:** add a [trusted publisher](https://docs.pypi.org/trusted-publishers/) for project
  `sg-tools`, with this repository, workflow `release.yml` and environment `pypi`. (Before the
  first release, add it as a "pending publisher".) No API token is needed.
- **GitHub:** in Settings → Pages, set *Source* to **GitHub Actions**. Optionally add
  protection rules (such as required reviewers) to the `pypi` environment.

## License

Licensed under the [Apache License, Version 2.0](LICENSE).
