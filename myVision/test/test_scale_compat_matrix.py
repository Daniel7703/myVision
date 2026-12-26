"""Shared compatibility matrix for single-node and cluster adapters."""

from __future__ import annotations

import unittest
from typing import Any

from myVision.scale.compat import (
    COMPATIBILITY_MATRIX,
    AdapterMode,
    AdapterStatus,
    CompatibilityArea,
    matrix_entry,
)
from myVision.scale.config_query import InMemoryConfigQueryAdapter
from myVision.scale.memory import (
    InMemoryMediaLocator,
    InMemoryMetadataRepository,
    InMemoryVectorStore,
)
from myVision.scale.vector_store import ClusterVectorStore, SqliteVectorStore
from myVision.test.scale_compat_matrix import (
    CONFIG_SITE_FIXTURES,
    AdapterBundle,
    exercise_config_query,
    exercise_event_query,
    exercise_media_location,
    exercise_vector_query,
)


class PendingClusterAdapter:
    """Stub proving that pending cluster matrix items are not implemented."""

    def config_query(self) -> dict[str, Any]:
        raise NotImplementedError("cluster config-query adapter is not implemented")

    def event_query(self) -> None:
        raise NotImplementedError("cluster event-query adapter is not implemented")

    def media_location(self) -> None:
        raise NotImplementedError("cluster media-location adapter is not implemented")


class TestScaleCompatibilityMatrix(unittest.TestCase):
    def setUp(self) -> None:
        self.single_node = AdapterBundle(
            name="single-node-in-memory",
            config_query=InMemoryConfigQueryAdapter(
                deployment_mode="all-in-one",
                sites=CONFIG_SITE_FIXTURES["sites"],
                edge_nodes=CONFIG_SITE_FIXTURES["edge_nodes"],
                cameras=CONFIG_SITE_FIXTURES["cameras"],
            ),
            metadata_repository=InMemoryMetadataRepository(),
            media_locator=InMemoryMediaLocator(),
            vector_store=InMemoryVectorStore(),
        )

    def tearDown(self) -> None:
        self.single_node.close()

    def test_single_node_config_query(self) -> None:
        exercise_config_query(self, self.single_node.config_query)

    def test_single_node_event_query(self) -> None:
        exercise_event_query(self, self.single_node.metadata_repository)

    def test_single_node_media_location(self) -> None:
        exercise_media_location(self, self.single_node.media_locator)

    def test_single_node_vector_query(self) -> None:
        exercise_vector_query(self, self.single_node.vector_store)

    def test_cluster_vector_query(self) -> None:
        store = ClusterVectorStore(SqliteVectorStore())
        self.addCleanup(store.close)
        exercise_vector_query(self, store)

    def test_matrix_marks_cluster_adapters_pending(self) -> None:
        pending = PendingClusterAdapter()
        calls = {
            CompatibilityArea.CONFIG_QUERY: pending.config_query,
            CompatibilityArea.EVENT_QUERY: pending.event_query,
            CompatibilityArea.MEDIA_LOCATION: pending.media_location,
        }
        for area in (
            CompatibilityArea.CONFIG_QUERY,
            CompatibilityArea.EVENT_QUERY,
            CompatibilityArea.MEDIA_LOCATION,
        ):
            entry = matrix_entry(area, AdapterMode.CLUSTER)
            self.assertEqual(entry.status, AdapterStatus.NOT_IMPLEMENTED)
            self.assertTrue(entry.notes)
            with self.subTest(area=area):
                with self.assertRaises(NotImplementedError):
                    calls[area]()
        self.assertEqual(len(COMPATIBILITY_MATRIX), 8)

    def test_matrix_marks_cluster_vector_query_implemented(self) -> None:
        entry = matrix_entry(CompatibilityArea.VECTOR_QUERY, AdapterMode.CLUSTER)
        self.assertEqual(entry.status, AdapterStatus.IMPLEMENTED)
        self.assertTrue(entry.notes)

    def test_matrix_marks_single_node_adapters_implemented(self) -> None:
        for area in CompatibilityArea:
            entry = matrix_entry(area, AdapterMode.SINGLE_NODE)
            self.assertEqual(entry.status, AdapterStatus.IMPLEMENTED)
            self.assertTrue(entry.notes)
        self.assertEqual(len(COMPATIBILITY_MATRIX), 8)


if __name__ == "__main__":
    unittest.main()
