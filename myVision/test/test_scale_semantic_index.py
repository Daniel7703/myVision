"""Tests for semantic search switches and index lifecycle state machine."""

import sys
import unittest
from concurrent.futures import Future
from types import SimpleNamespace
from unittest.mock import MagicMock

_MOCK_MODULES = [
    "tflite_runtime",
    "tflite_runtime.interpreter",
    "ai_edge_litert",
    "ai_edge_litert.interpreter",
]
for _mod in _MOCK_MODULES:
    if _mod not in sys.modules:
        sys.modules[_mod] = MagicMock()

from myVision.data_processing.post.semantic_trigger import (  # noqa: E402
    SemanticTriggerProcessor,
)
from myVision.data_processing.types import PostProcessDataEnum  # noqa: E402
from myVision.embeddings.maintainer import EmbeddingMaintainer  # noqa: E402
from myVision.scale.semantic_index import (  # noqa: E402
    InvalidSemanticIndexStateError,
    SemanticIndexError,
    SemanticIndexScopeRegistry,
    SemanticIndexState,
    SemanticIndexStatus,
    SemanticIndexTransitionError,
    SemanticSearchDisabledError,
    SemanticSearchIndexStateMachine,
    aggregate_semantic_index_status,
)


def _scoped_config() -> SimpleNamespace:
    return SimpleNamespace(
        semantic_search=SimpleNamespace(enabled=True),
        sites={
            "site-off": SimpleNamespace(semantic_search=SimpleNamespace(enabled=False)),
            "site-on": SimpleNamespace(semantic_search=SimpleNamespace(enabled=True)),
        },
        cameras={
            "cam-site-off": SimpleNamespace(
                site="site-off",
                semantic_search=SimpleNamespace(enabled=None),
            ),
            "cam-site-on": SimpleNamespace(
                site="site-on",
                semantic_search=SimpleNamespace(enabled=None),
            ),
            "cam-explicit-off": SimpleNamespace(
                site="site-on",
                semantic_search=SimpleNamespace(enabled=False),
            ),
            "cam-explicit-on": SimpleNamespace(
                site="site-off",
                semantic_search=SimpleNamespace(enabled=True),
            ),
        },
    )


class TestSemanticIndexStatus(unittest.TestCase):
    def test_default_disabled_status_blocks_queries(self) -> None:
        machine = SemanticSearchIndexStateMachine()
        status = machine.status()

        self.assertEqual(status.state, SemanticIndexState.DISABLED)
        self.assertEqual(machine.state, SemanticIndexState.DISABLED)
        self.assertFalse(status.queryable)
        self.assertFalse(status.incomplete)
        self.assertEqual(status.backfill_progress, 0.0)
        self.assertIsNotNone(status.warning)
        self.assertIn("disabled", status.warning or "")

        with self.assertRaises(SemanticSearchDisabledError):
            machine.ensure_queryable()
        with self.assertRaises(SemanticSearchDisabledError):
            machine.query_metadata()

    def test_status_validation_rejects_invalid_values(self) -> None:
        with self.assertRaises(InvalidSemanticIndexStateError):
            SemanticIndexStatus(state="disabled")  # type: ignore[arg-type]
        with self.assertRaises(SemanticIndexError):
            SemanticIndexStatus(coverage_start=20, coverage_end=10)
        with self.assertRaises(SemanticIndexError):
            SemanticIndexStatus(backfill_completed=5, backfill_total=2)
        with self.assertRaises(SemanticIndexError):
            SemanticIndexStatus(backfill_completed=True)
        with self.assertRaises(SemanticIndexError):
            SemanticIndexStatus(lag_seconds=float("nan"))
        with self.assertRaises(SemanticIndexError):
            SemanticIndexStatus(
                state=SemanticIndexState.DEGRADED,
                degraded_reason=None,
            )
        with self.assertRaises(SemanticIndexError):
            SemanticIndexStatus(
                state=SemanticIndexState.DEGRADED,
                degraded_reason="  ",
            )
        with self.assertRaises(InvalidSemanticIndexStateError):
            SemanticSearchIndexStateMachine(object())  # type: ignore[arg-type]


class TestSemanticIndexTransitions(unittest.TestCase):
    def test_full_lifecycle_transitions_and_metadata(self) -> None:
        machine = SemanticSearchIndexStateMachine()
        self.assertFalse(machine.is_transition_allowed(SemanticIndexState.DEGRADED))
        with self.assertRaises(SemanticIndexTransitionError):
            machine.update_backfill(1)
        with self.assertRaises(SemanticIndexTransitionError):
            machine.mark_degraded("store unavailable")

        backfilling = machine.start_backfill(
            10,
            completed_units=2,
            coverage_start=100.0,
            coverage_end=200.0,
            lag_seconds=5.0,
        )
        self.assertEqual(backfilling.state, SemanticIndexState.BACKFILLING)
        self.assertTrue(backfilling.queryable)
        self.assertTrue(backfilling.incomplete)
        self.assertAlmostEqual(backfilling.backfill_progress, 0.2)
        self.assertIn("incomplete", backfilling.warning or "")
        self.assertEqual(machine.ensure_queryable(), backfilling)

        updated = machine.update_backfill(
            5,
            total_units=12,
            coverage_end=250.0,
            lag_seconds=3.0,
        )
        self.assertEqual(updated.backfill_completed, 5)
        self.assertEqual(updated.backfill_total, 12)
        self.assertEqual(updated.coverage_start, 100.0)
        self.assertEqual(updated.coverage_end, 250.0)
        self.assertEqual(updated.lag_seconds, 3.0)
        self.assertAlmostEqual(updated.backfill_progress, 5 / 12)

        degraded = machine.mark_degraded("vector store unavailable", lag_seconds=12.0)
        self.assertEqual(degraded.state, SemanticIndexState.DEGRADED)
        self.assertTrue(degraded.queryable)
        self.assertTrue(degraded.incomplete)
        self.assertIn("incomplete", degraded.warning or "")
        self.assertIn("vector store unavailable", degraded.warning or "")
        self.assertEqual(degraded.lag_seconds, 12.0)

        resumed = machine.start_backfill(6, completed_units=1)
        self.assertEqual(resumed.state, SemanticIndexState.BACKFILLING)
        self.assertEqual(resumed.coverage_start, 100.0)
        self.assertEqual(resumed.coverage_end, 250.0)
        self.assertIsNone(resumed.degraded_reason)

        ready = machine.mark_ready(coverage_end=300.0)
        self.assertEqual(ready.state, SemanticIndexState.READY)
        self.assertTrue(ready.queryable)
        self.assertFalse(ready.incomplete)
        self.assertEqual(ready.backfill_completed, 6)
        self.assertEqual(ready.backfill_total, 6)
        self.assertEqual(ready.backfill_progress, 1.0)
        self.assertEqual(ready.coverage_start, 100.0)
        self.assertEqual(ready.coverage_end, 300.0)
        self.assertIsNone(ready.warning)

        metadata = machine.query_metadata()
        self.assertEqual(metadata["state"], "ready")
        self.assertEqual(metadata["coverage_start"], 100.0)
        self.assertEqual(metadata["coverage_end"], 300.0)
        self.assertEqual(metadata["backfill_progress"], 1.0)
        self.assertFalse(metadata["incomplete"])
        self.assertIsNone(metadata["warning"])

    def test_ready_lag_warns_and_ready_transition_is_idempotent(self) -> None:
        machine = SemanticSearchIndexStateMachine()
        lagging = machine.mark_ready(lag_seconds=15.0)
        self.assertEqual(lagging.state, SemanticIndexState.READY)
        self.assertTrue(lagging.incomplete is False)
        self.assertIn("lagging", lagging.warning or "")
        self.assertEqual(machine.mark_ready().state, SemanticIndexState.READY)
        self.assertIsNone(machine.status().warning)

    def test_disable_preserves_metadata_and_reenable_is_incremental(self) -> None:
        machine = SemanticSearchIndexStateMachine()
        machine.start_backfill(
            8,
            completed_units=3,
            coverage_start=10.0,
            coverage_end=80.0,
        )
        disabled = machine.disable()
        self.assertEqual(disabled.state, SemanticIndexState.DISABLED)
        self.assertFalse(disabled.queryable)
        self.assertEqual(disabled.coverage_start, 10.0)
        self.assertEqual(disabled.coverage_end, 80.0)
        self.assertEqual(disabled.backfill_completed, 3)
        self.assertEqual(disabled.backfill_total, 8)
        self.assertEqual(machine.disable().state, SemanticIndexState.DISABLED)
        with self.assertRaises(SemanticSearchDisabledError):
            machine.ensure_queryable()

        resumed = machine.start_backfill(8, completed_units=3)
        self.assertEqual(resumed.state, SemanticIndexState.BACKFILLING)
        self.assertEqual(resumed.coverage_start, 10.0)
        self.assertEqual(resumed.coverage_end, 80.0)
        self.assertEqual(resumed.backfill_completed, 3)
        self.assertEqual(resumed.backfill_total, 8)

    def test_direct_ready_and_invalid_backfill_updates(self) -> None:
        machine = SemanticSearchIndexStateMachine()
        ready = machine.mark_ready(coverage_start=1.0, coverage_end=2.0)
        self.assertEqual(ready.state, SemanticIndexState.READY)
        self.assertEqual(ready.backfill_progress, 1.0)
        with self.assertRaises(SemanticIndexTransitionError):
            machine.update_backfill(1)
        with self.assertRaises(SemanticIndexError):
            machine.start_backfill(2, completed_units=3)
        with self.assertRaises(SemanticIndexError):
            machine.mark_degraded("")

        machine.disable()
        with self.assertRaises(SemanticIndexTransitionError):
            machine.update_backfill(1)


class TestSemanticSearchScopeIntegration(unittest.TestCase):
    def test_embed_thumbnail_skips_disabled_camera_and_site_scopes(self) -> None:
        maintainer = EmbeddingMaintainer.__new__(EmbeddingMaintainer)
        maintainer.config = _scoped_config()
        calls: list[str] = []

        class FakeEmbeddings:
            def submit_embed_thumbnail(
                self, event_id: str, thumbnail: bytes
            ) -> Future[object]:
                calls.append(event_id)
                future: Future[object] = Future()
                future.set_result(None)
                return future

        maintainer.embeddings = FakeEmbeddings()

        self.assertIsNone(
            maintainer._embed_thumbnail("ev-site", b"thumb", "cam-site-off")
        )
        self.assertIsNone(
            maintainer._embed_thumbnail("ev-explicit", b"thumb", "cam-explicit-off")
        )
        self.assertEqual(calls, [])
        self.assertIsNotNone(
            maintainer._embed_thumbnail("ev-site-on", b"thumb", "cam-site-on")
        )
        self.assertIsNotNone(
            maintainer._embed_thumbnail("ev-override", b"thumb", "cam-explicit-on")
        )
        self.assertEqual(calls, ["ev-site-on", "ev-override"])

    def test_pending_semantic_trigger_skips_disabled_scope(self) -> None:
        maintainer = EmbeddingMaintainer.__new__(EmbeddingMaintainer)
        maintainer.config = _scoped_config()
        processed: list[object] = []

        class Processor:
            def process_data(self, data, data_type):
                processed.append(data)

        future: Future[object] = Future()
        future.set_result(None)
        maintainer._pending_semantic_triggers = [
            (
                future,
                Processor(),
                {
                    "event_id": "ev-off",
                    "camera": "cam-site-off",
                    "type": "image",
                },
            )
        ]
        maintainer._process_pending_semantic_triggers()
        self.assertEqual(processed, [])
        self.assertEqual(maintainer._pending_semantic_triggers, [])

    def test_semantic_trigger_processor_returns_before_db_access_when_disabled(
        self,
    ) -> None:
        config = _scoped_config()
        config.cameras["cam-site-off"].semantic_search.triggers = {}
        processor = SemanticTriggerProcessor.__new__(SemanticTriggerProcessor)
        processor.config = config
        processor.db = MagicMock()

        processor.process_data(
            {"event_id": "ev-off", "camera": "cam-site-off", "type": "image"},
            PostProcessDataEnum.tracked_object,
        )

        processor.db.execute_sql.assert_not_called()


class TestSemanticIndexRegistry(unittest.TestCase):
    def test_aggregate_reports_incomplete_degraded_and_coverage(self) -> None:
        ready = SemanticIndexStatus(
            state=SemanticIndexState.READY,
            coverage_start=100.0,
            coverage_end=200.0,
            backfill_completed=5,
            backfill_total=5,
        )
        backfilling = SemanticIndexStatus(
            state=SemanticIndexState.BACKFILLING,
            coverage_start=50.0,
            coverage_end=150.0,
            backfill_completed=2,
            backfill_total=10,
        )
        degraded = SemanticIndexStatus(
            state=SemanticIndexState.DEGRADED,
            coverage_start=20.0,
            coverage_end=80.0,
            backfill_completed=2,
            backfill_total=8,
            degraded_reason="vector shard offline",
        )

        self.assertEqual(
            aggregate_semantic_index_status([]).state,
            SemanticIndexState.READY,
        )
        combined = aggregate_semantic_index_status([ready, backfilling, degraded])
        self.assertEqual(combined.state, SemanticIndexState.DEGRADED)
        self.assertTrue(combined.incomplete)
        self.assertEqual(combined.coverage_start, 20.0)
        self.assertEqual(combined.coverage_end, 200.0)
        self.assertEqual(combined.backfill_completed, 9)
        self.assertEqual(combined.backfill_total, 23)
        self.assertEqual(combined.degraded_reason, "vector shard offline")
        self.assertIn("degraded", combined.warning or "")

        all_disabled = aggregate_semantic_index_status(
            [
                SemanticIndexStatus(state=SemanticIndexState.DISABLED),
                SemanticIndexStatus(state=SemanticIndexState.DISABLED),
            ]
        )
        self.assertEqual(all_disabled.state, SemanticIndexState.DISABLED)
        self.assertFalse(all_disabled.queryable)

    def test_registry_resolves_narrowest_scope_and_aggregates(self) -> None:
        registry = SemanticIndexScopeRegistry()
        self.assertEqual(
            registry.status("camera:front").state, SemanticIndexState.READY
        )
        registry.set_status(
            "global",
            SemanticIndexStatus(state=SemanticIndexState.BACKFILLING),
        )
        self.assertEqual(
            registry.resolve(["camera:front", "site:home", "global"]).state,
            SemanticIndexState.BACKFILLING,
        )
        registry.set_status(
            "site:home",
            SemanticIndexStatus(
                state=SemanticIndexState.DEGRADED,
                degraded_reason="embedding lag",
            ),
        )
        resolved = registry.resolve(["camera:front", "site:home", "global"])
        self.assertEqual(resolved.state, SemanticIndexState.DEGRADED)
        self.assertEqual(resolved.degraded_reason, "embedding lag")
        self.assertTrue(registry.has_scope("site:home"))


if __name__ == "__main__":
    unittest.main()
