"""Shared cursor pagination and field projection helpers for list APIs."""

from __future__ import annotations

import base64
import binascii
import json
import math
from collections.abc import Collection, Mapping, Sequence
from typing import Any


class ListQueryError(ValueError):
    """Raised when list pagination or field trimming input is invalid."""


def encode_list_cursor(values: Sequence[Any]) -> str:
    """Encode cursor key components as an opaque URL-safe token."""
    payload = json.dumps(list(values), separators=(",", ":"), ensure_ascii=True).encode(
        "utf-8"
    )
    return base64.urlsafe_b64encode(payload).decode("ascii")


def decode_list_cursor(
    cursor: str,
    *,
    expected_length: int | None = None,
    max_length: int = 1024,
) -> list[Any]:
    """Decode an opaque cursor and reject malformed or unexpected tokens."""
    if not cursor or len(cursor) > max_length:
        raise ListQueryError("Invalid cursor")
    try:
        padding = "=" * (-len(cursor) % 4)
        raw = base64.urlsafe_b64decode(cursor + padding)
        payload = json.loads(raw.decode("utf-8"))
    except (
        binascii.Error,
        UnicodeDecodeError,
        TypeError,
        ValueError,
    ) as exc:
        raise ListQueryError("Invalid cursor") from exc

    if not isinstance(payload, list) or not payload:
        raise ListQueryError("Invalid cursor")
    if expected_length is not None and len(payload) != expected_length:
        raise ListQueryError("Invalid cursor")
    for value in payload:
        if isinstance(value, bool):
            continue
        if isinstance(value, (str, int)) or value is None:
            continue
        if isinstance(value, float) and math.isfinite(value):
            continue
        raise ListQueryError("Invalid cursor")
    return payload


def parse_fields(
    fields: str | None,
    allowed: Collection[str],
    *,
    default: Sequence[str] | None = None,
) -> tuple[str, ...] | None:
    """Validate a comma-separated field list against allowed field names."""
    if fields is None or fields.strip() == "":
        return tuple(default) if default is not None else None
    allowed_set = set(allowed)
    parsed: list[str] = []
    for part in fields.split(","):
        name = part.strip()
        if not name:
            raise ListQueryError("Invalid fields")
        if name not in allowed_set:
            raise ListQueryError(f"Unsupported field: {name}")
        if name not in parsed:
            parsed.append(name)
    if not parsed:
        raise ListQueryError("Invalid fields")
    return tuple(parsed)


def project_fields(
    item: Mapping[str, Any],
    fields: Sequence[str] | None,
) -> dict[str, Any]:
    """Project an item to requested fields while preserving field order."""
    if fields is None:
        return dict(item)
    return {field: item.get(field) for field in fields}
