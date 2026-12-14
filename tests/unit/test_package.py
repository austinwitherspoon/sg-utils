"""Unit tests for the top-level ``sg_utils`` package."""

from importlib.metadata import version

import sg_utils


def test_version_matches_metadata() -> None:
    """__version__ matches the installed package metadata."""
    assert sg_utils.__version__ == version("sg-utils")


def test_version_is_exported() -> None:
    """__version__ is listed in the package's public API."""
    assert "__version__" in sg_utils.__all__
