"""HTTP tests for configurable signed and gateway media playback URLs."""

from __future__ import annotations

import unittest

from myVision.scale.media_access import (
    SignedMediaAccessAdapter,
    TunnelGatewayAccessAdapter,
)
from myVision.scale.media_index import SqliteMediaLocator
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp


class TestHttpScaleMediaAccess(BaseTestHttp):
    def setUp(self) -> None:
        super().setUp(models=[])
        self.app = super().create_app()

    def _index(self, client: AuthTestClient, media_id: str = "recording:seg-1") -> None:
        response = client.post(
            "/media/index",
            json={
                "media_id": media_id,
                "event_id": "evt-1",
                "camera_id": "front_door",
                "kind": "recording",
                "node_id": "edge-a",
                "uri": "http://edge-a.local/media/recordings/seg-1",
                "available": True,
            },
        )
        self.assertEqual(response.status_code, 200)

    def test_playback_uses_signed_direct_url_builder(self) -> None:
        locator = SqliteMediaLocator(
            ":memory:",
            url_builder=SignedMediaAccessAdapter(
                "edge-secret", public_base_url="https://edge.example"
            ).build_url,
        )
        self.addCleanup(locator.close)
        self.app.media_locator = locator
        with AuthTestClient(self.app) as client:
            self._index(client)
            response = client.get("/media/playback/recording:seg-1?ttl_seconds=60")
            self.assertEqual(response.status_code, 200)
            body = response.json()
            self.assertTrue(body["authorized"])
            self.assertEqual(body["status"], "authorized")
            self.assertTrue(
                body["url"].startswith("https://edge.example/media/recordings/seg-1?")
            )
            self.assertIn("subject=admin", body["url"])
            self.assertIn("signature=", body["url"])
            self.assertIn("expires=", body["url"])
            self.assertEqual(body["grant"]["url"], body["url"])

    def test_playback_uses_controlled_gateway_url_builder(self) -> None:
        locator = SqliteMediaLocator(
            ":memory:",
            url_builder=TunnelGatewayAccessAdapter(
                "https://center.example/media-gateway", "gw-secret"
            ).build_url,
        )
        self.addCleanup(locator.close)
        self.app.media_locator = locator
        with AuthTestClient(self.app) as client:
            self._index(client)
            response = client.get("/media/playback/recording:seg-1?ttl_seconds=60")
            self.assertEqual(response.status_code, 200)
            body = response.json()
            self.assertTrue(body["authorized"])
            self.assertTrue(
                body["url"].startswith("https://center.example/media-gateway?")
            )
            self.assertIn("node_id=edge-a", body["url"])
            self.assertIn("media_id=recording%3Aseg-1", body["url"])
            self.assertIn("subject=admin", body["url"])
            self.assertIn("signature=", body["url"])
            self.assertNotIn("http://edge-a.local", body["url"])
            self.assertEqual(body["grant"]["url"], body["url"])


if __name__ == "__main__":
    unittest.main()
