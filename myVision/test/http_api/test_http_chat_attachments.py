"""HTTP tests for chat attachment upload, content access and cleanup."""

import datetime
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from myVision.api.chat import _append_messages
from myVision.models import (
    ChatArtifact,
    ChatAttachment,
    ChatConversation,
    ChatMessage,
    ChatPendingApproval,
    ChatTraceBlock,
)
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp

OWNER = {"remote-user": "alice", "remote-role": "viewer"}
OTHER = {"remote-user": "bob", "remote-role": "viewer"}
ADMIN = {"remote-user": "root", "remote-role": "admin"}
ANONYMOUS = {"remote-user": "anonymous", "remote-role": "viewer"}


def png_bytes() -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (24, 16), (255, 0, 0)).save(buffer, format="PNG")
    return buffer.getvalue()


class TestChatAttachmentsHttp(BaseTestHttp):
    def setUp(self):
        super().setUp(
            models=[
                ChatConversation,
                ChatMessage,
                ChatTraceBlock,
                ChatPendingApproval,
                ChatAttachment,
                ChatArtifact,
            ]
        )
        self.minimal_config["models"] = [
            {"devices": ["cpu"], "labelmap_path": "labelmap.txt"}
        ]
        self.app = super().create_app()
        self.client = AuthTestClient(self.app)

        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name) / "attachments"
        self.root.mkdir()
        patcher = patch("myVision.chat_attachments.store.ATTACHMENT_ROOT", self.root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _conversation(self, conversation_id: str, user: str = "alice"):
        now = datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
        return ChatConversation.create(
            id=conversation_id,
            user=user,
            title=None,
            frozen_at=now,
            created_at=now,
            updated_at=now,
        )

    def _upload(
        self,
        *,
        name: str = "photo.png",
        data: bytes | None = None,
        content_type: str = "image/png",
        headers: dict[str, str] | None = OWNER,
    ):
        return self.client.post(
            "/chat/attachments",
            files={
                "file": (name, data if data is not None else png_bytes(), content_type)
            },
            headers=headers or {},
        )

    def test_routes_are_registered(self) -> None:
        paths = self.app.openapi()["paths"]
        self.assertIn("/chat/attachments", paths)
        self.assertIn("/chat/attachments/{attachment_id}/content", paths)

    def test_upload_and_content_access(self) -> None:
        data = png_bytes()
        response = self._upload(data=data)
        self.assertEqual(response.status_code, 201)
        attachment = response.json()["attachment"]
        self.assertEqual(attachment["kind"], "image")
        self.assertEqual(attachment["name"], "photo.png")
        self.assertEqual(attachment["status"], "pending")
        self.assertEqual(attachment["size_bytes"], len(data))
        self.assertEqual(
            attachment["url"], f"/chat/attachments/{attachment['id']}/content"
        )
        self.assertNotIn("storage_path", attachment)

        content = self.client.get(
            f"/chat/attachments/{attachment['id']}/content", headers=OWNER
        )
        self.assertEqual(content.status_code, 200)
        self.assertEqual(content.content, data)
        self.assertEqual(content.headers["content-type"], "image/png")
        self.assertEqual(content.headers["x-content-type-options"], "nosniff")
        self.assertIn("inline", content.headers["content-disposition"])

        download = self.client.get(
            f"/chat/attachments/{attachment['id']}/content?download=1",
            headers=OWNER,
        )
        self.assertEqual(download.status_code, 200)
        self.assertIn("attachment", download.headers["content-disposition"])

        admin_content = self.client.get(
            f"/chat/attachments/{attachment['id']}/content", headers=ADMIN
        )
        self.assertEqual(admin_content.status_code, 200)

        other = self.client.get(
            f"/chat/attachments/{attachment['id']}/content", headers=OTHER
        )
        self.assertEqual(other.status_code, 404)

        anonymous = self.client.get(
            f"/chat/attachments/{attachment['id']}/content", headers=ANONYMOUS
        )
        self.assertEqual(anonymous.status_code, 401)

    def test_upload_requires_auth_and_validates_files(self) -> None:
        unauthorized = self._upload(headers=ANONYMOUS)
        self.assertEqual(unauthorized.status_code, 401)

        empty = self._upload(name="empty.png", data=b"")
        self.assertEqual(empty.status_code, 400)
        self.assertIn("error", empty.json())

        svg = self._upload(
            name="vector.svg",
            data=b"<svg xmlns='http://www.w3.org/2000/svg'></svg>",
            content_type="image/svg+xml",
        )
        self.assertEqual(svg.status_code, 400)
        self.assertIn("error", svg.json())

        disguised = self._upload(
            name="script.png",
            data=b"#!/bin/sh\necho hi\n",
            content_type="image/png",
        )
        self.assertEqual(disguised.status_code, 400)

        self._upload(data=png_bytes())
        self.assertEqual(ChatAttachment.select().count(), 1)

    def test_delete_conversation_cleans_bound_attachments(self) -> None:
        upload = self._upload()
        self.assertEqual(upload.status_code, 201)
        attachment = upload.json()["attachment"]
        attachment_id = attachment["id"]
        attachment_row = ChatAttachment.get(ChatAttachment.id == attachment_id)
        attachment_dir = Path(attachment_row.storage_path).parent
        self.assertTrue(attachment_dir.exists())

        conversation_id = "conv-attachment"
        self._conversation(conversation_id)
        message_ids = _append_messages(
            conversation_id,
            [{"role": "user", "content": "look"}],
            attachment_ids=[attachment_id],
            username="alice",
        )
        self.assertEqual(len(message_ids), 1)
        bound = ChatAttachment.get(ChatAttachment.id == attachment_id)
        self.assertEqual(bound.status, "bound")
        self.assertEqual(bound.conversation_id, conversation_id)
        self.assertEqual(bound.message_id, message_ids[0])
        self.assertIsNone(bound.expires_at)

        response = self.client.delete(
            f"/chat/conversations/{conversation_id}", headers=OWNER
        )
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(
            ChatAttachment.get_or_none(ChatAttachment.id == attachment_id)
        )
        self.assertFalse(attachment_dir.exists())


if __name__ == "__main__":
    unittest.main()
