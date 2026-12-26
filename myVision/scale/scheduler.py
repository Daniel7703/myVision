"""Internal node scheduling contract and reference first-fit scheduler."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from myVision.config.config import FrigateConfig
    from myVision.scale.node_registry import NodeRegistry


class PlacementReason(str, Enum):
    ACCEPTED = "accepted"
    NO_CANDIDATES = "no_candidates"
    NO_ELIGIBLE_NODE = "no_eligible_node"
    CAPACITY_EXCEEDED = "capacity_exceeded"
    SITE_CAPACITY_EXCEEDED = "site_capacity_exceeded"
    REQUIRED_NODE_UNAVAILABLE = "required_node_unavailable"


@dataclass(frozen=True, slots=True)
class NodeCapacity:
    max_cameras: int
    max_event_rate: float
    max_embedding_rate: float
    max_storage_bytes: int
    max_accelerator_slots: int = 0
    reserved_ratio: float = 0.3

    def __post_init__(self) -> None:
        if (
            min(
                self.max_cameras,
                self.max_event_rate,
                self.max_embedding_rate,
                self.max_storage_bytes,
                self.max_accelerator_slots,
            )
            < 0
        ):
            raise ValueError("Node capacity values must be non-negative")
        if not 0.0 <= self.reserved_ratio < 1.0:
            raise ValueError("reserved_ratio must be in [0, 1)")


@dataclass(frozen=True, slots=True)
class NodeUsage:
    cameras: int = 0
    event_rate: float = 0.0
    embedding_rate: float = 0.0
    storage_bytes: int = 0
    accelerator_slots: int = 0

    def __post_init__(self) -> None:
        if (
            min(
                self.cameras,
                self.event_rate,
                self.embedding_rate,
                self.storage_bytes,
                self.accelerator_slots,
            )
            < 0
        ):
            raise ValueError("Node usage values must be non-negative")


@dataclass(frozen=True, slots=True)
class CameraDemand:
    camera_id: str
    site_id: str
    required_capabilities: frozenset[str] = frozenset()
    camera_slots: int = 1
    event_rate: float = 0.0
    embedding_rate: float = 0.0
    storage_bytes: int = 0
    accelerator_slots: int = 0
    required_node_id: str | None = None
    preferred_node_id: str | None = None

    def __post_init__(self) -> None:
        if self.camera_slots < 0:
            raise ValueError("camera_slots must be non-negative")
        if (
            min(
                self.event_rate,
                self.embedding_rate,
                self.storage_bytes,
                self.accelerator_slots,
            )
            < 0
        ):
            raise ValueError("Camera demand values must be non-negative")
        required_node = _normalize_affinity_node_id(
            self.required_node_id, "required_node_id"
        )
        preferred_node = _normalize_affinity_node_id(
            self.preferred_node_id, "preferred_node_id"
        )
        if (
            required_node is not None
            and preferred_node is not None
            and required_node != preferred_node
        ):
            raise ValueError(
                "required_node_id and preferred_node_id must not reference "
                "different nodes"
            )
        object.__setattr__(self, "required_node_id", required_node)
        object.__setattr__(self, "preferred_node_id", preferred_node)


def _normalize_affinity_node_id(value: str | None, field_name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")
    return value.strip()


@dataclass(frozen=True, slots=True)
class NodeCandidate:
    node_id: str
    site_id: str | None
    capabilities: frozenset[str]
    capacity: NodeCapacity
    usage: NodeUsage
    healthy: bool = True
    cordoned: bool = False
    draining: bool = False
    degraded_reasons: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PlacementDecision:
    accepted: bool
    node_id: str | None = None
    reason: PlacementReason = PlacementReason.ACCEPTED
    degraded: bool = False
    degraded_reasons: tuple[str, ...] = ()
    blocked_dimensions: tuple[str, ...] = ()
    required_node_id: str | None = None
    preferred_node_id: str | None = None
    preferred_node_honored: bool = True


class NodeScheduler(Protocol):
    """Selects an eligible edge node for a camera placement request."""

    def select_node(
        self,
        demand: CameraDemand,
        candidates: Sequence[NodeCandidate],
    ) -> PlacementDecision: ...


_EPSILON = 1e-9

_DEGRADED_REASON_BY_DIMENSION: dict[str, str] = {
    "cameras": "camera_capacity_headroom_exceeded",
    "event_rate": "event_rate_headroom_exceeded",
    "embedding_rate": "embedding_rate_headroom_exceeded",
    "storage_bytes": "storage_pressure",
    "accelerator_slots": "accelerator_headroom_exceeded",
}


def capacity_violations(
    capacity: NodeCapacity,
    usage: NodeUsage,
    demand: CameraDemand,
) -> tuple[str, ...]:
    """Return capacity dimensions whose hard budget would be exceeded."""
    violations: list[str] = []
    if usage.cameras + demand.camera_slots > capacity.max_cameras + _EPSILON:
        violations.append("cameras")
    if usage.event_rate + demand.event_rate > capacity.max_event_rate + _EPSILON:
        violations.append("event_rate")
    if (
        usage.embedding_rate + demand.embedding_rate
        > capacity.max_embedding_rate + _EPSILON
    ):
        violations.append("embedding_rate")
    if (
        usage.storage_bytes + demand.storage_bytes
        > capacity.max_storage_bytes + _EPSILON
    ):
        violations.append("storage_bytes")
    if (
        usage.accelerator_slots + demand.accelerator_slots
        > capacity.max_accelerator_slots + _EPSILON
    ):
        violations.append("accelerator_slots")
    return tuple(violations)


def headroom_violations(
    capacity: NodeCapacity,
    usage: NodeUsage,
    demand: CameraDemand,
) -> tuple[str, ...]:
    """Return dimensions where demand exceeds budget after reserved headroom."""
    usable_ratio = 1.0 - capacity.reserved_ratio
    violations: list[str] = []
    if (
        usage.cameras + demand.camera_slots
        > capacity.max_cameras * usable_ratio + _EPSILON
    ):
        violations.append("cameras")
    if (
        usage.event_rate + demand.event_rate
        > capacity.max_event_rate * usable_ratio + _EPSILON
    ):
        violations.append("event_rate")
    if (
        usage.embedding_rate + demand.embedding_rate
        > capacity.max_embedding_rate * usable_ratio + _EPSILON
    ):
        violations.append("embedding_rate")
    if (
        usage.storage_bytes + demand.storage_bytes
        > capacity.max_storage_bytes * usable_ratio + _EPSILON
    ):
        violations.append("storage_bytes")
    if (
        usage.accelerator_slots + demand.accelerator_slots
        > capacity.max_accelerator_slots * usable_ratio + _EPSILON
    ):
        violations.append("accelerator_slots")
    return tuple(violations)


def node_within_hard_capacity(candidate: NodeCandidate, demand: CameraDemand) -> bool:
    """Check demand against hard capacity without reserving headroom."""
    return not capacity_violations(candidate.capacity, candidate.usage, demand)


def node_has_capacity(candidate: NodeCandidate, demand: CameraDemand) -> bool:
    """Check demand against capacity after reserving headroom."""
    return not headroom_violations(candidate.capacity, candidate.usage, demand)


def _sum_usage(usages: Iterable[NodeUsage]) -> NodeUsage:
    cameras = 0
    event_rate = 0.0
    embedding_rate = 0.0
    storage_bytes = 0
    accelerator_slots = 0
    for usage in usages:
        cameras += usage.cameras
        event_rate += usage.event_rate
        embedding_rate += usage.embedding_rate
        storage_bytes += usage.storage_bytes
        accelerator_slots += usage.accelerator_slots
    return NodeUsage(
        cameras=cameras,
        event_rate=event_rate,
        embedding_rate=embedding_rate,
        storage_bytes=storage_bytes,
        accelerator_slots=accelerator_slots,
    )


def _projected_load(candidate: NodeCandidate, demand: CameraDemand) -> float:
    capacity = candidate.capacity
    usage = candidate.usage
    dimensions = (
        (usage.cameras + demand.camera_slots, capacity.max_cameras),
        (usage.event_rate + demand.event_rate, capacity.max_event_rate),
        (usage.embedding_rate + demand.embedding_rate, capacity.max_embedding_rate),
        (usage.storage_bytes + demand.storage_bytes, capacity.max_storage_bytes),
        (
            usage.accelerator_slots + demand.accelerator_slots,
            capacity.max_accelerator_slots,
        ),
    )
    score = 0.0
    for projected, limit in dimensions:
        if limit <= 0:
            if projected > 0:
                return float("inf")
            continue
        ratio = projected / limit
        if ratio > score:
            score = ratio
    return score


def _degraded_reasons(
    dimensions: Sequence[str],
    *,
    prefix: str = "",
) -> list[str]:
    return [
        f"{prefix}{_DEGRADED_REASON_BY_DIMENSION.get(dimension, dimension)}"
        for dimension in dimensions
    ]


def node_is_eligible(candidate: NodeCandidate, demand: CameraDemand) -> bool:
    """Check placement eligibility independent of capacity."""
    return not _eligibility_blockers(candidate, demand)


def _eligibility_blockers(
    candidate: NodeCandidate,
    demand: CameraDemand,
) -> tuple[str, ...]:
    blockers: list[str] = []
    if not candidate.healthy:
        blockers.append("healthy")
    if candidate.cordoned:
        blockers.append("cordoned")
    if candidate.draining:
        blockers.append("draining")
    if candidate.site_id != demand.site_id:
        blockers.append("site")
    if not demand.required_capabilities <= candidate.capabilities:
        blockers.append("capabilities")
    return tuple(blockers)


def _attach_affinity(
    decision: PlacementDecision,
    demand: CameraDemand,
    *,
    preferred_node_honored: bool,
) -> PlacementDecision:
    return PlacementDecision(
        accepted=decision.accepted,
        node_id=decision.node_id,
        reason=decision.reason,
        degraded=decision.degraded,
        degraded_reasons=decision.degraded_reasons,
        blocked_dimensions=decision.blocked_dimensions,
        required_node_id=demand.required_node_id,
        preferred_node_id=demand.preferred_node_id,
        preferred_node_honored=preferred_node_honored,
    )


def _select_with_affinity(
    demand: CameraDemand,
    candidates: Sequence[NodeCandidate],
    select_allowed: Callable[[set[str] | None], PlacementDecision],
) -> PlacementDecision:
    preferred_configured = demand.preferred_node_id is not None
    if demand.required_node_id is not None:
        required_id = demand.required_node_id
        required = next(
            (candidate for candidate in candidates if candidate.node_id == required_id),
            None,
        )
        if required is None:
            return PlacementDecision(
                False,
                None,
                PlacementReason.REQUIRED_NODE_UNAVAILABLE,
                blocked_dimensions=("required_node_missing",),
                required_node_id=required_id,
                preferred_node_id=demand.preferred_node_id,
                preferred_node_honored=False,
            )
        blockers = _eligibility_blockers(required, demand)
        if blockers:
            return PlacementDecision(
                False,
                None,
                PlacementReason.REQUIRED_NODE_UNAVAILABLE,
                blocked_dimensions=tuple(sorted(blockers)),
                required_node_id=required_id,
                preferred_node_id=demand.preferred_node_id,
                preferred_node_honored=False,
            )
        core = select_allowed({required_id})
        if core.accepted:
            honored = (
                not preferred_configured or core.node_id == demand.preferred_node_id
            )
            return _attach_affinity(core, demand, preferred_node_honored=honored)
        return PlacementDecision(
            False,
            None,
            PlacementReason.REQUIRED_NODE_UNAVAILABLE,
            degraded_reasons=core.degraded_reasons,
            blocked_dimensions=core.blocked_dimensions,
            required_node_id=required_id,
            preferred_node_id=demand.preferred_node_id,
            preferred_node_honored=False,
        )

    if demand.preferred_node_id is not None:
        preferred_id = demand.preferred_node_id
        preferred = next(
            (
                candidate
                for candidate in candidates
                if candidate.node_id == preferred_id
            ),
            None,
        )
        if preferred is not None and node_is_eligible(preferred, demand):
            preferred_decision = select_allowed({preferred_id})
            if preferred_decision.accepted:
                return _attach_affinity(
                    preferred_decision, demand, preferred_node_honored=True
                )
        fallback = select_allowed(None)
        honored = fallback.accepted and fallback.node_id == preferred_id
        return _attach_affinity(fallback, demand, preferred_node_honored=honored)

    return select_allowed(None)


class FirstFitNodeScheduler:
    """Reference scheduler that picks the first fitting node by node_id."""

    def select_node(
        self,
        demand: CameraDemand,
        candidates: Sequence[NodeCandidate],
    ) -> PlacementDecision:
        return _select_with_affinity(
            demand,
            candidates,
            lambda allowed: self._select_allowed(demand, candidates, allowed),
        )

    def _select_allowed(
        self,
        demand: CameraDemand,
        candidates: Sequence[NodeCandidate],
        allowed: set[str] | None,
    ) -> PlacementDecision:
        if not candidates:
            return PlacementDecision(False, None, PlacementReason.NO_CANDIDATES)

        eligible = sorted(
            (
                candidate
                for candidate in candidates
                if node_is_eligible(candidate, demand)
                and (allowed is None or candidate.node_id in allowed)
            ),
            key=lambda candidate: candidate.node_id,
        )
        if not eligible:
            return PlacementDecision(False, None, PlacementReason.NO_ELIGIBLE_NODE)

        for candidate in eligible:
            if node_has_capacity(candidate, demand):
                return PlacementDecision(
                    True, candidate.node_id, PlacementReason.ACCEPTED
                )

        return PlacementDecision(False, None, PlacementReason.CAPACITY_EXCEEDED)


class CapacityAwareScheduler:
    """Capacity-aware scheduler with reserved headroom and optional degradation.

    Hard capacity budgets (including optional aggregate site budgets) are never
    exceeded. When ``allow_degraded`` is enabled, candidates that stay within
    hard budgets but cross reserved headroom thresholds can be accepted with an
    explicit degraded marker instead of being rejected.
    """

    def __init__(
        self,
        *,
        allow_degraded: bool = False,
        site_budgets: Mapping[str, NodeCapacity] | None = None,
    ) -> None:
        self._allow_degraded = bool(allow_degraded)
        self._site_budgets: dict[str, NodeCapacity] = {}
        if site_budgets is not None:
            for site_id, budget in site_budgets.items():
                if not isinstance(site_id, str) or not site_id.strip():
                    raise ValueError("site budget keys must be non-empty strings")
                if not isinstance(budget, NodeCapacity):
                    raise TypeError("site budgets must be NodeCapacity values")
                self._site_budgets[site_id] = budget

    @property
    def allow_degraded(self) -> bool:
        return self._allow_degraded

    @property
    def site_budgets(self) -> dict[str, NodeCapacity]:
        return dict(self._site_budgets)

    def select_node(
        self,
        demand: CameraDemand,
        candidates: Sequence[NodeCandidate],
    ) -> PlacementDecision:
        return _select_with_affinity(
            demand,
            candidates,
            lambda allowed: self._select_allowed(demand, candidates, allowed),
        )

    def _select_allowed(
        self,
        demand: CameraDemand,
        candidates: Sequence[NodeCandidate],
        allowed: set[str] | None,
    ) -> PlacementDecision:
        if not candidates:
            return PlacementDecision(False, None, PlacementReason.NO_CANDIDATES)

        eligible = [
            candidate
            for candidate in candidates
            if node_is_eligible(candidate, demand)
            and (allowed is None or candidate.node_id in allowed)
        ]
        if not eligible:
            return PlacementDecision(False, None, PlacementReason.NO_ELIGIBLE_NODE)

        site_usage: dict[str, NodeUsage] = {}
        for candidate in candidates:
            if candidate.site_id is None:
                continue
            current = site_usage.get(candidate.site_id)
            site_usage[candidate.site_id] = (
                candidate.usage
                if current is None
                else _sum_usage((current, candidate.usage))
            )

        normal: list[NodeCandidate] = []
        degraded_candidates: list[tuple[NodeCandidate, tuple[str, ...]]] = []
        site_blocked: set[str] = set()
        node_blocked_hard: set[str] = set()
        node_blocked_headroom: set[str] = set()
        site_blocked_headroom: set[str] = set()
        all_degraded_reasons: set[str] = set()
        eligible_after_site = 0

        for candidate in eligible:
            site_budget = (
                None
                if candidate.site_id is None
                else self._site_budgets.get(candidate.site_id)
            )
            site_headroom_dims: tuple[str, ...] = ()
            if site_budget is not None:
                usage = site_usage.get(candidate.site_id or "", NodeUsage())
                hard_site = capacity_violations(site_budget, usage, demand)
                if hard_site:
                    site_blocked.update(hard_site)
                    continue
                site_headroom_dims = headroom_violations(site_budget, usage, demand)
                site_blocked_headroom.update(site_headroom_dims)
            eligible_after_site += 1

            hard_node = capacity_violations(candidate.capacity, candidate.usage, demand)
            if hard_node:
                node_blocked_hard.update(hard_node)
                continue

            headroom_dims = headroom_violations(
                candidate.capacity, candidate.usage, demand
            )
            node_blocked_headroom.update(headroom_dims)
            reasons = _degraded_reasons(headroom_dims)
            reasons.extend(_degraded_reasons(site_headroom_dims, prefix="site_"))
            reasons.extend(str(reason) for reason in candidate.degraded_reasons)
            unique_reasons = tuple(dict.fromkeys(reasons))
            if unique_reasons:
                all_degraded_reasons.update(unique_reasons)
                degraded_candidates.append((candidate, unique_reasons))
            else:
                normal.append(candidate)

        if normal:
            chosen = min(
                normal,
                key=lambda candidate: (
                    _projected_load(candidate, demand),
                    candidate.node_id,
                ),
            )
            return PlacementDecision(True, chosen.node_id, PlacementReason.ACCEPTED)

        if eligible_after_site == 0:
            return PlacementDecision(
                False,
                None,
                PlacementReason.SITE_CAPACITY_EXCEEDED,
                blocked_dimensions=tuple(sorted(site_blocked)),
            )

        if self._allow_degraded and degraded_candidates:
            chosen_degraded, selected_reasons = min(
                degraded_candidates,
                key=lambda item: (
                    _projected_load(item[0], demand),
                    item[0].node_id,
                ),
            )
            return PlacementDecision(
                True,
                chosen_degraded.node_id,
                PlacementReason.ACCEPTED,
                degraded=True,
                degraded_reasons=selected_reasons,
            )

        blocked_dimensions = tuple(
            sorted(node_blocked_hard | node_blocked_headroom | site_blocked_headroom)
        )
        return PlacementDecision(
            False,
            None,
            PlacementReason.CAPACITY_EXCEEDED,
            degraded_reasons=tuple(sorted(all_degraded_reasons)),
            blocked_dimensions=tuple(blocked_dimensions),
        )


DEFAULT_RESERVED_RATIO = 0.3
UNLIMITED_MAX_CAMERAS = 1_000_000
UNLIMITED_MAX_EVENT_RATE = 1.0e12
UNLIMITED_MAX_EMBEDDING_RATE = 1.0e12
UNLIMITED_MAX_STORAGE_BYTES = 10**18
UNLIMITED_MAX_ACCELERATOR_SLOTS = 1_000_000


def _budget_dict(budget: object) -> dict[str, Any]:
    if budget is None:
        return {}
    payload: Mapping[object, object]
    if isinstance(budget, Mapping):
        payload = budget
    else:
        dump = getattr(budget, "model_dump", None)
        if not callable(dump):
            raise ValueError("capacity budget must be a mapping or config model")
        dumped = dump(exclude_unset=True, exclude_none=True)
        if not isinstance(dumped, Mapping):
            raise ValueError("capacity budget model_dump must return a mapping")
        payload = dumped
    result: dict[str, Any] = {}
    for key, value in payload.items():
        if isinstance(key, str) and value is not None:
            result[key] = value
    return result


def _merge_budgets(*budgets: object) -> dict[str, Any]:
    merged: dict[str, Any] = {"reserved_ratio": DEFAULT_RESERVED_RATIO}
    for budget in budgets:
        merged.update(_budget_dict(budget))
    return merged


def _int_limit(value: object, default: int, name: str) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a non-negative integer")
    if isinstance(value, float) and not value.is_integer():
        raise ValueError(f"{name} must be a non-negative integer")
    return int(value)


def _float_limit(value: object, default: float, name: str) -> float:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number")
    return float(value)


def _capacity_from_mapping(data: Mapping[str, Any]) -> NodeCapacity:
    return NodeCapacity(
        max_cameras=_int_limit(
            data.get("max_cameras"), UNLIMITED_MAX_CAMERAS, "max_cameras"
        ),
        max_event_rate=_float_limit(
            data.get("max_event_rate"),
            UNLIMITED_MAX_EVENT_RATE,
            "max_event_rate",
        ),
        max_embedding_rate=_float_limit(
            data.get("max_embedding_rate"),
            UNLIMITED_MAX_EMBEDDING_RATE,
            "max_embedding_rate",
        ),
        max_storage_bytes=_int_limit(
            data.get("max_storage_bytes"),
            UNLIMITED_MAX_STORAGE_BYTES,
            "max_storage_bytes",
        ),
        max_accelerator_slots=_int_limit(
            data.get("max_accelerator_slots"),
            UNLIMITED_MAX_ACCELERATOR_SLOTS,
            "max_accelerator_slots",
        ),
        reserved_ratio=_float_limit(
            data.get("reserved_ratio"),
            DEFAULT_RESERVED_RATIO,
            "reserved_ratio",
        ),
    )


def budget_to_node_capacity(
    budget: object = None,
    *,
    base: object = None,
) -> NodeCapacity:
    """Build a ``NodeCapacity`` from a capacity budget mapping or config model."""
    return _capacity_from_mapping(_merge_budgets(base, budget))


def resolve_camera_demand(
    camera_id: str,
    camera_config: Any = None,
    *,
    site_id: str | None = None,
    required_capabilities: Iterable[str] = (),
    explicit_node_id: str | None = None,
    camera_slots: int = 1,
    event_rate: float = 0.0,
    embedding_rate: float = 0.0,
    storage_bytes: int = 0,
    accelerator_slots: int = 0,
) -> CameraDemand:
    """Resolve a scheduler demand from camera config and request overrides."""
    if not isinstance(camera_id, str) or not camera_id.strip():
        raise ValueError("camera_id must be a non-empty string")
    config_site = getattr(camera_config, "site", None)
    explicit_site = site_id
    if explicit_site is not None:
        if not isinstance(explicit_site, str) or not explicit_site.strip():
            raise ValueError("site_id must be a non-empty string")
        explicit_site = explicit_site.strip()
        if config_site is not None and config_site != explicit_site:
            raise ValueError("site_id does not match camera site")
    resolved_site = explicit_site if explicit_site is not None else config_site
    if not isinstance(resolved_site, str) or not resolved_site.strip():
        raise ValueError("camera site is required for placement")
    resolved_site = resolved_site.strip()

    placement = getattr(camera_config, "placement", None)
    configured_capabilities = (
        () if placement is None else getattr(placement, "required_capabilities", ())
    )
    capability_set: set[str] = set()
    for capability in (*configured_capabilities, *tuple(required_capabilities)):
        if not isinstance(capability, str) or not capability.strip():
            raise ValueError("required_capabilities must contain non-empty strings")
        capability_set.add(capability.strip())

    required_node_id = (
        None if placement is None else getattr(placement, "required_node_id", None)
    )
    preferred_node_id = (
        None if placement is None else getattr(placement, "preferred_node_id", None)
    )
    explicit_node = _normalize_affinity_node_id(explicit_node_id, "node_id")
    if explicit_node is not None and required_node_id is not None:
        if explicit_node != required_node_id:
            raise ValueError("node_id conflicts with camera placement.required_node_id")

    return CameraDemand(
        camera_id=camera_id.strip(),
        site_id=resolved_site,
        required_capabilities=frozenset(capability_set),
        camera_slots=camera_slots,
        event_rate=event_rate,
        embedding_rate=embedding_rate,
        storage_bytes=storage_bytes,
        accelerator_slots=accelerator_slots,
        required_node_id=required_node_id,
        preferred_node_id=preferred_node_id,
    )


def build_node_candidates(
    config: FrigateConfig,
    *,
    usages: Mapping[str, NodeUsage] | None = None,
    node_registry: NodeRegistry | None = None,
) -> list[NodeCandidate]:
    """Build scheduler candidates from config using node/site budget inheritance.

    When a node registry is supplied, scheduling eligibility includes live
    heartbeat health and cordon/drain state, and advertised capability labels
    are merged with the configured capability set.
    """
    usage_map: Mapping[str, NodeUsage] = {} if usages is None else usages
    candidates: list[NodeCandidate] = []
    for node_id in sorted(config.edge_nodes):
        node_config = config.edge_nodes[node_id]
        site_id = node_config.site
        site_config = config.sites.get(site_id) if site_id is not None else None
        site_budget = None if site_config is None else site_config.capacity_budget
        capacity = _capacity_from_mapping(
            _merge_budgets(
                config.capacity_budget,
                site_budget,
                node_config.capacity_budget,
            )
        )
        capabilities = frozenset(node_config.capabilities)
        healthy = True
        cordoned = False
        draining = False
        degraded_reasons: tuple[str, ...] = ()
        if node_registry is not None:
            status = node_registry.get_status(node_id)
            if status is None:
                healthy = False
            else:
                healthy = status.healthy
                cordoned = status.cordoned
                draining = status.draining
                degraded_reasons = tuple(status.degraded_reasons)
                capabilities = capabilities | status.capabilities.labels()
        candidates.append(
            NodeCandidate(
                node_id=node_id,
                site_id=site_id,
                capabilities=capabilities,
                capacity=capacity,
                usage=usage_map.get(node_id, NodeUsage()),
                healthy=healthy,
                cordoned=cordoned,
                draining=draining,
                degraded_reasons=degraded_reasons,
            )
        )
    return candidates
