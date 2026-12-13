"""Convert values between Python types and the server's JSON format.

Example:
    >>> import datetime
    >>> from sg_tools.async_shotgun._transform import transform_outbound
    >>> transform_outbound({"due": datetime.date(2024, 5, 1)}, convert_to_utc=False)
    {'due': '2024-05-01'}
"""

import datetime
from collections.abc import Callable, Mapping
from typing import Any

from shotgun_api3.shotgun import SG_TIMEZONE, Shotgun

from sg_tools.async_shotgun._types import JSONValue

__all__ = [
    "dict_to_extra_data",
    "dict_to_list",
    "transform_inbound",
    "transform_outbound",
    "visit_data",
]

_WIRE_DATETIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def visit_data(data: JSONValue, visitor: Callable[[JSONValue], JSONValue]) -> JSONValue:
    """Walk nested lists, tuples, and dicts, applying ``visitor`` to each value.

    Empty containers and falsy values (``None``, ``0``, ``""``) are returned as-is.

    Args:
        data: The data to walk.
        visitor: Function called on each non-container value.

    Returns:
        A copy of ``data`` with each value transformed.

    Example:
        >>> from sg_tools.async_shotgun._transform import visit_data
        >>> visit_data({"a": [1, 2]}, lambda value: value * 10)
        {'a': [10, 20]}
    """
    if not data:
        return data
    if isinstance(data, list):
        return [visit_data(item, visitor) for item in data]
    if isinstance(data, tuple):
        return tuple(visit_data(item, visitor) for item in data)
    if isinstance(data, dict):
        return {key: visit_data(value, visitor) for key, value in data.items()}
    return visitor(data)


def transform_outbound(data: JSONValue, convert_to_utc: bool) -> JSONValue:
    """Convert dates and times into the strings the server expects.

    Datetimes become ``YYYY-MM-DDTHH:MM:SSZ``; naive ones are treated as local time and converted
    to UTC when ``convert_to_utc`` is true. Dates become ``YYYY-MM-DD``. Times are combined with
    today's date and sent as datetimes.

    Args:
        data: The value to convert.
        convert_to_utc: Convert datetimes from local time to UTC.

    Returns:
        The converted value.

    Example:
        >>> import datetime
        >>> from sg_tools.async_shotgun._transform import transform_outbound
        >>> transform_outbound([datetime.datetime(2024, 5, 1, 9, 30)], convert_to_utc=False)
        ['2024-05-01T09:30:00Z']
    """
    local_now = datetime.datetime.now()

    def change_tz(value: datetime.datetime) -> datetime.datetime:
        if not convert_to_utc:
            return value
        if value.tzinfo is None:
            value = value.replace(tzinfo=SG_TIMEZONE.local)
        return value.astimezone(SG_TIMEZONE.utc)

    def outbound(value: JSONValue) -> JSONValue:
        if isinstance(value, datetime.datetime):
            return change_tz(value).strftime(_WIRE_DATETIME_FORMAT)
        if isinstance(value, datetime.date):
            return value.strftime("%Y-%m-%d")
        if isinstance(value, datetime.time):
            combined = local_now.replace(
                hour=value.hour,
                minute=value.minute,
                second=value.second,
                microsecond=value.microsecond,
            )
            return change_tz(combined).strftime(_WIRE_DATETIME_FORMAT)
        return value

    return visit_data(data, outbound)


def transform_inbound(data: JSONValue, convert_to_utc: bool) -> JSONValue:
    """Convert the server's datetime strings into :class:`datetime.datetime` objects.

    When ``convert_to_utc`` is true the datetimes are converted to local time and keep their
    local time zone; otherwise they are naive UTC datetimes.

    Args:
        data: The decoded response.
        convert_to_utc: Convert datetimes from UTC to local time.

    Returns:
        The converted value.

    Example:
        >>> from sg_tools.async_shotgun._transform import transform_inbound
        >>> transform_inbound({"at": "2024-05-01T09:30:00Z"}, convert_to_utc=False)
        {'at': datetime.datetime(2024, 5, 1, 9, 30)}
    """

    def inbound(value: JSONValue) -> JSONValue:
        if isinstance(value, str) and len(value) == 20 and Shotgun._DATE_TIME_PATTERN.match(value):
            try:
                parsed = datetime.datetime.strptime(value, _WIRE_DATETIME_FORMAT)
            except ValueError:
                return value
            if convert_to_utc:
                return parsed.replace(tzinfo=SG_TIMEZONE.utc).astimezone(SG_TIMEZONE.local)
            return parsed
        return value

    return visit_data(data, inbound)


def dict_to_list(
    d: Mapping[str, Any] | None,
    key_name: str = "field_name",
    value_name: str = "value",
    extra_data: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Turn ``{key: value}`` into ``[{key_name: key, value_name: value}]``.

    Args:
        d: The dictionary to convert.
        key_name: The key that holds each original key.
        value_name: The key that holds each original value.
        extra_data: Extra items to merge into the entry for each original key.

    Returns:
        A list with one dictionary per item of ``d``.

    Example:
        >>> from sg_tools.async_shotgun._transform import dict_to_list
        >>> dict_to_list({"code": "sh010"}, extra_data={"code": {"mode": "set"}})
        [{'field_name': 'code', 'value': 'sh010', 'mode': 'set'}]
    """
    result = []
    for key, value in (d or {}).items():
        entry = {key_name: key, value_name: value}
        entry.update((extra_data or {}).get(key, {}))
        result.append(entry)
    return result


def dict_to_extra_data(
    d: Mapping[str, Any] | None, key_name: str = "value"
) -> dict[str, dict[str, Any]]:
    """Turn ``{key: value}`` into ``{key: {key_name: value}}`` for :func:`dict_to_list`.

    Args:
        d: The dictionary to convert.
        key_name: The key that holds each value.

    Returns:
        The converted dictionary.

    Example:
        >>> from sg_tools.async_shotgun._transform import dict_to_extra_data
        >>> dict_to_extra_data({"shots": "add"}, "multi_entity_update_mode")
        {'shots': {'multi_entity_update_mode': 'add'}}
    """
    return {key: {key_name: value} for key, value in (d or {}).items()}
