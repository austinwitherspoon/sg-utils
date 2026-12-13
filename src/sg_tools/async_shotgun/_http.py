"""HTTP helpers for :class:`~sg_tools.AsyncShotgun`.

Example:
    >>> from sg_tools.async_shotgun._http import form_fields
    >>> form_fields({"entity_id": 5, "filmstrip": True})
    {'entity_id': '5', 'filmstrip': 'True'}
"""

import functools
import logging
import socket
from collections.abc import Mapping
from typing import Any

from shotgun_api3.shotgun import KEEPALIVE_IDLE_SECS, KEEPALIVE_INTERVAL_SECS, KEEPALIVE_PROBE_COUNT

__all__ = ["form_fields", "keepalive_socket_options"]

LOG = logging.getLogger(__name__)


@functools.cache
def keepalive_socket_options() -> tuple[tuple[int, int, int], ...]:
    """Return TCP keepalive socket options supported by this OS.

    Keepalive helps detect dropped idle connections instead of leaving dead sockets in the pool.
    Unsupported options are skipped automatically.

    Returns:
        ``(level, option, value)`` tuples to pass to ``socket_options``.

    Example:
        >>> import socket
        >>> from sg_tools.async_shotgun._http import keepalive_socket_options
        >>> (socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1) in keepalive_socket_options()
        True
    """
    candidates: list[tuple[int, int, int]] = [(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)]
    idle_option = getattr(socket, "TCP_KEEPIDLE", None) or getattr(socket, "TCP_KEEPALIVE", None)
    for option, value in (
        (idle_option, KEEPALIVE_IDLE_SECS),
        (getattr(socket, "TCP_KEEPINTVL", None), KEEPALIVE_INTERVAL_SECS),
        (getattr(socket, "TCP_KEEPCNT", None), KEEPALIVE_PROBE_COUNT),
    ):
        if option is not None:
            candidates.append((socket.IPPROTO_TCP, option, value))

    accepted = []
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        for level, option, value in candidates:
            try:
                probe.setsockopt(level, option, value)
            except OSError:
                LOG.debug("TCP keepalive option %s is not supported here.", option)
            else:
                accepted.append((level, option, value))
    return tuple(accepted)


def form_fields(params: Mapping[str, Any]) -> dict[str, str]:
    """Convert form parameters into the strings sent to the server.

    Values are converted with :class:`str`, so ``True`` becomes ``"True"``, matching
    ``shotgun_api3``.

    Args:
        params: The form parameters.

    Returns:
        The parameters with string values.

    Example:
        >>> from sg_tools.async_shotgun._http import form_fields
        >>> form_fields({"multipart_upload": False})
        {'multipart_upload': 'False'}
    """
    return {
        key: value.decode("utf-8") if isinstance(value, bytes) else str(value)
        for key, value in params.items()
    }
