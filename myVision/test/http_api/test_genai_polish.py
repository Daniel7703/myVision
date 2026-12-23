"""Tests for the GenAI prompt polish endpoint."""

import time
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp


class FakeChatClient:
    def __init__(self, content=None, error=None, delay=0):
        self.content = content
        self.error = error
        self.delay = delay
        self.calls = []

    def chat_with_tools(self, messages, tools=None, tool_choice="auto", **kwargs):
        self.calls.append(
            {"messages": messages, "tools": tools, "tool_choice": tool_choice}
        )
        if self.delay:
            time.sleep(self.delay)
        if self.error is not None:
            raise self.error
        return {"content": self.content, "reasoning": None, "tool_calls": None}


class TestHttpGenAIPolish(BaseTestHttp):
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

    def client(self, role="admin") -> TestClient:
        return AuthTestClient(self.app)

    def use_chat_client(self, client):
        self.app.genai_manager = SimpleNamespace(chat_client=client)
        return client

    def test_requires_admin(self):
        fake = self.use_chat_client(FakeChatClient("```markdown\n# ok\n```"))

        with self.client() as client:
            response = client.post(
                "/genai/polish",
                json={"text": "be nice"},
                headers={"remote-role": "viewer"},
            )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(fake.calls, [])

    def test_rejects_blank_text(self):
        fake = self.use_chat_client(FakeChatClient("unused"))

        with self.client() as client:
            response = client.post("/genai/polish", json={"text": "   \n "})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(fake.calls, [])

    def test_rejects_oversized_text(self):
        fake = self.use_chat_client(FakeChatClient("unused"))

        with self.client() as client:
            response = client.post("/genai/polish", json={"text": "a" * 20001})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(fake.calls, [])

    def test_requires_a_chat_role(self):
        self.app.genai_manager = SimpleNamespace(chat_client=None)

        with self.client() as client:
            response = client.post("/genai/polish", json={"text": "be nice"})

        self.assertEqual(response.status_code, 400)
        self.assertIn("chat role", response.json()["message"])

    def test_returns_markdown_and_sends_the_language(self):
        fake = self.use_chat_client(FakeChatClient("## Normal\n\n- a person walks by"))

        with self.client() as client:
            response = client.post(
                "/genai/polish",
                json={"text": "normal: person", "language": "Chinese (Simplified)"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["markdown"], "## Normal\n\n- a person walks by"
        )
        self.assertEqual(len(fake.calls), 1)
        sent = fake.calls[0]["messages"][0]["content"]
        self.assertIn("Chinese (Simplified)", sent)
        self.assertIn("normal: person", sent)
        self.assertIsNone(fake.calls[0]["tools"])

    def test_strips_a_wrapping_code_fence(self):
        self.use_chat_client(
            FakeChatClient("```markdown\n## Normal\n\n- a person walks by\n```")
        )

        with self.client() as client:
            response = client.post("/genai/polish", json={"text": "normal: person"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["markdown"], "## Normal\n\n- a person walks by"
        )

    def test_stalled_provider_returns_a_gateway_timeout(self):
        self.use_chat_client(FakeChatClient("unused", delay=0.2))

        with (
            patch("myVision.api.app.GENAI_POLISH_TIMEOUT", 0.05),
            self.client() as client,
        ):
            response = client.post("/genai/polish", json={"text": "normal: person"})

        self.assertEqual(response.status_code, 504)
        self.assertIn("timed out", response.json()["message"])

    def test_provider_failure_is_a_bad_gateway(self):
        self.use_chat_client(FakeChatClient(error=RuntimeError("upstream down")))

        with self.client() as client:
            response = client.post("/genai/polish", json={"text": "normal: person"})

        self.assertEqual(response.status_code, 502)
        self.assertIn("failed", response.json()["message"])

    def test_empty_model_response_is_a_bad_gateway(self):
        self.use_chat_client(FakeChatClient("   "))

        with self.client() as client:
            response = client.post("/genai/polish", json={"text": "normal: person"})

        self.assertEqual(response.status_code, 502)

    def test_defaults_to_the_activity_context_builder(self):
        fake = self.use_chat_client(FakeChatClient("## normal"))

        with self.client() as client:
            response = client.post("/genai/polish", json={"text": "normal: person"})

        self.assertEqual(response.status_code, 200)
        sent = fake.calls[0]["messages"][0]["content"]
        self.assertIn("activity context prompt", sent)
        self.assertIn("threat level", sent)

    def test_uses_the_object_caption_builder_when_requested(self):
        fake = self.use_chat_client(FakeChatClient("## focus"))

        with self.client() as client:
            response = client.post(
                "/genai/polish",
                json={
                    "text": "Analyze the {label}",
                    "prompt_type": "object_caption",
                },
            )

        self.assertEqual(response.status_code, 200)
        sent = fake.calls[0]["messages"][0]["content"]
        self.assertIn("object caption prompt", sent)
        self.assertIn("Analyze the {label}", sent)

    def test_uses_the_fast_triage_translation_builder(self):
        fake = self.use_chat_client(
            FakeChatClient("```text\nDescreva o comportamento. $camera\n```")
        )

        with self.client() as client:
            response = client.post(
                "/genai/polish",
                json={
                    "text": "Describe the behavior. $camera",
                    "language": "Portuguese",
                    "prompt_type": "fast_triage",
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["markdown"], "Descreva o comportamento. $camera"
        )
        sent = fake.calls[0]["messages"][0]["content"]
        self.assertIn("fast triage prompt", sent)
        self.assertIn("Portuguese", sent)
        self.assertIn("Describe the behavior. $camera", sent)
        self.assertNotIn("Report dangerous behaviors or phenomena", sent)

    def test_fast_triage_translation_requires_admin(self):
        fake = self.use_chat_client(FakeChatClient("unused"))

        with self.client() as client:
            response = client.post(
                "/genai/polish",
                json={"text": "Describe $camera", "prompt_type": "fast_triage"},
                headers={"remote-role": "viewer"},
            )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(fake.calls, [])

    def test_fast_triage_translation_rejects_blank_text(self):
        fake = self.use_chat_client(FakeChatClient("unused"))

        with self.client() as client:
            response = client.post(
                "/genai/polish",
                json={"text": "   ", "prompt_type": "fast_triage"},
            )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(fake.calls, [])

    def test_fast_triage_translation_rejects_oversized_text(self):
        fake = self.use_chat_client(FakeChatClient("unused"))

        with self.client() as client:
            response = client.post(
                "/genai/polish",
                json={"text": "a" * 20001, "prompt_type": "fast_triage"},
            )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(fake.calls, [])

    def test_fast_triage_translation_requires_a_chat_role(self):
        self.app.genai_manager = SimpleNamespace(chat_client=None)

        with self.client() as client:
            response = client.post(
                "/genai/polish",
                json={"text": "Describe $camera", "prompt_type": "fast_triage"},
            )

        self.assertEqual(response.status_code, 400)
        self.assertIn("chat role", response.json()["message"])

    def test_fast_triage_translation_timeout(self):
        self.use_chat_client(FakeChatClient("unused", delay=0.2))

        with (
            patch("myVision.api.app.GENAI_POLISH_TIMEOUT", 0.05),
            self.client() as client,
        ):
            response = client.post(
                "/genai/polish",
                json={"text": "Describe $camera", "prompt_type": "fast_triage"},
            )

        self.assertEqual(response.status_code, 504)
        self.assertIn("timed out", response.json()["message"])

    def test_fast_triage_translation_empty_response(self):
        self.use_chat_client(FakeChatClient("   "))

        with self.client() as client:
            response = client.post(
                "/genai/polish",
                json={"text": "Describe $camera", "prompt_type": "fast_triage"},
            )

        self.assertEqual(response.status_code, 502)

    def test_fast_triage_translation_provider_failure(self):
        self.use_chat_client(FakeChatClient(error=RuntimeError("upstream down")))

        with self.client() as client:
            response = client.post(
                "/genai/polish",
                json={"text": "Describe $camera", "prompt_type": "fast_triage"},
            )

        self.assertEqual(response.status_code, 502)
        self.assertIn("failed", response.json()["message"])

    def test_rejects_an_unknown_prompt_type(self):
        fake = self.use_chat_client(FakeChatClient("unused"))

        with self.client() as client:
            response = client.post(
                "/genai/polish",
                json={"text": "normal: person", "prompt_type": "other"},
            )

        self.assertEqual(response.status_code, 422)
        self.assertEqual(fake.calls, [])
