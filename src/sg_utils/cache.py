"""Lazy, per-site and per-identity caches for Shotgun queries."""

from __future__ import annotations

import math
import threading
import time
from copy import deepcopy
from typing import Any

from shotgun_api3.shotgun import OrderItem, Shotgun

from sg_utils.thread_safe import ThreadSafeShotgun

__all__ = ["CachedFind", "CachedFindOne"]

_CacheKey = tuple[str, str | None, str | None, str | None, Shotgun | None]


class CachedFind:
    """A lazily evaluated, cached ``Shotgun.find`` query.

    Results are cached separately by site and authentication identity. Connections without a
    known script or login are isolated by client instance. Results and query arguments are copied
    so changes made by callers do not affect the cache.

    Args:
        entity_type: Entity type to find.
        filters: Shotgun filters.
        fields: Fields to return.
        order: Sort order.
        filter_operator: Filter combination operator.
        limit: Maximum number of results, or 0 for no limit.
        retired_only: Return only retired entities.
        page: Page number, or 0 for all pages.
        include_archived_projects: Include entities in archived projects.
        additional_filter_presets: Additional Shotgun filter presets.
        cache_ttl: Lifetime in seconds after the query completes, or ``None`` for no expiry.

    Raises:
        ValueError: If ``cache_ttl`` is negative or not finite.

    Example:
        >>> query = CachedFind("Group", [["name", "is", "Editorial"]], ["name"])
        >>> isinstance(query, CachedFind)
        True
    """

    def __init__(
        self,
        entity_type: str,
        filters: list[Any] | tuple[Any, ...] | dict[str, Any],
        fields: list[str] | None = None,
        order: list[OrderItem] | None = None,
        filter_operator: str | None = None,
        limit: int = 0,
        retired_only: bool = False,
        page: int = 0,
        include_archived_projects: bool = True,
        additional_filter_presets: list[dict[str, Any]] | None = None,
        *,
        cache_ttl: float | None = None,
    ) -> None:
        """Store the query without contacting the server."""
        if cache_ttl is not None and (not math.isfinite(cache_ttl) or cache_ttl < 0):
            raise ValueError("cache_ttl must be a finite, non-negative number of seconds")
        self._entity_type: str = entity_type
        self._filters = deepcopy(filters)
        self._fields = deepcopy(fields)
        self._order = deepcopy(order)
        self._filter_operator: str | None = filter_operator
        self._limit: int = limit
        self._retired_only: bool = retired_only
        self._page: int = page
        self._include_archived_projects: bool = include_archived_projects
        self._additional_filter_presets = deepcopy(additional_filter_presets)
        self._cache_ttl: float | None = cache_ttl
        self._cache: dict[_CacheKey, tuple[float, list[dict[str, Any]]]] = {}
        self._lock: threading.Lock = threading.Lock()

    def get(self, sg: Shotgun) -> list[dict[str, Any]]:
        """Return the cached results, querying the server on a miss or expiry.

        Args:
            sg: Shotgun connection to use for the query.

        Returns:
            A list of matching entities. An empty list is cached too.

        Example:
            .. code-block:: python

                groups = CachedFind("Group", [], ["name"]).get(sg)
        """
        config = sg.config
        auth_config = sg._auth_connection.config if isinstance(sg, ThreadSafeShotgun) else config
        script_name = auth_config.script_name
        login = auth_config.user_login
        key: _CacheKey = (
            sg.base_url,
            script_name,
            login,
            config.sudo_as_login,
            None if script_name or login else sg,
        )
        with self._lock:
            entry = self._cache.get(key)
            if entry is not None and (
                self._cache_ttl is None or time.monotonic() - entry[0] < self._cache_ttl
            ):
                return deepcopy(entry[1])
            results: list[dict[str, Any]] = [
                dict(entity)
                for entity in sg.find(
                    self._entity_type,
                    deepcopy(self._filters),
                    deepcopy(self._fields),
                    deepcopy(self._order),
                    self._filter_operator,
                    self._limit,
                    self._retired_only,
                    self._page,
                    self._include_archived_projects,
                    deepcopy(self._additional_filter_presets),
                )
            ]
            self._cache[key] = (time.monotonic(), deepcopy(results))
            return results


class CachedFindOne:
    """A cached ``Shotgun.find_one``-style query, evaluated only on :meth:`get`.

    Accepts the same query options as ``Shotgun.find_one`` and ``cache_ttl`` in seconds.
    See :class:`CachedFind` for caching and expiry behavior.

    Args:
        entity_type: Entity type to find.
        filters: Shotgun filters.
        fields: Fields to return.
        order: Sort order.
        filter_operator: Filter combination operator.
        retired_only: Return only retired entities.
        include_archived_projects: Include entities in archived projects.
        additional_filter_presets: Additional Shotgun filter presets.
        cache_ttl: Lifetime in seconds after the query completes, or ``None`` for no expiry.

    Raises:
        ValueError: If ``cache_ttl`` is negative or not finite.

    Example:
        >>> editorial_group = CachedFindOne("Group", [["name", "is", "Editorial"]], ["name"])
        >>> isinstance(editorial_group, CachedFindOne)
        True
    """

    def __init__(
        self,
        entity_type: str,
        filters: list[Any] | tuple[Any, ...] | dict[str, Any],
        fields: list[str] | None = None,
        order: list[OrderItem] | None = None,
        filter_operator: str | None = None,
        retired_only: bool = False,
        include_archived_projects: bool = True,
        additional_filter_presets: list[dict[str, Any]] | None = None,
        *,
        cache_ttl: float | None = None,
    ) -> None:
        """Store the query without contacting the server."""
        self._query: CachedFind = CachedFind(
            entity_type,
            filters,
            fields,
            order,
            filter_operator,
            limit=1,
            retired_only=retired_only,
            include_archived_projects=include_archived_projects,
            additional_filter_presets=additional_filter_presets,
            cache_ttl=cache_ttl,
        )

    def get(self, sg: Shotgun) -> dict[str, Any] | None:
        """Return one cached entity, or ``None`` when no entity matches.

        Args:
            sg: Shotgun connection to use for the query.

        Returns:
            The first matching entity, or ``None``.

        Example:
            .. code-block:: python

                group = CachedFindOne("Group", [["name", "is", "Editorial"]], ["name"]).get(sg)
        """
        results = self._query.get(sg)
        return results[0] if results else None
