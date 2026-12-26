"""ACL-aware vector query preparation and authorization-safe search."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field, replace

from myVision.scale.vector import (
    VectorFilter,
    VectorMatch,
    VectorQuery,
    VectorSearchResult,
    VectorStore,
    VectorStoreError,
    encode_vector_cursor,
    validate_vector_query,
)


class VectorAccessError(VectorStoreError):
    """Base error for invalid vector access scopes."""


class InvalidVectorAccessError(VectorAccessError, ValueError):
    """Raised when a vector access scope is malformed."""


def _normalize_string_set(values: Iterable[str], name: str) -> frozenset[str]:
    if isinstance(values, (str, bytes, bytearray)):
        raise InvalidVectorAccessError(f"{name} must be an iterable of strings")
    normalized: set[str] = set()
    for value in values:
        if not isinstance(value, str) or not value.strip():
            raise InvalidVectorAccessError(f"{name} must contain non-empty strings")
        normalized.add(value)
    return frozenset(normalized)


@dataclass(frozen=True, slots=True)
class VectorAccessScope:
    """Camera and site authorization scope for semantic vector queries.

    ``allowed_cameras`` is fail closed: an empty set authorizes no records.
    ``allowed_sites=None`` means that site membership is unrestricted, while an
    empty set authorizes no sites. Both constraints must match when present.
    """

    allowed_cameras: frozenset[str] = field(default_factory=frozenset)
    allowed_sites: frozenset[str] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "allowed_cameras",
            _normalize_string_set(self.allowed_cameras, "allowed_cameras"),
        )
        if self.allowed_sites is not None:
            object.__setattr__(
                self,
                "allowed_sites",
                _normalize_string_set(self.allowed_sites, "allowed_sites"),
            )

    def allows_camera(self, camera_id: str) -> bool:
        return camera_id in self.allowed_cameras

    def allows_site(self, site_id: str) -> bool:
        return self.allowed_sites is None or site_id in self.allowed_sites

    def allows_record(self, camera_id: str, site_id: str) -> bool:
        return self.allows_camera(camera_id) and self.allows_site(site_id)

    def allows_match(self, match: VectorMatch) -> bool:
        return self.allows_record(match.camera_id, match.site_id)


def apply_vector_access_scope(
    query: VectorQuery,
    scope: VectorAccessScope,
    *,
    requested_cameras: Iterable[str] | None = None,
    requested_sites: Iterable[str] | None = None,
) -> VectorQuery:
    """Intersect query filters with authorization scope for store pushdown."""
    if not isinstance(query, VectorQuery):
        raise InvalidVectorAccessError("query must be a VectorQuery")
    if not isinstance(scope, VectorAccessScope):
        raise InvalidVectorAccessError("scope must be a VectorAccessScope")
    validate_vector_query(query)
    filters = query.filters
    camera_constraints: list[frozenset[str]] = [scope.allowed_cameras]
    if filters.camera_ids is not None:
        camera_constraints.append(filters.camera_ids)
    if requested_cameras is not None:
        camera_constraints.append(
            _normalize_string_set(requested_cameras, "requested_cameras")
        )
    effective_cameras = frozenset.intersection(*camera_constraints)
    site_constraints: list[frozenset[str]] = []
    if scope.allowed_sites is not None:
        site_constraints.append(scope.allowed_sites)
    if filters.site_ids is not None:
        site_constraints.append(filters.site_ids)
    if requested_sites is not None:
        site_constraints.append(
            _normalize_string_set(requested_sites, "requested_sites")
        )
    effective_sites: frozenset[str] | None = None
    if site_constraints:
        effective_sites = frozenset.intersection(*site_constraints)
    scoped_filters = replace(
        filters,
        camera_ids=effective_cameras,
        site_ids=effective_sites,
    )
    return replace(query, filters=scoped_filters)


def _has_empty_filter(filters: VectorFilter) -> bool:
    return bool(
        (filters.camera_ids is not None and not filters.camera_ids)
        or (filters.site_ids is not None and not filters.site_ids)
        or (filters.labels is not None and not filters.labels)
    )


def _match_allowed_by_filters(match: VectorMatch, filters: VectorFilter) -> bool:
    if filters.camera_ids is not None and match.camera_id not in filters.camera_ids:
        return False
    if filters.site_ids is not None and match.site_id not in filters.site_ids:
        return False
    if filters.labels is not None and match.label not in filters.labels:
        return False
    if filters.start_time is not None and match.event_time < filters.start_time:
        return False
    if filters.end_time is not None and match.event_time > filters.end_time:
        return False
    return True


class AuthorizedVectorSearch:
    """Execute vector searches with pushdown and defense-in-depth ACL checks."""

    def __init__(self, store: VectorStore) -> None:
        if not callable(getattr(store, "search", None)):
            raise InvalidVectorAccessError("store must provide search")
        self._store = store

    @property
    def store(self) -> VectorStore:
        return self._store

    def search(
        self,
        query: VectorQuery,
        scope: VectorAccessScope,
        *,
        requested_cameras: Iterable[str] | None = None,
        requested_sites: Iterable[str] | None = None,
    ) -> VectorSearchResult:
        """Return only authorized matches, preserving stable cursor paging."""
        scoped_query = apply_vector_access_scope(
            query,
            scope,
            requested_cameras=requested_cameras,
            requested_sites=requested_sites,
        )
        if _has_empty_filter(scoped_query.filters):
            return VectorSearchResult(matches=(), next_cursor=None)
        result = self._store.search(scoped_query)
        authorized = [
            match
            for match in result.matches
            if scope.allows_match(match)
            and _match_allowed_by_filters(match, scoped_query.filters)
        ]
        if len(authorized) == len(result.matches):
            return VectorSearchResult(
                matches=tuple(authorized),
                next_cursor=result.next_cursor,
            )
        collected: list[VectorMatch] = list(authorized)
        current_result = result
        seen_cursors: set[str] = set()
        if scoped_query.cursor is not None:
            seen_cursors.add(scoped_query.cursor)
        while len(collected) <= scoped_query.limit:
            cursor = current_result.next_cursor
            if cursor is None or cursor in seen_cursors:
                break
            seen_cursors.add(cursor)
            current_result = self._store.search(replace(scoped_query, cursor=cursor))
            for match in current_result.matches:
                if scope.allows_match(match) and _match_allowed_by_filters(
                    match, scoped_query.filters
                ):
                    collected.append(match)
        page = tuple(collected[: scoped_query.limit])
        next_cursor = None
        if len(collected) > scoped_query.limit and page:
            last = page[-1]
            next_cursor = encode_vector_cursor(
                last.distance, last.event_id, last.modality
            )
        return VectorSearchResult(matches=page, next_cursor=next_cursor)


def search_authorized(
    store: VectorStore,
    query: VectorQuery,
    scope: VectorAccessScope,
    *,
    requested_cameras: Iterable[str] | None = None,
    requested_sites: Iterable[str] | None = None,
) -> VectorSearchResult:
    """Convenience helper for authorized vector search."""
    return AuthorizedVectorSearch(store).search(
        query,
        scope,
        requested_cameras=requested_cameras,
        requested_sites=requested_sites,
    )


__all__ = [
    "AuthorizedVectorSearch",
    "InvalidVectorAccessError",
    "VectorAccessError",
    "VectorAccessScope",
    "apply_vector_access_scope",
    "search_authorized",
]
