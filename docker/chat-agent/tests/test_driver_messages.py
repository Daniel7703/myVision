"""Tests for driver translation of stored conversation messages."""

import unittest

from openjiuwen.core.foundation.llm.schema.message import (
    AssistantMessage,
    SystemMessage,
    UserMessage,
)

from chat_harness import contract as c
from chat_harness import driver


def _request(messages: list[c.RunMessage]) -> c.CreateRunRequest:
    return c.CreateRunRequest(
        run_id="run-1",
        conversation_id="conv-1",
        messages=messages,
    )


class TestDriverMessages(unittest.TestCase):
    def test_run_message_accepts_multimodal_content(self) -> None:
        content = [
            {"type": "text", "text": "what is this?"},
            {
                "type": "image_url",
                "image_url": {"url": "data:image/png;base64,abc"},
            },
        ]

        message = c.RunMessage(role="user", content=content)

        self.assertEqual(message.content, content)

    def test_last_user_message_plain_text(self) -> None:
        request = _request(
            [
                c.RunMessage(role="user", content="first"),
                c.RunMessage(role="user", content="second"),
            ]
        )

        self.assertEqual(driver._last_user_message(request), "second")
        self.assertEqual(driver._content_text("plain"), "plain")

    def test_last_user_message_joins_multimodal_text(self) -> None:
        content = [
            {"type": "text", "text": "first "},
            {"type": "text", "text": " second"},
            {
                "type": "image_url",
                "image_url": {"url": "data:image/png;base64,abc"},
            },
        ]
        request = _request([c.RunMessage(role="user", content=content)])

        self.assertEqual(driver._content_text(content), "first\nsecond")
        self.assertEqual(driver._last_user_message(request), "first\nsecond")

    def test_last_user_message_image_only_fallback(self) -> None:
        content = [
            {
                "type": "image_url",
                "image_url": {"url": "data:image/png;base64,abc"},
            }
        ]
        request = _request([c.RunMessage(role="user", content=content)])

        self.assertEqual(
            driver._last_user_message(request),
            "Analyze the attached content.",
        )

    def test_last_user_message_requires_a_non_empty_user_message(self) -> None:
        no_user = _request([c.RunMessage(role="assistant", content="hi")])
        empty = _request([c.RunMessage(role="user", content=[])])

        with self.assertRaises(driver.RunError):
            driver._last_user_message(no_user)
        with self.assertRaises(driver.RunError):
            driver._last_user_message(empty)

    def test_to_message_preserves_user_and_model_content(self) -> None:
        content = [
            {"type": "text", "text": "what is this?"},
            {
                "type": "image_url",
                "image_url": {"url": "data:image/png;base64,abc"},
            },
        ]

        user = driver._to_message(c.RunMessage(role="user", content=content))
        assistant = driver._to_message(
            c.RunMessage(role="assistant", content="answer")
        )
        system = driver._to_message(
            c.RunMessage(role="system", content="instructions")
        )
        tool = driver._to_message(c.RunMessage(role="tool", content="done"))

        self.assertIsInstance(user, UserMessage)
        self.assertEqual(user.content, content)
        self.assertIsInstance(assistant, AssistantMessage)
        self.assertEqual(assistant.content, "answer")
        self.assertIsInstance(system, SystemMessage)
        self.assertEqual(system.content, "instructions")
        self.assertIsInstance(tool, UserMessage)
        self.assertEqual(tool.content, "Tool result: done")

    def test_history_preserves_prior_images_and_injects_current_images(self) -> None:
        prior_content = [
            {"type": "text", "text": "prior image"},
            {
                "type": "image_url",
                "image_url": {"url": "data:image/png;base64,first"},
            },
        ]
        current_image = {
            "type": "image_url",
            "image_url": {"url": "data:image/png;base64,current"},
        }
        request = _request(
            [
                c.RunMessage(role="system", content="instructions"),
                c.RunMessage(role="user", content=prior_content),
                c.RunMessage(role="assistant", content="answer"),
                c.RunMessage(
                    role="user",
                    content=[
                        {"type": "text", "text": "what about this?"},
                        current_image,
                    ],
                ),
            ]
        )

        history = driver._history_messages(request)

        self.assertEqual(len(history), 4)
        self.assertIsInstance(history[1], UserMessage)
        self.assertEqual(history[1].content, prior_content)
        self.assertIsInstance(history[3], UserMessage)
        self.assertEqual(
            history[3].content,
            [
                {
                    "type": "text",
                    "text": "Images attached to the current user message.",
                },
                current_image,
            ],
        )

    def test_history_without_current_images_keeps_existing_messages(self) -> None:
        request = _request(
            [
                c.RunMessage(role="user", content="first"),
                c.RunMessage(role="assistant", content="answer"),
                c.RunMessage(role="user", content="second"),
            ]
        )

        history = driver._history_messages(request)

        self.assertEqual(len(history), 2)
        self.assertEqual(history[0].content, "first")
        self.assertEqual(history[1].content, "answer")


if __name__ == "__main__":
    unittest.main()
