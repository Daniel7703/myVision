"""HTTP tests for effective semantic search scope gating."""

from unittest.mock import Mock

from myVision.api.auth import get_allowed_cameras_for_filter
from myVision.models import Event, Recordings, ReviewSegment, Timeline
from myVision.test.http_api.base_http_test import (
    AuthTestClient,
    BaseTestHttp,
    Request,
)


class TestHttpSemanticSearchScope(BaseTestHttp):
    def setUp(self):
        super().setUp([Event, Recordings, ReviewSegment, Timeline])
        camera_base = {
            "ffmpeg": {
                "inputs": [{"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}]
            },
            "detect": {"height": 1080, "width": 1920, "fps": 5},
        }
        cameras = {
            "front_door": {
                **camera_base,
                "ffmpeg": {
                    "inputs": [
                        {"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}
                    ]
                },
            },
            "cam_override_on": {
                **camera_base,
                "site": "site-disabled",
                "semantic_search": {"enabled": True},
                "ffmpeg": {
                    "inputs": [
                        {"path": "rtsp://10.0.0.2:554/video", "roles": ["detect"]}
                    ]
                },
            },
            "cam_site_off": {
                **camera_base,
                "site": "site-disabled",
                "ffmpeg": {
                    "inputs": [
                        {"path": "rtsp://10.0.0.3:554/video", "roles": ["detect"]}
                    ]
                },
            },
            "cam_camera_off": {
                **camera_base,
                "site": "site-enabled",
                "semantic_search": {"enabled": False},
                "ffmpeg": {
                    "inputs": [
                        {"path": "rtsp://10.0.0.4:554/video", "roles": ["detect"]}
                    ]
                },
            },
        }
        self.minimal_config["semantic_search"] = {"enabled": True}
        self.minimal_config["sites"] = {
            "site-disabled": {"semantic_search": {"enabled": False}},
            "site-enabled": {"semantic_search": {"enabled": True}},
        }
        self.minimal_config["cameras"] = cameras
        self.app = self.create_app()

    def tearDown(self):
        self.app.dependency_overrides.clear()
        super().tearDown()

    def test_global_disabled_blocks_search_entry_even_with_camera_override(
        self,
    ) -> None:
        mock_embeddings = Mock()
        self.app.embeddings = mock_embeddings
        self.app.frigate_config.semantic_search.enabled = False

        with AuthTestClient(self.app) as client:
            response = client.get(
                "/events/search",
                params={"query": "car", "cameras": "cam_override_on"},
            )

        assert response.status_code == 400
        assert response.json()["message"] == "Semantic search is not enabled"
        mock_embeddings.search_thumbnail.assert_not_called()
        mock_embeddings.search_description.assert_not_called()

    def test_disabled_site_and_camera_scopes_block_search_entry(self) -> None:
        mock_embeddings = Mock()
        self.app.embeddings = mock_embeddings

        with AuthTestClient(self.app) as client:
            for camera in ("cam_site_off", "cam_camera_off"):
                response = client.get(
                    "/events/search",
                    params={"query": "car", "cameras": camera},
                )
                assert response.status_code == 400
                assert response.json()["message"] == "Semantic search is not enabled"

        mock_embeddings.search_thumbnail.assert_not_called()
        mock_embeddings.search_description.assert_not_called()

    def test_all_disabled_allowed_scope_blocks_unfiltered_search(self) -> None:
        mock_embeddings = Mock()
        self.app.embeddings = mock_embeddings

        async def only_disabled_scope(request: Request):
            return ["cam_site_off"]

        self.app.dependency_overrides[get_allowed_cameras_for_filter] = (
            only_disabled_scope
        )

        with AuthTestClient(self.app) as client:
            response = client.get(
                "/events/search",
                params={"query": "car", "cameras": "all"},
            )

        assert response.status_code == 400
        assert response.json()["message"] == "Semantic search is not enabled"
        mock_embeddings.search_thumbnail.assert_not_called()

    def test_camera_explicit_enable_overrides_disabled_site(self) -> None:
        event_id = "event.override"
        mock_embeddings = Mock()
        mock_embeddings.search_thumbnail.return_value = [(event_id, 0.05)]
        self.app.embeddings = mock_embeddings

        with AuthTestClient(self.app) as client:
            self.insert_mock_event(event_id, camera="cam_override_on")
            response = client.get(
                "/events/search",
                params={
                    "search_type": "similarity",
                    "event_id": event_id,
                    "cameras": "cam_override_on",
                },
            )

        assert response.status_code == 200
        events = response.json()
        assert [event["id"] for event in events] == [event_id]
        mock_embeddings.search_thumbnail.assert_called_once()

    def test_mixed_request_filters_out_disabled_scope_results(self) -> None:
        enabled_id = "event.enabled"
        disabled_id = "event.disabled"
        mock_embeddings = Mock()
        mock_embeddings.search_thumbnail.return_value = [
            (enabled_id, 0.05),
            (disabled_id, 0.06),
        ]
        self.app.embeddings = mock_embeddings

        with AuthTestClient(self.app) as client:
            self.insert_mock_event(enabled_id, camera="front_door")
            self.insert_mock_event(disabled_id, camera="cam_site_off")
            response = client.get(
                "/events/search",
                params={
                    "search_type": "similarity",
                    "event_id": enabled_id,
                    "cameras": "front_door,cam_site_off",
                },
            )

        assert response.status_code == 200
        events = response.json()
        assert [event["id"] for event in events] == [enabled_id]
        mock_embeddings.search_thumbnail.assert_called_once()

    def test_similarity_anchor_in_disabled_scope_is_blocked(self) -> None:
        event_id = "event.disabled.anchor"
        mock_embeddings = Mock()
        self.app.embeddings = mock_embeddings

        with AuthTestClient(self.app) as client:
            self.insert_mock_event(event_id, camera="cam_site_off")
            response = client.get(
                "/events/search",
                params={
                    "search_type": "similarity",
                    "event_id": event_id,
                },
            )

        assert response.status_code == 400
        assert response.json()["message"] == "Semantic search is not enabled"
        mock_embeddings.search_thumbnail.assert_not_called()


if __name__ == "__main__":
    import unittest

    unittest.main()
