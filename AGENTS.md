# AGENTS.md

Guidelines for anyone (humans or AI agents) working on `sg-tools`. Keep code clear, simple,
well-typed, and well-documented.

## Project layout

- `src/sg_tools/` — library source code (helpers for Autodesk Flow Production Tracking / ShotGrid
  built on `shotgun_api3`).
- `tests/unit/` and `tests/integration/` — unit and integration tests.
- `docs/` — Sphinx documentation (published to GitHub Pages on release).
- Supports **Python 3.10+**, managed with `uv`. Add packages with `uv add` or `uv add --group dev`;
  never edit `uv.lock` by hand. Keep runtime dependencies minimal.

## Required checks

All of these must pass before a change is done:

```bash
pre-commit run --all-files                     # lint, format, type check, file/workflow checks
uv run pytest                                  # unit tests on Python 3.10 (minimum supported)
uv run --python 3.13 --isolated pytest         # unit tests on a current Python
uv run sphinx-build -W -b html docs docs/_build/html
```

Never skip git hooks (`--no-verify`) and never weaken a lint or check rule—fix the code instead.
Pin GitHub Actions to commit SHAs. Never publish to PyPI by hand; use the Prepare release workflow.
The shared workflows intentionally use `@main` so both sg-tools and sg-model use the latest strategy.

## Python 3.10 compatibility

All code must run on Python 3.10. Avoid features added in newer versions:

- No `asyncio.TaskGroup`, `asyncio.timeout`, or `ExceptionGroup` / `except*` (3.11) — use
  `asyncio.gather` and `asyncio.wait_for`.
- No `typing.Self`, `Required`, `NotRequired`, `override`, or `TypeIs` (unless imported from
  `typing_extensions`).
- No `type X = ...` or `class C[T]` syntax (3.12) — use `TypeAlias` and `TypeVar`.
- No `tomllib`, `datetime.UTC`, or `enum.StrEnum` (3.11).
- `X | Y` type unions are fine on 3.10.

## Rules

1. **Type hints everywhere.** Annotate every function, method, argument, return value, and
   module-level constant. Avoid `Any` when a more specific type works. `ty check` must pass with
   no warnings. Import the client type as `from shotgun_api3.shotgun import Shotgun`.
2. **Simple, clear docstrings everywhere.** Every module, class, function, and method (including
   in `tests/`) must have a Google-style docstring (`Args:`, `Returns:`, `Raises:`, `Yields:` as
   needed). Keep explanations plain and concise.
3. **Examples on public APIs.** Public functions and classes should include an `Example:` section.
   Use runnable doctests (`>>>`) when no live server is needed; use a normal code block otherwise.
4. **Unit tests with 90%+ coverage.** `pytest` requires at least 90% branch coverage. Never hit a
   real site in unit tests—use the [fake-sg](https://github.com/austinwitherspoon/fake-sg) fixtures
   in `tests/conftest.py` (`fake_sg`, `fake_sg_factory`, `fake_sg_url`). Do not use `mockgun`. Use
   `unittest.mock` only for things `fake-sg` cannot simulate (like network errors or timeouts).
5. **Integration tests.** Put them in `tests/integration/`, mark them `@pytest.mark.integration`,
   use the `sg` fixture, and clean up anything they create.
6. **Update docs.** Add new public APIs to `docs/api.rst`, add a short guide with examples in
   `docs/`. Add noteworthy downstream-facing features, fixes, compatibility changes, and breaking changes to the
   Unreleased section of `docs/changelog.md`. Skip internal-only changes and minor maintenance that does not affect
   users. Use `### Added`, `### Changed`, `### Fixed`, or `### Removed` headings and concise bullet points.
7. **Public API.** Export public names in `sg_tools/__init__.py` and list them in `__all__`. Don't
   break public APIs without a deprecation path and a changelog note.
8. **Concurrency.** `shotgun_api3.Shotgun` is not thread-safe—give each thread its own connection.
   Async code must not block the event loop. Always limit concurrent requests to avoid rate limits.
9. **Security.** Never commit credentials, site URLs, or real studio data. Read secrets from
   environment variables.

## Style

- Write small, focused functions with clear names. Remove dead or commented-out code.
- Raise specific exceptions with helpful messages; never silently ignore errors.
- Use `logging.getLogger(__name__)` instead of `print` in library code.
