"""Tests for the GenAI activity context catalog endpoint."""

from unittest.mock import patch

from fastapi.testclient import TestClient

from myVision.activity_contexts import ACTIVITY_CONTEXTS
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp


class TestHttpActivityContexts(BaseTestHttp):
    def setUp(self):
        super().setUp([])
        # The default detector model reads /labelmap.txt, which only exists in
        # the container image; these tests never touch detection.
        labels = patch(
            "myVision.detectors.detector_config.load_labels",
            return_value={0: "person"},
        )
        labels.start()
        self.addCleanup(labels.stop)
        self.app = self.create_app()

    def client(self) -> TestClient:
        return AuthTestClient(self.app)

    def test_requires_authentication(self):
        with TestClient(self.app) as client:
            response = client.get("/genai/activity_contexts")

        self.assertEqual(response.status_code, 401)

    def test_allows_any_authenticated_role(self):
        with self.client() as client:
            response = client.get(
                "/genai/activity_contexts",
                headers={"remote-user": "viewer", "remote-role": "viewer"},
            )

        self.assertEqual(response.status_code, 200)

    def test_returns_every_builtin_template(self):
        with self.client() as client:
            response = client.get("/genai/activity_contexts")

        self.assertEqual(response.status_code, 200)
        entries = response.json()
        self.assertEqual(
            [entry["name"] for entry in entries],
            list(ACTIVITY_CONTEXTS.keys()),
        )
        for entry in entries:
            self.assertIsInstance(entry["name"], str)
            self.assertIsInstance(entry["title"], str)
            self.assertIsInstance(entry["description"], str)
            self.assertIsInstance(entry["prompt"], str)
            self.assertGreater(len(entry["prompt"]), 0)
            self.assertIsInstance(entry["concerns"], list)
