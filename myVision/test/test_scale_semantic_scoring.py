"""Tests for versioned shared normalization statistics and score fusion."""

from __future__ import annotations

import math
import os
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from pydantic import ValidationError

from myVision.config.classification import SemanticSearchConfig
from myVision.embeddings import EmbeddingsContext
from myVision.models import Event, Recordings, ReviewSegment, Timeline
from myVision.scale.config_policy import (
    DEFAULT_DESCRIPTION_WEIGHT,
    DEFAULT_FUSION_VERSION,
    DEFAULT_VISUAL_WEIGHT,
    semantic_search_fusion_settings,
)
from myVision.scale.semantic_scoring import (
    DEFAULT_FUSION_VERSION as SCORING_DEFAULT_FUSION_VERSION,
)
from myVision.scale.semantic_scoring import (
    DESCRIPTION_MODALITY,
    VISUAL_MODALITY,
    FusionWeights,
    InMemorySemanticScoringStore,
    InvalidSemanticScoringError,
    NormalizationStats,
    SemanticSearchScoring,
    SharedNormalizationStats,
    SqliteSemanticScoringStore,
    fuse_modality_results,
    fusion_weights_from_config,
    semantic_search_model_version,
)
from myVision.scale.vector import ModelVersion
from myVision.test.http_api.base_http_test import (
    AuthTestClient,
    BaseTestHttp,
)

MODEL = ModelVersion(
    model_id="jinav1",
    model_version="1",
    dimensions=768,
    preprocessing_version="semantic-search-v1",
)
OTHER_MODEL = ModelVersion(
    model_id="jinav2",
    model_version="2",
    dimensions=1024,
    preprocessing_version="semantic-search-v2",
)


class TestNormalizationStats(unittest.TestCase):
    def test_initial_stats_are_neutral(self) -> None:
        stats = NormalizationStats.initial(MODEL, VISUAL_MODALITY)
        self.assertEqual(stats.version, 0)
        self.assertEqual(stats.n, 0)
        self.assertEqual(stats.stddev, 0.0)
        self.assertEqual(stats.normalize([0.1, 0.4]), [0.1, 0.4])
        self.assertEqual(stats.score_from_distance(0.2), 0.5)

    def test_welford_update_versions_and_normalizes(self) -> None:
        stats = NormalizationStats.initial(MODEL, VISUAL_MODALITY)
        updated = stats.update([0.1, 0.2, 0.3])
        self.assertEqual(updated.version, 1)
        self.assertEqual(updated.n, 3)
        self.assertAlmostEqual(updated.mean, 0.2)
        self.assertAlmostEqual(updated.variance, 0.01)
        self.assertAlmostEqual(updated.stddev, 0.1)
        normalized = updated.normalize([0.1, 0.2, 0.3])
        self.assertAlmostEqual(normalized[0], -1.0)
        self.assertAlmostEqual(normalized[1], 0.0)
        self.assertAlmostEqual(normalized[2], 1.0)
        self.assertAlmostEqual(updated.score_from_distance(0.2), 0.5)
        self.assertGreater(
            updated.score_from_distance(0.1),
            updated.score_from_distance(0.2),
        )
        self.assertLess(
            updated.score_from_distance(0.3),
            updated.score_from_distance(0.2),
        )

    def test_empty_update_returns_same_snapshot(self) -> None:
        stats = NormalizationStats.initial(MODEL, VISUAL_MODALITY)
        self.assertIs(stats.update([]), stats)

    def test_round_trip_and_alias_normalization(self) -> None:
        stats = NormalizationStats.initial(MODEL, "visual", scale_factor=2.0, bias=1.0)
        self.assertEqual(stats.modality, VISUAL_MODALITY)
        payload = stats.to_dict()
        restored = NormalizationStats.from_dict(payload)
        self.assertEqual(restored, stats)

    def test_invalid_stats_are_rejected(self) -> None:
        with self.assertRaises(InvalidSemanticScoringError):
            NormalizationStats.initial(OTHER_MODEL, " ")
        with self.assertRaises(InvalidSemanticScoringError):
            NormalizationStats(MODEL, VISUAL_MODALITY, n=True)
        with self.assertRaises(InvalidSemanticScoringError):
            NormalizationStats(MODEL, VISUAL_MODALITY, n=-1)
        with self.assertRaises(InvalidSemanticScoringError):
            NormalizationStats(MODEL, VISUAL_MODALITY, m2=-0.1)
        with self.assertRaises(InvalidSemanticScoringError):
            NormalizationStats(MODEL, VISUAL_MODALITY, mean=math.nan)
        with self.assertRaises(InvalidSemanticScoringError):
            NormalizationStats(MODEL, VISUAL_MODALITY, mean=math.inf)
        with self.assertRaises(InvalidSemanticScoringError):
            NormalizationStats(MODEL, VISUAL_MODALITY, scale_factor=0.0)
        with self.assertRaises(InvalidSemanticScoringError):
            NormalizationStats(MODEL, VISUAL_MODALITY, version=-1)
        with self.assertRaises(InvalidSemanticScoringError):
            NormalizationStats.initial(OTHER_MODEL, VISUAL_MODALITY).normalize(
                [math.nan]
            )
        with self.assertRaises(InvalidSemanticScoringError):
            NormalizationStats.from_dict({"modality": VISUAL_MODALITY})
        with self.assertRaises(InvalidSemanticScoringError):
            NormalizationStats.from_dict("not-a-mapping")  # type: ignore[arg-type]


class TestFusionWeightsAndResults(unittest.TestCase):
    def test_default_weights_and_validation(self) -> None:
        weights = FusionWeights()
        self.assertEqual(weights.version, SCORING_DEFAULT_FUSION_VERSION)
        self.assertEqual(weights.visual_weight, DEFAULT_VISUAL_WEIGHT)
        self.assertEqual(weights.description_weight, DEFAULT_DESCRIPTION_WEIGHT)
        self.assertEqual(
            weights.to_dict(),
            {
                "version": DEFAULT_FUSION_VERSION,
                "visual_weight": DEFAULT_VISUAL_WEIGHT,
                "description_weight": DEFAULT_DESCRIPTION_WEIGHT,
            },
        )
        self.assertEqual(FusionWeights.from_dict(weights.to_dict()), weights)
        self.assertEqual(weights.weight_for(VISUAL_MODALITY), 0.65)
        self.assertEqual(weights.weight_for(DESCRIPTION_MODALITY), 0.35)

        with self.assertRaises(InvalidSemanticScoringError):
            FusionWeights(version="")
        with self.assertRaises(InvalidSemanticScoringError):
            FusionWeights(visual_weight=-0.1, description_weight=1.1)
        with self.assertRaises(InvalidSemanticScoringError):
            FusionWeights(visual_weight=0.5, description_weight=0.4)
        with self.assertRaises(InvalidSemanticScoringError):
            FusionWeights(visual_weight=math.nan, description_weight=0.35)
        with self.assertRaises(InvalidSemanticScoringError):
            weights.weight_for("audio")
        with self.assertRaises(InvalidSemanticScoringError):
            FusionWeights.from_dict({"version": "v1"})

    def test_dual_modality_weighted_fusion(self) -> None:
        weights = FusionWeights(
            version="weights-v2",
            visual_weight=0.8,
            description_weight=0.2,
        )
        result = fuse_modality_results(
            visual_distance=0.2,
            description_distance=0.8,
            visual_score=0.9,
            description_score=0.3,
            weights=weights,
        )
        assert result is not None
        self.assertAlmostEqual(result.final_score, 0.78)
        self.assertAlmostEqual(result.fused_distance, 0.32)
        self.assertEqual(result.sources, (VISUAL_MODALITY, DESCRIPTION_MODALITY))
        self.assertEqual(result.missing_modalities, ())
        self.assertEqual(result.fusion_version, "weights-v2")
        self.assertEqual(result.visual_score, 0.9)
        self.assertEqual(result.description_score, 0.3)
        self.assertEqual(result.visual_distance, 0.2)
        self.assertEqual(result.description_distance, 0.8)
        payload = result.to_dict()
        self.assertEqual(payload["sources"], [VISUAL_MODALITY, DESCRIPTION_MODALITY])
        self.assertEqual(payload["missing_modalities"], [])

    def test_missing_modalities_are_explicit_and_not_penalized(self) -> None:
        weights = FusionWeights(visual_weight=0.8, description_weight=0.2)
        visual_only = fuse_modality_results(
            visual_distance=0.1,
            description_distance=None,
            visual_score=0.91,
            description_score=None,
            weights=weights,
        )
        assert visual_only is not None
        self.assertEqual(visual_only.final_score, 0.91)
        self.assertEqual(visual_only.fused_distance, 0.1)
        self.assertEqual(visual_only.sources, (VISUAL_MODALITY,))
        self.assertEqual(visual_only.missing_modalities, (DESCRIPTION_MODALITY,))

        description_only = fuse_modality_results(
            visual_distance=None,
            description_distance=0.7,
            visual_score=None,
            description_score=0.12,
            weights=weights,
        )
        assert description_only is not None
        self.assertEqual(description_only.final_score, 0.12)
        self.assertEqual(description_only.fused_distance, 0.7)
        self.assertEqual(description_only.sources, (DESCRIPTION_MODALITY,))
        self.assertEqual(description_only.missing_modalities, (VISUAL_MODALITY,))

        both_missing = fuse_modality_results(
            visual_distance=None,
            description_distance=None,
            visual_score=None,
            description_score=None,
            weights=weights,
        )
        self.assertIsNone(both_missing)

    def test_requested_modality_subset_and_zero_weight(self) -> None:
        weights = FusionWeights(visual_weight=0.0, description_weight=1.0)
        result = fuse_modality_results(
            visual_distance=0.1,
            description_distance=0.6,
            visual_score=0.95,
            description_score=0.4,
            weights=weights,
            requested_modalities=[DESCRIPTION_MODALITY],
        )
        assert result is not None
        self.assertEqual(result.final_score, 0.4)
        self.assertEqual(result.fused_distance, 0.6)
        self.assertEqual(result.sources, (DESCRIPTION_MODALITY,))
        self.assertEqual(result.missing_modalities, ())

        both = fuse_modality_results(
            visual_distance=0.1,
            description_distance=0.6,
            visual_score=0.95,
            description_score=0.4,
            weights=weights,
        )
        assert both is not None
        self.assertAlmostEqual(both.final_score, 0.4)
        self.assertAlmostEqual(both.fused_distance, 0.6)

    def test_invalid_fusion_inputs_are_rejected(self) -> None:
        weights = FusionWeights()
        with self.assertRaises(InvalidSemanticScoringError):
            fuse_modality_results(
                visual_distance=0.1,
                description_distance=None,
                visual_score=None,
                description_score=None,
                weights=weights,
            )
        with self.assertRaises(InvalidSemanticScoringError):
            fuse_modality_results(
                visual_distance=0.1,
                description_distance=None,
                visual_score=1.2,
                description_score=None,
                weights=weights,
            )
        with self.assertRaises(InvalidSemanticScoringError):
            fuse_modality_results(
                visual_distance=math.inf,
                description_distance=None,
                visual_score=0.5,
                description_score=None,
                weights=weights,
            )
        with self.assertRaises(InvalidSemanticScoringError):
            fuse_modality_results(
                visual_distance=0.1,
                description_distance=None,
                visual_score=0.5,
                description_score=None,
                weights="invalid-weights",  # type: ignore[arg-type]
            )


class TestSemanticSearchScoring(unittest.TestCase):
    def test_shared_stats_and_version_isolation_in_memory(self) -> None:
        store = InMemorySemanticScoringStore()
        scoring = SemanticSearchScoring(MODEL, store)
        stats, normalized = scoring.normalize_with_stats(
            VISUAL_MODALITY,
            [0.1, 0.2, 0.3],
            save_stats=True,
        )
        self.assertEqual(stats.version, 1)
        for actual, expected in zip(normalized, [-1.0, 0.0, 1.0]):
            self.assertAlmostEqual(actual, expected)
        loaded = scoring.load_stats(VISUAL_MODALITY)
        self.assertEqual(loaded, stats)

        other = SemanticSearchScoring(OTHER_MODEL, store)
        self.assertEqual(other.load_stats(VISUAL_MODALITY).n, 0)
        other.normalize_with_stats(
            VISUAL_MODALITY,
            [0.7, 0.8],
            save_stats=True,
        )
        self.assertEqual(other.load_stats(VISUAL_MODALITY).n, 2)
        self.assertEqual(scoring.load_stats(VISUAL_MODALITY).n, 3)

        # Reads do not mutate shared statistics.
        scoring.normalize(VISUAL_MODALITY, [0.2], save_stats=False)
        self.assertEqual(scoring.load_stats(VISUAL_MODALITY).n, 3)

    def test_constructor_seeds_only_missing_fusion_weights(self) -> None:
        store = InMemorySemanticScoringStore()
        configured = FusionWeights(
            version="configured-v2",
            visual_weight=0.2,
            description_weight=0.8,
        )
        first = SemanticSearchScoring(MODEL, store, configured)
        self.assertEqual(first.fusion_weights(), configured)

        second = SemanticSearchScoring(MODEL, store, FusionWeights())
        self.assertEqual(second.fusion_weights(), configured)

        updated = FusionWeights(
            version="configured-v3",
            visual_weight=0.5,
            description_weight=0.5,
        )
        self.assertEqual(second.fusion_weights(configure=updated), updated)
        self.assertEqual(first.fusion_weights(), updated)

        self.assertIsNone(
            second.store.load_fusion(OTHER_MODEL),
        )

    def test_fuse_raw_distances_uses_stats_and_missing_modalities(self) -> None:
        scoring = SemanticSearchScoring(
            MODEL,
            InMemorySemanticScoringStore(),
            FusionWeights(version="v3", visual_weight=0.75, description_weight=0.25),
        )
        scoring.normalize_with_stats(
            VISUAL_MODALITY,
            [0.1, 0.2, 0.3],
            save_stats=True,
        )
        scoring.normalize_with_stats(
            DESCRIPTION_MODALITY,
            [0.2, 0.4, 0.6],
            save_stats=True,
        )
        result = scoring.fuse_raw_distances(
            visual_distance=0.2,
            description_distance=0.4,
        )
        assert result is not None
        visual_stats = scoring.load_stats(VISUAL_MODALITY)
        description_stats = scoring.load_stats(DESCRIPTION_MODALITY)
        expected_score = 0.75 * visual_stats.score_from_distance(
            0.2
        ) + 0.25 * description_stats.score_from_distance(0.4)
        expected_distance = (
            0.75 * visual_stats.normalize([0.2])[0]
            + 0.25 * description_stats.normalize([0.4])[0]
        )
        self.assertAlmostEqual(result.final_score, expected_score)
        self.assertAlmostEqual(result.fused_distance, expected_distance)
        self.assertEqual(result.fusion_version, "v3")

        partial = scoring.fuse_raw_distances(
            visual_distance=None,
            description_distance=0.4,
        )
        assert partial is not None
        self.assertAlmostEqual(
            partial.final_score, description_stats.score_from_distance(0.4)
        )
        self.assertEqual(partial.missing_modalities, (VISUAL_MODALITY,))
        self.assertIsNone(
            scoring.fuse_raw_distances(
                visual_distance=None,
                description_distance=None,
            )
        )

        with self.assertRaises(InvalidSemanticScoringError):
            scoring.fuse_raw_distances(
                visual_distance=0.2,
                description_distance=0.4,
                visual_stats=NormalizationStats.initial(OTHER_MODEL, VISUAL_MODALITY),
            )

    def test_shared_normalization_adapter_matches_legacy_interface(self) -> None:
        scoring = SemanticSearchScoring(MODEL, InMemorySemanticScoringStore())
        stats = SharedNormalizationStats(scoring, VISUAL_MODALITY)
        self.assertEqual(stats.n, 0)
        self.assertEqual(stats.stddev, 0.0)
        normalized = stats.normalize([0.1, 0.2, 0.3], save_stats=True)
        for actual, expected in zip(normalized, [-1.0, 0.0, 1.0]):
            self.assertAlmostEqual(actual, expected)
        self.assertEqual(stats.n, 3)
        self.assertAlmostEqual(stats.mean, 0.2)
        self.assertAlmostEqual(stats.m2, 0.02)
        self.assertAlmostEqual(stats.variance, 0.01)
        self.assertAlmostEqual(stats.stddev, 0.1)
        stats._update([0.4])
        self.assertEqual(stats.n, 4)

        payload = stats.to_dict()
        restored = SharedNormalizationStats(
            SemanticSearchScoring(OTHER_MODEL, InMemorySemanticScoringStore()),
            VISUAL_MODALITY,
        )
        legacy_payload = {
            "n": payload["n"],
            "mean": payload["mean"],
            "m2": payload["m2"],
        }
        restored.from_dict(legacy_payload)
        self.assertEqual(restored.n, 4)
        self.assertEqual(restored.mean, payload["mean"])

    def test_config_helpers_tolerate_partial_runtime_configs(self) -> None:
        config = SemanticSearchConfig(
            fusion_version="custom-v4",
            visual_weight=0.25,
            description_weight=0.75,
        )
        runtime = SimpleNamespace(semantic_search=config)
        self.assertEqual(
            semantic_search_fusion_settings(runtime),
            ("custom-v4", 0.25, 0.75),
        )
        self.assertEqual(
            fusion_weights_from_config(runtime),
            FusionWeights(
                version="custom-v4",
                visual_weight=0.25,
                description_weight=0.75,
            ),
        )
        self.assertEqual(
            fusion_weights_from_config(
                SimpleNamespace(semantic_search=SimpleNamespace(enabled=True))
            ),
            FusionWeights(),
        )
        self.assertEqual(
            fusion_weights_from_config(
                SimpleNamespace(
                    semantic_search=SimpleNamespace(
                        fusion_version="",
                        visual_weight=0.5,
                        description_weight=0.4,
                    )
                )
            ),
            FusionWeights(),
        )
        self.assertEqual(
            fusion_weights_from_config(
                SimpleNamespace(
                    semantic_search=SimpleNamespace(
                        visual_weight=True,
                        description_weight=0.35,
                    )
                )
            ),
            FusionWeights(),
        )

        with self.assertRaises(ValidationError):
            SemanticSearchConfig(visual_weight=0.5, description_weight=0.4)
        with self.assertRaises(ValidationError):
            SemanticSearchConfig(visual_weight=-0.1, description_weight=1.1)
        with self.assertRaises(ValidationError):
            SemanticSearchConfig(fusion_version="")

        model = semantic_search_model_version(
            SimpleNamespace(semantic_search=SimpleNamespace(model="provider_embedding"))
        )
        self.assertEqual(model.model_id, "provider_embedding")
        self.assertEqual(model.dimensions, 768)
        self.assertEqual(semantic_search_model_version(None), MODEL)


class TestSqliteSemanticScoringStore(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "scoring.db")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_multiple_stores_share_stats_and_fusion_config(self) -> None:
        configured = FusionWeights(
            version="shared-v2",
            visual_weight=0.3,
            description_weight=0.7,
        )
        store_a = SqliteSemanticScoringStore(self.path)
        store_b = SqliteSemanticScoringStore(self.path)
        self.addCleanup(store_a.close)
        self.addCleanup(store_b.close)
        replica_a = SemanticSearchScoring(MODEL, store_a, configured)
        # Replica B starts with default constructor values but must observe the
        # already configured shared weights rather than replacing them.
        replica_b = SemanticSearchScoring(MODEL, store_b)
        self.assertEqual(replica_b.fusion_weights(), configured)

        stats, normalized = replica_a.normalize_with_stats(
            VISUAL_MODALITY,
            [0.1, 0.2, 0.3],
            save_stats=True,
        )
        for actual, expected in zip(normalized, [-1.0, 0.0, 1.0]):
            self.assertAlmostEqual(actual, expected)
        replica_b_stats = replica_b.load_stats(VISUAL_MODALITY)
        self.assertEqual(replica_b_stats, stats)
        self.assertEqual(replica_b_stats.version, 1)
        self.assertEqual(replica_b_stats.n, 3)

        updated_weights = FusionWeights(
            version="shared-v3",
            visual_weight=0.6,
            description_weight=0.4,
        )
        replica_b.fusion_weights(configure=updated_weights)
        self.assertEqual(replica_a.fusion_weights(), updated_weights)

        # Updating through a second store keeps the Welford statistics shared.
        updated = replica_b.store.update_normalization(MODEL, VISUAL_MODALITY, [0.4])
        self.assertEqual(updated.version, 2)
        self.assertEqual(updated.n, 4)
        self.assertEqual(replica_a.load_stats(VISUAL_MODALITY).n, 4)

    def test_model_versions_are_isolated_in_shared_store(self) -> None:
        with SqliteSemanticScoringStore(self.path) as store:
            scoring_a = SemanticSearchScoring(
                MODEL,
                store,
                FusionWeights(
                    version="model-a", visual_weight=0.9, description_weight=0.1
                ),
            )
            scoring_b = SemanticSearchScoring(
                OTHER_MODEL,
                store,
                FusionWeights(
                    version="model-b", visual_weight=0.1, description_weight=0.9
                ),
            )
            scoring_a.normalize_with_stats(VISUAL_MODALITY, [0.1, 0.2], save_stats=True)
            scoring_b.normalize_with_stats(
                VISUAL_MODALITY, [0.8, 0.9, 1.0], save_stats=True
            )
            self.assertEqual(scoring_a.load_stats(VISUAL_MODALITY).n, 2)
            self.assertEqual(scoring_b.load_stats(VISUAL_MODALITY).n, 3)
            self.assertEqual(scoring_a.fusion_weights().version, "model-a")
            self.assertEqual(scoring_b.fusion_weights().version, "model-b")
            self.assertAlmostEqual(
                scoring_a.load_stats(VISUAL_MODALITY).mean,
                0.15,
            )
            self.assertAlmostEqual(
                scoring_b.load_stats(VISUAL_MODALITY).mean,
                0.9,
            )

    def test_stale_statistics_overwrite_is_rejected(self) -> None:
        with SqliteSemanticScoringStore(self.path) as store:
            newer = NormalizationStats(
                model=MODEL,
                modality=VISUAL_MODALITY,
                version=3,
                n=2,
                mean=0.2,
                m2=0.02,
            )
            store.save_normalization(newer)
            stale = NormalizationStats(
                model=MODEL,
                modality=VISUAL_MODALITY,
                version=2,
                n=1,
                mean=0.1,
                m2=0.0,
            )
            with self.assertRaises(InvalidSemanticScoringError):
                store.save_normalization(stale)
            self.assertEqual(store.load_normalization(MODEL, VISUAL_MODALITY), newer)

            with self.assertRaises(InvalidSemanticScoringError):
                store.save_normalization("not-stats")  # type: ignore[arg-type]
            with self.assertRaises(InvalidSemanticScoringError):
                store.save_fusion(MODEL, "not-weights")  # type: ignore[arg-type]
            with self.assertRaises(InvalidSemanticScoringError):
                SqliteSemanticScoringStore("")

    def test_concurrent_replica_updates_are_atomic(self) -> None:
        store = SqliteSemanticScoringStore(self.path)
        self.addCleanup(store.close)
        store.update_normalization(MODEL, VISUAL_MODALITY, [0.0])
        errors: list[BaseException] = []
        barrier = threading.Barrier(4)

        def worker(offset: int) -> None:
            replica = SqliteSemanticScoringStore(self.path)
            try:
                barrier.wait()
                for index in range(5):
                    replica.update_normalization(
                        MODEL,
                        VISUAL_MODALITY,
                        [0.1 * (offset + index)],
                    )
            except BaseException as exc:  # pragma: no cover - diagnostics
                errors.append(exc)
            finally:
                replica.close()

        threads = [
            threading.Thread(target=worker, args=(offset,)) for offset in range(4)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        final = store.load_normalization(MODEL, VISUAL_MODALITY)
        assert final is not None
        self.assertEqual(final.n, 21)
        self.assertEqual(final.version, 21)

    def test_embeddings_context_uses_shared_sqlite_store(self) -> None:
        configured = FusionWeights(
            version="context-v2",
            visual_weight=0.4,
            description_weight=0.6,
        )
        db = SimpleNamespace(database=self.path)
        with patch("myVision.embeddings.EmbeddingsRequestor") as requestor_cls:
            requestor_cls.return_value = MagicMock()
            context_a = EmbeddingsContext(
                db,
                semantic_model=MODEL,
                fusion_weights=configured,
            )
            context_b = EmbeddingsContext(db, semantic_model=MODEL)
            self.addCleanup(context_a.stop)
            self.addCleanup(context_b.stop)

            normalized = context_a.thumb_stats.normalize(
                [0.1, 0.2, 0.3], save_stats=True
            )
            for actual, expected in zip(normalized, [-1.0, 0.0, 1.0]):
                self.assertAlmostEqual(actual, expected)
            self.assertEqual(context_b.thumb_stats.n, 3)
            self.assertAlmostEqual(context_b.thumb_stats.stddev, 0.1)
            self.assertEqual(
                context_b.semantic_scoring.fusion_weights(),
                configured,
            )
            context_b.desc_stats.normalize([0.2, 0.4, 0.6], save_stats=True)
            self.assertEqual(context_a.desc_stats.n, 3)

    def test_embeddings_context_uses_in_memory_store_for_memory_database(self) -> None:
        db = SimpleNamespace(database=":memory:")
        with patch("myVision.embeddings.EmbeddingsRequestor") as requestor_cls:
            requestor_cls.return_value = MagicMock()
            context = EmbeddingsContext(db)
            self.addCleanup(context.stop)
            self.assertEqual(context.thumb_stats.n, 0)
            context.thumb_stats.normalize([0.1, 0.2], save_stats=True)
            self.assertEqual(context.thumb_stats.n, 2)
            self.assertEqual(
                context.semantic_scoring.fusion_weights(),
                FusionWeights(),
            )


class _FakeScoringContext:
    def __init__(
        self,
        scoring: SemanticSearchScoring,
        thumbnail_results: list[tuple[str, float]],
        description_results: list[tuple[str, float]],
    ) -> None:
        self.semantic_scoring = scoring
        self.thumb_stats = SharedNormalizationStats(scoring, VISUAL_MODALITY)
        self.desc_stats = SharedNormalizationStats(scoring, DESCRIPTION_MODALITY)
        self._thumbnail_results = thumbnail_results
        self._description_results = description_results

    def search_thumbnail(
        self,
        query: str,
        event_ids: list[str] | None = None,
        candidate_limit: int | None = None,
    ) -> list[tuple[str, float]]:
        return list(self._thumbnail_results)

    def search_description(
        self,
        query: str,
        event_ids: list[str] | None = None,
        candidate_limit: int | None = None,
    ) -> list[tuple[str, float]]:
        return list(self._description_results)


class TestHttpSemanticScoringFusion(BaseTestHttp):
    def setUp(self) -> None:
        super().setUp([Event, Recordings, ReviewSegment, Timeline])
        self.app = super().create_app()
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "shared-scoring.db")
        self.store = SqliteSemanticScoringStore(self.db_path)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.store.close)

    def tearDown(self) -> None:
        self.app.dependency_overrides.clear()
        super().tearDown()

    def test_event_search_reports_fused_scores_and_missing_modalities(self) -> None:
        configured = FusionWeights(
            version="api-v2",
            visual_weight=0.8,
            description_weight=0.2,
        )
        scoring = SemanticSearchScoring(MODEL, self.store, configured)
        scoring.normalize_with_stats(VISUAL_MODALITY, [0.1, 0.2, 0.3], save_stats=True)
        scoring.normalize_with_stats(
            DESCRIPTION_MODALITY, [0.2, 0.4, 0.6], save_stats=True
        )
        context = _FakeScoringContext(
            scoring,
            [("both", 0.2), ("visual_only", 0.3)],
            [("both", 0.4), ("description_only", 0.5)],
        )
        self.app.embeddings = context
        config = self.app.frigate_config.semantic_search
        config.enabled = True
        config.fusion_version = "api-v2"
        config.visual_weight = 0.8
        config.description_weight = 0.2

        with AuthTestClient(self.app) as client:
            super().insert_mock_event("both")
            super().insert_mock_event("visual_only")
            super().insert_mock_event("description_only")
            response = client.get(
                "/events/search",
                params={
                    "query": "person",
                    "search_type": "thumbnail,description",
                    "sort": "relevance",
                },
            )
            assert response.status_code == 200
            events = {event["id"]: event for event in response.json()}

        self.assertEqual(
            set(events),
            {"both", "visual_only", "description_only"},
        )
        both = events["both"]
        self.assertEqual(both["search_sources"], ["thumbnail", "description"])
        self.assertEqual(both["search_missing_modalities"], [])
        self.assertEqual(both["search_fusion_version"], "api-v2")
        self.assertEqual(both["search_source"], "thumbnail")
        self.assertIn("search_score", both)
        self.assertIn("search_distance", both)

        visual_stats = scoring.load_stats(VISUAL_MODALITY)
        description_stats = scoring.load_stats(DESCRIPTION_MODALITY)
        expected_score = 0.8 * visual_stats.score_from_distance(
            0.2
        ) + 0.2 * description_stats.score_from_distance(0.4)
        expected_distance = (
            0.8 * visual_stats.normalize([0.2])[0]
            + 0.2 * description_stats.normalize([0.4])[0]
        )
        self.assertAlmostEqual(both["search_score"], expected_score)
        self.assertAlmostEqual(both["search_distance"], expected_distance)

        visual_only = events["visual_only"]
        self.assertEqual(visual_only["search_sources"], ["thumbnail"])
        self.assertEqual(visual_only["search_missing_modalities"], ["description"])
        self.assertAlmostEqual(
            visual_only["search_score"],
            visual_stats.score_from_distance(0.3),
        )
        self.assertAlmostEqual(
            visual_only["search_distance"],
            visual_stats.normalize([0.3])[0],
        )

        description_only = events["description_only"]
        self.assertEqual(description_only["search_sources"], ["description"])
        self.assertEqual(description_only["search_missing_modalities"], ["thumbnail"])
        self.assertAlmostEqual(
            description_only["search_score"],
            description_stats.score_from_distance(0.5),
        )
        self.assertAlmostEqual(
            description_only["search_distance"],
            description_stats.normalize([0.5])[0],
        )

        # Another control-plane replica opening the same shared database reads
        # the configured weights and updated statistics used by the API.
        replica_store = SqliteSemanticScoringStore(self.db_path)
        self.addCleanup(replica_store.close)
        replica = SemanticSearchScoring(MODEL, replica_store)
        self.assertEqual(replica.fusion_weights(), configured)
        self.assertEqual(
            replica.load_stats(VISUAL_MODALITY),
            visual_stats,
        )
        self.assertEqual(
            replica.load_stats(DESCRIPTION_MODALITY),
            description_stats,
        )


if __name__ == "__main__":
    unittest.main()
