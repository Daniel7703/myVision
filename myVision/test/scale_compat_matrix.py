"""Shared external-semantics scenarios for the adapter compatibility matrix."""

from __future__ import annotations

import unittest
from dataclasses import dataclass
from typing import Any

from myVision.scale.bus import EventBus
from myVision.scale.config_query import ConfigQuery, ConfigQueryError, ConfigScope
from myVision.scale.media import (
    MediaAccessDeniedError,
    MediaLocation,
    MediaLocator,
    MediaNotFoundError,
    MediaUnavailableError,
)
from myVision.scale.repository import (
    CameraRecord,
    EventQuery,
    EventRecord,
    InvalidRepositoryQuery,
    MetadataRepository,
    SiteRecord,
)
from myVision.scale.vector import (
    ModelVersion,
    VectorDimensionError,
    VectorFilter,
    VectorQuery,
    VectorRecord,
    VectorStore,
)
from myVision.test.scale_contract_suite import AllowListPolicy


@dataclass
class AdapterBundle:
    """Adapters needed to exercise one deployment mode."""

    name: str
    config_query: ConfigQuery
    metadata_repository: MetadataRepository
    media_locator: MediaLocator
    vector_store: VectorStore
    event_bus: EventBus | None = None

    def close(self) -> None:
        self.config_query.close()
        self.metadata_repository.close()
        self.media_locator.close()
        self.vector_store.close()
        if self.event_bus is not None:
            self.event_bus.close()


def exercise_config_query(
    test_case: unittest.TestCase,
    adapter: ConfigQuery,
    *,
    expected_mode: str = "all-in-one",
) -> None:
    """Verify scoped configuration query semantics."""
    full = adapter.query_config()
    test_case.assertEqual(full["deployment"]["mode"], expected_mode)
    test_case.assertEqual(set(full["sites"]), {"site-a", "site-b"})
    test_case.assertEqual(set(full["cameras"]), {"cam-a", "cam-b", "cam-c"})
    test_case.assertEqual(set(full["edge_nodes"]), {"edge-a", "edge-b"})

    site_a = adapter.query_config(ConfigScope(site_id="site-a"))
    test_case.assertEqual(set(site_a["sites"]), {"site-a"})
    test_case.assertEqual(set(site_a["cameras"]), {"cam-a", "cam-b"})
    test_case.assertEqual(set(site_a["edge_nodes"]), {"edge-a"})
    test_case.assertIn("cam-a", site_a["cameras"])
    test_case.assertNotIn("cam-c", site_a["cameras"])

    camera_a = adapter.query_config(ConfigScope(camera_id="cam-a"))
    test_case.assertEqual(set(camera_a["sites"]), {"site-a"})
    test_case.assertEqual(set(camera_a["cameras"]), {"cam-a"})
    test_case.assertEqual(set(camera_a["edge_nodes"]), {"edge-a"})

    with test_case.assertRaises(ConfigQueryError):
        adapter.query_config(ConfigScope(site_id="missing-site"))

    with test_case.assertRaises(ConfigQueryError):
        adapter.query_config(ConfigScope(site_id="site-a", camera_id="cam-c"))

    # Returned views are copies and cannot mutate adapter state.
    site_a["sites"]["site-a"]["name"] = "mutated"
    refreshed = adapter.query_config(ConfigScope(site_id="site-a"))
    test_case.assertEqual(refreshed["sites"]["site-a"]["name"], "Site A")


def exercise_event_query(
    test_case: unittest.TestCase,
    repository: MetadataRepository,
) -> None:
    """Verify event query filtering, overlap, and pagination semantics."""
    repository.upsert_site(SiteRecord(site_id="site-a", name="Site A"))
    repository.upsert_site(SiteRecord(site_id="site-b", name="Site B"))
    repository.upsert_camera(CameraRecord(camera_id="cam-a", site_id="site-a"))
    repository.upsert_camera(CameraRecord(camera_id="cam-b", site_id="site-a"))
    repository.upsert_camera(CameraRecord(camera_id="cam-c", site_id="site-b"))

    events = [
        EventRecord(
            event_id="ev-1",
            site_id="site-a",
            camera_id="cam-a",
            label="person",
            start_time=100.0,
            end_time=110.0,
            attributes={"zone": "front"},
        ),
        EventRecord(
            event_id="ev-2",
            site_id="site-a",
            camera_id="cam-b",
            label="car",
            start_time=200.0,
            end_time=210.0,
        ),
        EventRecord(
            event_id="ev-3",
            site_id="site-b",
            camera_id="cam-c",
            label="person",
            start_time=300.0,
            end_time=400.0,
        ),
        EventRecord(
            event_id="ev-4",
            site_id="site-a",
            camera_id="cam-a",
            label="person",
            start_time=250.0,
            end_time=None,
        ),
    ]
    for event in events:
        repository.save_event(event)

    first_page = repository.list_events(EventQuery(limit=2))
    test_case.assertEqual(
        [item.event_id for item in first_page.items],
        ["ev-3", "ev-4"],
    )
    test_case.assertIsNotNone(first_page.next_cursor)

    second_page = repository.list_events(
        EventQuery(limit=2, cursor=first_page.next_cursor)
    )
    test_case.assertEqual(
        [item.event_id for item in second_page.items],
        ["ev-2", "ev-1"],
    )
    test_case.assertIsNone(second_page.next_cursor)

    scoped = repository.list_events(
        EventQuery(camera_ids=frozenset({"cam-a"}), labels=frozenset({"person"}))
    )
    test_case.assertEqual([item.event_id for item in scoped.items], ["ev-4", "ev-1"])

    overlapping = repository.list_events(EventQuery(start_time=250.0, end_time=350.0))
    test_case.assertEqual(
        [item.event_id for item in overlapping.items],
        ["ev-3", "ev-4"],
    )

    empty_scope = repository.list_events(EventQuery(camera_ids=frozenset()))
    test_case.assertEqual(empty_scope.items, ())

    with test_case.assertRaises(InvalidRepositoryQuery):
        repository.list_events(EventQuery(limit=0))

    with test_case.assertRaises(InvalidRepositoryQuery):
        repository.list_events(EventQuery(cursor="not-a-cursor"))


def exercise_media_location(
    test_case: unittest.TestCase,
    locator: MediaLocator,
) -> None:
    """Verify media authorization, availability, and expiry semantics."""
    policy = AllowListPolicy({"alice"})
    locator.put(
        MediaLocation(
            media_id="media-1",
            event_id="ev-1",
            camera_id="cam-a",
            kind="clip",
            node_id="edge-a",
            uri="https://edge-a.example/media/media-1.mp4",
        )
    )
    locator.put(
        MediaLocation(
            media_id="media-expired",
            event_id="ev-2",
            camera_id="cam-a",
            kind="snapshot",
            node_id="edge-a",
            uri="https://edge-a.example/media/media-2.jpg",
            expires_at=500.0,
        )
    )
    locator.put(
        MediaLocation(
            media_id="media-node",
            event_id="ev-3",
            camera_id="cam-a",
            kind="clip",
            node_id="edge-b",
            uri="https://edge-b.example/media/media-3.mp4",
        )
    )

    grant = locator.issue_access(
        "media-1",
        "alice",
        policy,
        ttl_seconds=60,
        now=1000.0,
    )
    test_case.assertEqual(grant.media_id, "media-1")
    test_case.assertEqual(grant.subject, "alice")
    test_case.assertEqual(grant.expires_at, 1060.0)
    test_case.assertTrue(
        grant.url.startswith("https://edge-a.example/media/media-1.mp4")
    )

    with test_case.assertRaises(MediaNotFoundError):
        locator.issue_access("missing", "alice", policy, now=1000.0)

    with test_case.assertRaises(MediaAccessDeniedError):
        locator.issue_access("media-1", "bob", policy, now=1000.0)

    with test_case.assertRaises(MediaUnavailableError) as expired:
        locator.issue_access("media-expired", "alice", policy, now=1000.0)
    test_case.assertEqual(expired.exception.reason, "expired")

    locator.update_availability("media-1", available=False, reason="retention_expired")
    with test_case.assertRaises(MediaUnavailableError) as removed:
        locator.issue_access("media-1", "alice", policy, now=1000.0)
    test_case.assertEqual(removed.exception.reason, "retention_expired")

    locator.set_node_availability("edge-b", available=False, reason="offline")
    with test_case.assertRaises(MediaUnavailableError) as offline:
        locator.issue_access("media-node", "alice", policy, now=1000.0)
    test_case.assertEqual(offline.exception.reason, "offline")


def exercise_vector_query(
    test_case: unittest.TestCase,
    store: VectorStore,
) -> None:
    """Verify vector filtering, model isolation, and cursor paging semantics."""
    model_v1 = ModelVersion(
        model_id="clip",
        model_version="1",
        dimensions=3,
        preprocessing_version="p1",
    )
    model_v2 = ModelVersion(
        model_id="clip",
        model_version="2",
        dimensions=3,
        preprocessing_version="p2",
    )
    records = [
        VectorRecord(
            event_id="ev-a",
            site_id="site-a",
            camera_id="cam-a",
            modality="thumbnail",
            model=model_v1,
            embedding=(1.0, 0.0, 0.0),
            event_time=100.0,
            label="person",
            attributes={"zone": "front"},
        ),
        VectorRecord(
            event_id="ev-e",
            site_id="site-a",
            camera_id="cam-a",
            modality="thumbnail",
            model=model_v1,
            embedding=(0.0, 1.0, 0.0),
            event_time=130.0,
            label="person",
            attributes={"zone": "back"},
        ),
        VectorRecord(
            event_id="ev-b",
            site_id="site-b",
            camera_id="cam-b",
            modality="thumbnail",
            model=model_v1,
            embedding=(0.999, 0.001, 0.0),
            event_time=200.0,
            label="car",
        ),
        VectorRecord(
            event_id="ev-c",
            site_id="site-a",
            camera_id="cam-a",
            modality="description",
            model=model_v1,
            embedding=(0.9, 0.1, 0.0),
            event_time=150.0,
            label="person",
            attributes={"zone": "front"},
        ),
        VectorRecord(
            event_id="ev-d",
            site_id="site-a",
            camera_id="cam-a",
            modality="thumbnail",
            model=model_v2,
            embedding=(1.0, 0.0, 0.0),
            event_time=160.0,
            label="person",
        ),
    ]
    store.upsert(records)

    authorized = store.search(
        VectorQuery(
            embedding=(1.0, 0.0, 0.0),
            model=model_v1,
            modalities=frozenset({"thumbnail"}),
            filters=VectorFilter(camera_ids=frozenset({"cam-a"})),
            limit=10,
        )
    )
    test_case.assertEqual(
        [match.event_id for match in authorized.matches],
        ["ev-a", "ev-e"],
    )
    test_case.assertNotIn("ev-b", [match.event_id for match in authorized.matches])
    test_case.assertAlmostEqual(authorized.matches[0].distance, 0.0, places=4)

    scoped = store.search(
        VectorQuery(
            embedding=(1.0, 0.0, 0.0),
            model=model_v1,
            modalities=frozenset({"thumbnail"}),
            filters=VectorFilter(
                site_ids=frozenset({"site-a"}),
                labels=frozenset({"person"}),
                attributes={"zone": "front"},
                start_time=50.0,
                end_time=180.0,
            ),
            limit=10,
        )
    )
    test_case.assertEqual([match.event_id for match in scoped.matches], ["ev-a"])

    multimodal = store.search(
        VectorQuery(
            embedding=(1.0, 0.0, 0.0),
            model=model_v1,
            modalities=frozenset({"thumbnail", "description"}),
            filters=VectorFilter(
                camera_ids=frozenset({"cam-a"}),
                attributes={"zone": "front"},
                start_time=50.0,
                end_time=180.0,
            ),
            limit=10,
        )
    )
    test_case.assertEqual(
        {(match.event_id, match.modality) for match in multimodal.matches},
        {("ev-a", "thumbnail"), ("ev-c", "description")},
    )

    page_one = store.search(
        VectorQuery(
            embedding=(1.0, 0.0, 0.0),
            model=model_v1,
            modalities=frozenset({"thumbnail"}),
            filters=VectorFilter(site_ids=frozenset({"site-a"})),
            limit=1,
        )
    )
    test_case.assertEqual([match.event_id for match in page_one.matches], ["ev-a"])
    test_case.assertIsNotNone(page_one.next_cursor)
    page_two = store.search(
        VectorQuery(
            embedding=(1.0, 0.0, 0.0),
            model=model_v1,
            modalities=frozenset({"thumbnail"}),
            filters=VectorFilter(site_ids=frozenset({"site-a"})),
            limit=1,
            cursor=page_one.next_cursor,
        )
    )
    test_case.assertEqual([match.event_id for match in page_two.matches], ["ev-e"])
    test_case.assertIsNone(page_two.next_cursor)

    empty_scope = store.search(
        VectorQuery(
            embedding=(1.0, 0.0, 0.0),
            model=model_v1,
            modalities=frozenset({"thumbnail"}),
            filters=VectorFilter(camera_ids=frozenset()),
            limit=10,
        )
    )
    test_case.assertEqual(empty_scope.matches, ())

    invalid_vector = VectorRecord(
        event_id="ev-bad",
        site_id="site-a",
        camera_id="cam-a",
        modality="thumbnail",
        model=model_v1,
        embedding=(1.0, 0.0),
        event_time=1.0,
    )
    with test_case.assertRaises(VectorDimensionError):
        store.upsert([invalid_vector])


CONFIG_SITE_FIXTURES: dict[str, Any] = {
    "sites": {
        "site-a": {"name": "Site A"},
        "site-b": {"name": "Site B"},
    },
    "edge_nodes": {
        "edge-a": {"site": "site-a"},
        "edge-b": {"site": "site-b"},
    },
    "cameras": {
        "cam-a": {"site": "site-a"},
        "cam-b": {"site": "site-a"},
        "cam-c": {"site": "site-b"},
    },
}
