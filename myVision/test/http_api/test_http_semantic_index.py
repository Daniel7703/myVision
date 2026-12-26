"""HTTP tests for semantic search index metadata and store failures."""

import json
from unittest.mock import Mock

from myVision.models import Event, Recordings, ReviewSegment, Timeline
from myVision.scale.semantic_index import SemanticIndexState, SemanticIndexStatus
from myVision.scale.vector_store import VectorStoreUnavailableError
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp


class TestHttpSemanticIndexMetadata(BaseTestHttp):
    def setUp(self):
        super().setUp([Event, Recordings, ReviewSegment, Timeline])
        self.minimal_config["semantic_search"] = {"enabled": True}
        self.app = self.create_app()
        self.app.frigate_config.semantic_search.enabled = True
        mock_embeddings = Mock()
        mock_embeddings.search_thumbnail.return_value = [("anchor", 0.1)]
        mock_embeddings.thumb_stats.normalize.return_value = [0.1]
        self.app.embeddings = mock_embeddings

    def tearDown(self):
        self.app.dependency_overrides.clear()
        super().tearDown()

    def _search(self, client, **extra):
        params = {"search_type": "similarity", "event_id": "anchor", **extra}
        return client.get("/events/search", params=params)

    def test_ready_response_returns_index_and_active_model_metadata(self) -> None:
        self.app.semantic_index_registry.set_status(
            "camera:front_door",
            SemanticIndexStatus(
                state=SemanticIndexState.READY,
                coverage_start=1000.0,
                coverage_end=2000.0,
                backfill_completed=5,
                backfill_total=5,
            ),
        )
        with AuthTestClient(self.app) as client:
            self.insert_mock_event("anchor")
            response = self._search(client)

        assert response.status_code == 200
        assert [event["id"] for event in response.json()] == ["anchor"]
        assert response.headers["X-Semantic-Index-State"] == "ready"
        assert response.headers["X-Semantic-Index-Incomplete"] == "false"
        assert response.headers["X-Semantic-Coverage-Start"] == "1000"
        assert response.headers["X-Semantic-Coverage-End"] == "2000"
        assert response.headers["X-Semantic-Backfill-Completed"] == "5"
        assert response.headers["X-Semantic-Backfill-Total"] == "5"
        assert response.headers["X-Semantic-Backfill-Progress"] == "1"
        assert "X-Semantic-Index-Warning" not in response.headers
        model = json.loads(response.headers["X-Semantic-Active-Model-Version"])
        assert model == {
            "model_id": "jinav1",
            "model_version": "1",
            "dimensions": 768,
            "preprocessing_version": "semantic-search-v1",
        }
        metadata = json.loads(response.headers["X-Semantic-Index-Metadata"])
        assert metadata["active_model_version"] == model
        assert metadata["state"] == "ready"
        assert metadata["coverage_start"] == 1000.0
        assert metadata["coverage_end"] == 2000.0

    def test_backfilling_response_warns_and_reports_progress(self) -> None:
        self.app.semantic_index_registry.set_status(
            "camera:front_door",
            SemanticIndexStatus(
                state=SemanticIndexState.BACKFILLING,
                coverage_start=50.0,
                coverage_end=500.0,
                backfill_completed=2,
                backfill_total=10,
                lag_seconds=12.5,
            ),
        )
        with AuthTestClient(self.app) as client:
            self.insert_mock_event("anchor")
            response = self._search(client)

        assert response.status_code == 200
        assert response.headers["X-Semantic-Index-State"] == "backfilling"
        assert response.headers["X-Semantic-Index-Incomplete"] == "true"
        assert response.headers["X-Semantic-Backfill-Completed"] == "2"
        assert response.headers["X-Semantic-Backfill-Total"] == "10"
        assert response.headers["X-Semantic-Backfill-Progress"] == "0.2"
        assert response.headers["X-Semantic-Data-Lag"] == "12.5"
        assert "may be incomplete" in response.headers["X-Semantic-Index-Warning"]
        metadata = json.loads(response.headers["X-Semantic-Index-Metadata"])
        assert metadata["incomplete"] is True
        assert metadata["backfill_progress"] == 0.2
        assert metadata["lag_seconds"] == 12.5

    def test_degraded_response_reports_affected_range_and_reason(self) -> None:
        self.app.semantic_index_registry.set_status(
            "camera:front_door",
            SemanticIndexStatus(
                state=SemanticIndexState.DEGRADED,
                coverage_start=10.0,
                coverage_end=20.0,
                backfill_completed=4,
                backfill_total=10,
                degraded_reason="vector shard offline",
            ),
        )
        with AuthTestClient(self.app) as client:
            self.insert_mock_event("anchor")
            response = self._search(client)

        assert response.status_code == 200
        assert response.headers["X-Semantic-Index-State"] == "degraded"
        assert response.headers["X-Semantic-Index-Incomplete"] == "true"
        assert response.headers["X-Semantic-Coverage-Start"] == "10"
        assert response.headers["X-Semantic-Coverage-End"] == "20"
        assert response.headers["X-Semantic-Degraded-Reason"] == "vector shard offline"
        assert "vector shard offline" in response.headers["X-Semantic-Index-Warning"]
        metadata = json.loads(response.headers["X-Semantic-Index-Metadata"])
        assert metadata["state"] == "degraded"
        assert metadata["coverage_start"] == 10.0
        assert metadata["coverage_end"] == 20.0
        assert metadata["degraded_reason"] == "vector shard offline"
        assert metadata["incomplete"] is True

    def test_empty_and_paged_responses_keep_index_metadata_headers(self) -> None:
        self.app.semantic_index_registry.set_status(
            "camera:front_door",
            SemanticIndexStatus(
                state=SemanticIndexState.BACKFILLING,
                backfill_completed=1,
                backfill_total=2,
            ),
        )
        with AuthTestClient(self.app) as client:
            self.insert_mock_event("anchor")
            self.insert_mock_event("event-2")
            self.app.embeddings.search_thumbnail.return_value = [
                ("anchor", 0.1),
                ("event-2", 0.2),
            ]
            paged = self._search(client, limit=1)
            assert paged.status_code == 200
            assert len(paged.json()) == 1
            assert paged.headers.get("X-Next-Cursor") is not None
            assert paged.headers["X-Semantic-Index-State"] == "backfilling"

            self.app.embeddings.search_thumbnail.return_value = []
            empty = self._search(client)
            assert empty.status_code == 200
            assert empty.json() == []
            assert empty.headers["X-Semantic-Index-State"] == "backfilling"
            assert empty.headers["X-Semantic-Index-Incomplete"] == "true"

    def test_vector_store_failure_returns_explicit_error(self) -> None:
        self.app.semantic_index_registry.set_status(
            "camera:front_door",
            SemanticIndexStatus(
                state=SemanticIndexState.DEGRADED,
                degraded_reason="store offline",
            ),
        )
        self.app.embeddings.search_thumbnail.side_effect = VectorStoreUnavailableError(
            "vector store unavailable"
        )
        with AuthTestClient(self.app) as client:
            self.insert_mock_event("anchor")
            response = self._search(client)

        assert response.status_code == 503
        payload = response.json()
        assert payload["success"] is False
        assert payload["error"] == "vector_store_unavailable"
        assert payload["index_state"] == "degraded"
        assert payload["degraded_reason"] == "store offline"
        assert payload["incomplete"] is True
        assert payload["active_model_version"]["model_id"] == "jinav1"
        assert response.headers["X-Semantic-Index-State"] == "degraded"

    def test_query_description_store_failure_returns_explicit_error(self) -> None:
        self.app.embeddings.search_description.side_effect = (
            VectorStoreUnavailableError("vector store unavailable")
        )
        with AuthTestClient(self.app) as client:
            self.insert_mock_event("anchor")
            response = client.get(
                "/events/search",
                params={"query": "person", "search_type": "description"},
            )

        assert response.status_code == 503
        assert response.json()["error"] == "vector_store_unavailable"
        assert response.headers["X-Semantic-Index-State"] == "ready"
