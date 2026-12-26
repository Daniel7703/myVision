"""Reusable contract tests for single-node and cluster scale adapters."""

from __future__ import annotations

import copy
import math
import time
import unittest
from collections.abc import Callable

from myVision.scale.bus import (
    BusMessage,
    EventBus,
    EventBusClosedError,
    EventBusSubscription,
)
from myVision.scale.media import (
    MediaAccessDeniedError,
    MediaLocation,
    MediaLocator,
    MediaLocatorError,
    MediaNotFoundError,
    MediaUnavailableError,
)
from myVision.scale.policy import (
    PolicyError,
    PolicyResolver,
    ResolvedPolicy,
)
from myVision.scale.repository import (
    CameraRecord,
    EdgeNodeRecord,
    EventQuery,
    EventRecord,
    InvalidRepositoryQuery,
    MetadataRepository,
    SiteRecord,
)
from myVision.scale.scheduler import (
    CameraDemand,
    NodeCandidate,
    NodeCapacity,
    NodeScheduler,
    NodeUsage,
    PlacementDecision,
    PlacementReason,
)
from myVision.scale.vector import (
    ModelVersion,
    VectorFilter,
    VectorQuery,
    VectorRecord,
    VectorStore,
    VectorStoreError,
)
from myVision.scale.vector_store import VectorStoreClosedError


def wait_until(
    test_case: unittest.TestCase,
    predicate: Callable[[], bool],
    timeout: float = 2.0,
) -> None:
    """Wait for an asynchronous bus or worker condition to become true."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.005)
    if not predicate():
        test_case.fail("Condition was not met before timeout")


class AllowListPolicy:
    """Test policy that allows an explicit subject allowlist."""

    def __init__(self, allowed: set[str]) -> None:
        self.allowed = frozenset(allowed)

    def can_access(self, subject: str, location: MediaLocation) -> bool:
        return subject in self.allowed


class MetadataRepositoryContractMixin:
    repository: MetadataRepository

    def test_site_camera_and_node_crud(self) -> None:
        site_a = SiteRecord(
            site_id="site-a",
            name="Site A",
            semantic_search_enabled=True,
            retention_days=90,
            capacity_budget={"cameras": 10},
        )
        site_b = SiteRecord(site_id="site-b", name="Site B")
        self.repository.upsert_site(site_a)
        self.repository.upsert_site(site_b)
        self.assertEqual(self.repository.get_site("site-a"), site_a)
        self.assertEqual(
            [site.site_id for site in self.repository.list_sites()],
            ["site-a", "site-b"],
        )

        updated_a = SiteRecord(site_id="site-a", name="Site A Updated")
        self.repository.upsert_site(updated_a)
        self.assertEqual(self.repository.get_site("site-a"), updated_a)

        camera_1 = CameraRecord(
            camera_id="camera-1",
            site_id="site-a",
            display_name="Front Door",
            camera_groups=("entrance",),
        )
        camera_2 = CameraRecord(camera_id="camera-2", site_id="site-a")
        camera_3 = CameraRecord(camera_id="camera-3", site_id="site-b")
        for camera in (camera_1, camera_2, camera_3):
            self.repository.upsert_camera(camera)
        self.assertEqual(self.repository.get_camera("camera-1"), camera_1)
        self.assertEqual(
            [camera.camera_id for camera in self.repository.list_cameras()],
            ["camera-1", "camera-2", "camera-3"],
        )
        self.assertEqual(
            [
                camera.camera_id
                for camera in self.repository.list_cameras(site_id="site-a")
            ],
            ["camera-1", "camera-2"],
        )

        node_1 = EdgeNodeRecord(
            node_id="node-1",
            site_id="site-a",
            version="1.0.0",
            capabilities=frozenset({"gpu", "npu"}),
            capacity={"cameras": 60},
            healthy=True,
            registered_at=100.0,
        )
        node_2 = EdgeNodeRecord(node_id="node-2", site_id="site-b")
        self.repository.upsert_node(node_1)
        self.repository.upsert_node(node_2)
        self.assertEqual(self.repository.get_node("node-1"), node_1)
        self.assertEqual(
            [node.node_id for node in self.repository.list_nodes()],
            ["node-1", "node-2"],
        )
        self.assertEqual(
            [node.node_id for node in self.repository.list_nodes(site_id="site-b")],
            ["node-2"],
        )
        self.assertIsNone(self.repository.get_node("missing-node"))

    def test_event_upsert_filters_and_cursor_pagination(self) -> None:
        events = [
            EventRecord("e1", "site-a", "cam-1", "person", 100.0, 110.0),
            EventRecord("e2", "site-a", "cam-1", "car", 200.0, 210.0),
            EventRecord("e3", "site-b", "cam-2", "person", 300.0, 310.0),
            EventRecord(
                "e4",
                "site-b",
                "cam-2",
                "person",
                400.0,
                None,
                attributes={"zone": "gate"},
            ),
            EventRecord("e5", "site-a", "cam-2", "truck", 400.0, 410.0),
        ]
        for event in events:
            self.repository.save_event(event)
        self.assertEqual(self.repository.get_event("e3"), events[2])

        first = self.repository.list_events(EventQuery(limit=2))
        self.assertEqual([event.event_id for event in first.items], ["e5", "e4"])
        self.assertIsNotNone(first.next_cursor)

        second = self.repository.list_events(
            EventQuery(limit=2, cursor=first.next_cursor)
        )
        self.assertEqual([event.event_id for event in second.items], ["e3", "e2"])
        self.assertIsNotNone(second.next_cursor)

        third = self.repository.list_events(
            EventQuery(limit=2, cursor=second.next_cursor)
        )
        self.assertEqual([event.event_id for event in third.items], ["e1"])
        self.assertIsNone(third.next_cursor)

        site_filtered = self.repository.list_events(
            EventQuery(site_ids=frozenset({"site-b"}), labels=frozenset({"person"}))
        )
        self.assertEqual(
            [event.event_id for event in site_filtered.items], ["e4", "e3"]
        )
        empty_filter = self.repository.list_events(
            EventQuery(labels=frozenset(), limit=10)
        )
        self.assertEqual(empty_filter.items, ())

        camera_filtered = self.repository.list_events(
            EventQuery(camera_ids=frozenset({"cam-1"}), limit=10)
        )
        self.assertEqual(
            [event.event_id for event in camera_filtered.items], ["e2", "e1"]
        )
        overlapping = self.repository.list_events(
            EventQuery(start_time=305.0, limit=10)
        )
        self.assertEqual(
            [event.event_id for event in overlapping.items],
            ["e5", "e4", "e3"],
        )
        ended_before = self.repository.list_events(EventQuery(end_time=305.0, limit=10))
        self.assertEqual(
            [event.event_id for event in ended_before.items],
            ["e3", "e2", "e1"],
        )
        ongoing = self.repository.list_events(EventQuery(start_time=411.0, limit=10))
        self.assertEqual([event.event_id for event in ongoing.items], ["e4"])
        no_overlap = self.repository.list_events(EventQuery(end_time=50.0, limit=10))
        self.assertEqual(no_overlap.items, ())

        updated = EventRecord("e1", "site-a", "cam-1", "vehicle", 100.0, 110.0)
        self.repository.save_event(updated)
        self.assertEqual(self.repository.get_event("e1"), updated)
        self.assertEqual(len(self.repository.list_events(EventQuery()).items), 5)

        self.assertTrue(self.repository.delete_event("e1"))
        self.assertFalse(self.repository.delete_event("e1"))
        self.assertIsNone(self.repository.get_event("e1"))

    def test_event_query_validation(self) -> None:
        with self.assertRaises(InvalidRepositoryQuery):
            self.repository.list_events(EventQuery(limit=0))
        with self.assertRaises(InvalidRepositoryQuery):
            self.repository.list_events(EventQuery(cursor="not-a-valid-cursor"))


class VectorStoreContractMixin:
    vector_store: VectorStore

    @staticmethod
    def _model(
        *,
        model_id: str = "embed",
        model_version: str = "1",
        dimensions: int = 3,
        preprocessing_version: str = "prep-1",
    ) -> ModelVersion:
        return ModelVersion(
            model_id=model_id,
            model_version=model_version,
            dimensions=dimensions,
            preprocessing_version=preprocessing_version,
        )

    @staticmethod
    def _record(
        event_id: str,
        modality: str,
        embedding: tuple[float, ...],
        *,
        model: ModelVersion,
        camera_id: str = "cam-a",
        site_id: str = "site-a",
        label: str = "person",
        event_time: float = 100.0,
        attributes: dict[str, object] | None = None,
    ) -> VectorRecord:
        return VectorRecord(
            event_id=event_id,
            site_id=site_id,
            camera_id=camera_id,
            modality=modality,
            model=model,
            embedding=embedding,
            event_time=event_time,
            label=label,
            attributes={} if attributes is None else attributes,
        )

    def test_vector_upsert_count_and_model_isolation(self) -> None:
        model_v1 = self._model()
        model_v2 = self._model(model_version="2", preprocessing_version="prep-2")
        first = self._record("e1", "thumbnail", (1.0, 0.0, 0.0), model=model_v1)
        second = self._record(
            "e2",
            "description",
            (0.0, 1.0, 0.0),
            model=model_v1,
            label="car",
        )
        other_model = self._record("e1", "thumbnail", (0.0, 1.0, 0.0), model=model_v2)
        self.vector_store.upsert([first, second])
        self.assertEqual(self.vector_store.count(), 2)
        self.assertEqual(self.vector_store.count(model=model_v1), 2)
        self.assertEqual(self.vector_store.count(modality="thumbnail"), 1)

        self.vector_store.upsert([other_model])
        self.assertEqual(self.vector_store.count(), 3)
        self.assertEqual(self.vector_store.count(model=model_v2), 1)

        updated = self._record(
            "e1",
            "thumbnail",
            (0.0, 0.0, 1.0),
            model=model_v1,
            label="vehicle",
            attributes={"zone": "gate"},
        )
        self.vector_store.upsert([updated])
        self.assertEqual(self.vector_store.count(), 3)

        result = self.vector_store.search(
            VectorQuery(
                embedding=(0.0, 0.0, 1.0),
                model=model_v1,
                modalities=frozenset({"thumbnail"}),
                limit=5,
            )
        )
        self.assertEqual(len(result.matches), 1)
        match = result.matches[0]
        self.assertEqual(match.event_id, "e1")
        self.assertEqual(match.modality, "thumbnail")
        self.assertEqual(match.model, model_v1)
        self.assertEqual(match.label, "vehicle")
        self.assertAlmostEqual(match.distance, 0.0, places=4)

    def test_vector_search_filters_and_acl(self) -> None:
        model_v1 = self._model()
        model_v2 = self._model(model_version="2", preprocessing_version="prep-2")
        authorized_thumb = self._record(
            "e-authorized-thumb",
            "thumbnail",
            (0.0, 0.0, 1.0),
            model=model_v1,
            label="person",
            event_time=100.0,
            attributes={"zone": "entry", "risk": 1},
        )
        unauthorized_thumb = self._record(
            "e-unauthorized-thumb",
            "thumbnail",
            (1.0, 0.0, 0.0),
            model=model_v1,
            camera_id="cam-b",
            site_id="site-b",
        )
        authorized_description = self._record(
            "e-authorized-description",
            "description",
            (0.9, 0.1, 0.0),
            model=model_v1,
            label="car",
            event_time=200.0,
            attributes={"zone": "exit"},
        )
        authorized_v2 = self._record(
            "e-authorized-v2",
            "thumbnail",
            (1.0, 0.0, 0.0),
            model=model_v2,
        )
        self.vector_store.upsert(
            [
                authorized_thumb,
                unauthorized_thumb,
                authorized_description,
                authorized_v2,
            ]
        )

        acl_result = self.vector_store.search(
            VectorQuery(
                embedding=(1.0, 0.0, 0.0),
                model=model_v1,
                modalities=frozenset({"thumbnail"}),
                filters=VectorFilter(camera_ids=frozenset({"cam-a"})),
                limit=10,
            )
        )
        self.assertEqual(
            [match.event_id for match in acl_result.matches],
            ["e-authorized-thumb"],
        )

        combined = self.vector_store.search(
            VectorQuery(
                embedding=(1.0, 0.0, 0.0),
                model=model_v1,
                modalities=frozenset({"thumbnail", "description"}),
                filters=VectorFilter(camera_ids=frozenset({"cam-a"})),
                limit=10,
            )
        )
        self.assertEqual(
            [match.event_id for match in combined.matches],
            ["e-authorized-description", "e-authorized-thumb"],
        )

        by_label = self.vector_store.search(
            VectorQuery(
                embedding=(1.0, 0.0, 0.0),
                model=model_v1,
                modalities=frozenset({"thumbnail", "description"}),
                filters=VectorFilter(labels=frozenset({"car"})),
                limit=10,
            )
        )
        self.assertEqual(
            [match.event_id for match in by_label.matches],
            ["e-authorized-description"],
        )

        by_attributes = self.vector_store.search(
            VectorQuery(
                embedding=(1.0, 0.0, 0.0),
                model=model_v1,
                modalities=frozenset({"thumbnail", "description"}),
                filters=VectorFilter(attributes={"zone": "entry", "risk": 1}),
                limit=10,
            )
        )
        self.assertEqual(
            [match.event_id for match in by_attributes.matches],
            ["e-authorized-thumb"],
        )
        missing_attribute = self.vector_store.search(
            VectorQuery(
                embedding=(1.0, 0.0, 0.0),
                model=model_v1,
                modalities=frozenset({"thumbnail", "description"}),
                filters=VectorFilter(attributes={"zone": "unknown"}),
                limit=10,
            )
        )
        self.assertEqual(missing_attribute.matches, ())

        by_time = self.vector_store.search(
            VectorQuery(
                embedding=(1.0, 0.0, 0.0),
                model=model_v1,
                modalities=frozenset({"thumbnail", "description"}),
                filters=VectorFilter(start_time=150.0),
                limit=10,
            )
        )
        self.assertEqual(
            [match.event_id for match in by_time.matches],
            ["e-authorized-description"],
        )
        before_time = self.vector_store.search(
            VectorQuery(
                embedding=(1.0, 0.0, 0.0),
                model=model_v1,
                modalities=frozenset({"thumbnail", "description"}),
                filters=VectorFilter(
                    camera_ids=frozenset({"cam-a"}),
                    end_time=150.0,
                ),
                limit=10,
            )
        )
        self.assertEqual(
            [match.event_id for match in before_time.matches],
            ["e-authorized-thumb"],
        )

        empty_scope = self.vector_store.search(
            VectorQuery(
                embedding=(1.0, 0.0, 0.0),
                model=model_v1,
                modalities=frozenset({"thumbnail", "description"}),
                filters=VectorFilter(site_ids=frozenset()),
                limit=10,
            )
        )
        self.assertEqual(empty_scope.matches, ())

    def test_vector_cursor_pagination_over_100_has_no_duplicates_or_gaps(self) -> None:
        model = self._model()
        records = [
            self._record(
                f"event-{index:03d}",
                "thumbnail",
                (
                    math.cos(index * 0.01),
                    math.sin(index * 0.01),
                    0.0,
                ),
                model=model,
            )
            for index in range(125)
        ]
        self.vector_store.upsert(records)
        seen: list[str] = []
        cursor: str | None = None
        pages = 0
        while True:
            page = self.vector_store.search(
                VectorQuery(
                    embedding=(1.0, 0.0, 0.0),
                    model=model,
                    modalities=frozenset({"thumbnail"}),
                    limit=17,
                    cursor=cursor,
                )
            )
            seen.extend(match.event_id for match in page.matches)
            cursor = page.next_cursor
            pages += 1
            if cursor is None:
                break
        self.assertEqual(pages, 8)
        self.assertEqual(seen, [f"event-{index:03d}" for index in range(125)])
        self.assertEqual(len(seen), len(set(seen)))

    def test_vector_cursor_pagination_has_no_duplicates(self) -> None:
        model = self._model()
        embeddings = [
            ("e1", (1.0, 0.0, 0.0)),
            ("e2", (0.5, 0.8660254, 0.0)),
            ("e3", (0.0, 1.0, 0.0)),
            ("e4", (-0.5, 0.8660254, 0.0)),
            ("e5", (-1.0, 0.0, 0.0)),
        ]
        self.vector_store.upsert(
            [
                self._record(event_id, "thumbnail", embedding, model=model)
                for event_id, embedding in embeddings
            ]
        )
        seen: list[str] = []
        cursor: str | None = None
        for _ in range(4):
            page = self.vector_store.search(
                VectorQuery(
                    embedding=(1.0, 0.0, 0.0),
                    model=model,
                    modalities=frozenset({"thumbnail"}),
                    limit=2,
                    cursor=cursor,
                )
            )
            seen.extend(match.event_id for match in page.matches)
            cursor = page.next_cursor
            if cursor is None:
                break
        self.assertEqual(seen, ["e1", "e2", "e3", "e4", "e5"])
        self.assertIsNone(cursor)

        all_matches = self.vector_store.search(
            VectorQuery(
                embedding=(1.0, 0.0, 0.0),
                model=model,
                modalities=frozenset({"thumbnail"}),
                limit=10,
            )
        )
        self.assertIsNone(all_matches.next_cursor)
        self.assertEqual(len(all_matches.matches), 5)

    def test_vector_delete_and_validation_errors(self) -> None:
        model_v1 = self._model()
        model_v2 = self._model(model_version="2", preprocessing_version="prep-2")
        self.vector_store.upsert(
            [
                self._record("e1", "thumbnail", (1.0, 0.0, 0.0), model=model_v1),
                self._record("e1", "description", (0.0, 1.0, 0.0), model=model_v1),
                self._record("e2", "thumbnail", (0.0, 0.0, 1.0), model=model_v1),
                self._record("e3", "thumbnail", (1.0, 0.0, 0.0), model=model_v2),
            ]
        )
        self.assertEqual(
            self.vector_store.delete(["e1"], modality="thumbnail", model=model_v1),
            1,
        )
        self.assertEqual(self.vector_store.count(), 3)
        self.assertEqual(self.vector_store.delete(["e1"], model=model_v1), 1)
        self.assertEqual(self.vector_store.delete(["missing"]), 0)
        self.assertEqual(self.vector_store.delete([]), 0)
        self.assertEqual(self.vector_store.delete(["e2", "e3"], model=model_v2), 1)
        self.assertEqual(self.vector_store.count(), 1)

        invalid_dimension = self._record(
            "e-invalid", "thumbnail", (1.0, 0.0), model=model_v1
        )
        valid_new = self._record("e-new", "thumbnail", (1.0, 0.0, 0.0), model=model_v1)
        with self.assertRaises(VectorStoreError):
            self.vector_store.upsert([valid_new, invalid_dimension])
        self.assertEqual(self.vector_store.count(), 1)
        self.assertEqual(
            self.vector_store.count(model=model_v1, modality="thumbnail"), 1
        )

        invalid_finite = self._record(
            "e-nan", "thumbnail", (float("nan"), 0.0, 0.0), model=model_v1
        )
        with self.assertRaises(VectorStoreError):
            self.vector_store.upsert([invalid_finite])
        self.assertEqual(self.vector_store.count(), 1)

        with self.assertRaises(VectorStoreError):
            self.vector_store.search(
                VectorQuery(
                    embedding=(1.0, 0.0),
                    model=model_v1,
                    modalities=frozenset({"thumbnail"}),
                )
            )
        with self.assertRaises(VectorStoreError):
            self.vector_store.search(
                VectorQuery(
                    embedding=(1.0, 0.0, 0.0),
                    model=model_v1,
                    modalities=frozenset({"thumbnail"}),
                    limit=0,
                )
            )
        with self.assertRaises(VectorStoreError):
            self.vector_store.search(
                VectorQuery(
                    embedding=(1.0, 0.0, 0.0),
                    model=model_v1,
                    modalities=frozenset(),
                )
            )
        with self.assertRaises(VectorStoreError):
            self.vector_store.search(
                VectorQuery(
                    embedding=(1.0, 0.0, 0.0),
                    model=model_v1,
                    modalities=frozenset({"thumbnail"}),
                    cursor="not-a-valid-cursor",
                )
            )

    def test_vector_filtered_pagination_and_version_isolation_parity(self) -> None:
        model_v1 = self._model()
        model_v2 = self._model(model_version="2", preprocessing_version="prep-2")
        expected: list[str] = []
        records: list[VectorRecord] = []
        for index in range(7):
            event_id = f"event-{index:02d}"
            for modality in ("description", "thumbnail"):
                records.append(
                    self._record(
                        event_id,
                        modality,
                        (1.0, 0.0, 0.0),
                        model=model_v1,
                        label="person",
                        event_time=100.0 + index,
                        attributes={"zone": "gate"},
                    )
                )
                expected.append(f"{event_id}:{modality}")

        decoys = [
            self._record(
                "event-00",
                "thumbnail",
                (1.0, 0.0, 0.0),
                model=model_v2,
                label="person",
                attributes={"zone": "gate"},
            ),
            self._record(
                "decoy-camera",
                "thumbnail",
                (1.0, 0.0, 0.0),
                model=model_v1,
                camera_id="cam-b",
                label="person",
                attributes={"zone": "gate"},
            ),
            self._record(
                "decoy-label",
                "thumbnail",
                (1.0, 0.0, 0.0),
                model=model_v1,
                label="car",
                attributes={"zone": "gate"},
            ),
            self._record(
                "decoy-attribute",
                "thumbnail",
                (1.0, 0.0, 0.0),
                model=model_v1,
                label="person",
                attributes={"zone": "exit"},
            ),
            self._record(
                "decoy-time",
                "thumbnail",
                (1.0, 0.0, 0.0),
                model=model_v1,
                label="person",
                event_time=500.0,
                attributes={"zone": "gate"},
            ),
        ]
        self.vector_store.upsert(records + decoys)

        query = VectorQuery(
            embedding=(1.0, 0.0, 0.0),
            model=model_v1,
            modalities=frozenset({"description", "thumbnail"}),
            filters=VectorFilter(
                site_ids=frozenset({"site-a"}),
                camera_ids=frozenset({"cam-a"}),
                labels=frozenset({"person"}),
                attributes={"zone": "gate"},
                start_time=99.0,
                end_time=110.0,
            ),
            limit=3,
        )
        seen: list[str] = []
        cursor: str | None = None
        pages = 0
        while True:
            page = self.vector_store.search(
                VectorQuery(
                    embedding=query.embedding,
                    model=query.model,
                    modalities=query.modalities,
                    filters=query.filters,
                    limit=query.limit,
                    cursor=cursor,
                )
            )
            for match in page.matches:
                self.assertEqual(match.model, model_v1)
                seen.append(f"{match.event_id}:{match.modality}")
            cursor = page.next_cursor
            pages += 1
            if cursor is None:
                break

        self.assertEqual(pages, 5)
        self.assertEqual(seen, expected)
        self.assertEqual(len(seen), len(set(seen)))

    def test_vector_query_error_and_closed_store_semantics_parity(self) -> None:
        model_v1 = self._model()
        valid = self._record("event-1", "thumbnail", (1.0, 0.0, 0.0), model=model_v1)
        self.vector_store.upsert([valid])
        self.assertEqual(self.vector_store.count(), 1)

        invalid_records = [
            self._record("event-bad-dim", "thumbnail", (1.0, 0.0), model=model_v1),
            self._record(
                "event-bad-nan",
                "thumbnail",
                (float("nan"), 0.0, 0.0),
                model=model_v1,
            ),
        ]
        for invalid in invalid_records:
            with self.subTest(invalid=invalid.event_id):
                with self.assertRaises(VectorStoreError):
                    self.vector_store.upsert([invalid])
                self.assertEqual(self.vector_store.count(), 1)

        invalid_queries = [
            VectorQuery(
                embedding=(1.0, 0.0),
                model=model_v1,
                modalities=frozenset({"thumbnail"}),
            ),
            VectorQuery(
                embedding=(1.0, 0.0, 0.0),
                model=model_v1,
                modalities=frozenset({"thumbnail"}),
                limit=0,
            ),
            VectorQuery(
                embedding=(1.0, 0.0, 0.0),
                model=model_v1,
                modalities=frozenset(),
            ),
            VectorQuery(
                embedding=(1.0, 0.0, 0.0),
                model=model_v1,
                modalities=frozenset({"thumbnail"}),
                cursor="malformed-cursor",
            ),
        ]
        for invalid_query in invalid_queries:
            with self.subTest(query=invalid_query):
                with self.assertRaises(VectorStoreError):
                    self.vector_store.search(invalid_query)
        self.assertEqual(self.vector_store.count(), 1)

        self.vector_store.close()
        if hasattr(self.vector_store, "closed"):
            self.assertTrue(self.vector_store.closed)
            self.vector_store.close()
            with self.assertRaises(VectorStoreClosedError):
                self.vector_store.upsert([valid])
            with self.assertRaises(VectorStoreClosedError):
                self.vector_store.delete(["event-1"])
            with self.assertRaises(VectorStoreClosedError):
                self.vector_store.search(
                    VectorQuery(
                        embedding=(1.0, 0.0, 0.0),
                        model=model_v1,
                        modalities=frozenset({"thumbnail"}),
                    )
                )
            with self.assertRaises(VectorStoreClosedError):
                self.vector_store.count()


class EventBusContractMixin:
    event_bus: EventBus

    def test_publish_subscribe_wildcards_and_sequence(self) -> None:
        exact: list[BusMessage] = []
        wildcard: list[BusMessage] = []
        other: list[BusMessage] = []
        subscriptions: list[EventBusSubscription] = [
            self.event_bus.subscribe("events.created", exact.append),
            self.event_bus.subscribe("events.*", wildcard.append),
            self.event_bus.subscribe("other.*", other.append),
        ]
        try:
            first = self.event_bus.publish("events.created", {"id": 1}, key="key-1")
            second = self.event_bus.publish("events.created", {"id": 2}, key="key-2")
            third = self.event_bus.publish("other.updated", {"id": 3})
            wait_until(
                self,
                lambda: len(exact) == 2 and len(wildcard) == 2 and len(other) == 1,
            )
            self.assertEqual([message.sequence for message in exact], [1, 2])
            self.assertLess(first.sequence, second.sequence)
            self.assertEqual(first.message_id, exact[0].message_id)
            self.assertTrue(first.message_id)
            self.assertEqual(first.topic, "events.created")
            self.assertEqual(dict(first.payload), {"id": 1})
            self.assertEqual(first.key, "key-1")
            self.assertEqual(
                [message.topic for message in wildcard],
                [
                    "events.created",
                    "events.created",
                ],
            )
            self.assertEqual([message.topic for message in other], ["other.updated"])
            self.assertEqual(third.sequence, 3)
        finally:
            for subscription in subscriptions:
                subscription.close()

    def test_unsubscribe_is_idempotent_and_stops_delivery(self) -> None:
        received: list[BusMessage] = []
        barrier: list[BusMessage] = []
        subscription = self.event_bus.subscribe("topic.*", received.append)
        subscription.close()
        subscription.close()
        barrier_subscription = self.event_bus.subscribe("topic.*", barrier.append)
        try:
            self.event_bus.publish("topic.one", {"n": 1})
            self.event_bus.publish("topic.two", {"n": 2})
            wait_until(self, lambda: len(barrier) == 2)
            self.assertEqual(received, [])
        finally:
            barrier_subscription.close()

    def test_closed_bus_rejects_publish_and_subscribe(self) -> None:
        self.event_bus.close()
        self.event_bus.close()
        with self.assertRaises(EventBusClosedError):
            self.event_bus.publish("topic.one", {"n": 1})
        with self.assertRaises(EventBusClosedError):
            self.event_bus.subscribe("topic.*", lambda message: None)


class MediaLocatorContractMixin:
    media_locator: MediaLocator

    @staticmethod
    def _location(
        media_id: str = "media-1",
        *,
        uri: str = "https://edge.test/media/1?token=abc",
        available: bool = True,
        unavailable_reason: str | None = None,
        expires_at: float | None = 1000.0,
        node_id: str | None = "node-1",
        kind: str = "clip",
    ) -> MediaLocation:
        return MediaLocation(
            media_id=media_id,
            event_id="event-1",
            camera_id="cam-a",
            kind=kind,
            node_id=node_id,
            uri=uri,
            available=available,
            unavailable_reason=unavailable_reason,
            expires_at=expires_at,
        )

    def test_put_get_and_issue_access_grant(self) -> None:
        location = self._location()
        self.media_locator.put(location)
        self.assertEqual(self.media_locator.get("media-1"), location)
        self.assertIsNone(self.media_locator.get("missing-media"))

        policy = AllowListPolicy({"alice"})
        grant = self.media_locator.issue_access(
            "media-1",
            "alice",
            policy,
            ttl_seconds=60,
            now=100.0,
        )
        self.assertEqual(grant.media_id, "media-1")
        self.assertEqual(grant.subject, "alice")
        self.assertEqual(grant.node_id, "node-1")
        self.assertEqual(grant.kind, "clip")
        self.assertEqual(grant.expires_at, 160.0)
        self.assertTrue(grant.url.startswith(location.uri))
        self.assertIn("subject=alice", grant.url)
        self.assertIn("expires=160", grant.url)

        plain_location = self._location(
            "media-2", uri="https://edge.test/media/2", node_id=None
        )
        self.media_locator.put(plain_location)
        plain_grant = self.media_locator.issue_access(
            "media-2", "alice", policy, ttl_seconds=30, now=10.0
        )
        self.assertTrue(plain_grant.url.startswith("https://edge.test/media/2?"))
        self.assertIn("subject=alice", plain_grant.url)
        self.assertIn("expires=40", plain_grant.url)

    def test_access_denied_and_not_found_errors(self) -> None:
        unavailable = self._location(available=False, unavailable_reason="deleted")
        self.media_locator.put(unavailable)
        policy = AllowListPolicy({"alice"})
        with self.assertRaises(MediaAccessDeniedError):
            self.media_locator.issue_access(
                "media-1", "mallory", policy, ttl_seconds=60, now=100.0
            )
        with self.assertRaises(MediaNotFoundError):
            self.media_locator.issue_access(
                "missing-media", "alice", policy, ttl_seconds=60, now=100.0
            )
        with self.assertRaises(MediaLocatorError):
            self.media_locator.issue_access(
                "media-1", "alice", policy, ttl_seconds=0, now=100.0
            )

    def test_availability_expiry_and_node_state(self) -> None:
        self.media_locator.put(
            self._location(available=False, unavailable_reason="deleted")
        )
        policy = AllowListPolicy({"alice"})
        with self.assertRaises(MediaUnavailableError) as context:
            self.media_locator.issue_access(
                "media-1", "alice", policy, ttl_seconds=60, now=100.0
            )
        self.assertEqual(context.exception.reason, "deleted")

        self.media_locator.update_availability("media-1", available=True, reason=None)
        grant = self.media_locator.issue_access(
            "media-1", "alice", policy, ttl_seconds=60, now=100.0
        )
        self.assertEqual(grant.expires_at, 160.0)

        self.media_locator.update_availability("media-1", available=False, reason=None)
        with self.assertRaises(MediaUnavailableError) as context:
            self.media_locator.issue_access(
                "media-1", "alice", policy, ttl_seconds=60, now=100.0
            )
        self.assertEqual(context.exception.reason, "unavailable")

        self.media_locator.update_availability("media-1", available=True, reason=None)
        self.media_locator.set_node_availability(
            "node-1", available=False, reason="offline"
        )
        with self.assertRaises(MediaUnavailableError) as context:
            self.media_locator.issue_access(
                "media-1", "alice", policy, ttl_seconds=60, now=100.0
            )
        self.assertEqual(context.exception.reason, "offline")

        self.media_locator.set_node_availability("node-1", available=False, reason=None)
        with self.assertRaises(MediaUnavailableError) as context:
            self.media_locator.issue_access(
                "media-1", "alice", policy, ttl_seconds=60, now=100.0
            )
        self.assertEqual(context.exception.reason, "node_unavailable")

        self.media_locator.set_node_availability("node-1", available=True, reason=None)
        self.media_locator.put(self._location("media-expiring", expires_at=100.0))
        with self.assertRaises(MediaUnavailableError) as context:
            self.media_locator.issue_access(
                "media-expiring", "alice", policy, ttl_seconds=60, now=100.0
            )
        self.assertEqual(context.exception.reason, "expired")
        before_expiry = self.media_locator.issue_access(
            "media-expiring", "alice", policy, ttl_seconds=60, now=99.0
        )
        self.assertEqual(before_expiry.expires_at, 159.0)


class NodeSchedulerContractMixin:
    scheduler: NodeScheduler

    @staticmethod
    def _candidate(
        node_id: str,
        *,
        site_id: str | None = "site-a",
        capabilities: frozenset[str] = frozenset({"gpu"}),
        capacity: NodeCapacity | None = None,
        usage: NodeUsage | None = None,
        healthy: bool = True,
        cordoned: bool = False,
        draining: bool = False,
    ) -> NodeCandidate:
        return NodeCandidate(
            node_id=node_id,
            site_id=site_id,
            capabilities=capabilities,
            capacity=capacity
            or NodeCapacity(
                max_cameras=10,
                max_event_rate=100.0,
                max_embedding_rate=50.0,
                max_storage_bytes=1000,
                max_accelerator_slots=2,
                reserved_ratio=0.3,
            ),
            usage=usage or NodeUsage(),
            healthy=healthy,
            cordoned=cordoned,
            draining=draining,
        )

    @staticmethod
    def _demand(
        *,
        site_id: str = "site-a",
        required_capabilities: frozenset[str] = frozenset({"gpu"}),
        camera_slots: int = 1,
        event_rate: float = 1.0,
        embedding_rate: float = 1.0,
        storage_bytes: int = 10,
        accelerator_slots: int = 0,
    ) -> CameraDemand:
        return CameraDemand(
            camera_id="camera-1",
            site_id=site_id,
            required_capabilities=required_capabilities,
            camera_slots=camera_slots,
            event_rate=event_rate,
            embedding_rate=embedding_rate,
            storage_bytes=storage_bytes,
            accelerator_slots=accelerator_slots,
        )

    def test_no_candidates_and_no_eligible_nodes(self) -> None:
        demand = self._demand()
        self.assertEqual(
            self.scheduler.select_node(demand, []),
            PlacementDecision(False, None, PlacementReason.NO_CANDIDATES),
        )
        ineligible_candidates = [
            self._candidate("wrong-site", site_id="site-b"),
            self._candidate("missing-capability", capabilities=frozenset()),
            self._candidate("unhealthy", healthy=False),
            self._candidate("cordoned", cordoned=True),
            self._candidate("draining", draining=True),
        ]
        for candidate in ineligible_candidates:
            with self.subTest(candidate=candidate.node_id):
                decision = self.scheduler.select_node(demand, [candidate])
                self.assertFalse(decision.accepted)
                self.assertIsNone(decision.node_id)
                self.assertEqual(decision.reason, PlacementReason.NO_ELIGIBLE_NODE)

    def test_capacity_reservation_and_dimensions(self) -> None:
        demand = self._demand(camera_slots=2)
        over_cameras = self._candidate("over-cameras", usage=NodeUsage(cameras=6))
        decision = self.scheduler.select_node(demand, [over_cameras])
        self.assertFalse(decision.accepted)
        self.assertEqual(decision.reason, PlacementReason.CAPACITY_EXCEEDED)

        boundary = self._candidate("boundary", usage=NodeUsage(cameras=5))
        decision = self.scheduler.select_node(demand, [boundary])
        self.assertEqual(
            decision,
            PlacementDecision(True, "boundary", PlacementReason.ACCEPTED),
        )

        overloaded_dimensions = [
            self._candidate(
                "over-event",
                usage=NodeUsage(cameras=1, event_rate=69.0),
            ),
            self._candidate(
                "over-embedding",
                usage=NodeUsage(cameras=1, embedding_rate=34.0),
            ),
            self._candidate(
                "over-storage",
                usage=NodeUsage(cameras=1, storage_bytes=699),
            ),
            self._candidate(
                "over-accelerator",
                usage=NodeUsage(cameras=1, accelerator_slots=1),
                capacity=NodeCapacity(
                    max_cameras=10,
                    max_event_rate=100.0,
                    max_embedding_rate=50.0,
                    max_storage_bytes=1000,
                    max_accelerator_slots=2,
                    reserved_ratio=0.3,
                ),
            ),
        ]
        dimension_demand = self._demand(
            camera_slots=1,
            event_rate=2.0,
            embedding_rate=2.0,
            storage_bytes=2,
            accelerator_slots=1,
        )
        for candidate in overloaded_dimensions:
            with self.subTest(candidate=candidate.node_id):
                decision = self.scheduler.select_node(dimension_demand, [candidate])
                self.assertFalse(decision.accepted)
                self.assertEqual(decision.reason, PlacementReason.CAPACITY_EXCEEDED)

        no_reservation = self._candidate(
            "no-reservation",
            usage=NodeUsage(cameras=1),
            capacity=NodeCapacity(
                max_cameras=2,
                max_event_rate=100.0,
                max_embedding_rate=50.0,
                max_storage_bytes=1000,
                reserved_ratio=0.0,
            ),
        )
        decision = self.scheduler.select_node(
            self._demand(camera_slots=1), [no_reservation]
        )
        self.assertTrue(decision.accepted)
        self.assertEqual(decision.node_id, "no-reservation")

    def test_deterministic_selection_and_fallback(self) -> None:
        demand = self._demand()
        node_b = self._candidate("node-b", usage=NodeUsage(cameras=1))
        node_a = self._candidate("node-a", usage=NodeUsage(cameras=1))
        first = self.scheduler.select_node(demand, [node_b, node_a])
        second = self.scheduler.select_node(demand, [node_a, node_b])
        self.assertTrue(first.accepted)
        self.assertEqual(first.node_id, "node-a")
        self.assertEqual(first, second)

        overloaded_a = self._candidate("node-a", usage=NodeUsage(cameras=7))
        decision = self.scheduler.select_node(demand, [overloaded_a, node_b])
        self.assertTrue(decision.accepted)
        self.assertEqual(decision.node_id, "node-b")


class PolicyResolverContractMixin:
    policy_resolver: PolicyResolver

    def test_semantic_search_inheritance(self) -> None:
        for global_value in (False, True):
            for site_value in (None, True, False):
                for camera_value in (None, True, False):
                    with self.subTest(
                        global_value=global_value,
                        site_value=site_value,
                        camera_value=camera_value,
                    ):
                        if not global_value:
                            expected, source = False, "global"
                        elif camera_value is not None:
                            expected, source = camera_value, "camera"
                        elif site_value is not None:
                            expected, source = site_value, "site"
                        else:
                            expected, source = True, "global"
                        resolved = self.policy_resolver.resolve_semantic_search_enabled(
                            global_enabled=global_value,
                            site_enabled=site_value,
                            camera_enabled=camera_value,
                        )
                        self.assertEqual(resolved, ResolvedPolicy(expected, source))

    def test_retention_inheritance_and_validation(self) -> None:
        self.assertEqual(
            self.policy_resolver.resolve_retention_days(
                default_days=90,
                global_days=None,
                site_days=None,
                camera_days=None,
            ),
            ResolvedPolicy(90, "default"),
        )
        self.assertEqual(
            self.policy_resolver.resolve_retention_days(
                default_days=90,
                global_days=180,
                site_days=None,
                camera_days=None,
            ),
            ResolvedPolicy(180, "global"),
        )
        self.assertEqual(
            self.policy_resolver.resolve_retention_days(
                default_days=90,
                global_days=180,
                site_days=30,
                camera_days=None,
            ),
            ResolvedPolicy(30, "site"),
        )
        self.assertEqual(
            self.policy_resolver.resolve_retention_days(
                default_days=90,
                global_days=180,
                site_days=30,
                camera_days=7,
            ),
            ResolvedPolicy(7, "camera"),
        )
        invalid_cases = [
            (0, None, None, None),
            (90, 0, None, None),
            (90, None, 0, None),
            (90, None, None, 0),
            (90, None, None, -1),
        ]
        for values in invalid_cases:
            with self.subTest(values=values):
                with self.assertRaises(PolicyError):
                    self.policy_resolver.resolve_retention_days(
                        default_days=values[0],
                        global_days=values[1],
                        site_days=values[2],
                        camera_days=values[3],
                    )

    def test_capacity_budget_deep_merge_and_source(self) -> None:
        default_budget = {
            "limits": {"cameras": 10, "events": 100},
            "flags": {"audit": True},
            "nodes": ["default"],
        }
        global_budget = {"limits": {"events": 200}, "global": 1}
        site_budget = {"limits": {"cameras": 20}}
        camera_budget = {"limits": {"storage": 5}, "nodes": ["camera"]}
        original_inputs = copy.deepcopy(
            (default_budget, global_budget, site_budget, camera_budget)
        )
        resolved = self.policy_resolver.resolve_capacity_budget(
            default_budget=default_budget,
            global_budget=global_budget,
            site_budget=site_budget,
            camera_budget=camera_budget,
        )
        self.assertEqual(resolved.source, "camera")
        self.assertEqual(
            resolved.value,
            {
                "limits": {
                    "cameras": 20,
                    "events": 200,
                    "storage": 5,
                },
                "flags": {"audit": True},
                "nodes": ["camera"],
                "global": 1,
            },
        )
        self.assertEqual(
            (default_budget, global_budget, site_budget, camera_budget),
            original_inputs,
        )
        self.assertEqual(
            self.policy_resolver.resolve_capacity_budget(
                default_budget=default_budget,
                global_budget=None,
                site_budget=None,
                camera_budget=None,
            ),
            ResolvedPolicy(copy.deepcopy(default_budget), "default"),
        )
        self.assertEqual(
            self.policy_resolver.resolve_capacity_budget(
                default_budget=default_budget,
                global_budget=global_budget,
                site_budget=None,
                camera_budget=None,
            ).source,
            "global",
        )
        self.assertEqual(
            self.policy_resolver.resolve_capacity_budget(
                default_budget=default_budget,
                global_budget=global_budget,
                site_budget=site_budget,
                camera_budget=None,
            ).source,
            "site",
        )
