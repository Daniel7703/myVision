"""Tests for attachment expansion, vision guards and video frame tools."""

import asyncio
import base64
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from myVision.api.chat import (
    _execute_get_video_attachment_frames,
    chat_completion,
)
from myVision.api.defs.request.chat_body import (
    ChatCompletionRequest,
    ChatMessage as RequestChatMessage,
)
from myVision.chat_attachments.expansion import (
    AttachmentExpansionError,
    expand_attachments_for_model,
    model_supports_vision,
)
from myVision.chat_attachments.media import MediaProcessingError
from myVision.chat_attachments.store import write_attachment_file
from myVision.genai.tool_images import split_tool_image
from myVision.models import ChatAttachment
from myVision.test.test_chat_attachments import AttachmentDatabaseTestCase


def _tool_request(
    conversation_id: str | None = "conv-1",
    user: str | None = "owner",
) -> SimpleNamespace:
    headers = {}
    if user is not None:
        headers["remote-user"] = user
    return SimpleNamespace(
        state=SimpleNamespace(conversation_id=conversation_id),
        headers=headers,
    )


class TestModelSupportsVision(unittest.TestCase):
    def test_client_without_vision_is_detected(self) -> None:
        client = SimpleNamespace(supports_vision=False)
        self.assertFalse(model_supports_vision(client))

    def test_configured_model_capability_takes_precedence(self) -> None:
        client = SimpleNamespace(
            genai_config=SimpleNamespace(model="vision-model"),
            supports_vision=False,
            list_model_capabilities=lambda: {
                "vision-model": {"supports_vision": True}
            },
        )
        self.assertTrue(model_supports_vision(client))

    def test_explicit_false_capability_is_detected(self) -> None:
        client = SimpleNamespace(
            genai_config=SimpleNamespace(model="text-only"),
            supports_vision=True,
            list_model_capabilities=lambda: {
                "text-only": {"supports_vision": False}
            },
        )
        self.assertFalse(model_supports_vision(client))

    def test_override_without_capabilities_is_allowed(self) -> None:
        client = SimpleNamespace(
            genai_config=SimpleNamespace(model="text-only"),
            supports_vision=False,
            list_model_capabilities=lambda: {
                "text-only": {"supports_vision": False}
            },
        )
        self.assertTrue(model_supports_vision(client, "different-model"))

    def test_capability_lookup_failure_falls_back(self) -> None:
        def fail() -> None:
            raise RuntimeError("unavailable")

        client = SimpleNamespace(supports_vision=False, list_model_capabilities=fail)
        self.assertFalse(model_supports_vision(client))


class TestAttachmentExpansion(AttachmentDatabaseTestCase):
    def test_image_prefers_analysis_file_and_does_not_mutate_input(self) -> None:
        attachment = self.make_attachment(
            "img-analysis",
            preview={
                "width": 100,
                "height": 80,
                "analysis_file": "analysis.jpg",
            },
        )
        write_attachment_file(attachment.id, "analysis.jpg", b"analysis-bytes")
        conversation = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "What is this?"},
                    {
                        "type": "attachment",
                        "attachment_id": attachment.id,
                        "kind": "image",
                        "name": "photo.png",
                        "media_type": "image/png",
                        "size_bytes": 4,
                    },
                ],
            }
        ]

        expanded = expand_attachments_for_model(conversation)

        encoded = base64.b64encode(b"analysis-bytes").decode()
        self.assertEqual(
            expanded[0]["content"],
            [
                {"type": "text", "text": "What is this?"},
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/jpeg;base64,{encoded}"},
                },
            ],
        )
        self.assertEqual(conversation[0]["content"][1]["type"], "attachment")

    def test_image_falls_back_to_source_file(self) -> None:
        attachment = self.make_attachment("img-source")
        write_attachment_file(attachment.id, "source.png", b"source-bytes")
        conversation = [
            {
                "role": "user",
                "content": [
                    {
                        "type": "attachment",
                        "attachment_id": attachment.id,
                        "kind": "image",
                        "name": "photo.png",
                        "media_type": "image/png",
                        "size_bytes": 12,
                    }
                ],
            }
        ]

        expanded = expand_attachments_for_model(conversation)

        encoded = base64.b64encode(b"source-bytes").decode()
        self.assertEqual(
            expanded[0]["content"][0],
            {
                "type": "image_url",
                "image_url": {"url": f"data:image/png;base64,{encoded}"},
            },
        )

    def test_video_expands_to_metadata_and_tool_hint(self) -> None:
        attachment = self.make_attachment(
            "vid-meta",
            kind="video",
            media_type="video/mp4",
            name="clip.mp4",
            preview={"duration": 125.5, "width": 640, "height": 480},
        )
        conversation = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Analyze this"},
                    {
                        "type": "attachment",
                        "attachment_id": attachment.id,
                        "kind": "video",
                        "name": "clip.mp4",
                        "media_type": "video/mp4",
                        "size_bytes": 100,
                    },
                ],
            }
        ]

        expanded = expand_attachments_for_model(conversation)

        parts = expanded[0]["content"]
        self.assertEqual(parts[0], {"type": "text", "text": "Analyze this"})
        self.assertEqual(parts[1]["type"], "text")
        text = parts[1]["text"]
        self.assertIn(attachment.id, text)
        self.assertIn("clip.mp4", text)
        self.assertIn("duration=125.50s", text)
        self.assertIn("resolution=640x480", text)
        self.assertIn("get_video_attachment_frames", text)
        self.assertIn("8 frames per minute", text)
        self.assertIn("120 frames", text)
        self.assertEqual(conversation[0]["content"][1]["type"], "attachment")

    def test_plain_messages_and_list_content_are_preserved(self) -> None:
        conversation = [
            {"role": "user", "content": "hello"},
            {
                "role": "user",
                "content": [{"type": "text", "text": "already structured"}],
            },
            {"role": "assistant", "content": "hi"},
        ]
        expanded = expand_attachments_for_model(conversation)
        self.assertEqual(expanded, conversation)
        self.assertIsNot(expanded, conversation)

    def test_invalid_or_missing_attachment_raises(self) -> None:
        cases = [
            [{"type": "attachment", "attachment_id": ""}],
            [{"type": "attachment", "attachment_id": "missing-id"}],
        ]
        for content in cases:
            with self.subTest(content=content):
                with self.assertRaises(AttachmentExpansionError):
                    expand_attachments_for_model(
                        [{"role": "user", "content": content}]
                    )

    def test_missing_file_and_unsupported_kind_raise(self) -> None:
        missing = self.make_attachment("img-missing")
        with self.assertRaises(AttachmentExpansionError):
            expand_attachments_for_model(
                [
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "attachment",
                                "attachment_id": missing.id,
                            }
                        ],
                    }
                ]
            )

        unsupported = self.make_attachment(
            "audio-1",
            kind="audio",
            media_type="audio/mpeg",
            preview={},
        )
        with self.assertRaises(AttachmentExpansionError):
            expand_attachments_for_model(
                [
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "attachment",
                                "attachment_id": unsupported.id,
                            }
                        ],
                    }
                ]
            )


class TestSplitToolImage(unittest.TestCase):
    def test_legacy_single_image_shape(self) -> None:
        raw = {
            "camera": "front_door",
            "_image_url": "data:image/png;base64,abc",
            "_image_text": "event snapshot",
        }
        cleaned, message = split_tool_image(raw)
        self.assertEqual(cleaned, {"camera": "front_door"})
        self.assertEqual(
            message,
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "event snapshot"},
                    {
                        "type": "image_url",
                        "image_url": {"url": "data:image/png;base64,abc"},
                    },
                ],
            },
        )

    def test_multiple_images_are_combined_in_order(self) -> None:
        raw = {
            "attachment_id": "vid-1",
            "_image_urls": [
                {"url": "data:image/jpeg;base64,1", "text": "frame 1"},
                {"url": "data:image/jpeg;base64,2", "text": "frame 2"},
            ],
        }
        cleaned, message = split_tool_image(raw)
        self.assertEqual(cleaned, {"attachment_id": "vid-1"})
        content = message["content"]
        self.assertEqual(content[0], {"type": "text", "text": "frame 1"})
        self.assertEqual(
            content[1],
            {
                "type": "image_url",
                "image_url": {"url": "data:image/jpeg;base64,1"},
            },
        )
        self.assertEqual(content[2], {"type": "text", "text": "frame 2"})
        self.assertEqual(
            content[3],
            {
                "type": "image_url",
                "image_url": {"url": "data:image/jpeg;base64,2"},
            },
        )

    def test_result_without_images(self) -> None:
        raw = {"ok": True}
        cleaned, message = split_tool_image(raw)
        self.assertIs(cleaned, raw)
        self.assertIsNone(message)


class TestVideoAttachmentFramesTool(AttachmentDatabaseTestCase):
    def _bound_video(self, attachment_id: str = "video-1") -> ChatAttachment:
        return self.make_attachment(
            attachment_id,
            kind="video",
            name="clip.mp4",
            media_type="video/mp4",
            conversation_id="conv-1",
            message_id="msg-1",
            status="bound",
            preview={"duration": 600.0, "width": 1920, "height": 1080},
        )

    def test_rejects_missing_conversation_or_attachment_id(self) -> None:
        result = asyncio.run(
            _execute_get_video_attachment_frames(
                _tool_request(conversation_id=None),
                {"attachment_id": "video-1"},
                [],
            )
        )
        self.assertIn("error", result)

        self._bound_video()
        result = asyncio.run(
            _execute_get_video_attachment_frames(
                _tool_request(),
                {},
                [],
            )
        )
        self.assertIn("error", result)

    def test_rejects_invalid_parameters(self) -> None:
        self._bound_video()
        invalid_arguments = [
            {"attachment_id": "video-1", "frame_count": 0},
            {"attachment_id": "video-1", "frame_count": 121},
            {"attachment_id": "video-1", "frame_count": 1.5},
            {"attachment_id": "video-1", "frame_count": True},
            {"attachment_id": "video-1", "interval_seconds": 0},
            {"attachment_id": "video-1", "interval_seconds": -1},
            {
                "attachment_id": "video-1",
                "frame_count": 10,
                "interval_seconds": 2,
            },
        ]
        for arguments in invalid_arguments:
            with self.subTest(arguments=arguments):
                result = asyncio.run(
                    _execute_get_video_attachment_frames(
                        _tool_request(), arguments, []
                    )
                )
                self.assertIn("error", result)

    def test_rejects_attachment_not_bound_to_conversation(self) -> None:
        self._bound_video()
        image = self.make_attachment(
            "image-1",
            conversation_id="conv-1",
            message_id="msg-1",
            status="bound",
        )
        pending = self.make_attachment(
            "video-pending",
            kind="video",
            name="clip.mp4",
            media_type="video/mp4",
            conversation_id="conv-1",
            status="pending",
            preview={"duration": 10.0, "width": 640, "height": 480},
        )
        cases = [
            (_tool_request(), {"attachment_id": "missing"}),
            (_tool_request(conversation_id="conv-2"), {"attachment_id": "video-1"}),
            (_tool_request(), {"attachment_id": image.id}),
            (_tool_request(), {"attachment_id": pending.id}),
            (
                _tool_request(user="other"),
                {"attachment_id": "video-1"},
            ),
        ]
        for request, arguments in cases:
            with self.subTest(arguments=arguments):
                result = asyncio.run(
                    _execute_get_video_attachment_frames(request, arguments, [])
                )
                self.assertIn("error", result)

    def test_returns_frames_as_multi_image_user_message(self) -> None:
        self._bound_video()
        first_path, _ = write_attachment_file("video-1", "frame-0.jpg", b"frame-1")
        second_path, _ = write_attachment_file("video-1", "frame-1.jpg", b"frame-2")
        extraction = SimpleNamespace(
            frames=[
                SimpleNamespace(timestamp=0.5, storage_path=first_path),
                SimpleNamespace(timestamp=1.5, storage_path=second_path),
            ],
            cached=False,
        )
        with patch(
            "myVision.api.chat.extract_video_frames", return_value=extraction
        ) as extract:
            result = asyncio.run(
                _execute_get_video_attachment_frames(
                    _tool_request(),
                    {
                        "attachment_id": "video-1",
                        "frame_count": 2,
                        "start_seconds": 0,
                        "end_seconds": 2,
                    },
                    [],
                )
            )

        self.assertNotIn("error", result)
        extract.assert_called_once()
        self.assertEqual(
            extract.call_args.args[:2],
            ("video-1", str(self.root / "video-1" / "source.png")),
        )
        self.assertEqual(extract.call_args.kwargs["frame_count"], 2)
        self.assertEqual(extract.call_args.kwargs["start_seconds"], 0.0)
        self.assertEqual(extract.call_args.kwargs["end_seconds"], 2.0)
        self.assertEqual(result["frame_count"], 2)
        self.assertFalse(result["cached"])
        self.assertEqual(
            result["frames"],
            [
                {"index": 1, "timestamp": 0.5},
                {"index": 2, "timestamp": 1.5},
            ],
        )
        self.assertEqual(len(result["_image_urls"]), 2)
        self.assertEqual(
            result["_image_urls"][0]["url"],
            "data:image/jpeg;base64," + base64.b64encode(b"frame-1").decode(),
        )
        self.assertEqual(
            result["_image_urls"][0]["text"], "Video frame 1/2 at 0.50s"
        )
        self.assertEqual(
            result["_image_urls"][1]["text"], "Video frame 2/2 at 1.50s"
        )

        cleaned, message = split_tool_image(result)
        self.assertNotIn("_image_urls", cleaned)
        self.assertEqual(
            len(
                [
                    part
                    for part in message["content"]
                    if part["type"] == "image_url"
                ]
            ),
            2,
        )

    def test_default_arguments_and_cached_flag_are_passed_through(self) -> None:
        self._bound_video()
        frame_path, _ = write_attachment_file("video-1", "frame-only.jpg", b"frame")
        extraction = SimpleNamespace(
            frames=[SimpleNamespace(timestamp=5.0, storage_path=frame_path)],
            cached=True,
        )
        with patch(
            "myVision.api.chat.extract_video_frames", return_value=extraction
        ) as extract:
            result = asyncio.run(
                _execute_get_video_attachment_frames(
                    _tool_request(), {"attachment_id": "video-1"}, []
                )
            )

        self.assertNotIn("error", result)
        self.assertTrue(result["cached"])
        self.assertEqual(extract.call_args.args[2], 600.0)
        self.assertIsNone(extract.call_args.kwargs["frame_count"])
        self.assertIsNone(extract.call_args.kwargs["interval_seconds"])
        self.assertIsNone(extract.call_args.kwargs["start_seconds"])
        self.assertIsNone(extract.call_args.kwargs["end_seconds"])

    def test_extraction_error_is_returned(self) -> None:
        self._bound_video()
        with patch(
            "myVision.api.chat.extract_video_frames",
            side_effect=MediaProcessingError("Cannot decode video"),
        ):
            result = asyncio.run(
                _execute_get_video_attachment_frames(
                    _tool_request(), {"attachment_id": "video-1"}, []
                )
            )
        self.assertIn("Cannot decode video", result["error"])

        extraction = SimpleNamespace(
            frames=[
                SimpleNamespace(
                    timestamp=1.0,
                    storage_path=str(self.root / "video-1" / "missing.jpg"),
                )
            ],
            cached=False,
        )
        with patch(
            "myVision.api.chat.extract_video_frames", return_value=extraction
        ):
            result = asyncio.run(
                _execute_get_video_attachment_frames(
                    _tool_request(), {"attachment_id": "video-1"}, []
                )
            )
        self.assertIn("error", result)


class TestChatCompletionVisionGuard(AttachmentDatabaseTestCase):
    def _request(self, client: SimpleNamespace):  # type: ignore[name-defined]
        return SimpleNamespace(
            app=SimpleNamespace(
                genai_manager=SimpleNamespace(chat_client=client)
            ),
            headers={"remote-user": "owner"},
        )

    def _body(self, attachment_id: str) -> ChatCompletionRequest:
        return ChatCompletionRequest(
            message=RequestChatMessage(role="user", content="look at this"),
            attachment_ids=[attachment_id],
        )

    def test_non_vision_model_is_rejected_before_conversation_creation(self) -> None:
        attachment = self.make_attachment("img-guard")
        write_attachment_file(attachment.id, "source.png", b"image")
        client = SimpleNamespace(supports_vision=False)
        with patch("myVision.api.chat._resolve_conversation") as resolve:
            response = asyncio.run(
                chat_completion(self._request(client), self._body(attachment.id))
            )
        self.assertEqual(response.status_code, 400)
        self.assertIn("does not support image or video", response.body.decode())
        resolve.assert_not_called()
        attachment = ChatAttachment.get_by_id(attachment.id)
        self.assertEqual(attachment.status, "pending")
        self.assertIsNone(attachment.conversation_id)

    def test_expansion_failure_is_rejected_before_conversation_creation(self) -> None:
        attachment = self.make_attachment("img-expand-error")
        write_attachment_file(attachment.id, "source.png", b"image")
        client = SimpleNamespace(supports_vision=True)
        with (
            patch("myVision.api.chat._resolve_conversation") as resolve,
            patch(
                "myVision.api.chat.expand_attachments_for_model",
                side_effect=AttachmentExpansionError("Attachment cannot be read."),
            ),
        ):
            response = asyncio.run(
                chat_completion(self._request(client), self._body(attachment.id))
            )
        self.assertEqual(response.status_code, 400)
        self.assertIn("Attachment cannot be read.", response.body.decode())
        resolve.assert_not_called()
        attachment = ChatAttachment.get_by_id(attachment.id)
        self.assertEqual(attachment.status, "pending")
        self.assertIsNone(attachment.conversation_id)


if __name__ == "__main__":
    unittest.main()
