"""Tests for partition-aware vector retention and explicit cleanup."""

from __future__ import annotations

import unittest
from datetime import UTC, datetime
from types import SimpleNamespace

from myVision.scale.memory import InMemoryVectorStore
from myVision.scale.vector import ModelVersion, VectorQuery, VectorRecord
from myVision.scale.vector_retention import (
    InvalidVectorRetentionError,
    VectorRetentionManager,
    VectorRetentionTarget,
    partition_cutoff,
    resolve_retention_targets,
    time_partition_bounds,
)
from myVision.scale.vector_store import InvalidVectorStoreError, SqliteVectorStore

MODEL = ModelVersion("embed", "1", 3, "prep-1")
OTHER_MODEL = ModelVersion("embed", "2", 3, "prep-1")


def _epoch(year: int, month: int, day: int, hour: int = 0) -> float:
    return datetime(year, month, day, hour, tzinfo=UTC).timestamp()


def _record(
    event_id: str,
    event_time: float,
    *,
    camera: str = "front",
    site: str = "site-a",
    modality: str = "thumbnail",
    model: ModelVersion = MODEL,
) -> VectorRecord:
    return VectorRecord(
        event_id=event_id,
        site_id=site,
        camera_id=camera,
        modality=modality,
        model=model,
        embedding=(1.0, 0.0, 0.0),
        event_time=event_time,
        label="person",
        attributes={},
    )


def _all_event_ids(store: InMemoryVectorStore | SqliteVectorStore) -> set[str]:
    result = store.search(
        VectorQuery(
            embedding=(1.0, 0.0, 0.0),
            model=MODEL,
            modalities=frozenset({"thumbnail"}),
            limit=100,
        )
    )
    return {match.event_id for match in result.matches}


class TestVectorRetentionStores(unittest.TestCase):
    def _stores(self) -> list[InMemoryVectorStore | SqliteVectorStore]:
        sqlite_store = SqliteVectorStore(":memory:")
        self.addCleanup(sqlite_store.close)
        return [InMemoryVectorStore(), sqlite_store]

    def test_partition_listing_partition_delete_and_expired_delete(self) -> None:
        first_time = _epoch(2026, 1, 7, 10)
        second_time = _epoch(2026, 1, 8, 10)
        for store in self._stores():
            with self.subTest(store=type(store).__name__):
                store.upsert(
                    [
                        _record("old-1", first_time),
                        _record("old-2", first_time, camera="back"),
                        _record("new", second_time),
                        _record("new-other-model", second_time, model=OTHER_MODEL),
                    ]
                )
                self.assertEqual(
                    store.list_time_partitions(model=MODEL),
                    ("2026-01-07", "2026-01-08"),
                )
                self.assertEqual(
                    store.list_time_partitions(model=OTHER_MODEL),
                    ("2026-01-08",),
                )
                self.assertEqual(
                    store.delete_time_partitions(("2026-01-08",), model=OTHER_MODEL),
                    1,
                )
                self.assertEqual(
                    store.delete_expired_before(
                        first_time + 1, camera_id="front", model=MODEL
                    ),
                    1,
                )
                self.assertEqual(
                    store.delete_time_partitions(("2026-01-07",), model=MODEL),
                    1,
                )
                self.assertEqual(store.count(model=MODEL), 1)
                self.assertEqual(store.count(model=OTHER_MODEL), 0)
                with self.assertRaises(InvalidVectorStoreError):
                    store.delete_vectors()
                with self.assertRaises(InvalidVectorStoreError):
                    store.delete_expired_before(float("nan"))
                with self.assertRaises(InvalidVectorStoreError):
                    store.delete_expired_before(True)  # type: ignore[arg-type]
                with self.assertRaises(InvalidVectorStoreError):
                    store.delete_time_partitions(("",))


class TestVectorRetentionCleanup(unittest.TestCase):
    def setUp(self) -> None:
        self.now = _epoch(2026, 1, 10, 12)
        self.sqlite_store = SqliteVectorStore(":memory:")
        self.addCleanup(self.sqlite_store.close)

    def _stores(self) -> list[InMemoryVectorStore | SqliteVectorStore]:
        return [InMemoryVectorStore(), self.sqlite_store]

    def test_expired_partition_release_and_retained_data_untouched(self) -> None:
        for store in self._stores():
            with self.subTest(store=type(store).__name__):
                store.upsert(
                    [
                        _record("released", _epoch(2026, 1, 7, 10)),
                        _record("partial-expired", _epoch(2026, 1, 9, 10)),
                        _record("partial-retained", _epoch(2026, 1, 9, 14)),
                        _record("recent", _epoch(2026, 1, 10, 10)),
                    ]
                )
                manager = VectorRetentionManager(
                    store,
                    targets=(VectorRetentionTarget("front", "site-a", 1),),
                    model=MODEL,
                )

                result = manager.cleanup_expired(now=self.now)

                self.assertEqual(result.kind, "expired")
                self.assertEqual(result.deleted_vectors, 2)
                self.assertEqual(result.partitions_checked, 2)
                self.assertEqual(result.released_partitions, ("2026-01-07",))
                self.assertEqual(result.partial_partitions, ("2026-01-09",))
                self.assertFalse(result.has_more)
                self.assertEqual(
                    _all_event_ids(store),
                    {"partial-retained", "recent"},
                )
                self.assertEqual(
                    store.list_time_partitions(model=MODEL),
                    ("2026-01-09", "2026-01-10"),
                )
                payload = result.to_dict()
                self.assertEqual(payload["kind"], "expired")
                self.assertEqual(payload["targets"][0]["camera_id"], "front")
                self.assertEqual(payload["model"]["model_version"], "1")

    def test_cleanup_runs_when_semantic_search_is_disabled(self) -> None:
        config = SimpleNamespace(
            semantic_search=SimpleNamespace(enabled=False),
            retention_policy=SimpleNamespace(resolved_days=lambda: 1),
            sites={},
            cameras={
                "front": SimpleNamespace(
                    site=None,
                    semantic_search=SimpleNamespace(enabled=False),
                    retention_policy=None,
                ),
                "back": SimpleNamespace(
                    site=None,
                    semantic_search=SimpleNamespace(enabled=True),
                    retention_policy=None,
                ),
            },
        )
        targets = resolve_retention_targets(config)
        self.assertEqual(
            targets,
            (
                VectorRetentionTarget("back", "default", 1),
                VectorRetentionTarget("front", "default", 1),
            ),
        )
        for store in self._stores():
            with self.subTest(store=type(store).__name__):
                store.upsert(
                    [
                        _record("expired-front", _epoch(2026, 1, 8, 10)),
                        _record(
                            "expired-back",
                            _epoch(2026, 1, 8, 10),
                            camera="back",
                            site="default",
                        ),
                        _record("retained-front", _epoch(2026, 1, 10, 8)),
                    ]
                )
                manager = VectorRetentionManager(store, config=config, model=MODEL)

                result = manager.cleanup_expired(now=self.now)

                self.assertEqual(result.deleted_vectors, 2)
                self.assertEqual(result.targets, targets)
                self.assertEqual(_all_event_ids(store), {"retained-front"})

    def test_per_camera_retention_boundaries_and_partial_deletion(self) -> None:
        targets = (
            VectorRetentionTarget("front", "site-a", 1),
            VectorRetentionTarget("back", "site-b", 3),
        )
        store = InMemoryVectorStore()
        store.upsert(
            [
                _record("front-old", _epoch(2026, 1, 6, 10)),
                _record(
                    "back-old",
                    _epoch(2026, 1, 6, 10),
                    camera="back",
                    site="site-b",
                ),
                _record("front-expired", _epoch(2026, 1, 8, 10)),
                _record(
                    "back-retained",
                    _epoch(2026, 1, 8, 10),
                    camera="back",
                    site="site-b",
                ),
                _record(
                    "back-boundary",
                    _epoch(2026, 1, 7, 13),
                    camera="back",
                    site="site-b",
                ),
                _record("front-partial", _epoch(2026, 1, 7, 10)),
                _record(
                    "back-partial",
                    _epoch(2026, 1, 7, 10),
                    camera="back",
                    site="site-b",
                ),
            ]
        )
        manager = VectorRetentionManager(store, targets=targets, model=MODEL)

        result = manager.cleanup_expired(now=self.now)

        self.assertEqual(result.released_partitions, ("2026-01-06",))
        self.assertEqual(result.partial_partitions, ("2026-01-07", "2026-01-08"))
        self.assertEqual(result.deleted_vectors, 5)
        self.assertEqual(
            _all_event_ids(store),
            {"back-retained", "back-boundary"},
        )

    def test_max_partitions_processes_oldest_shards_incrementally(self) -> None:
        store = InMemoryVectorStore()
        store.upsert(
            [
                _record("p4", _epoch(2026, 1, 4, 10)),
                _record("p5", _epoch(2026, 1, 5, 10)),
                _record("p6", _epoch(2026, 1, 6, 10)),
            ]
        )
        manager = VectorRetentionManager(
            store,
            targets=(VectorRetentionTarget("front", "site-a", 1),),
            model=MODEL,
        )

        first = manager.cleanup_expired(now=self.now, max_partitions=2)
        self.assertEqual(first.released_partitions, ("2026-01-04", "2026-01-05"))
        self.assertEqual(first.remaining_partitions, 1)
        self.assertTrue(first.has_more)
        self.assertEqual(_all_event_ids(store), {"p6"})

        second = manager.cleanup_expired(now=self.now, max_partitions=2)
        self.assertEqual(second.released_partitions, ("2026-01-06",))
        self.assertEqual(second.remaining_partitions, 0)
        self.assertFalse(second.has_more)
        self.assertEqual(_all_event_ids(store), set())

    def test_explicit_cleanup_ignores_retention_and_semantic_switch(self) -> None:
        store = InMemoryVectorStore()
        store.upsert(
            [
                _record("recent-a", _epoch(2026, 1, 10, 10)),
                _record("recent-b", _epoch(2026, 1, 10, 10)),
                _record(
                    "recent-other-model",
                    _epoch(2026, 1, 10, 10),
                    model=OTHER_MODEL,
                ),
            ]
        )
        disabled_config = SimpleNamespace(
            semantic_search=SimpleNamespace(enabled=False),
            cameras={},
        )
        manager = VectorRetentionManager(store, config=disabled_config)

        by_event = manager.cleanup_explicit(event_ids=["recent-a"], now=self.now)
        self.assertEqual(by_event.kind, "explicit")
        self.assertEqual(by_event.deleted_vectors, 1)
        self.assertEqual(store.count(model=MODEL), 1)

        by_model = manager.cleanup_explicit(model=OTHER_MODEL, camera_id="front")
        self.assertEqual(by_model.deleted_vectors, 1)
        self.assertEqual(store.count(model=OTHER_MODEL), 0)

        by_partition = manager.cleanup_explicit(partitions=("2026-01-10",), model=MODEL)
        self.assertEqual(by_partition.released_partitions, ("2026-01-10",))
        self.assertEqual(by_partition.deleted_vectors, 1)
        self.assertEqual(store.count(model=MODEL), 0)

    def test_configuration_resolution_and_validation_errors(self) -> None:
        config = SimpleNamespace(
            retention_policy=SimpleNamespace(resolved_days=lambda: 60),
            sites={
                "site-a": SimpleNamespace(
                    retention_policy=SimpleNamespace(resolved_days=lambda: 30),
                    semantic_search=SimpleNamespace(enabled=None),
                )
            },
            cameras={
                "cam-default": SimpleNamespace(site=None, retention_policy=None),
                "cam-site": SimpleNamespace(
                    site="site-a",
                    retention_policy=SimpleNamespace(resolved_days=lambda: 180),
                ),
            },
        )
        self.assertEqual(
            resolve_retention_targets(config),
            (
                VectorRetentionTarget("cam-default", "default", 60),
                VectorRetentionTarget("cam-site", "site-a", 180),
            ),
        )
        self.assertEqual(resolve_retention_targets(SimpleNamespace()), ())
        start, end = time_partition_bounds("2026-01-07")
        self.assertEqual(start, _epoch(2026, 1, 7))
        self.assertEqual(end, _epoch(2026, 1, 8))
        self.assertEqual(partition_cutoff(self.now, 2), self.now - 2 * 86400)
        with self.assertRaises(InvalidVectorRetentionError):
            time_partition_bounds("2026-1-7")
        with self.assertRaises(InvalidVectorRetentionError):
            time_partition_bounds("not-a-date")
        with self.assertRaises(InvalidVectorRetentionError):
            partition_cutoff(self.now, 0)

        store = InMemoryVectorStore()
        with self.assertRaises(InvalidVectorRetentionError):
            VectorRetentionManager(SimpleNamespace())  # type: ignore[arg-type]
        with self.assertRaises(InvalidVectorRetentionError):
            VectorRetentionManager(
                store,
                config=config,
                targets=(VectorRetentionTarget("front", "default", 1),),
            )
        with self.assertRaises(InvalidVectorRetentionError):
            VectorRetentionManager(
                store,
                targets=(
                    VectorRetentionTarget("front", "default", 1),
                    VectorRetentionTarget("front", "default", 2),
                ),
            )
        manager = VectorRetentionManager(
            store, targets=(VectorRetentionTarget("front", "default", 1),)
        )
        with self.assertRaises(InvalidVectorRetentionError):
            manager.cleanup_expired(now=self.now, max_partitions=0)
        with self.assertRaises(InvalidVectorRetentionError):
            manager.cleanup_expired(now=float("inf"))
        with self.assertRaises(InvalidVectorRetentionError):
            manager.cleanup_explicit()
        with self.assertRaises(InvalidVectorRetentionError):
            manager.cleanup_explicit(partitions=("bad",))


if __name__ == "__main__":
    unittest.main()
