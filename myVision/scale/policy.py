"""Internal policy inheritance contract and reference resolver."""

from __future__ import annotations

import copy
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Generic, Literal, Protocol, TypeVar

T = TypeVar("T")
PolicySource = Literal["global", "site", "camera", "default"]


class PolicyError(ValueError):
    """Raised when policy values cannot be resolved."""


@dataclass(frozen=True, slots=True)
class ResolvedPolicy(Generic[T]):
    value: T
    source: PolicySource


class PolicyResolver(Protocol):
    """Resolves effective policy values across global, site, and camera scopes."""

    def resolve_semantic_search_enabled(
        self,
        *,
        global_enabled: bool,
        site_enabled: bool | None,
        camera_enabled: bool | None,
    ) -> ResolvedPolicy[bool]: ...

    def resolve_retention_days(
        self,
        *,
        default_days: int,
        global_days: int | None,
        site_days: int | None,
        camera_days: int | None,
    ) -> ResolvedPolicy[int]: ...

    def resolve_capacity_budget(
        self,
        *,
        default_budget: Mapping[str, Any],
        global_budget: Mapping[str, Any] | None,
        site_budget: Mapping[str, Any] | None,
        camera_budget: Mapping[str, Any] | None,
    ) -> ResolvedPolicy[dict[str, Any]]: ...


def _deep_merge(base: Mapping[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(dict(base))
    for key, value in override.items():
        existing = merged.get(key)
        if isinstance(existing, Mapping) and isinstance(value, Mapping):
            merged[key] = _deep_merge(existing, value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


class InheritancePolicyResolver:
    """Reference resolver implementing global/site/camera inheritance rules."""

    def resolve_semantic_search_enabled(
        self,
        *,
        global_enabled: bool,
        site_enabled: bool | None,
        camera_enabled: bool | None,
    ) -> ResolvedPolicy[bool]:
        if not global_enabled:
            return ResolvedPolicy(False, "global")
        if camera_enabled is not None:
            return ResolvedPolicy(camera_enabled, "camera")
        if site_enabled is not None:
            return ResolvedPolicy(site_enabled, "site")
        return ResolvedPolicy(True, "global")

    def resolve_retention_days(
        self,
        *,
        default_days: int,
        global_days: int | None,
        site_days: int | None,
        camera_days: int | None,
    ) -> ResolvedPolicy[int]:
        for layer in (global_days, site_days, camera_days):
            if layer is not None and layer < 1:
                raise PolicyError("Retention days must be positive")
        if default_days < 1:
            raise PolicyError("Default retention days must be positive")
        if camera_days is not None:
            return ResolvedPolicy(camera_days, "camera")
        if site_days is not None:
            return ResolvedPolicy(site_days, "site")
        if global_days is not None:
            return ResolvedPolicy(global_days, "global")
        return ResolvedPolicy(default_days, "default")

    def resolve_capacity_budget(
        self,
        *,
        default_budget: Mapping[str, Any],
        global_budget: Mapping[str, Any] | None,
        site_budget: Mapping[str, Any] | None,
        camera_budget: Mapping[str, Any] | None,
    ) -> ResolvedPolicy[dict[str, Any]]:
        merged: dict[str, Any] = copy.deepcopy(dict(default_budget))
        source: PolicySource = "default"
        layers: list[tuple[Mapping[str, Any] | None, PolicySource]] = [
            (global_budget, "global"),
            (site_budget, "site"),
            (camera_budget, "camera"),
        ]
        for layer, layer_source in layers:
            if layer is not None:
                merged = _deep_merge(merged, layer)
                source = layer_source
        return ResolvedPolicy(merged, source)
