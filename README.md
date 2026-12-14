<img src="./docs/sg-utils-social-preview.png" alt="sg-utils social preview" width="100%">

[Documentation](https://austinwitherspoon.github.io/sg-utils/) |
[Releases](https://github.com/austinwitherspoon/sg-utils/releases) |
[PyPI](https://pypi.org/project/sg-utils/)

If you find this project useful you may also be interested in these:

**[fake-sg](https://github.com/austinwitherspoon/fake-sg)**: A better mockgun. Shotgun emulator
with 100% API compatibility for better unit tests.

**[sg-model](https://github.com/austinwitherspoon/sg-model)**: Pydantic powered ORM for Shotgun.
More convenient and safer shotgun queries.

# sg-utils

Useful Python utilities for Shotgun / Shotgrid / Flow PT.

`sg-utils` builds on the official [`shotgun_api3`](https://github.com/shotgunsoftware/python-api)
library and adds two main tools so you can run many requests at once instead of one by one:

- **`ThreadSafeShotgun`** — a drop-in replacement for `Shotgun` that you can safely share across
  multiple threads.
- **`AsyncShotgun`** — an `async`/`await` version of `Shotgun` for `asyncio` programs.

> **Status:** Early development (alpha). The API may change before 1.0.

## Installation

Requires Python 3.10 or newer.

```bash
pip install sg-utils
# or
uv add sg-utils
```

## Quick start

### Using threads (`ThreadSafeShotgun`)

Use `ThreadSafeShotgun` just like `shotgun_api3.Shotgun`, and share it safely across threads:

```python
import os
from concurrent.futures import ThreadPoolExecutor
from sg_utils import ThreadSafeShotgun

with ThreadSafeShotgun(
    os.environ["SG_URL"],
    script_name=os.environ["SG_SCRIPT_NAME"],
    api_key=os.environ["SG_API_KEY"],
) as sg:
    with ThreadPoolExecutor(max_workers=10) as pool:
        shots = list(
            pool.map(
                lambda shot_id: sg.find_one("Shot", [["id", "is", shot_id]], ["code"]),
                [1, 2, 3],
            )
        )
```

### Using `asyncio` (`AsyncShotgun`)

Use `AsyncShotgun` just like `shotgun_api3.Shotgun`, with `await`:

```python
import asyncio
import os
from sg_utils import AsyncShotgun


async def main() -> None:
    sg = AsyncShotgun(
        os.environ["SG_URL"],
        script_name=os.environ["SG_SCRIPT_NAME"],
        api_key=os.environ["SG_API_KEY"],
    )
    shots, assets = await asyncio.gather(
        sg.find("Shot", [], ["code"]),
        sg.find("Asset", [], ["code"]),
    )
    print(len(shots), len(assets))


asyncio.run(main())
```

## Documentation

Read the full guides and API reference on
[GitHub Pages](https://austinwitherspoon.github.io/sg-utils/).

To build the docs locally:

```bash
uv run sphinx-build -W -b html docs docs/_build/html
```

## Development

This project uses [uv](https://docs.astral.sh/uv/) to manage Python and dependencies.

```bash
uv sync                                  # install dependencies
uv run pytest                            # run unit tests and doctests
uv run --python 3.13 --isolated pytest   # test on Python 3.13
uv run ruff check .                      # check code style
uv run ruff format .                     # format code
uv run ty check                          # check types
```

Unit tests use [fake-sg](https://github.com/austinwitherspoon/fake-sg), a local fake ShotGrid
server (currently installed from `../fake-sg`).

### Pre-commit hooks

We use [pre-commit](https://pre-commit.com/) to run linting, formatting, type checks, and spell
checks automatically before each commit:

```bash
uv tool install pre-commit --with pre-commit-uv   # once per machine
pre-commit install                                # once per clone
pre-commit run --all-files                        # run all checks manually
```

### Integration tests

Integration tests talk to a real site and are skipped unless these environment variables are set:

| Variable         | Description     |
| ---------------- | --------------- |
| `SG_URL`         | Site URL        |
| `SG_SCRIPT_NAME` | API script name |
| `SG_API_KEY`     | API script key  |

```bash
uv run pytest -m integration
```

Always use a test or sandbox site—never run integration tests against production.

See [AGENTS.md](AGENTS.md) for the coding rules and quality standards.

## Releasing

1. Check that the Unreleased section in `docs/changelog.md` describes the changes users need to know about.
2. Run the **Prepare release** workflow on `main` with a stable tag such as `v1.2.3`. Prereleases are not supported.
   The workflow runs CI, commits the versioned changelog, pushes the commit and tag atomically, and dispatches Release.
3. Release runs CI again on the tag, builds and publishes to PyPI, deploys the tagged docs, and attaches distributions
   to a GitHub release draft. Review the Copilot-written notes against the included changelog before publishing the
   draft. PyPI publication happens before that review.

The tag supplies the package version; do not bump `pyproject.toml` in a commit. Configure PyPI trusted publishing
for `release.yml` and the `pypi` environment, GitHub Pages to use Actions with the `github-pages` environment allowing
`v*` tags, and allow Actions to write contents and dispatch workflows. Branch protection must allow the release bot
to push the preparation commit. Copilot CLI requests use the repository owner's Copilot entitlement.

The reusable CI, documentation, and release workflows in this repository are shared with sg-model from `main`.
PyPI publishing remains in each project's release workflow because trusted publishing does not support reusable
workflows.

If preparation fails because `main` moved, rerun it from the latest `main`. If the commit and tag were pushed but
dispatch failed, manually run **Release** at that tag. Otherwise, rerun failed jobs in the existing Release run;
do not rerun a successful PyPI upload, as released versions are immutable. If a partial PyPI upload cannot be retried,
investigate the published files before choosing a new version. Existing release drafts are never overwritten.

The release workflow converts relative README links to absolute GitHub URLs pinned to the release
tag before building the distributions. The checked-in README keeps relative links for local previews.

## License

Licensed under the [Apache License, Version 2.0](LICENSE).
