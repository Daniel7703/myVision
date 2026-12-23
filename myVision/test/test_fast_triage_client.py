"""Tests for the fast behavior triage client entry point."""

import json
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from myVision.genai import GenAIClient


class _FakeClient(GenAIClient):
    def __init__(self, response: str | None):
        self.response = response
        self.send = MagicMock(return_value=response)

    def _send(self, *args, **kwargs) -> str | None:
        return self.send(*args, **kwargs)


def _review_data() -> dict:
    return {
        "id": "review-id",
        "camera": "front",
        "start_time": 1796367000.0,
        "data": {"zones": ["yard"], "person_count": 1},
    }


def _valid_response() -> str:
    return json.dumps(
        {
            "title": "Two people fighting near the yard gate",
            "behaviors": [
                {
                    "title": "Two people fighting near the yard gate",
                    "confidence": 0.72,
                    "evidence": "Two people make repeated fast contact.",
                },
                {
                    "title": "Person climbing the yard fence",
                    "confidence": 0.81,
                    "evidence": "A person is halfway over the fence.",
                },
            ],
            "summary": "A person should review the footage.",
            "score": 0.72,
            "risk_level": 2,
        }
    )


class TestFastBehaviorTriageClient(unittest.TestCase):
    def test_returns_parsed_output(self):
        client = _FakeClient(_valid_response())

        result = client.generate_fast_behavior_triage(
            _review_data(),
            [b"a", b"b"],
            [1796367001.0, 1796367002.0],
        )

        self.assertIsNotNone(result)
        self.assertEqual(result.title, "Two people fighting near the yard gate")
        self.assertEqual(len(result.behaviors), 2)
        self.assertEqual(result.behaviors[0].confidence, 0.72)
        self.assertEqual(result.behaviors[1].title, "Person climbing the yard fence")
        self.assertEqual(result.summary, "A person should review the footage.")

    def test_accepts_an_empty_behavior_list(self):
        client = _FakeClient(
            json.dumps(
                {
                    "title": "No dangerous behavior observed",
                    "behaviors": [],
                    "summary": "No dangerous behavior or phenomenon was observed.",
                    "score": 0.0,
                    "risk_level": 0,
                }
            )
        )

        result = client.generate_fast_behavior_triage(
            _review_data(),
            [b"a"],
            [1796367001.0],
        )

        self.assertIsNotNone(result)
        self.assertEqual(result.behaviors, [])

    def test_forwards_timeout_and_frame_times_to_prompt(self):
        client = _FakeClient(_valid_response())

        client.generate_fast_behavior_triage(
            _review_data(),
            [b"a"],
            [1796367001.0],
            preferred_language="Chinese (Simplified)",
            timeout=3.5,
        )

        args, kwargs = client.send.call_args
        self.assertEqual(kwargs["timeout"], 3.5)
        self.assertIn("Chinese (Simplified)", args[0])
        self.assertIn("Frame 1: 1.0 seconds", args[0])

    def test_forwards_a_custom_prompt_template(self):
        client = _FakeClient(_valid_response())

        client.generate_fast_behavior_triage(
            _review_data(),
            [b"a"],
            [1796367001.0],
            prompt_template="Custom prompt for $camera.",
        )

        args, _ = client.send.call_args
        self.assertEqual(args[0], "Custom prompt for front.")

    def test_custom_prompt_template_replaces_the_builtin_prompt(self):
        client = _FakeClient(_valid_response())

        client.generate_fast_behavior_triage(
            _review_data(),
            [b"a"],
            [1796367001.0],
            prompt_template="Custom prompt for $camera.",
        )

        args, _ = client.send.call_args
        self.assertEqual(args[0], "Custom prompt for front.")

    def test_debug_save_writes_the_effective_prompt(self):
        client = _FakeClient(_valid_response())

        with tempfile.TemporaryDirectory() as clips_dir:
            with patch("myVision.genai.CLIPS_DIR", clips_dir):
                client.generate_fast_behavior_triage(
                    _review_data(),
                    [b"a"],
                    [1796367001.0],
                    prompt_template="Custom prompt for $camera.",
                    debug_save=True,
                )

            prompt_path = os.path.join(
                clips_dir,
                "genai-requests",
                "fast-triage-review-id",
                "prompt.txt",
            )
            with open(prompt_path) as f:
                saved_prompt = f.read()

        self.assertEqual(saved_prompt, "Custom prompt for front.")
        self.assertNotIn("$camera", saved_prompt)

    def test_strips_markdown_code_fences(self):
        client = _FakeClient(f"```json\n{_valid_response()}\n```")

        result = client.generate_fast_behavior_triage(
            _review_data(),
            [b"a"],
            [1796367001.0],
        )

        self.assertIsNotNone(result)

    def test_empty_response_returns_none(self):
        client = _FakeClient(None)

        self.assertIsNone(
            client.generate_fast_behavior_triage(
                _review_data(),
                [b"a"],
                [1796367001.0],
            )
        )

    def test_invalid_json_returns_none(self):
        client = _FakeClient("not json")

        self.assertIsNone(
            client.generate_fast_behavior_triage(
                _review_data(),
                [b"a"],
                [1796367001.0],
            )
        )

    def test_schema_mismatch_returns_none(self):
        client = _FakeClient(_valid_response().replace('"behaviors"', '"events"'))

        self.assertIsNone(
            client.generate_fast_behavior_triage(
                _review_data(),
                [b"a"],
                [1796367001.0],
            )
        )

    def test_no_images_returns_none_without_calling_the_model(self):
        client = _FakeClient(_valid_response())

        self.assertIsNone(
            client.generate_fast_behavior_triage(
                _review_data(),
                [],
                [],
            )
        )
        client.send.assert_not_called()


if __name__ == "__main__":
    unittest.main()
