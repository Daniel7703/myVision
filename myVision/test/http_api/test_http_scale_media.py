"""HTTP tests for center media index and playback authorization APIs."""

from __future__ import annotations

import unittest
from typing import Any

from fastapi import Request

from myVision.api.auth import get_allowed_cameras_for_filter
from myVision.config import RetentionPolicyConfig
from myVision.models import Event, Recordings, ReviewSegment
from myVision.scale.media_index import SqliteMediaLocator
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp


class TestHttpScaleMedia(BaseTestHttp):
    def setUp(self) -> None:
        super().setUp(models=[Event, Recordings, ReviewSegment])
        self.app = super().create_app()
        self.media_locator = SqliteMediaLocator(":memory:")
        self.app.media_locator = self.media_locator
        self.addCleanup(self.media_locator.close)

    def _index(
        self,
        client: AuthTestClient,
        *,
        media_id: str = "recording:seg-1",
        camera_id: str = "front_door",
        node_id: str = "edge-a",
        expires_at: float | None = None,
        available: bool = True,
        unavailable_reason: str | None = None,
    ) -> dict[str, Any]:
        response = client.post(
            "/media/index",
            json={
                "media_id": media_id,
                "event_id": "evt-1",
                "camera_id": camera_id,
                "kind": "recording",
                "node_id": node_id,
                "uri": f"http://edge-a.local/media/recordings/{media_id}",
                "available": available,
                "unavailable_reason": unavailable_reason,
                "expires_at": expires_at,
            },
        )
        self.assertEqual(response.status_code, 200)
        return response.json()["location"]

    def test_authorized_playback_and_metadata_listing(self) -> None:
        with AuthTestClient(self.app) as client:
            location = self._index(client)
            self.assertEqual(location["media_id"], "recording:seg-1")
            self.assertTrue(location["available"])

            response = client.get("/media/playback/recording:seg-1?ttl_seconds=60")
            self.assertEqual(response.status_code, 200)
            body = response.json()
            self.assertTrue(body["authorized"])
            self.assertEqual(body["status"], "authorized")
            self.assertIsNone(body["reason"])
            self.assertEqual(body["location"]["node_id"], "edge-a")
            self.assertEqual(body["location"]["uri"], location["uri"])
            self.assertIsNotNone(body["grant"])
            self.assertIsNotNone(body["url"])
            self.assertEqual(body["grant"]["url"], body["url"])
            self.assertIn("subject=admin", body["url"])
            self.assertIn("expires=", body["url"])
            self.assertGreater(body["grant"]["expires_at"], body["checked_at"])

            listing = client.get("/media/index?camera_id=front_door")
            self.assertEqual(listing.status_code, 200)
            listing_body = listing.json()
            self.assertEqual(listing_body["count"], 1)
            self.assertEqual(
                listing_body["locations"][0]["media_id"], "recording:seg-1"
            )
            empty = client.get("/media/index?camera_id=garage")
            self.assertEqual(empty.json()["count"], 0)

    def test_forbidden_expired_node_unavailable_and_missing_statuses(self) -> None:
        with AuthTestClient(self.app) as client:
            self._index(client, media_id="recording:seg-1")
            self._index(
                client,
                media_id="recording:expired",
                expires_at=1.0,
            )
            self._index(
                client,
                media_id="recording:offline",
                node_id="edge-offline",
            )

            async def no_cameras(_request: Request) -> list[str]:
                return []

            original = self.app.dependency_overrides[get_allowed_cameras_for_filter]
            self.app.dependency_overrides[get_allowed_cameras_for_filter] = no_cameras
            try:
                denied = client.get("/media/playback/recording:seg-1")
            finally:
                self.app.dependency_overrides[get_allowed_cameras_for_filter] = original
            self.assertEqual(denied.status_code, 403)
            denied_body = denied.json()
            self.assertFalse(denied_body["authorized"])
            self.assertEqual(denied_body["status"], "forbidden")
            self.assertIsNone(denied_body["grant"])
            self.assertIsNone(denied_body["url"])

            expired = client.get("/media/playback/recording:expired")
            self.assertEqual(expired.status_code, 410)
            expired_body = expired.json()
            self.assertEqual(expired_body["status"], "unavailable")
            self.assertEqual(expired_body["reason"], "expired")
            self.assertIsNone(expired_body["grant"])
            self.assertIsNone(expired_body["url"])

            node_response = client.post(
                "/media/nodes/edge-offline/availability",
                json={"available": False, "reason": "offline"},
            )
            self.assertEqual(node_response.status_code, 200)
            self.assertEqual(
                node_response.json(),
                {"node_id": "edge-offline", "available": False, "reason": "offline"},
            )
            offline = client.get("/media/playback/recording:offline")
            self.assertEqual(offline.status_code, 410)
            offline_body = offline.json()
            self.assertEqual(offline_body["status"], "unavailable")
            self.assertEqual(offline_body["reason"], "offline")
            self.assertIsNone(offline_body["url"])

            availability = client.post(
                "/media/availability",
                json={
                    "media_id": "recording:seg-1",
                    "available": False,
                    "reason": "deleted",
                },
            )
            self.assertEqual(availability.status_code, 200)
            self.assertFalse(availability.json()["location"]["available"])
            deleted = client.get("/media/playback/recording:seg-1")
            self.assertEqual(deleted.status_code, 410)
            self.assertEqual(deleted.json()["reason"], "deleted")
            self.assertIsNone(deleted.json()["url"])

            missing = client.get("/media/playback/recording:missing")
            self.assertEqual(missing.status_code, 404)
            self.assertEqual(missing.json()["status"], "not_found")
            self.assertIsNone(missing.json()["url"])

    def test_malformed_media_requests(self) -> None:
        with AuthTestClient(self.app) as client:
            malformed = client.post("/media/index", json={"media_id": ""})
            self.assertEqual(malformed.status_code, 400)
            availability = client.post(
                "/media/availability", json={"media_id": "x", "available": "yes"}
            )
            self.assertEqual(availability.status_code, 400)
            missing_update = client.post(
                "/media/availability",
                json={"media_id": "missing", "available": False},
            )
            self.assertEqual(missing_update.status_code, 404)
            node_bad = client.post(
                "/media/nodes/edge-a/availability", json={"available": 1}
            )
            self.assertEqual(node_bad.status_code, 400)
            bad_ttl = client.get("/media/playback/missing?ttl_seconds=0")
            self.assertEqual(bad_ttl.status_code, 400)

    def test_retention_policy_endpoint_exposes_asset_overrides_and_hints(
        self,
    ) -> None:
        self.app.frigate_config.retention_policy = RetentionPolicyConfig(template="90d")
        self.app.frigate_config.cameras[
            "front_door"
        ].retention_policy = RetentionPolicyConfig(
            template="custom",
            retention_days=30,
            asset_overrides={
                "event_metadata": 90,
                "recordings": 30,
                "event_clips": 30,
                "thumbnails": 30,
                "semantic_vectors": 30,
            },
        )
        with AuthTestClient(self.app) as client:
            response = client.get("/retention/policies?camera_id=front_door")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["template"], "90d")
        self.assertEqual(body["default_retention_days"], 90)
        self.assertEqual(body["count"], 1)
        camera = body["cameras"][0]
        self.assertEqual(camera["camera_id"], "front_door")
        self.assertEqual(camera["retention_days"], 30)
        self.assertEqual(camera["retention_source"], "camera")
        self.assertEqual(camera["assets"]["event_metadata"]["days"], 90)
        self.assertEqual(camera["assets"]["event_metadata"]["source"], "camera")
        self.assertEqual(camera["assets"]["recordings"]["days"], 30)
        self.assertTrue(camera["media_metadata_difference"])
        self.assertIn(
            "Event metadata retention is 90 days",
            camera["media_metadata_retention_hint"],
        )
        self.assertIn("marked as expired", camera["media_metadata_retention_hint"])

        with AuthTestClient(self.app) as client:
            missing = client.get("/retention/policies?camera_id=missing")
        self.assertEqual(missing.status_code, 404)

    def test_expired_media_query_marks_media_and_returns_retention_hint(
        self,
    ) -> None:
        self.app.frigate_config.cameras[
            "front_door"
        ].retention_policy = RetentionPolicyConfig(
            template="custom",
            retention_days=30,
            asset_overrides={"event_metadata": 90, "recordings": 30},
        )
        with AuthTestClient(self.app) as client:
            self._index(client, media_id="recording:expired", expires_at=1.0)
            response = client.get("/media/index?camera_id=front_door")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["count"], 1)
        self.assertEqual(body["expired_count"], 1)
        location = body["locations"][0]
        self.assertTrue(location["expired"])
        self.assertEqual(location["query_status"], "expired")
        self.assertIn("has expired", location["query_hint"])
        self.assertIn("event metadata remains queryable", location["query_hint"])
        self.assertIn("Event metadata retention is 90 days", body["retention_hint"])
        self.assertIn("marked as expired", body["retention_hint"])


if __name__ == "__main__":
    unittest.main()
