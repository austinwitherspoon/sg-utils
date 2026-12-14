"""Sphinx configuration for sg-utils."""

from importlib.metadata import version as _version

project = "sg-utils"
author = "Austin Witherspoon"
copyright = "2026, Austin Witherspoon"
release = _version("sg-utils")
if release == "0.0.0":
    release = "development"
version = ".".join(release.split(".")[:2])

extensions = [
    "sphinx.ext.autodoc",
    "sphinx.ext.napoleon",
    "sphinx.ext.intersphinx",
    "sphinx.ext.viewcode",
    "sphinx_autodoc_typehints",
    "myst_parser",
]

source_suffix = {".rst": "restructuredtext", ".md": "markdown"}
exclude_patterns = ["_build"]

autodoc_default_options = {"members": True, "show-inheritance": True}
napoleon_google_docstring = True
napoleon_numpy_docstring = False

# shotgun_api3's docs resolve the cross-references in the Shotgun docstrings that
# ThreadSafeShotgun reuses for its forwarded methods.
intersphinx_mapping = {
    "python": ("https://docs.python.org/3", None),
    "shotgun_api3": ("https://developers.shotgridsoftware.com/python-api/", None),
}

html_theme = "furo"
html_title = f"sg-utils {release}"
