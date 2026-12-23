"""Tests for the built-in GenAI fast triage prompt endpoint."""

from unittest.mock import patch

from fastapi.testclient import TestClient

from myVision.genai.prompts import (
    fast_triage_prompt_template,
    fast_triage_prompt_variables,
)
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp


class TestHttpFastTriagePrompt(BaseTestHttp):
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
            response = client.get("/genai/fast_triage_prompt")

        self.assertEqual(response.status_code, 401)

    def test_allows_any_authenticated_role(self):
        with self.client() as client:
            response = client.get(
                "/genai/fast_triage_prompt",
                headers={"remote-user": "viewer", "remote-role": "viewer"},
            )

        self.assertEqual(response.status_code, 200)

    def test_returns_the_builtin_template_and_variables(self):
        with self.client() as client:
            response = client.get("/genai/fast_triage_prompt")

        self.assertEqual(response.status_code, 200)
        content = response.json()
        self.assertEqual(content["template"], fast_triage_prompt_template())
        self.assertEqual(content["placeholders"], fast_triage_prompt_variables())
        self.assertTrue(content["template"])
        self.assertTrue(content["placeholders"])

    def test_template_and_variables_match_the_runtime_prompt(self):
        with self.client() as client:
            response = client.get("/genai/fast_triage_prompt")

        content = response.json()
        for placeholder in content["placeholders"]:
            self.assertIn(f"${placeholder['name']}", content["template"])

    def test_template_contains_no_runtime_data(self):
        with self.client() as client:
            response = client.get("/genai/fast_triage_prompt")

        template = response.json()["template"]
        self.assertNotIn("Front Door", template)
        self.assertNotIn("Review started at Monday", template)
        self.assertNotIn("People currently tracked: 2", template)
