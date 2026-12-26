"""Adapter resolving effective policies from Frigate configuration models."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any

from myVision.scale.policy import (
    InheritancePolicyResolver,
    PolicyError,
    PolicyResolver,
    ResolvedPolicy,
)

if TYPE_CHECKING:
    from myVision.config.config import FrigateConfig
    from myVision.config.scale import (
        CapacityBudgetConfig,
        RetentionPolicyConfig,
    )

DEFAULT_RETENTION_DAYS = 90
DEFAULT_CAPACITY_BUDGET: dict[str, Any] = {"reserved_ratio": 0.3}
DEFAULT_SEMANTIC_SEARCH_CANDIDATE_LIMIT = 500
MAX_SEMANTIC_SEARCH_CANDIDATE_LIMIT = 1_000_000
DEFAULT_FUSION_VERSION = "v1"
DEFAULT_VISUAL_WEIGHT = 0.65
DEFAULT_DESCRIPTION_WEIGHT = 0.35
RETENTION_ASSET_CATEGORIES = (
    "recordings",
    "event_clips",
    "event_metadata",
    "thumbnails",
    "semantic_vectors",
)
RETENTION_MEDIA_CATEGORIES = (
    "recordings",
    "event_clips",
    "thumbnails",
)


def semantic_search_fusion_settings(
    config: Any,
) -> tuple[str, float, float]:
    """Return validated fusion version and weights from runtime config.

    Partial or mocked runtime configurations fall back to the built-in default
    initial weights so legacy tests and contexts remain compatible.
    """
    settings = getattr(config, "semantic_search", None)
    version = getattr(settings, "fusion_version", DEFAULT_FUSION_VERSION)
    visual_weight = getattr(settings, "visual_weight", DEFAULT_VISUAL_WEIGHT)
    description_weight = getattr(
        settings, "description_weight", DEFAULT_DESCRIPTION_WEIGHT
    )
    if not isinstance(version, str) or not version.strip():
        version = DEFAULT_FUSION_VERSION
    if (
        isinstance(visual_weight, bool)
        or not isinstance(visual_weight, (int, float))
        or isinstance(description_weight, bool)
        or not isinstance(description_weight, (int, float))
    ):
        return (
            version,
            DEFAULT_VISUAL_WEIGHT,
            DEFAULT_DESCRIPTION_WEIGHT,
        )
    visual = float(visual_weight)
    description = float(description_weight)
    if (
        not math.isfinite(visual)
        or not math.isfinite(description)
        or visual < 0
        or description < 0
        or abs(visual + description - 1.0) > 1e-6
    ):
        return (
            version,
            DEFAULT_VISUAL_WEIGHT,
            DEFAULT_DESCRIPTION_WEIGHT,
        )
    return version, visual, description


def _retention_days(policy: RetentionPolicyConfig | None) -> int | None:
    if policy is None:
        return None
    fields_set = getattr(policy, "model_fields_set", None)
    if (
        isinstance(fields_set, (set, frozenset))
        and "template" not in fields_set
        and "retention_days" not in fields_set
    ):
        return None
    return policy.resolved_days()


def _asset_retention_override(
    policy: RetentionPolicyConfig | None,
    category: str,
) -> int | None:
    if policy is None:
        return None
    overrides = getattr(policy, "asset_overrides", None)
    if overrides is None:
        return None
    value = getattr(overrides, category, None)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return None
    return value


def retention_media_metadata_hint(
    assets: Mapping[str, ResolvedPolicy[int] | int],
) -> str | None:
    """Describe media versus metadata retention differences for query hints."""
    metadata = assets.get("event_metadata")
    if metadata is None:
        return None
    metadata_days = metadata.value if isinstance(metadata, ResolvedPolicy) else metadata
    differences: list[str] = []
    for category in RETENTION_MEDIA_CATEGORIES:
        value = assets.get(category)
        if value is None:
            continue
        days = value.value if isinstance(value, ResolvedPolicy) else value
        if days != metadata_days:
            differences.append(f"{category} {days}d")
    if not differences:
        return None
    return (
        f"Event metadata retention is {metadata_days} days while media retention "
        f"differs ({', '.join(differences)}). Metadata query results remain "
        "available after media expires, and expired media is marked as expired."
    )


def _capacity_budget(budget: CapacityBudgetConfig | None) -> dict[str, Any] | None:
    if budget is None:
        return None
    values = budget.model_dump(exclude_unset=True, exclude_none=True)
    return values or None


class ConfigPolicyResolver:
    """Resolves semantic search, retention, and capacity policies from config."""

    def __init__(
        self,
        config: FrigateConfig,
        resolver: PolicyResolver | None = None,
    ) -> None:
        self._config = config
        self._resolver = resolver or InheritancePolicyResolver()

    def _camera(self, camera_id: str) -> Any:
        camera = self._config.cameras.get(camera_id)
        if camera is None:
            raise PolicyError(f"Unknown camera: {camera_id}")
        return camera

    def _site_for_camera(self, camera_id: str) -> Any:
        camera = self._camera(camera_id)
        if camera.site is None:
            return None
        site = self._config.sites.get(camera.site)
        if site is None:
            raise PolicyError(
                f"Camera '{camera_id}' references undefined site '{camera.site}'"
            )
        return site

    def semantic_search_enabled_global(self) -> ResolvedPolicy[bool]:
        return self._resolver.resolve_semantic_search_enabled(
            global_enabled=self._config.semantic_search.enabled,
            site_enabled=None,
            camera_enabled=None,
        )

    def semantic_search_enabled_for_site(self, site_id: str) -> ResolvedPolicy[bool]:
        site = self._config.sites.get(site_id)
        if site is None:
            raise PolicyError(f"Unknown site: {site_id}")
        return self._resolver.resolve_semantic_search_enabled(
            global_enabled=self._config.semantic_search.enabled,
            site_enabled=site.semantic_search.enabled,
            camera_enabled=None,
        )

    def semantic_search_enabled(self, camera_id: str) -> ResolvedPolicy[bool]:
        camera = self._camera(camera_id)
        site = self._site_for_camera(camera_id)
        return self._resolver.resolve_semantic_search_enabled(
            global_enabled=self._config.semantic_search.enabled,
            site_enabled=(site.semantic_search.enabled if site is not None else None),
            camera_enabled=camera.semantic_search.enabled,
        )

    def semantic_search_candidate_limit(self) -> int:
        """Return the configured global semantic search candidate limit."""
        return semantic_search_candidate_limit(self._config)

    def semantic_search_fusion_settings(self) -> tuple[str, float, float]:
        """Return the configured fusion weights version and values."""
        return semantic_search_fusion_settings(self._config)

    def retention_days(self, camera_id: str) -> ResolvedPolicy[int]:
        camera = self._camera(camera_id)
        site = self._site_for_camera(camera_id)
        return self._resolver.resolve_retention_days(
            default_days=DEFAULT_RETENTION_DAYS,
            global_days=self._config.retention_policy.resolved_days(),
            site_days=(
                _retention_days(site.retention_policy) if site is not None else None
            ),
            camera_days=_retention_days(camera.retention_policy),
        )

    def retention_assets(self, camera_id: str) -> dict[str, ResolvedPolicy[int]]:
        """Resolve effective retention days for every asset category."""
        camera = self._camera(camera_id)
        site = self._site_for_camera(camera_id)
        base = self.retention_days(camera_id)
        layers: list[tuple[str, Any]] = [
            ("camera", camera.retention_policy),
            ("site", site.retention_policy if site is not None else None),
            ("global", self._config.retention_policy),
        ]
        resolved: dict[str, ResolvedPolicy[int]] = {}
        for category in RETENTION_ASSET_CATEGORIES:
            override = None
            for source, policy in layers:
                value = _asset_retention_override(policy, category)
                if value is not None:
                    override = ResolvedPolicy(value, source)  # type: ignore[arg-type]
                    break
            resolved[category] = override or ResolvedPolicy(base.value, base.source)
        return resolved

    def retention_media_metadata_hint(self, camera_id: str) -> str | None:
        """Return a hint when media and metadata retention periods differ."""
        return retention_media_metadata_hint(self.retention_assets(camera_id))

    def capacity_budget(self, camera_id: str) -> ResolvedPolicy[dict[str, Any]]:
        camera = self._camera(camera_id)
        site = self._site_for_camera(camera_id)
        return self._resolver.resolve_capacity_budget(
            default_budget=DEFAULT_CAPACITY_BUDGET,
            global_budget=_capacity_budget(self._config.capacity_budget),
            site_budget=(
                _capacity_budget(site.capacity_budget) if site is not None else None
            ),
            camera_budget=_capacity_budget(camera.capacity_budget),
        )

    def capacity_alert_thresholds_for_site(self, site_id: str | None) -> dict[str, Any]:
        """Resolve alert thresholds for a site with global inheritance."""
        global_thresholds = _alert_thresholds(
            getattr(self._config, "capacity_alert_thresholds", None)
        )
        if site_id is None:
            return global_thresholds
        site = self._config.sites.get(site_id)
        site_thresholds = (
            _alert_thresholds(getattr(site, "capacity_alert_thresholds", None))
            if site is not None
            else {}
        )
        merged = dict(global_thresholds)
        merged.update(
            {key: value for key, value in site_thresholds.items() if value is not None}
        )
        return {key: value for key, value in merged.items() if value is not None}

    def capacity_alert_thresholds(self, camera_id: str) -> dict[str, Any]:
        """Resolve alert thresholds for a camera through its site."""
        camera = self._camera(camera_id)
        return self.capacity_alert_thresholds_for_site(camera.site)


def _alert_thresholds(model: Any) -> dict[str, Any]:
    if model is None:
        return {}
    dump = getattr(model, "model_dump", None)
    if not callable(dump):
        return {}
    values = dump(exclude_unset=True, exclude_none=True)
    if not isinstance(values, dict):
        return {}
    return {key: value for key, value in values.items() if value is not None}


def _explicit_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    return None


def _runtime_global_semantic_search_enabled(config: Any) -> bool:
    value = getattr(
        getattr(config, "semantic_search", None),
        "enabled",
        False,
    )
    if isinstance(value, bool):
        return value
    return bool(value)


def _runtime_site_semantic_search_enabled(config: Any, camera: Any) -> bool | None:
    site_id = getattr(camera, "site", None)
    if not isinstance(site_id, str) or not site_id:
        return None
    sites = getattr(config, "sites", None)
    if not isinstance(sites, Mapping):
        return None
    site = sites.get(site_id)
    if site is None:
        return None
    return _explicit_bool(
        getattr(getattr(site, "semantic_search", None), "enabled", None)
    )


def is_semantic_search_enabled(
    config: Any,
    camera_id: str | None = None,
    resolver: PolicyResolver | None = None,
) -> bool:
    """Return whether semantic search is effective for a runtime camera scope.

    This helper is safe for partially constructed test configurations. Unknown
    cameras fail closed once the global switch is on, while a missing camera
    identifier checks only the global switch.
    """
    global_enabled = _runtime_global_semantic_search_enabled(config)
    if not global_enabled:
        return False
    if camera_id is None:
        return True

    cameras = getattr(config, "cameras", None)
    if not isinstance(cameras, Mapping):
        return False
    camera = cameras.get(camera_id)
    if camera is None:
        return False

    camera_enabled = _explicit_bool(
        getattr(getattr(camera, "semantic_search", None), "enabled", None)
    )
    site_enabled = _runtime_site_semantic_search_enabled(config, camera)
    policy_resolver = resolver or InheritancePolicyResolver()
    return policy_resolver.resolve_semantic_search_enabled(
        global_enabled=True,
        site_enabled=site_enabled,
        camera_enabled=camera_enabled,
    ).value


def is_semantic_search_enabled_for_site(
    config: Any,
    site_id: str,
    resolver: PolicyResolver | None = None,
) -> bool:
    """Return whether semantic search is effective for a runtime site scope."""
    global_enabled = _runtime_global_semantic_search_enabled(config)
    if not global_enabled:
        return False
    sites = getattr(config, "sites", None)
    if not isinstance(sites, Mapping):
        return False
    site = sites.get(site_id)
    if site is None:
        return False
    site_enabled = _explicit_bool(
        getattr(getattr(site, "semantic_search", None), "enabled", None)
    )
    policy_resolver = resolver or InheritancePolicyResolver()
    return policy_resolver.resolve_semantic_search_enabled(
        global_enabled=True,
        site_enabled=site_enabled,
        camera_enabled=None,
    ).value


def semantic_search_candidate_limit(config: Any) -> int:
    """Return the configured semantic search candidate expansion limit.

    Partial or mocked runtime configurations fall back to the default so
    existing callers remain safe. The upper bound protects log and memory use
    for malformed runtime objects bypassing Pydantic validation.
    """
    value = getattr(
        getattr(config, "semantic_search", None),
        "candidate_limit",
        None,
    )
    if type(value) is not int or value < 1:
        return DEFAULT_SEMANTIC_SEARCH_CANDIDATE_LIMIT
    return min(value, MAX_SEMANTIC_SEARCH_CANDIDATE_LIMIT)


def semantic_search_enabled_cameras(
    config: Any,
    camera_ids: Iterable[str],
    resolver: PolicyResolver | None = None,
) -> list[str]:
    """Return the subset of camera identifiers with semantic search enabled."""
    enabled: list[str] = []
    seen: set[str] = set()
    for camera_id in camera_ids:
        if camera_id in seen:
            continue
        seen.add(camera_id)
        if is_semantic_search_enabled(config, camera_id, resolver):
            enabled.append(camera_id)
    return enabled


def resolve_camera_policies(
    config: FrigateConfig,
    camera_id: str,
    resolver: PolicyResolver | None = None,
) -> Mapping[str, ResolvedPolicy[Any]]:
    """Return all effective policies for a camera from a single adapter."""
    adapter = ConfigPolicyResolver(config, resolver)
    return {
        "semantic_search_enabled": adapter.semantic_search_enabled(camera_id),
        "retention_days": adapter.retention_days(camera_id),
        "capacity_budget": adapter.capacity_budget(camera_id),
    }
