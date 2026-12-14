"""Shared type aliases for :class:`~sg_utils.AsyncShotgun`.

Records returned by the server are plain dictionaries whose fields depend on your site's schema.

Example:
    >>> from sg_utils.async_shotgun._types import Entity
    >>> shot: Entity = {"type": "Shot", "id": 1, "code": "sh010"}
    >>> shot["code"]
    'sh010'
"""

from collections.abc import Mapping, Sequence
from typing import Any, TypeAlias

__all__ = ["Entity", "Filters", "JSONValue", "SortSpec"]

Entity: TypeAlias = dict[str, Any]
"""A record returned by the server, such as ``{"type": "Shot", "id": 1, "code": "sh010"}``."""

JSONValue: TypeAlias = Any
"""Any JSON value sent to or returned from the server."""

Filters: TypeAlias = Sequence[Any] | Mapping[str, Any]
"""Query filters: a list of filter conditions, or a filter dictionary."""

SortSpec: TypeAlias = Sequence[Mapping[str, str]]
"""A list of sort rules like ``{"field_name": "code", "direction": "asc"}``."""
