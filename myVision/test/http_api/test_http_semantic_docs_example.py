"""Regression test for the documented semantic search request example."""

from __future__ import annotations

import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from myVision.models import Event, Recordings, ReviewSegment, Timeline
from myVision.scale.semantic_index import SemanticIndexState, SemanticIndexStatus
from myVision.scale.semantic_scoring import (
    DESCRIPTION_MODALITY,
    VISUAL_MODALITY,
    FusionWeights,
    SemanticSearchScoring,
    SharedNormalizationStats,
    SqliteSemanticScoringStore,
)
from myVision.scale.vector import ModelVersion
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp

REPO_ROOT = Path(__file__).resolve().parents[3]
SCALE_DOC = REPO_ROOT / "docs" / "docs" / "configuration" / "scale.md"
DOC_EXAMPLE_PATTERN = re.compile(r"\$\{FRIGATE_URL\}(/events/search\?[^\"\s]+)")
MODEL = ModelVersion(
    model_id="jinav1",
    model_version="1",
    dimensions=768,
    preprocessing_version="semantic-search-v1",
)


class _ScoringContext:
    def __init__(self, scoring: SemanticSearchScoring) -> None:
        self.semantic_scoring = scoring
        self.thumb_stats = SharedNormalizationStats(scoring, VISUAL_MODALITY)
        self.desc_stats = SharedNormalizationStats(scoring, DESCRIPTION_MODALITY)

    def search_thumbnail(
        self,
        query: str,
        event_ids: list[str] | None = None,
        candidate_limit: int | None = None,
    ) -> list[tuple[str, float]]:
        return [("both", 0.2), ("visual_only", 0.3)]

    def search_description(
        self,
        query: str,
        event_ids: list[str] | None = None,
        candidate_limit: int | None = None,
    ) -> list[tuple[str, float]]:
        return [("both", 0.4), ("description_only", 0.5)]


class TestHttpSemanticDocsExample(BaseTestHttp):
    def setUp(self) -> None:
        super().setUp([Event, Recordings, ReviewSegment, Timeline])
        self.app = super().create_app()
        self.tmp = tempfile.TemporaryDirectory()
        self.store = SqliteSemanticScoringStore(
            os.path.join(self.tmp.name, "shared-scoring.db")
        )
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.store.close)

    def tearDown(self) -> None:
        self.app.dependency_overrides.clear()
        super().tearDown()

    def test_documented_event_search_example_matches_api(self) -> None:
        content = SCALE_DOC.read_text(encoding="utf-8")
        match = DOC_EXAMPLE_PATTERN.search(content)
        assert match is not None
        split = urlsplit(match.group(1))
        assert split.path == "/events/search"
        params = {key: values[0] for key, values in parse_qs(split.query).items()}
        assert params == {
            "query": "person at gate",
            "search_type": "description,thumbnail",
            "cameras": "front_door",
            "limit": "25",
            "sort": "relevance",
        }

        scoring = SemanticSearchScoring(
            MODEL,
            self.store,
            FusionWeights(
                version="v1",
                visual_weight=0.65,
                description_weight=0.35,
            ),
        )
        scoring.normalize_with_stats(VISUAL_MODALITY, [0.1, 0.2, 0.3], save_stats=True)
        scoring.normalize_with_stats(
            DESCRIPTION_MODALITY, [0.2, 0.4, 0.6], save_stats=True
        )
        self.app.embeddings = _ScoringContext(scoring)
        config = self.app.frigate_config.semantic_search
        config.enabled = True
        config.candidate_limit = 500
        self.app.semantic_index_registry.set_status(
            "camera:front_door",
            SemanticIndexStatus(
                state=SemanticIndexState.READY,
                coverage_start=1000.0,
                coverage_end=2000.0,
                backfill_completed=10,
                backfill_total=10,
            ),
        )

        with AuthTestClient(self.app) as client:
            self.insert_mock_event("both", camera="front_door")
            self.insert_mock_event("visual_only", camera="front_door")
            self.insert_mock_event("description_only", camera="front_door")
            self.insert_mock_event("unauthorized", camera="back_door")
            response = client.get(split.path, params=params)

        assert response.status_code == 200
        events = {event["id"]: event for event in response.json()}
        assert set(events) == {"both", "visual_only", "description_only"}
        assert all(event["camera"] == "front_door" for event in events.values())
        both = events["both"]
        for field in (
            "search_score",
            "search_distance",
            "search_source",
            "search_sources",
            "search_missing_modalities",
            "search_fusion_version",
        ):
            assert field in both
        assert both["search_fusion_version"] == "v1"
        assert both["search_sources"] == ["thumbnail", "description"]
        assert both["search_missing_modalities"] == []
        assert events["visual_only"]["search_missing_modalities"] == ["description"]
        assert events["description_only"]["search_missing_modalities"] == ["thumbnail"]

        assert response.headers["X-Semantic-Index-State"] == "ready"
        assert response.headers["X-Semantic-Index-Incomplete"] == "false"
        assert response.headers["X-Semantic-Coverage-Start"] == "1000"
        assert response.headers["X-Semantic-Coverage-End"] == "2000"
        model = json.loads(response.headers["X-Semantic-Active-Model-Version"])
        assert model == {
            "model_id": "jinav1",
            "model_version": "1",
            "dimensions": 768,
            "preprocessing_version": "semantic-search-v1",
        }
        metadata = json.loads(response.headers["X-Semantic-Index-Metadata"])
        assert metadata["active_model_version"] == model
        assert metadata["coverage_start"] == 1000.0
        assert metadata["coverage_end"] == 2000.0


if __name__ == "__main__":
    unittest.main()
