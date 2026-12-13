# AGENTS.md

Instructions for AI coding agents (and humans) working on `sg-tools`. This is a public library
other developers depend on: favour clarity, stability and complete documentation over cleverness.

## Project

- Helpers for Autodesk Flow Production Tracking (ShotGrid / Shotgun) built on `shotgun_api3`,
  including threaded and `asyncio` querying.
- Source: `src/sg_tools/`. Tests: `tests/unit/`, `tests/integration/`. Docs: `docs/` (Sphinx,
  published to GitHub Pages).
- Supports **Python 3.10 and newer**; managed with `uv`. Add dependencies with `uv add`
  (runtime) or `uv add --group dev` (tooling); never edit `uv.lock` by hand. Keep runtime
  dependencies minimal, and only add ones that support Python 3.10.

## Checks: all must pass before a change is done

```bash
pre-commit run --all-files                     # ruff lint + format, ty, file/workflow checks
uv run pytest                                  # on 3.10, the minimum (pinned in .python-version)
uv run --python 3.13 --isolated pytest         # and on a current Python
uv run sphinx-build -W -b html docs docs/_build/html
```

Install the git hook once with `uv tool install pre-commit --with pre-commit-uv` and
`pre-commit install`. CI (`.github/workflows/`) runs the same checks on every pull request.
Never skip hooks (`--no-verify`) and never weaken a hook or lint rule to get a change through;
fix the code. Workflow actions are pinned to commit SHAs (zizmor enforces this). Keep the
workflows and these commands in sync. Releases are cut by pushing a `v<version>` tag matching
`pyproject.toml` (see README "Releasing"); never publish to PyPI by hand.

## Python 3.10 compatibility

Code must run unchanged on 3.10. Ruff (`target-version = "py310"`) and ty
(`python-version = "3.10"`) catch most problems, but watch for features newer than 3.10:

- `asyncio.TaskGroup`, `asyncio.timeout`, `ExceptionGroup` / `except*` (3.11): use
  `asyncio.gather` / `asyncio.wait_for` instead.
- `typing.Self`, `typing.Required` / `NotRequired`, `typing.override`, `typing.TypeIs`: import
  them from `typing_extensions` (add it as a dependency first) or avoid them.
- `type X = ...` aliases and `class C[T]` generic syntax (3.12): use `TypeAlias` and `TypeVar`.
- `tomllib` (3.11), `datetime.UTC` (3.11), `enum.StrEnum` (3.11).
- `X | Y` unions are fine at runtime on 3.10.

## Rules

1. **Type hints everywhere.** Every function, method, argument, return value and module-level
   constant is annotated (ruff's `ANN` rules), and `ty check` must pass with no warnings.
   Avoid `Any`; use precise types, `TypedDict`, `Protocol`, generics and `collections.abc` types. The package ships `py.typed`.
   For annotations, import the client as `from shotgun_api3.shotgun import Shotgun` (it isn't
   explicitly re-exported from `shotgun_api3`).
2. **Docstrings everywhere.** Every module, class, function and method (public and private),
   including tests, fixtures and helpers in `tests/`, has a Google-style docstring with `Args:`, `Returns:`, `Raises:` and `Yields:` as relevant.
   Ruff's `D` rules enforce this.
3. **Usage examples.** Public functions and classes include an `Example:` section. Prefer
   runnable doctests (`>>>`) that work without a live site; they run as part of `pytest`. Use
   plain code blocks for examples that need a real connection.
4. **Unit tests, 90% coverage minimum.** `pytest` fails below 90% branch coverage. Unit tests
   must never touch a real site. Use [fake-sg](https://github.com/austinwitherspoon/fake-sg), a
   local Shotgun-compatible server, through the fixtures in `tests/conftest.py`: `fake_sg` (a
   `Shotgun` connection to a fresh, empty site per test), `fake_sg_factory` (a new connection per
   call, e.g. one per thread) and `fake_sg_url`. Do **not** use `shotgun_api3.lib.mockgun`. Use
   `unittest.mock` only for things fake-sg can't produce, such as network errors or timeouts.
   Cover error paths, threading/async behaviour and edge cases, not just the happy path.
5. **Integration tests where possible.** Put them in `tests/integration/`, mark them
   `@pytest.mark.integration`, use the `sg` fixture from `tests/conftest.py` (skipped unless
   `SG_URL`, `SG_SCRIPT_NAME`, `SG_API_KEY` are set), and clean up any entities they create.
6. **Docs for every feature.** New public API appears in `docs/api.rst` (autodoc) and gets a
   narrative page or section in `docs/` with code examples. Update `docs/changelog.md`.
7. **Public API.** Export public names from `sg_tools/__init__.py` and list them in `__all__`.
   Anything not exported is private. Don't break public APIs without a deprecation path and a
   changelog entry.
8. **Concurrency.** `shotgun_api3.Shotgun` connections are not thread-safe: give each thread
   (or worker) its own connection. Async APIs must not block the event loop; run blocking
   calls in executors. Always bound concurrency, since sites rate-limit API requests.
9. **Security.** Never commit credentials, site URLs or real production data. Read secrets
   from environment variables.

## Style

- Small, focused modules and functions; descriptive names; no dead code or commented-out code.
- Raise specific exceptions with clear messages; never swallow exceptions silently.
- Use `logging.getLogger(__name__)`, never `print`, in library code.
