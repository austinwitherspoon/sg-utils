"""Unit tests for the top-level ``sg_tools`` package."""

from importlib.metadata import version

import sg_tools


def test_version_matches_metadata() -> None:
    """__version__ matches the installed package metadata."""
    assert sg_tools.__version__ == version("sg-tools")


def test_version_is_exported() -> None:
    """__version__ is listed in the package's public API."""
    assert "__version__" in sg_tools.__all__
